"""DOCX 패턴 블록 찾기·표시 읽기(WO-N11 ④ 작업 1, 설계 §5.4-B·F). 순수 함수, DB 없음.

학습 DOCX·제공 템플릿 본문에서 표지·장 구분·제목 띠·요약 상자·숫자 강조 행·디자인된 표 블록을 찾는다(`find_blocks`).
템플릿에 남긴 블록은 글자를 비우므로 다시 분류하지 않고, 본문 단계 북마크 `daon_pattern_<유형>_<n>`으로 감싸
`pattern_blocks`로 읽는다(③ Ruling 8과 같은 이유). 표지 칸 역할은 비우기 전에 정하고(`assign_cover_roles`)
역할 문단 안 북마크 `daon_pattern_cover_<역할>`로 남겨 `cover_roles`로 읽는다.

찾기 규칙(Global Constraints, 문턱값):
- 쪽 경계: 문단 `w:pageBreakBefore`(그 문단 앞), 쪽 나누기 `w:br type=page`(뒤에 글자가 없으면 문단 뒤, 있으면 문단 앞),
  문단 안 `w:sectPr`(문단 뒤).
- cover: 쪽 경계가 하나 이상 있을 때 첫 경계 전까지(요소 40개 이하, 글자나 그림이 있을 때).
- divider: 앞뒤가 쪽 경계인 쪽이 문단만이고, 글자 있는 문단이 1~3개, 첫째가 제목 1(스타일 이름·outline 0, 또는 본문 1.5배
  이상 글꼴)이고 모두 60자 이하.
- title_band: 1×1 표 안 글자 줄 1~2개, 줄마다 40자 이하, 모든 줄이 본문보다 큰 글꼴이나 굵게.
- callout: title_band가 아닌 1×1 표(글자 있음), 또는 같은 직접 `w:pBdr`(두 변 이상)·`w:shd`(흰색·auto 아닌 채움)를 가진 연속 문단.
  상한: 중첩 표 없음, 글자 줄 6개 이하, 글자 300자 이하(넘으면 패턴 아님 — 한글 변환 문서의 본문 전체 틀 표 등).
- 본문 단계 내용 컨트롤(w:sdt, Word 기본 표지·목차)은 한 단위: 안의 첫 문단 쪽 앞 나누기, 마지막 문단 쪽 나누기·구역 설정이 경계.
- kpi_row: 한 행 2~4칸 표에서 칸마다 큰 숫자(본문 1.5배 이상) 문단 + 칸 글자 60자 이하.
- table: 2행·2열 이상이고 머리 행(`w:tblHeader`, 첫 행 음영·굵게가 둘째 행과 다름, 또는 표 스타일 firstRow 조건 서식)이 있는 표.
"""
from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Any

from lxml import etree

DOCX_PATTERN_TYPES = ("cover", "divider", "title_band", "callout", "kpi_row", "table")
COVER_ROLES = ("title", "subtitle", "author", "date")
BOOKMARK_PREFIX = "daon_pattern_"
COVER_ROLE_PREFIX = BOOKMARK_PREFIX + "cover_"

_W = "http://schemas.openxmlformats.org/wordprocessingml/2006/main"
_MC_FALLBACK = "{http://schemas.openxmlformats.org/markup-compatibility/2006}Fallback"
_BLOCK_NAME = re.compile(r"^daon_pattern_(" + "|".join(DOCX_PATTERN_TYPES) + r")_(\d+)$")

_DEFAULT_PT = 11.0
_COVER_MAX = 40
_DIVIDER_CHARS = 60
_BAND_CHARS = 40
_KPI_CELL_CHARS = 60
_CALLOUT_LINES = 6
_CALLOUT_CHARS = 300
_AUTHOR_CHARS = 40
_BIG_RATIO = 1.5
_DATE = re.compile(r"\d{4}[.년\-/]\s*\d{1,2}")
_AUTHOR = re.compile(r"주식회사|㈜|\(주\)|컨소시엄|제안사|제안업체")
# 큰 숫자: 부호·숫자·쉼표·소수점, 뒤에 %·+·짧은 단위(억·개월 등). 01·02 같은 서수는 숫자 강조가 아니다(③과 같은 모양).
_NUMBER = re.compile(r"^[+\-~±]?\d[\d,.]*\s*[%％]?\s*[+]?\s*[가-힣A-Za-z]{0,3}[+]?$")
_ORDINAL = re.compile(r"^0\d+$")
_HEADING1_NAMES = frozenset(("heading1", "제목1"))
_PLAIN_FILLS = frozenset(("", "auto", "FFFFFF", "ffffff"))
_FALSE = frozenset(("0", "false", "off"))


