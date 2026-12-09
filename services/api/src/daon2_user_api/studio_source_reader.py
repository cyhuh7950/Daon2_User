"""Studio 생성용 Source 본문 리더. WO-F2 T2-01.

본문 1차 소스는 understanding_results.canonical_json.parser_validation(text/markdown/page_texts)이다(결정 G1).
문서 구조(개요)는 저장하지 않고 읽을 때 추출한다(G2).
"""

from __future__ import annotations

import json
import re
from contextlib import nullcontext
from dataclasses import dataclass
from typing import Mapping, Sequence

from .authorization import Action
from .cloud_storage import CloudAccessContext
from .studio_workspace import StudioContext, StudioError
from .template_source import is_template_filename

MAX_SECTION_CHARS = 3000
_OFFICE_SUFFIX = {"pptx_slide": ".pptx", "docx_part": ".docx"}
_HEADING = re.compile(r"^(#{1,6})\s+(.+?)\s*$", re.M)


_OFFICE_LABELS = {"pptx_slide": ("slide", "슬라이드"), "docx_part": ("part", "부분")}


def locator_label(kind: object, value: object) -> str:
    """사람이 읽는 위치 글. 오피스 로케이터는 '슬라이드 3'·'부분 3', 그 밖은 '종류 값' 그대로."""
    label = _OFFICE_LABELS.get(kind) if isinstance(kind, str) else None
    if label is not None and isinstance(value, str):
        try:
            parsed = json.loads(value)
        except ValueError:
            parsed = None
        if isinstance(parsed, dict) and list(parsed) == [label[0]] and type(parsed[label[0]]) is int:
            return f"{label[1]} {parsed[label[0]]}"
    return f"{kind or ''} {value or ''}".strip()


@dataclass(frozen=True, slots=True)
class SourceSection:
    source_version_id: str
    evidence_span_id: str | None
    locator_kind: str      # 'page' | 'section' | 'docx_block' | 'pptx_slide' | 'docx_part'
    locator_value: str
    heading: str | None
    text: str


@dataclass(frozen=True, slots=True)
class SourceText:
    source_id: str
    source_version_id: str
    filename: str
    sections: tuple[SourceSection, ...]
    truncated: bool


def _chunks(text: str, limit: int = MAX_SECTION_CHARS) -> list[str]:
    text = text.strip()
    if len(text) <= limit:
        return [text] if text else []
    parts, current = [], ""
    for paragraph in re.split(r"\n{2,}", text):
        if len(current) + len(paragraph) + 2 > limit and current:
            parts.append(current.strip())
            current = ""
        while len(paragraph) > limit:
            parts.append(paragraph[:limit])
            paragraph = paragraph[limit:]
        current += paragraph + "\n\n"
    if current.strip():
        parts.append(current.strip())
    return parts


def _numbered_pages(pages: object, *, objects: bool) -> list[tuple[int, str]]:
    """쪽별 본문 → [(쪽 번호, 글)]. 예전 문자열 목록(순번이 쪽)과, objects=True(PDF 글자층)일 때 {"page": 정수, "text": 글} 객체 목록을 받는다.

    글 파일 등 다른 해석 결과도 전체 글을 1쪽 객체로 감싸 저장하지만 실제 쪽이 아니므로 쪽으로 나누지 않는다(제목 단위 분할 유지).
    """
    if not isinstance(pages, (list, tuple)):
        return []
    result: list[tuple[int, str]] = []
    for index, item in enumerate(pages, 1):
        if isinstance(item, str):
            number, text = index, item
        elif objects and isinstance(item, Mapping) and type(item.get("page")) is int and isinstance(item.get("text"), str):
            number, text = int(item["page"]), str(item["text"])
        else:
            continue
        if text.strip():
            result.append((number, text))
    return result


