"""학습 문서(PPTX·DOCX)로 내용 없는 템플릿 만들기(WO-N11 ③-0 §5.3·§5.4). 순수 함수, DB 없음.

먼저 `check_office_package`로 안전 검사를 하고(거부는 `SourceRejected` 그대로), .potx·.dotx 본 파트
콘텐츠 형식은 메모리에서 일반 형식으로 바꿔 연다. 지우기 규칙(Global Constraints):
- PPTX: 슬라이드·발표자 노트·메모·사용자 지정 속성 지우기, 문서 속성 빈 값. 마스터·레이아웃(노트·유인물
  마스터 포함)의 자리표시자가 아닌 글 상자 글자와 바닥글·날짜·슬라이드 번호(·머리글) 자리표시자의 고정 글자
  지우기. 그림·도형·배경·테마 유지
- DOCX: 본문을 지우고 마지막 `w:sectPr`만 남김. 머리말·꼬리말은 그림·필드가 든 런은 남기고 글자 런은 지움.
  메모·변경 내용 추적·사용자 지정 XML·사용자 지정 속성 지우기, 문서 속성 빈 값. 스타일·번호·쪽 설정 유지
돌려주는 파일은 언제나 .pptx·.docx(일반 본 파트 형식)다.
"""
from __future__ import annotations

import io
import json
import zipfile
from dataclasses import dataclass
from typing import Any

from lxml import etree

from ..office_package import check_office_package
from ..source_ingest import SourceRejected

INFO_MAX_BYTES = 8192
REMOVED_TEXTS_MAX = 50
REMOVED_TEXT_CHARS = 120

_MAIN_PARTS = {"pptx": "ppt/presentation.xml", "docx": "word/document.xml"}
_TEMPLATE_TO_MAIN = {
    "application/vnd.openxmlformats-officedocument.presentationml.template.main+xml":
        "application/vnd.openxmlformats-officedocument.presentationml.presentation.main+xml",
    "application/vnd.openxmlformats-officedocument.wordprocessingml.template.main+xml":
        "application/vnd.openxmlformats-officedocument.wordprocessingml.document.main+xml",
}
_TYPES_NS = "http://schemas.openxmlformats.org/package/2006/content-types"
_A = "http://schemas.openxmlformats.org/drawingml/2006/main"
_P = "http://schemas.openxmlformats.org/presentationml/2006/main"
_W = "http://schemas.openxmlformats.org/wordprocessingml/2006/main"
_V = "urn:schemas-microsoft-com:vml"
_WP = "http://schemas.openxmlformats.org/drawingml/2006/wordprocessingDrawing"
_R = "http://schemas.openxmlformats.org/officeDocument/2006/relationships"

# 관계 형식 이름(마지막 경로 조각)으로 지우는 관계. Transitional·Strict·Microsoft 확장 주소를 함께 다룬다.
_DROP_PACKAGE_RELS = frozenset(("custom-properties", "thumbnail"))
_DROP_PPTX_RELS = frozenset(("commentAuthors", "authors", "customXml"))
_DROP_DOCX_RELS = frozenset((
    "comments", "commentsExtended", "commentsIds", "commentsExtensible", "people",
    "customXml", "glossaryDocument",
))
# 고정 글자를 지우는 자리표시자 형식: 바닥글·날짜·슬라이드 번호·머리글(노트·유인물 마스터).
_FIXED_TEXT_PLACEHOLDERS = frozenset(("ftr", "dt", "sldNum", "hdr"))
_CORE_TEXT_FIELDS = ("title", "author", "keywords", "comments", "last_modified_by",
                     "subject", "category", "content_status", "identifier", "version")
# 변경 내용 추적: 내용째 지우는 요소, 감싼 것만 벗기는 요소.
_REVISION_DROP = frozenset((
    "del", "moveFrom", "moveFromRangeStart", "moveFromRangeEnd", "moveToRangeStart", "moveToRangeEnd",
    "rPrChange", "pPrChange", "sectPrChange", "tblPrChange", "tblPrExChange", "tblGridChange",
    "tcPrChange", "trPrChange", "numberingChange",
    "commentRangeStart", "commentRangeEnd",
))
_REVISION_UNWRAP = frozenset(("ins", "moveTo"))
_KEEP_RUN_CHILDREN = frozenset((f"{{{_W}}}drawing", f"{{{_W}}}pict", f"{{{_W}}}fldChar",
                                f"{{{_W}}}instrText", f"{{{_W}}}object"))