def _w(name: str) -> str:
    return f"{{{_W}}}{name}"


@dataclass(frozen=True)
class Block:
    """본문 자식 인덱스 [start, end)의 패턴 후보."""
    start: int
    end: int
    kind: str


# ---------------------------------------------------------------- 스타일·글자

class _Styles:
    """스타일 파트로 글꼴 크기·굵게·제목 1 여부를 basedOn까지 푼다. 스타일 파트가 없으면 기본값만 쓴다."""

    def __init__(self, element: Any = None) -> None:
        self.by_id: dict[str, Any] = {}
        self.default_paragraph: str | None = None
        self.default_pt = _DEFAULT_PT
        if element is None:
            return
        size = element.find(f"{_w('docDefaults')}/{_w('rPrDefault')}/{_w('rPr')}/{_w('sz')}")
        self.default_pt = _half_points(size) or _DEFAULT_PT
        for style in element.iterchildren(_w("style")):
            style_id = style.get(_w("styleId"))
            if style_id:
                self.by_id[style_id] = style
                if style.get(_w("type")) == "paragraph" and style.get(_w("default")) in ("1", "true", "on"):
                    self.default_paragraph = style_id

    def _chain(self, style_id: str | None) -> list[Any]:
        chain: list[Any] = []
        seen: set[str] = set()
        while style_id and style_id not in seen and style_id in self.by_id:
            seen.add(style_id)
            style = self.by_id[style_id]
            chain.append(style)
            based = style.find(_w("basedOn"))
            style_id = based.get(_w("val")) if based is not None else None
        return chain

    def pt(self, style_id: str | None) -> float:
        for style in self._chain(style_id or self.default_paragraph):
            value = _half_points(style.find(f"{_w('rPr')}/{_w('sz')}"))
            if value:
                return value
        return self.default_pt

    def bold(self, style_id: str | None) -> bool:
        for style in self._chain(style_id or self.default_paragraph):
            flag = style.find(f"{_w('rPr')}/{_w('b')}")
            if flag is not None:
                return _on(flag)
        return False

    def heading1(self, style_id: str | None) -> bool:
        if not style_id:
            return False
        if style_id.replace(" ", "").lower() in _HEADING1_NAMES:
            return True
        for style in self._chain(style_id):
            name = style.find(_w("name"))
            if name is not None and (name.get(_w("val")) or "").replace(" ", "").lower() in _HEADING1_NAMES:
                return True
            level = style.find(f"{_w('pPr')}/{_w('outlineLvl')}")
            if level is not None:
                return level.get(_w("val")) == "0"
        return False


def _half_points(size: Any) -> float | None:
    if size is None:
        return None
    try:
        return int(size.get(_w("val"))) / 2
    except (TypeError, ValueError):
        return None


def _on(flag: Any) -> bool:
    return (flag.get(_w("val")) or "true").lower() not in _FALSE


def _paragraph_style(paragraph: Any) -> str | None:
    style = paragraph.find(f"{_w('pPr')}/{_w('pStyle')}")
    return style.get(_w("val")) if style is not None else None


def _owner(node: Any, tag: str) -> Any:
    parent = node.getparent()
    while parent is not None and parent.tag != tag:
        parent = parent.getparent()
    return parent


def _in_fallback(node: Any) -> bool:
    parent = node.getparent()
    while parent is not None:
        if parent.tag == _MC_FALLBACK:
            return True
        parent = parent.getparent()
    return False


_BLOCK_TAGS = ("p", "tbl", "sdt", "customXml", "altChunk")


