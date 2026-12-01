"""DOCX 자동 점검(WO-N11 ④ 작업 5, 설계 §5.4-D): 내보내기 전에 모델 없이 만든 워드 문서의 문제를 찾는다.

코드: old_text, placeholder_token, pattern_leftover, empty_block, table_too_wide, cover_overflow, direct_format(참고).
위치: "표지"·"목차"·"N장"·"부록"(작업 4 `located`로 본문 자식 인덱스에서 찾음), 본문 밖은 "머리말·꼬리말"·"문서 속성",
직접 서식은 문서 전체 비율이라 "본문". 글자 점검(old_text·placeholder_token)은 본문뿐 아니라 머리말·꼬리말·글 상자·각주·
메모·glossary·문서 속성(docProps)까지 모든 XML 파트에서 한다. 표지 제목 넘침은 렌더러가 이미 쟀으므로 `overflow`로 받는다.
"""
from __future__ import annotations

import io
import re
import zipfile
from bisect import bisect_right
from typing import Any, Sequence

from lxml import etree

from .pptx_checks import _MIN_OLD_TEXT as OLD_TEXT_MIN

CODES = ("old_text", "placeholder_token", "pattern_leftover", "empty_block", "table_too_wide", "cover_overflow",
         "direct_format")

_W = "http://schemas.openxmlformats.org/wordprocessingml/2006/main"
_PLACEHOLDER = re.compile(r"\{\{|xxxx|lorem|\[(?:작성|확인) 필요\]", re.IGNORECASE)
_LEFTOVER_PREFIXES = ("daon_pattern_", "daon_fill_cover_")
_DIRECT_RATIO = 0.30
_DIRECT_MIN_PARAGRAPHS = 5
_WIDE_TOLERANCE = 20  # twips(약 0.04cm)
_TWIPS_CM = 567.0
_HEADER_FOOTER = "머리말·꼬리말"
_PROPERTIES = "문서 속성"

# 직접 서식으로 세는 속성(문단 pPr·런 rPr). 스타일 참조·번호·쪽 나누기·윗첨자 런(근거 번호)은 뺀다.
_DIRECT_PPR = frozenset(("jc", "spacing", "ind", "shd", "pBdr", "tabs", "contextualSpacing", "textAlignment"))
_DIRECT_RPR = frozenset(("rFonts", "sz", "szCs", "b", "bCs", "i", "iCs", "color", "u", "highlight", "shd", "strike", "caps",
                         "smallCaps", "spacing", "w", "kern"))


def _w(name: str) -> str:
    return f"{{{_W}}}{name}"


def _norm(text: str) -> str:
    return re.sub(r"\s+", " ", text).strip().casefold()


def _parse(data: bytes):
    try:
        return etree.fromstring(data, etree.XMLParser(resolve_entities=False, no_network=True, load_dtd=False))
    except etree.XMLSyntaxError:
        return None


def _paragraph_texts(root) -> list[str]:
    """문단마다 글자(w:t)를 이어 붙인 글. 글 상자 안 문단은 따로 센다."""
    groups: dict[int, list[str]] = {}
    for t in root.iter(_w("t")):
        paragraph = next(t.iterancestors(_w("p")), None)
        groups.setdefault(id(paragraph) if paragraph is not None else id(t), []).append(t.text or "")
    return ["".join(parts) for parts in groups.values()]


class _Locator:
    """본문 자식 인덱스 → 위치. 작업 4 `located`(위치, 블록 첫 요소 인덱스)에서 가장 가까운 앞 블록의 위치."""

    def __init__(self, located: Sequence[tuple[str, int]]) -> None:
        pairs = sorted((index, name) for name, index in located if index >= 0)
        self._starts = [index for index, _ in pairs]
        self._names = [name for _, name in pairs]

    def __call__(self, index: int) -> str:
        position = bisect_right(self._starts, index) - 1
        if position >= 0:
            return self._names[position]
        return self._names[0] if self._names else "표지"


def _text_issues(location: str, texts: Sequence[str], banned: list[str], out: list[dict], seen: set) -> None:
    for text in texts:
        normalized = _norm(text)
        if not normalized:
            continue
        for phrase in banned:
            if phrase in normalized and ("old", location, phrase) not in seen:
                seen.add(("old", location, phrase))
                out.append({"location": location, "code": "old_text", "detail": f"옛 글자 '{phrase}'가 남아 있습니다"})
        for match in _PLACEHOLDER.finditer(text):
            token = match.group(0)
            if ("token", location, token.casefold()) not in seen:
                seen.add(("token", location, token.casefold()))
                out.append({"location": location, "code": "placeholder_token",
                            "detail": f"자리 표시 글자 '{token}'가 남아 있습니다"})


def _leftover_issues(location: str, root, out: list[dict], seen: set) -> None:
    for mark in root.iter(_w("bookmarkStart")):
        name = mark.get(_w("name")) or ""
        if name.startswith(_LEFTOVER_PREFIXES) and ("left", location, name) not in seen:
            seen.add(("left", location, name))
            out.append({"location": location, "code": "pattern_leftover", "detail": f"패턴 원본 표시 '{name}'가 남아 있습니다"})


def _is_empty_table(table) -> bool:
    if any(t.text and t.text.strip() for t in table.iter(_w("t"))):
        return False
    return not any(True for _ in table.iter(_w("drawing"), _w("pict"), _w("object"), _w("fldChar"), _w("fldSimple")))