def split_sections(source_version_id: str, parser: Mapping[str, object], *, max_chars: int,
                   spans_by_page: Mapping[int, str] | None = None, office_kind: str | None = None) -> tuple[list[SourceSection], bool]:
    """parser_validation → 섹션 목록. PDF 등 쪽 단위 본문은 page 로케이터, 그 밖은 section 순번."""
    sections: list[SourceSection] = []
    total = 0
    truncated = False

    def add(kind: str, value: str, heading: str | None, text: str) -> bool:
        nonlocal total, truncated
        if total + len(text) > max_chars:
            truncated = True
            return False
        total += len(text)
        span = spans_by_page.get(int(value)) if (spans_by_page and kind == "page" and value.isdigit()) else None
        sections.append(SourceSection(source_version_id, span, kind, value, heading, text))
        return True

    pages = parser.get("page_texts")
    if office_kind and parser.get("role") == "office_text_layer" and isinstance(pages, (list, tuple)):
        # 오피스 글자층: 슬라이드·부분 하나가 한 섹션(전체 글자). 조각으로 나누지 않아 근거 보기와 같은 단위로 다시 연다.
        from .office_text_understanding import encode_office_locator
        for item in pages:
            number, text = (item.get("page"), item.get("text")) if isinstance(item, Mapping) else (None, None)
            if type(number) is not int or not isinstance(text, str) or not text.strip():
                continue
            try:
                locator = encode_office_locator(office_kind, number)
            except ValueError:
                raise StudioError("AUTHORING_REFERENCE_UNAVAILABLE", 409) from None
            body = text.strip()
            if not sections and len(body) > max_chars:
                # 첫 섹션이 예산을 넘어도 비워 두지 않는다: 같은 위치로 예산까지 잘라 하나만 낸다.
                cut = body[:max_chars]
                boundary = max(cut.rfind(mark) for mark in (" ", "\n", "\t"))
                if boundary >= max_chars - 200 and boundary > 0:
                    cut = cut[:boundary]
                add(office_kind, locator, None, cut.rstrip())
                truncated = True
                break
            if not add(office_kind, locator, None, body):
                break
        return sections, truncated
    numbered = _numbered_pages(pages, objects=parser.get("role") == "pdf_text_layer")
    if numbered:
        for number, page in numbered:
            for piece in _chunks(page):
                if not add("page", str(number), None, piece):
                    return sections, truncated
        return sections, truncated
    body = parser.get("markdown") if isinstance(parser.get("markdown"), str) and parser.get("markdown") else parser.get("text")
    if not isinstance(body, str):
        return sections, truncated
    matches = list(_HEADING.finditer(body))
    blocks: list[tuple[str | None, str]] = []
    if matches:
        if body[:matches[0].start()].strip():
            blocks.append((None, body[:matches[0].start()]))
        for index, match in enumerate(matches):
            end = matches[index + 1].start() if index + 1 < len(matches) else len(body)
            blocks.append((match.group(2), body[match.end():end]))
    else:
        blocks.append((None, body))
    ordinal = 0
    for heading, content in blocks:
        for piece in _chunks(content):
            ordinal += 1
            if not add("section", f"s{ordinal}", heading, (f"{heading}\n{piece}" if heading else piece)):
                return sections, truncated
    return sections, truncated