def end_with_paragraph(parent: Any) -> None:
    """문단을 지운 뒤 호출한다. 표 칸(w:tc)·글 상자(w:txbxContent)는 문단으로 끝나야 하므로(Word 규칙, 어기면 손상 파일)
    마지막 블록 자식(문단·표·내용 컨트롤)이 문단이 아니면 빈 문단을 덧붙인다. parent가 블록 내용 컨트롤 안이면 그 바깥 칸·글 상자를 본다."""
    container = parent
    while container is not None and container.tag in (_w("sdtContent"), _w("sdt")):
        container = container.getparent()
    if container is None or container.tag not in (_w("tc"), _w("txbxContent")):
        return
    blocks = [child for child in container if child.tag in {_w(tag) for tag in _BLOCK_TAGS}]
    if not blocks or blocks[-1].tag != _w("p"):
        container.append(container.makeelement(_w("p"), {}))


def own_text(paragraph: Any) -> str:
    """문단 자신의 글자(안에 든 글 상자 문단 글자·대체 내용은 빼고)."""
    return "".join(node.text or "" for node in paragraph.iter(_w("t"))
                   if _owner(node, _w("p")) is paragraph and not _in_fallback(node))


def _own_runs(paragraph: Any) -> list[Any]:
    return [run for run in paragraph.iter(_w("r")) if _owner(run, _w("p")) is paragraph and not _in_fallback(run)]


def _run_text(run: Any) -> str:
    return "".join(node.text or "" for node in run.iterchildren(_w("t")))


def _paragraph_pt(paragraph: Any, styles: _Styles) -> float:
    """글자가 든 런의 가장 큰 글꼴 크기(pt)."""
    style_pt = styles.pt(_paragraph_style(paragraph))
    sizes = [_half_points(run.find(f"{_w('rPr')}/{_w('sz')}")) or style_pt
             for run in _own_runs(paragraph) if _run_text(run).strip()]
    return max(sizes) if sizes else style_pt


def _paragraph_bold(paragraph: Any, styles: _Styles) -> bool:
    style_bold = styles.bold(_paragraph_style(paragraph))
    runs = [run for run in _own_runs(paragraph) if _run_text(run).strip()]
    if not runs:
        return False
    for run in runs:
        flag = run.find(f"{_w('rPr')}/{_w('b')}")
        if not (_on(flag) if flag is not None else style_bold):
            return False
    return True


def _body_pt(children: list[Any], styles: _Styles) -> float:
    """본문 단계 문단 글꼴 크기의 글자 수 가중 최빈값(없으면 기본 문단 스타일 크기)."""
    weights: dict[float, int] = {}
    for child in children:
        if child.tag != _w("p"):
            continue
        style_pt = styles.pt(_paragraph_style(child))
        for run in _own_runs(child):
            text = _run_text(run).strip()
            if text:
                size = _half_points(run.find(f"{_w('rPr')}/{_w('sz')}")) or style_pt
                weights[size] = weights.get(size, 0) + len(text)
    if not weights:
        return styles.pt(None)
    return max(weights, key=lambda size: (weights[size], -size))


# ---------------------------------------------------------------- 블록 찾기

def _paragraph_breaks(paragraph: Any) -> tuple[bool, bool]:
    """문단이 만드는 쪽 경계: (문단 앞, 문단 뒤)."""
    before = after = False
    properties = paragraph.find(_w("pPr"))
    if properties is not None:
        flag = properties.find(_w("pageBreakBefore"))
        before = flag is not None and _on(flag)
        after = properties.find(_w("sectPr")) is not None
    after_break = None
    for node in paragraph.iter(_w("br"), _w("t")):
        if _owner(node, _w("p")) is not paragraph or _in_fallback(node):
            continue
        if node.tag == _w("br") and node.get(_w("type")) == "page":
            after_break = False
        elif node.tag == _w("t") and after_break is False and (node.text or "").strip():
            after_break = True
    if after_break is True:
        before = True
    elif after_break is False:
        after = True
    return before, after


def _sdt_paragraphs(sdt: Any) -> list[Any]:
    content = sdt.find(_w("sdtContent"))
    return [] if content is None else list(content.iterchildren(_w("p")))