def _section_widths(body) -> list[tuple[int, int | None]]:
    """(구역 끝 본문 자식 인덱스, 글 폭 twips 또는 None) 목록."""
    result: list[tuple[int, int | None]] = []
    for index, child in enumerate(body):
        if child.tag == _w("p"):
            sect = child.find(f"{_w('pPr')}/{_w('sectPr')}")
        else:
            sect = child if child.tag == _w("sectPr") else None
        if sect is None:
            continue
        size, margin = sect.find(_w("pgSz")), sect.find(_w("pgMar"))
        width = None
        if size is not None and margin is not None:
            try:
                width = int(size.get(_w("w"))) - int(margin.get(_w("left"))) - int(margin.get(_w("right")))
            except (TypeError, ValueError):
                width = None
        result.append((index, width))
    return result


def _is_direct(paragraph) -> bool:
    ppr = paragraph.find(_w("pPr"))
    if ppr is not None and any(etree.QName(c).localname in _DIRECT_PPR for c in ppr):
        return True
    for run in paragraph.iter(_w("r")):
        rpr = run.find(_w("rPr"))
        if rpr is not None and rpr.find(_w("vertAlign")) is None \
                and any(etree.QName(c).localname in _DIRECT_RPR for c in rpr) \
                and "".join(t.text or "" for t in run.iter(_w("t"))).strip():
            return True
    return False


def _body_issues(body, locate: _Locator, banned: list[str], out: list[dict], seen: set, has_located: bool) -> None:
    widths = _section_widths(body)
    ends = [end for end, _ in widths]
    direct = total = 0
    for index, child in enumerate(body):
        location = locate(index)
        _text_issues(location, _paragraph_texts(child), banned, out, seen)
        _leftover_issues(location, child, out, seen)
        if child.tag == _w("tbl"):
            if _is_empty_table(child):
                out.append({"location": location, "code": "empty_block", "detail": "글자도 그림도 없는 빈 표가 있습니다"})
            grid = child.find(_w("tblGrid"))
            if grid is not None:
                try:
                    table_width = sum(int(col.get(_w("w"))) for col in grid.iterchildren(_w("gridCol")))
                except (TypeError, ValueError):
                    table_width = 0
                position = bisect_right(ends, index - 1)  # 이 표를 끝에 둔 첫 구역
                limit = widths[position][1] if position < len(widths) else None
                if limit and table_width > limit + _WIDE_TOLERANCE:
                    out.append({"location": location, "code": "table_too_wide",
                                "detail": f"표 폭 {table_width / _TWIPS_CM:.1f}cm가 글 영역 {limit / _TWIPS_CM:.1f}cm보다 넓습니다"})
        elif child.tag == _w("p") and "".join(t.text or "" for t in child.iter(_w("t"))).strip():
            if not has_located or location.endswith("장"):  # 표지·목차·부록의 꾸밈은 세지 않는다
                total += 1
                direct += 1 if _is_direct(child) else 0
    if total >= _DIRECT_MIN_PARAGRAPHS and direct / total > _DIRECT_RATIO:
        out.append({"location": "본문", "code": "direct_format",
                    "detail": f"직접 서식 문단이 본문의 {direct * 100 // total}%입니다(참고)"})


def _sort_key(item: dict) -> tuple:
    location = item["location"]
    chapter = re.fullmatch(r"(\d+)장", location)
    if location == "표지":
        rank = 0
    elif location == "목차":
        rank = 1
    elif chapter:
        rank = 2
    else:
        rank = {"부록": 3, "본문": 4, _HEADER_FOOTER: 5, _PROPERTIES: 6}.get(location, 7)
    return (rank, int(chapter.group(1)) if chapter else 0, CODES.index(item["code"]))


def check_docx(content: bytes, *, banned_texts: list[str], located: list[tuple[str, int]],
               overflow: Sequence[str] = ()) -> list[dict]:
    """DOCX를 점검해 `{"location", "code", "detail"}` 목록을 돌려준다(위치 → 코드 순, 같은 위치·코드는 찾은 순서)."""
    banned: list[str] = []
    for phrase in banned_texts or []:
        normalized = _norm(str(phrase))
        if len(normalized) >= OLD_TEXT_MIN and normalized not in banned:
            banned.append(normalized)
    out: list[dict] = []
    seen: set = set()
    locate = _Locator(located)
    with zipfile.ZipFile(io.BytesIO(content)) as package:
        for name in package.namelist():
            if not name.endswith(".xml"):
                continue
            root = _parse(package.read(name))
            if root is None:
                continue
            if name == "word/document.xml":
                body = root.find(_w("body"))
                if body is not None:
                    _body_issues(body, locate, banned, out, seen, bool(located))
            elif name.startswith("docProps/"):
                texts = [(el.text or "").strip() for el in root.iter() if isinstance(el.tag, str) and len(el) == 0]
                _text_issues(_PROPERTIES, [text for text in texts if text], banned, out, seen)
            elif name.startswith("word/"):
                _text_issues(_HEADER_FOOTER, _paragraph_texts(root), banned, out, seen)
                _leftover_issues(_HEADER_FOOTER, root, out, seen)
    if "cover_title" in overflow:
        out.append({"location": "표지", "code": "cover_overflow", "detail": "표지 제목이 자리를 넘칩니다(글자 크기는 그대로)"})
    out.sort(key=_sort_key)  # 안정 정렬: 같은 위치·코드는 찾은 순서
    return out


def docx_check(issues: list[dict], blocks: int) -> dict[str, Any]:
    return {"id": "docx_check", "title": "문서 점검", "status": "done",
            "summary": {"blocks": blocks, "issues": len(issues)},
            "items": [{"location": i["location"], "code": i["code"], "detail": i["detail"]} for i in issues]}