@dataclass(frozen=True)
class TemplateResult:
    content: bytes
    format: str
    info: dict


def template_info_bytes(info: dict) -> int:
    """템플릿 정보를 저장할 때의 직렬화 크기(UTF-8 바이트)."""
    return len(json.dumps(info, ensure_ascii=False, separators=(",", ":")).encode("utf-8"))


def make_template(content: bytes, fmt: str) -> TemplateResult:
    """학습 문서로 옛 글자가 없는 템플릿을 만든다. 안전 검사 거부는 `SourceRejected` 그대로 올린다."""
    main_part = _MAIN_PARTS.get(fmt)
    if main_part is None:
        raise SourceRejected("UNSUPPORTED_FORMAT")
    archive = check_office_package(content, fmt)
    try:
        normalized = _normalize_main_type(archive, main_part)
    finally:
        archive.close()
    if fmt == "pptx":
        output, info = _make_pptx(normalized)
    else:
        output, info = _make_docx(normalized)
    return TemplateResult(content=output, format=fmt, info=_fit_info(info))


# ---------------------------------------------------------------- 공통

def _parser() -> etree.XMLParser:
    return etree.XMLParser(resolve_entities=False, no_network=True, load_dtd=False, huge_tree=False)


def _normalize_main_type(archive: zipfile.ZipFile, main_part: str) -> bytes:
    """본 파트가 .potx·.dotx 콘텐츠 형식이면 일반 형식으로 바꾼 패키지 바이트를 만든다(라이브러리가 템플릿 형식을 열지 않음)."""
    raw = archive.read("[Content_Types].xml")
    root = etree.fromstring(raw, _parser())
    changed = False
    for element in root.iter(f"{{{_TYPES_NS}}}Override"):
        if (element.get("PartName") or "").lstrip("/").lower() != main_part:
            continue
        replacement = _TEMPLATE_TO_MAIN.get(element.get("ContentType") or "")
        if replacement:
            element.set("ContentType", replacement)
            changed = True
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as target:
        for info in archive.infolist():
            if info.filename.endswith("/"):
                continue
            data = archive.read(info)
            if changed and info.filename == "[Content_Types].xml":
                data = etree.tostring(root, xml_declaration=True, encoding="UTF-8", standalone=True)
            target.writestr(info.filename, data)
    return buffer.getvalue()


def _local(tag: object) -> str:
    return etree.QName(tag).localname if isinstance(tag, str) else ""


def _rel_kind(reltype: str) -> str:
    return reltype.rstrip("/").rsplit("/", 1)[-1]


def _part_root(part: Any) -> Any:
    """XML 파트면 해석된 요소를, 일반 파트면 바이트를 안전 파서로 해석한 요소를 돌려준다."""
    element = getattr(part, "_element", None)
    if element is not None:
        return element
    try:
        return etree.fromstring(part.blob, _parser())
    except etree.XMLSyntaxError:
        return None


def _store_root(part: Any, root: Any) -> None:
    if getattr(part, "_element", None) is None:
        part._blob = etree.tostring(root, xml_declaration=True, encoding="UTF-8", standalone=True)


def _drop_rels(source: Any, kinds: frozenset[str]) -> None:
    """관계 형식 이름이 kinds에 든 관계를 지운다. 닿지 않는 파트는 라이브러리가 저장하지 않는다."""
    rels = source.rels if hasattr(source, "rels") else source._rels
    for rel_id in [rel_id for rel_id, rel in list(rels.items()) if _rel_kind(rel.reltype) in kinds]:
        _pop_rel(source, rel_id)


def _pop_rel(source: Any, rel_id: str) -> None:
    rels = source._rels if hasattr(source, "_rels") else source.rels
    if hasattr(rels, "pop"):
        rels.pop(rel_id)
    else:  # pragma: no cover - 라이브러리 내부 표 모양이 다를 때
        del rels[rel_id]


def _related_parts(source: Any, kind: str) -> list[Any]:
    rels = source.rels
    return [rel.target_part for rel in rels.values()
            if not rel.is_external and _rel_kind(rel.reltype) == kind]


def _clear_core(core: Any) -> None:
    for field in _CORE_TEXT_FIELDS:
        try:
            setattr(core, field, "")
        except (AttributeError, ValueError, TypeError):
            continue