def _boundaries(children: list[Any], limit: int) -> list[int]:
    """쪽 경계 위치. 본문 단계 내용 컨트롤(Word 기본 표지·목차 w:sdt)은 한 단위로 보고, 안의 첫 문단의
    쪽 앞 나누기와 마지막 문단의 쪽 나누기·구역 설정으로 경계를 정한다."""
    found: set[int] = set()
    for index, child in enumerate(children[:limit]):
        if child.tag == _w("p"):
            before, after = _paragraph_breaks(child)
        elif child.tag == _w("sdt"):
            paragraphs = _sdt_paragraphs(child)
            before = bool(paragraphs) and _paragraph_breaks(paragraphs[0])[0]
            after = bool(paragraphs) and _paragraph_breaks(paragraphs[-1])[1]
        else:
            continue
        if before:
            found.add(index)
        if after:
            found.add(index + 1)
    return sorted(position for position in found if 0 < position <= limit)


def _has_content(elements: list[Any]) -> bool:
    for element in elements:
        if any((node.text or "").strip() for node in element.iter(_w("t"))):
            return True
        if any(True for _ in element.iter(_w("drawing"), _w("pict"))):
            return True
    return False


def _is_divider(elements: list[Any], styles: _Styles, body_pt: float) -> bool:
    if not elements or any(element.tag != _w("p") for element in elements):
        return False
    lines = [(element, own_text(element).strip()) for element in elements]
    lines = [(element, text) for element, text in lines if text]
    if not 1 <= len(lines) <= 3 or any(len(text) > _DIVIDER_CHARS for _, text in lines):
        return False
    head = lines[0][0]
    return styles.heading1(_paragraph_style(head)) or _paragraph_pt(head, styles) >= body_pt * _BIG_RATIO


def _cells(row: Any) -> list[Any]:
    return list(row.iterchildren(_w("tc")))


def _cell_lines(cell: Any) -> list[Any]:
    return [paragraph for paragraph in cell.iterchildren(_w("p")) if own_text(paragraph).strip()]


def _fill(element: Any) -> str:
    shading = element.find(_w("shd")) if element is not None else None
    return (shading.get(_w("fill")) or "") if shading is not None else ""


def _row_fills(row: Any) -> list[str]:
    return [_fill(cell.find(_w("tcPr"))) for cell in _cells(row)]


def _row_bold(row: Any, styles: _Styles) -> bool:
    lines = [paragraph for cell in _cells(row) for paragraph in _cell_lines(cell)]
    return bool(lines) and all(_paragraph_bold(paragraph, styles) for paragraph in lines)


def _style_has_first_row(tbl: Any, styles: _Styles) -> bool:
    properties = tbl.find(_w("tblPr"))
    style = properties.find(_w("tblStyle")) if properties is not None else None
    if style is None:
        return False
    look = properties.find(_w("tblLook"))
    if look is not None:
        flag = look.get(_w("firstRow"))
        if flag is not None:
            if flag.lower() in _FALSE:
                return False
        else:
            try:
                if not int(look.get(_w("val")) or "20", 16) & 0x20:
                    return False
            except ValueError:
                pass
    for chain_style in styles._chain(style.get(_w("val"))):
        for conditional in chain_style.iterchildren(_w("tblStylePr")):
            if conditional.get(_w("type")) == "firstRow":
                return True
    return False


def _has_header(tbl: Any, rows: list[Any], styles: _Styles) -> bool:
    first, second = rows[0], rows[1]
    header = first.find(f"{_w('trPr')}/{_w('tblHeader')}")
    if header is not None and _on(header):
        return True
    fills = _row_fills(first)
    if fills and all(fill not in _PLAIN_FILLS for fill in fills) and fills != _row_fills(second):
        return True
    if _row_bold(first, styles) and not _row_bold(second, styles):
        return True
    return _style_has_first_row(tbl, styles)


def _is_big_number(paragraph: Any, styles: _Styles, body_pt: float) -> bool:
    text = own_text(paragraph).strip()
    return (bool(_NUMBER.match(text)) and not _ORDINAL.match(text)
            and _paragraph_pt(paragraph, styles) >= body_pt * _BIG_RATIO)