class StudioSourceReader:
    def __init__(self, cloud_store, *, object_storage=None) -> None:  # type: ignore[no-untyped-def]
        self._store = cloud_store
        self._storage = object_storage

    @staticmethod
    def _source_row(connection, context: StudioContext, version_id: str):  # type: ignore[no-untyped-def]
        """(source_id, 파일명, parser_validation) 한 줄. 삭제된 Source는 None."""
        return connection.execute(
            "SELECT sv.source_id,COALESCE(sv.canonical_json->>'filename',s.canonical_json->>'filename',sv.record_id),"
            "(SELECT ur.canonical_json->'parser_validation' FROM understanding_results ur WHERE ur.tenant_id=sv.tenant_id "
            " AND ur.workspace_id=sv.workspace_id AND ur.source_version_id=sv.record_id ORDER BY ur.version DESC LIMIT 1) "
            "FROM source_versions sv JOIN sources s ON s.tenant_id=sv.tenant_id AND s.workspace_id=sv.workspace_id AND s.record_id=sv.source_id "
            "WHERE sv.tenant_id=%s AND sv.workspace_id=%s AND sv.record_id=%s "
            "AND NOT EXISTS(SELECT 1 FROM deletion_requests d WHERE d.tenant_id=sv.tenant_id AND d.workspace_id=sv.workspace_id "
            "AND d.source_id=sv.source_id AND d.source_active=false)",
            (context.tenant_id, context.workspace_id, version_id)).fetchone()

    def read(self, context: StudioContext, source_version_ids: Sequence[str], *, max_chars_per_source: int = 120_000,
             require_body: bool = False, action: Action = Action.GENERATE, connection=None) -> tuple[SourceText, ...]:  # type: ignore[no-untyped-def]
        result: list[SourceText] = []
        scope = CloudAccessContext(context.tenant_id, context.workspace_id, context.actor_id, "studio.v2.read")
        transaction = self._store._transaction(scope) if connection is None else nullcontext(connection)
        with transaction as connection:
            for version_id in source_version_ids:
                row = self._source_row(connection, context, version_id)
                if row is not None and is_template_filename(row[1]):
                    # WO-N11 ③-0: 템플릿 파일(.potx·.dotx)은 문서 템플릿으로만 쓴다. 작성 근거·문체 표본에 넣지 않는다.
                    continue
                if row is None:
                    if require_body:
                        raise StudioError("AUTHORING_REFERENCE_UNAVAILABLE", 409)
                    continue
                spans = {}
                for span_id, canonical in connection.execute(
                        "SELECT record_id,canonical_json FROM evidence_spans WHERE tenant_id=%s AND workspace_id=%s AND source_version_id=%s ORDER BY record_id",
                        (context.tenant_id, context.workspace_id, version_id)).fetchall():
                    page = canonical.get("page") if isinstance(canonical, dict) else None
                    if isinstance(page, int) and page not in spans:
                        spans[page] = str(span_id)
                parser = row[2] if isinstance(row[2], dict) else {}
                name = str(row[1]).lower()
                office_kind = "pptx_slide" if name.endswith(".pptx") else "docx_part" if name.endswith(".docx") else None
                sections, truncated = split_sections(version_id, parser, max_chars=max_chars_per_source, spans_by_page=spans,
                                                     office_kind=office_kind)
                if require_body and not sections and str(row[1]).lower().endswith(".docx"):
                    sections, truncated = self._docx_sections(context, version_id, max_chars_per_source, action, connection)
                if require_body and not sections:
                    raise StudioError("AUTHORING_REFERENCE_UNAVAILABLE", 409)
                if not sections:
                    # 본문이 없으면 근거 구간 텍스트라도 쓴다(색인 핵심 사실).
                    for span_id, canonical in connection.execute(
                            "SELECT record_id,canonical_json FROM evidence_spans WHERE tenant_id=%s AND workspace_id=%s AND source_version_id=%s ORDER BY record_id",
                            (context.tenant_id, context.workspace_id, version_id)).fetchall():
                        if isinstance(canonical, dict) and isinstance(canonical.get("text"), str):
                            loc = canonical.get("locator") if isinstance(canonical.get("locator"), dict) else {}
                            sections.append(SourceSection(version_id, str(span_id), str(loc.get("kind") or "section"),
                                                          str(loc.get("value") or canonical.get("page") or "s1"), None, canonical["text"]))
                result.append(SourceText(str(row[0]), version_id, str(row[1]), tuple(sections), truncated))
        if not any(item.sections for item in result):
            raise StudioError("STUDIO_NO_READY_SOURCE", 409)
        return tuple(result)

    def _docx_sections(self, context: StudioContext, version_id: str, max_chars: int, action: Action,
                       connection) -> tuple[list[SourceSection], bool]:  # type: ignore[no-untyped-def]
        from .docx_source import encode_docx_block, read_docx
        from .source_ingest import SourceRejected
        from .studio_original_reader import StudioOriginalReader

        if self._storage is None:
            raise StudioError("AUTHORING_REFERENCE_UNAVAILABLE", 409)
        try:
            original = StudioOriginalReader(self._store, self._storage).read_docx(context, version_id, action=action, connection=connection)
            document = read_docx(original)
        except SourceRejected:
            raise StudioError("AUTHORING_REFERENCE_UNAVAILABLE", 409) from None
        sections: list[SourceSection] = []
        total = 0
        for block in document.blocks:
            body = block["text"]
            if not body.strip():
                continue
            if total + len(body) > max_chars:
                return sections, True
            locator = encode_docx_block(block["block_id"], 0, len(body))
            sections.append(SourceSection(version_id, None, "docx_block", locator, None, body))
            total += len(body)
        return sections, False

    def read_section(self, context: StudioContext, source_version_id: str, locator_kind: str, locator_value: str) -> tuple[str, str] | None:
        """(파일명, 본문) — 근거 보기에서 span이 없는 로케이터를 다시 찾는다."""
        if locator_kind in _OFFICE_SUFFIX:
            return self._office_section(context, source_version_id, locator_kind, locator_value)
        for source in self.read(context, [source_version_id], require_body=locator_kind == "docx_block", action=Action.VIEW):
            matches = [s.text for s in source.sections if s.locator_kind == locator_kind and s.locator_value == locator_value]
            if matches:
                return source.filename, "\n\n".join(matches)
        return None

    def _office_section(self, context: StudioContext, source_version_id: str, locator_kind: str,
                        locator_value: str) -> tuple[str, str] | None:
        """슬라이드·부분 번호로 그 장의 전체 글을 바로 찾는다. 읽기 예산과 무관하게 작성 때와 같은 글이 열린다."""
        from .office_text_understanding import decode_office_locator
        try:
            number = decode_office_locator(locator_kind, locator_value)
        except ValueError:
            return None
        scope = CloudAccessContext(context.tenant_id, context.workspace_id, context.actor_id, "studio.v2.read")
        with self._store._transaction(scope) as connection:
            row = self._source_row(connection, context, source_version_id)
        if row is None or not str(row[1]).lower().endswith(_OFFICE_SUFFIX[locator_kind]):
            return None
        parser = row[2] if isinstance(row[2], dict) else {}
        pages = parser.get("page_texts")
        if parser.get("role") != "office_text_layer" or not isinstance(pages, (list, tuple)):
            return None
        for item in pages:
            if isinstance(item, Mapping) and item.get("page") == number and type(item.get("page")) is int:
                text = item.get("text")
                if isinstance(text, str) and text.strip():
                    return str(row[1]), text.strip()
        return None