def _clean_app_properties(package: Any) -> None:
    """docProps/app.xml의 회사·관리자·서식 파일 이름을 비우고 제목 목록(슬라이드·문서 제목)을 지운다."""
    for part in package.iter_parts():
        if str(part.partname) != "/docProps/app.xml":
            continue
        root = _part_root(part)
        if root is None:
            return
        for child in list(root):
            name = _local(child.tag)
            if name in {"HeadingPairs", "TitlesOfParts", "HLinks"}:
                root.remove(child)
            elif name in {"Company", "Manager", "Template", "HyperlinkBase"}:
                child.text = ""
        _store_root(part, root)
        return


class _Removed:
    """지운 글자(문단 단위, 순서 유지·중복 제거)."""

    def __init__(self) -> None:
        self.items: list[str] = []
        self._seen: set[str] = set()

    def add(self, text: str) -> None:
        text = " ".join(text.split())
        if not text:
            return
        text = text[:REMOVED_TEXT_CHARS]
        if text in self._seen or len(self.items) >= REMOVED_TEXTS_MAX:
            return
        self._seen.add(text)
        self.items.append(text)


def _fit_info(info: dict) -> dict:
    """직렬화 8KiB 이하로 줄인다: 지운 글자 목록을 먼저, 다음으로 레이아웃·스타일 목록 뒤쪽을 줄인다."""
    for key in ("removed_texts", "styles", "layouts"):
        items = info.get(key)
        while isinstance(items, list) and items and template_info_bytes(info) > INFO_MAX_BYTES:
            items.pop()
    return info


# ---------------------------------------------------------------- PPTX

def _make_pptx(content: bytes) -> tuple[bytes, dict]:
    from pptx import Presentation

    try:
        prs = Presentation(io.BytesIO(content))
    except Exception:  # 라이브러리가 여러 종류의 예외로 실패한다.
        raise SourceRejected("CORRUPTED_SOURCE") from None

    usage: dict[int, int] = {}
    for slide in prs.slides:
        key = id(slide.slide_layout.part)
        usage[key] = usage.get(key, 0) + 1
    layouts = [{"name": layout.name, "used": usage.get(id(layout.part), 0)}
               for master in prs.slide_masters for layout in master.slide_layouts]

    presentation = prs.part
    slide_list = presentation._element.find(f"{{{_P}}}sldIdLst")
    if slide_list is not None:
        for slide_id in list(slide_list):
            rel_id = slide_id.get(f"{{{_R}}}id")
            slide_list.remove(slide_id)
            if rel_id and rel_id in presentation.rels:
                _pop_rel(presentation, rel_id)
    # 슬라이드를 가리키는 맞춤 쇼·구역 목록(구역 이름도 옛 글자)을 지운다.
    for element in list(presentation._element.iter()):
        if _local(element.tag) in {"custShowLst", "sectionLst"} and element.getparent() is not None:
            parent = element.getparent()
            parent.remove(element)
            if _local(parent.tag) == "ext" and len(parent) == 0 and parent.getparent() is not None:
                parent.getparent().remove(parent)
    _drop_rels(presentation, _DROP_PPTX_RELS)
    _drop_rels(presentation.package, _DROP_PACKAGE_RELS)

    removed = _Removed()
    pictures = 0
    design_parts: list[Any] = []
    for master in prs.slide_masters:
        design_parts.append(master.part)
        design_parts.extend(layout.part for layout in master.slide_layouts)
    for kind in ("notesMaster", "handoutMaster"):
        design_parts.extend(_related_parts(presentation, kind))
    for part in design_parts:
        root = _part_root(part)
        if root is None:
            continue
        _clean_pptx_design(root, removed)
        pictures += sum(1 for _ in root.iter(f"{{{_P}}}pic"))
        _store_root(part, root)

    _clear_core(prs.core_properties)
    _clean_app_properties(presentation.package)
    buffer = io.BytesIO()
    prs.save(buffer)
    return buffer.getvalue(), {"layouts": layouts, "removed_texts": removed.items, "kept_pictures": pictures}


def _placeholder_type(shape: Any) -> str | None:
    """p:sp의 자리표시자 형식. 자리표시자가 아니면 None, 형식이 없으면 'body'(OOXML 기본값)."""
    for nv in shape:
        if _local(nv.tag) != "nvSpPr":
            continue
        for child in nv:
            if _local(child.tag) != "nvPr":
                continue
            ph = child.find(f"{{{_P}}}ph")
            if ph is not None:
                return ph.get("type") or "body"
    return None