def _callout_sized(lines: list[Any]) -> bool:
    """요약 상자 크기 상한: 글자 줄 6개 이하, 글자 300자 이하(넘으면 틀·본문 묶음으로 보고 패턴에서 뺀다)."""
    return (len(lines) <= _CALLOUT_LINES
            and sum(len(own_text(line).strip()) for line in lines) <= _CALLOUT_CHARS)


def _classify_table(tbl: Any, styles: _Styles, body_pt: float) -> str | None:
    rows = list(tbl.iterchildren(_w("tr")))
    if not rows:
        return None
    cells = _cells(rows[0])
    if len(rows) == 1 and len(cells) == 1:
        cell = cells[0]
        lines = _cell_lines(cell)
        if not lines and not _has_content([cell]):
            return None
        if any(True for _ in cell.iter(_w("tbl"))):
            return None  # 중첩 표가 든 틀 표(한글 변환 문서의 본문 전체 틀 등)는 패턴이 아니다
        if (1 <= len(lines) <= 2
                and all(len(own_text(line).strip()) <= _BAND_CHARS for line in lines)
                and all(_paragraph_pt(line, styles) > body_pt or _paragraph_bold(line, styles) for line in lines)):
            return "title_band"
        return "callout" if _callout_sized(lines) else None
    if len(rows) == 1 and 2 <= len(cells) <= 4:
        if all(any(_is_big_number(line, styles, body_pt) for line in _cell_lines(cell))
               and len("".join(own_text(line) for line in _cell_lines(cell))) <= _KPI_CELL_CHARS
               for cell in cells):
            return "kpi_row"
        return None
    if len(rows) >= 2 and max(len(_cells(row)) for row in rows) >= 2 and _has_header(tbl, rows, styles):
        return "table"
    return None


def _box_signature(paragraph: Any) -> bytes | None:
    """테두리(두 변 이상)·채움 음영이 있는 문단의 상자 모양(직렬화). 없으면 None."""
    properties = paragraph.find(_w("pPr"))
    if properties is None:
        return None
    border = properties.find(_w("pBdr"))
    shading = properties.find(_w("shd"))
    boxed = (border is not None and len(border) >= 2) or _fill(properties) not in _PLAIN_FILLS
    if not boxed:
        return None
    return b"".join(etree.tostring(element, method="c14n") for element in (border, shading) if element is not None)


def find_blocks(body: Any, *, styles: Any = None) -> list[Block]:
    """본문에서 패턴 후보 블록을 모두 찾는다(앞에서부터 순서). styles는 스타일 파트 요소(없으면 기본 글꼴 11pt로 본다)."""
    resolver = _Styles(styles)
    children = list(body)
    limit = len(children)
    if limit and children[-1].tag == _w("sectPr"):
        limit -= 1
    body_pt = _body_pt(children[:limit], resolver)
    blocks: list[Block] = []
    taken: set[int] = set()
    boundaries = _boundaries(children, limit)
    if boundaries:
        end = boundaries[0]
        if end <= _COVER_MAX and _has_content(children[:end]):
            blocks.append(Block(0, end, "cover"))
            taken.update(range(0, end))
        for start, stop in zip(boundaries, boundaries[1:]):
            if start in taken:
                continue
            if _is_divider(children[start:stop], resolver, body_pt):
                blocks.append(Block(start, stop, "divider"))
                taken.update(range(start, stop))
    index = 0
    while index < limit:
        child = children[index]
        if index in taken:
            index += 1
            continue
        if child.tag == _w("tbl"):
            kind = _classify_table(child, resolver, body_pt)
            if kind is not None:
                blocks.append(Block(index, index + 1, kind))
            index += 1
            continue
        signature = _box_signature(child) if child.tag == _w("p") else None
        if signature is None:
            index += 1
            continue
        stop = index + 1
        while (stop < limit and stop not in taken and children[stop].tag == _w("p")
               and _box_signature(children[stop]) == signature):
            stop += 1
        group = [children[position] for position in range(index, stop) if own_text(children[position]).strip()]
        if group and _callout_sized(group):
            blocks.append(Block(index, stop, "callout"))
        index = stop
    return sorted(blocks, key=lambda block: block.start)


def shape_key(elements: list[Any], kind: str) -> tuple:
    """같은 유형 안에서 모양이 다른지 가르는 열쇠(callout·kpi_row·table에서 대표 2개까지 고를 때)."""
    first = elements[0]
    if kind == "callout":
        if first.tag == _w("tbl"):
            cell = first.find(f"{_w('tr')}/{_w('tc')}")
            return ("table", _fill(cell.find(_w("tcPr"))) if cell is not None else "")
        return ("paragraphs", _fill(first.find(_w("pPr"))))
    if kind == "kpi_row":
        row = first.find(_w("tr"))
        return (len(_cells(row)) if row is not None else 0,)
    if kind == "table":
        properties = first.find(_w("tblPr"))
        style = properties.find(_w("tblStyle")) if properties is not None else None
        rows = list(first.iterchildren(_w("tr")))
        return (style.get(_w("val")) if style is not None else "", tuple(_row_fills(rows[0])) if rows else (),
                max((len(_cells(row)) for row in rows), default=0))
    return (kind,)


# ---------------------------------------------------------------- 표지 역할

def assign_cover_roles(elements: list[Any], *, styles: Any = None) -> dict[str, Any]:
    """비우기 전 표지 문단(표 칸·글 상자 안 포함)에 역할을 정한다: 가장 큰 글꼴 = title, 날짜 모양 = date,
    회사·작성 주체 모양(40자 이하) = author, 남은 것 중 기본 글꼴보다 큰 가장 큰 글꼴 = subtitle. 역할 → 문단."""
    resolver = _Styles(styles)
    lines: list[tuple[Any, str, float]] = []
    for element in elements:
        for paragraph in element.iter(_w("p")):
            if _in_fallback(paragraph):
                continue
            text = own_text(paragraph).strip()
            if text:
                lines.append((paragraph, text, _paragraph_pt(paragraph, resolver)))
    roles: dict[str, Any] = {}
    if not lines:
        return roles
    title = max(range(len(lines)), key=lambda position: (lines[position][2], -position))
    roles["title"] = lines[title][0]
    rest = [line for position, line in enumerate(lines) if position != title]
    for paragraph, text, _ in rest:
        if "date" not in roles and _DATE.search(text):
            roles["date"] = paragraph
        elif "author" not in roles and _AUTHOR.search(text) and len(text) <= _AUTHOR_CHARS:
            roles["author"] = paragraph
    used = {id(paragraph) for paragraph in roles.values()}
    larger = [(pt, -position, paragraph) for position, (paragraph, _, pt) in enumerate(rest)
              if id(paragraph) not in used and pt > resolver.pt(None)]
    if larger:
        roles["subtitle"] = max(larger, key=lambda item: (item[0], item[1]))[2]
    return roles


def cover_roles(elements: list[Any]) -> dict[str, Any]:
    """템플릿 표지 블록에서 역할 북마크 `daon_pattern_cover_<역할>`이 든 문단을 찾는다. 역할 → 문단(w:p)."""
    found: dict[str, Any] = {}
    for element in elements:
        for mark in element.iter(_w("bookmarkStart")):
            name = mark.get(_w("name")) or ""
            role = name[len(COVER_ROLE_PREFIX):] if name.startswith(COVER_ROLE_PREFIX) else None
            if role in COVER_ROLES and role not in found:
                paragraph = mark if mark.tag == _w("p") else _owner(mark, _w("p"))
                if paragraph is not None:
                    found[role] = paragraph
    return found


# ---------------------------------------------------------------- 북마크로 읽기

def block_name(kind: str, number: int) -> str:
    return f"{BOOKMARK_PREFIX}{kind}_{number}"


def top_child(body: Any, node: Any) -> Any:
    """node를 품은 본문 단계 자식(본문에서 떨어졌으면 None)."""
    while node is not None and node.getparent() is not body:
        node = node.getparent()
    return node