def _clean_pptx_design(root: Any, removed: _Removed) -> None:
    for body in [element for element in root.iter() if _local(element.tag) == "txBody"]:
        shape = body.getparent()
        while shape is not None and shape.tag != f"{{{_P}}}sp":
            shape = shape.getparent()
        if shape is not None:
            kind = _placeholder_type(shape)
            if kind is not None and kind not in _FIXED_TEXT_PLACEHOLDERS:
                continue  # 제목·본문 자리표시자의 안내 글은 서식 견본이라 둔다.
        for paragraph in body.iter(f"{{{_A}}}p"):
            texts: list[str] = []
            for run in list(paragraph.iterchildren(f"{{{_A}}}r")):
                texts.append("".join(node.text or "" for node in run.iter(f"{{{_A}}}t")))
                paragraph.remove(run)
            removed.add("".join(texts))
    # 그림·도형의 대체 글(설명·제목)에도 옛 이름이 들어갈 수 있다.
    for element in root.iter():
        if _local(element.tag) == "cNvPr":
            for attribute in ("descr", "title"):
                if element.get(attribute):
                    element.set(attribute, "")


# ---------------------------------------------------------------- DOCX

def _make_docx(content: bytes) -> tuple[bytes, dict]:
    from docx import Document

    try:
        doc = Document(io.BytesIO(content))
    except Exception:  # 라이브러리가 여러 종류의 예외로 실패한다.
        raise SourceRejected("CORRUPTED_SOURCE") from None

    document_part = doc.part
    body = doc.element.body
    usage = _docx_style_usage(body, doc)
    styles = _docx_styles(doc, usage)

    # 본문: 마지막 w:sectPr만 남긴다.
    children = list(body)
    last = children[-1] if children and children[-1].tag == f"{{{_W}}}sectPr" else None
    for child in children:
        if child is not last:
            body.remove(child)
    if last is not None:
        _strip_revisions(last)

    removed = _Removed()
    pictures = 0
    for kind in ("header", "footer"):
        for part in _related_parts(document_part, kind):
            root = _part_root(part)
            if root is None:
                continue
            _strip_revisions(root)
            pictures += _clean_story(root, removed)
            _store_root(part, root)
    for kind, item in (("footnotes", "footnote"), ("endnotes", "endnote")):
        for part in _related_parts(document_part, kind):
            root = _part_root(part)
            if root is None:
                continue
            for note in list(root.iterchildren(f"{{{_W}}}{item}")):
                if note.get(f"{{{_W}}}type") in (None, "normal"):
                    root.remove(note)
            _store_root(part, root)
    for kind in ("styles", "numbering", "stylesWithEffects"):
        for part in _related_parts(document_part, kind):
            root = _part_root(part)
            if root is not None:
                _strip_revisions(root)
                _store_root(part, root)
    for part in _related_parts(document_part, "settings"):
        root = _part_root(part)
        if root is not None:
            for element in list(root.iterchildren(f"{{{_W}}}docVars")):
                root.remove(element)
            _store_root(part, root)

    _drop_rels(document_part, _DROP_DOCX_RELS)
    _drop_rels(document_part.package, _DROP_PACKAGE_RELS)
    _clear_core(doc.core_properties)
    _clean_app_properties(document_part.package)
    buffer = io.BytesIO()
    doc.save(buffer)
    return buffer.getvalue(), {"styles": styles, "removed_texts": removed.items, "kept_pictures": pictures}


def _docx_style_usage(body: Any, doc: Any) -> dict[str, int]:
    usage: dict[str, int] = {}
    default_paragraph = None
    styles_element = doc.styles.element
    for style in styles_element.iterchildren(f"{{{_W}}}style"):
        if style.get(f"{{{_W}}}type") == "paragraph" and style.get(f"{{{_W}}}default") in ("1", "true", "on"):
            default_paragraph = style.get(f"{{{_W}}}styleId")
    for paragraph in body.iter(f"{{{_W}}}p"):
        style = paragraph.find(f"{{{_W}}}pPr/{{{_W}}}pStyle")
        style_id = style.get(f"{{{_W}}}val") if style is not None else default_paragraph
        if style_id:
            usage[style_id] = usage.get(style_id, 0) + 1
    for tag in ("rStyle", "tblStyle"):
        for element in body.iter(f"{{{_W}}}{tag}"):
            style_id = element.get(f"{{{_W}}}val")
            if style_id:
                usage[style_id] = usage.get(style_id, 0) + 1
    return usage