def pattern_spans(body: Any) -> list[tuple[Any, Any, int | None, int | None]]:
    """패턴 북마크(`daon_pattern_<유형>_<n>`) 시작마다 (시작, 끝, 첫 자식 번호, 끝 자식 번호) — 시작을 품은 본문 자식부터
    끝을 품은 본문 자식까지(양 끝 포함). Word로 다시 저장하면 본문 단계 북마크가 문단(표 칸) 안으로 들어가므로 품은 자식으로
    범위를 정한다(틀 읽기 `pattern_blocks`·원본 지우기 `docx_render.remove_patterns` 공용). 짝 끝이 없거나 끝이 시작보다
    앞이면 번호는 (None, None).

    가장자리 규칙(Word 모양): 시작이 앞 블록 마지막 문단 맨 끝(모든 run 뒤)이면 다음 자식부터, 끝이 다음 블록 첫 문단 맨 앞
    (run 앞)이면 그 앞 자식까지 — 반대쪽에 내용이 있을 때. 내용이 없는 문단이라 판단할 수 없으면 앞뒤 패턴 범위가 같은 자식에서
    겹칠 때만 그 자식을 한쪽(시작이 맨 끝이면 앞 패턴, 아니면 뒤 패턴)에 준다(앞 블록이 다음 블록을 삼키지 않게)."""
    children = list(body)
    position = {id(child): index for index, child in enumerate(children)}
    ends = {node.get(_w("id")): node for node in body.iter(_w("bookmarkEnd"))}
    raw: list[list[Any]] = []  # [시작, 끝, 첫, 끝 번호, 시작 뒤 내용 없음, 끝 앞 내용 없음]
    for start in body.iter(_w("bookmarkStart")):
        if not _BLOCK_NAME.match(start.get(_w("name")) or ""):
            continue
        end = ends.get(start.get(_w("id")))
        first = position.get(id(top_child(body, start)))
        last = position.get(id(top_child(body, end))) if end is not None else None
        trailing = leading = False
        if first is not None and start.getparent() is not body:
            ahead, behind = _content_around(children[first], start)
            trailing = not behind
            if ahead and not behind:
                first += 1
        if last is not None and end.getparent() is not body:
            ahead, behind = _content_around(children[last], end)
            leading = not ahead
            if behind and not ahead:
                last -= 1
        if first is None or last is None or last < first:
            raw.append([start, end, None, None, False, False])
        else:
            raw.append([start, end, first, last, trailing, leading])
    placed = sorted((span for span in raw if span[2] is not None), key=lambda span: (span[2], span[3]))
    for before, after in zip(placed, placed[1:]):
        if before[3] == after[2] and before[3] > before[2] and after[3] > after[2]:
            if after[4]:
                after[2] += 1  # 뒤 패턴 시작이 그 자식 맨 끝 → 그 자식은 앞 패턴 것
            elif before[5]:
                before[3] -= 1  # 앞 패턴 끝이 그 자식 맨 앞 → 그 자식은 뒤 패턴 것
    return [(span[0], span[1], span[2], span[3]) for span in raw]


_CONTENT = frozenset(_w(tag) for tag in ("r", "fldSimple", "object", "pict"))


def _content_around(top: Any, mark: Any) -> tuple[bool, bool]:
    """본문 자식 top 안에서 mark 앞·뒤에 내용(run 등)이 있는가."""
    seen = ahead = behind = False
    for node in top.iter():
        if node is mark:
            seen = True
        elif node.tag in _CONTENT:
            if seen:
                behind = True
            else:
                ahead = True
    return ahead, behind


def pattern_blocks(body: Any) -> list[tuple[str, int, list]]:
    """템플릿 본문에서 북마크로 감싼 패턴 블록을 읽는다(다시 분류하지 않음). (유형, n, 요소 목록) — 앞에서부터 순서.
    북마크가 본문 단계면 그 사이 자식, 문단·표 안에 있으면(Word로 다시 저장한 틀) 그것을 품은 자식까지 블록이다."""
    children = list(body)
    result: list[tuple[str, int, list]] = []
    done = -1
    for start, end, first, last in sorted((span for span in pattern_spans(body) if span[2] is not None),
                                          key=lambda span: span[2]):
        if first <= done:
            continue  # 앞 블록 안에 든 북마크
        done = last
        elements = children[first:last + 1]
        if elements and elements[0] is start:
            elements = elements[1:]
        if elements and elements[-1] is end:
            elements = elements[:-1]
        match = _BLOCK_NAME.match(start.get(_w("name")) or "")
        result.append((match.group(1), int(match.group(2)), elements))
    return result