def _docx_styles(doc: Any, usage: dict[str, int]) -> list[dict]:
    """쓰인 스타일과 빠른 스타일(qFormat) 목록. 쓰인 것이 앞에 온다(크기 줄일 때 뒤부터 뺀다)."""
    used: list[dict] = []
    quick: list[dict] = []
    for style in doc.styles.element.iterchildren(f"{{{_W}}}style"):
        style_id = style.get(f"{{{_W}}}styleId")
        if not style_id or style.get(f"{{{_W}}}type") == "numbering":
            continue
        name_element = style.find(f"{{{_W}}}name")
        name = (name_element.get(f"{{{_W}}}val") if name_element is not None else None) or style_id
        count = usage.get(style_id, 0)
        entry = {"style_id": style_id, "name": name, "used": count}
        if count:
            used.append(entry)
        elif style.find(f"{{{_W}}}qFormat") is not None:
            quick.append(entry)
    used.sort(key=lambda entry: -entry["used"])
    return used + quick


def _strip_revisions(root: Any) -> None:
    """변경 내용 추적·메모 표시를 지운다: 지운 내용·서식 변경 기록은 통째로, 넣은 내용은 감싼 것만 벗긴다."""
    for element in list(root.iter()):
        name = _local(element.tag)
        parent = element.getparent()
        if parent is None or not element.tag.startswith(f"{{{_W}}}"):
            continue
        if name in _REVISION_DROP:
            parent.remove(element)
        elif name == "r" and element.find(f"{{{_W}}}commentReference") is not None:
            parent.remove(element)
    for element in list(root.iter()):
        if _local(element.tag) in _REVISION_UNWRAP and element.tag.startswith(f"{{{_W}}}"):
            parent = element.getparent()
            if parent is None:
                continue
            index = parent.index(element)
            for child in list(element):
                parent.insert(index, child)
                index += 1
            parent.remove(element)


def _clean_story(root: Any, removed: _Removed) -> int:
    """머리말·꼬리말: 그림·필드 런은 남기고(그 안의 w:t만 지움) 글자 런은 지운다. 남은 그림 수를 돌려준다."""
    texts: dict[Any, list[str]] = {}
    order: list[Any] = []
    field_depth = 0
    for run in list(root.iter(f"{{{_W}}}r")):
        paragraph = run.getparent()
        in_simple_field = False
        while paragraph is not None and paragraph.tag != f"{{{_W}}}p":
            in_simple_field = in_simple_field or paragraph.tag == f"{{{_W}}}fldSimple"
            paragraph = paragraph.getparent()
        for mark in run.iterchildren(f"{{{_W}}}fldChar"):
            kind = mark.get(f"{{{_W}}}fldCharType")
            field_depth += 1 if kind == "begin" else -1 if kind == "end" and field_depth else 0
        keep = any(node.tag in _KEEP_RUN_CHILDREN or _local(node.tag) == "AlternateContent"
                   for node in run)
        words = [node for node in run if node.tag in (f"{{{_W}}}t", f"{{{_W}}}delText")]
        if not words:
            continue
        if field_depth or in_simple_field:
            # 필드 결과(쪽 번호 등 계산 값)는 다시 계산되므로 글자만 지우고 옛 글자 목록에는 넣지 않는다.
            for node in words:
                run.remove(node)
            continue
        if paragraph is not None and paragraph not in texts:
            texts[paragraph] = []
            order.append(paragraph)
        if paragraph is not None:
            texts[paragraph].append("".join(node.text or "" for node in words))
        if keep:
            for node in words:
                run.remove(node)
        elif run.getparent() is not None:
            run.getparent().remove(run)
    for paragraph in order:
        removed.add("".join(texts[paragraph]))
    # VML 워드아트(워터마크) 글자와 그림 대체 글.
    for element in root.iter(f"{{{_V}}}textpath"):
        if element.get("string"):
            removed.add(element.get("string"))
            element.set("string", "")
    for element in root.iter():
        if _local(element.tag) in {"docPr", "cNvPr"}:
            for attribute in ("descr", "title"):
                if element.get(attribute):
                    element.set(attribute, "")
    return sum(1 for _ in root.iter(f"{{{_W}}}drawing")) + sum(1 for _ in root.iter(f"{{{_W}}}pict"))
