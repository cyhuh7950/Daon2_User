"""DOCX 내장 블록(WO-N11 ④ 작업 4, 설계 §5.4-C6·E, 신산님 결정): 틀에 패턴이 없거나 틀이 없을 때 쓰는 표지·요약 상자·
숫자 강조 행·표. 모두 anchor 요소 앞에 넣는다(본문 단계 요소 순서 그대로). 순수 함수, DB 없음.

- 색: 틀 테마의 accent1(강조)·lt2(옅은 음영)·dk2(글자), 테마가 없으면 고정 Daon2 테마(`pptx_layouts.DEFAULT_THEME`).
- 요약 상자: 칸 하나 표, 옅은 음영(lt2) + 위 테두리(accent1, 1.5pt). 왼쪽 색 띠는 쓰지 않는다(왼쪽·오른쪽·아래 테두리 없음).
- 숫자 강조 행: 한 행 표(칸 2~4), 값은 본문 크기의 2배 굵게(accent1), 라벨은 본문 크기.
- 표: 틀 표 스타일(사용 빈도 1위, `StyleMap.table`)이 있으면 그 스타일, 없으면 머리 행 음영(accent1, 흰 굵은 글자) 표.
  열 폭은 글자 길이 비율·최소 폭(본문 폭의 12% 또는 본문 3자)·본문 폭 안.
- 글자 크기는 본문 스타일 기준(줄이지 않음). 표지 제목만 자리(본문 폭 3줄)를 넘으면 `text_fit`으로 줄인다(30pt → 20pt까지).
"""
from __future__ import annotations

import re
from typing import Any

from docx.opc.constants import RELATIONSHIP_TYPE as RT
from docx.oxml import OxmlElement
from docx.oxml.ns import qn
from lxml import etree

from .pptx_layouts import DEFAULT_THEME
from .text_fit import measure_height

_A = "http://schemas.openxmlformats.org/drawingml/2006/main"
_THEME_NAMES = ("dk1", "lt1", "dk2", "lt2", "accent1", "accent2", "accent3", "accent4", "accent5", "accent6")
_DEFAULT_WIDTH = 9298  # A4 기본 여백(1304 twips)의 본문 폭
_DEFAULT_HALF_POINTS = 21
_TOP_RULE = 12  # 요약 상자 위 테두리 1.5pt(1/8pt 단위, 12pt 이하)
_CELL_MARGIN = 108
_MIN_RATIO = 0.12
_MIN_CHARS = 3
_COVER_TITLE_PT = 30
_COVER_TITLE_MIN_PT = 20
_COVER_TITLE_LINES = 3
_TWIPS_EMU = 635
_FONT_FALLBACK = "Malgun Gothic"


# ---------------------------------------------------------------- 문서 정보

def docx_theme(doc: Any) -> dict[str, str]:
    """문서 테마 색표(이름 → RRGGBB 대문자). 테마 파트가 없거나 읽지 못한 색은 고정 Daon2 테마 값."""
    theme = dict(DEFAULT_THEME)
    try:
        blob = doc.part.part_related_by(RT.THEME).blob
        root = etree.fromstring(blob)
    except Exception:  # noqa: BLE001 — 테마 파트가 없는 문서(고정 서식)
        return theme
    scheme = root.find(f".//{{{_A}}}clrScheme")
    if scheme is None:
        return theme
    for name in _THEME_NAMES:
        holder = scheme.find(f"{{{_A}}}{name}")
        color = holder[0] if holder is not None and len(holder) else None
        if color is None:
            continue
        value = color.get("val") if etree.QName(color).localname == "srgbClr" else color.get("lastClr")
        if value and re.fullmatch(r"[0-9A-Fa-f]{6}", value):
            theme[name] = value.upper()
    return theme


def _last_section(doc: Any) -> Any:
    return doc.element.body.find(qn("w:sectPr"))


def body_width(doc: Any) -> int:
    """마지막 구역의 본문 폭(twips) = 쪽 폭 − 좌우 여백."""
    section = _last_section(doc)
    size = section.find(qn("w:pgSz")) if section is not None else None
    margin = section.find(qn("w:pgMar")) if section is not None else None
    try:
        width = int(size.get(qn("w:w"))) - int(margin.get(qn("w:left"))) - int(margin.get(qn("w:right")))
    except (AttributeError, TypeError, ValueError):
        return _DEFAULT_WIDTH
    return width if width > 0 else _DEFAULT_WIDTH


def body_half_points(doc: Any) -> int:
    """본문(기본 문단 스타일) 글꼴 크기(반 포인트): 기본 문단 스타일 사슬 → 문서 기본값 → 10.5pt."""
    try:
        styles = doc.styles.element
    except Exception:  # noqa: BLE001
        return _DEFAULT_HALF_POINTS
    by_id = {style.get(qn("w:styleId")): style for style in styles.iterchildren(qn("w:style"))}
    style_id = next((key for key, style in by_id.items() if style.get(qn("w:type")) == "paragraph"
                     and style.get(qn("w:default")) in ("1", "true", "on")), None)
    seen: set[str] = set()
    while style_id and style_id in by_id and style_id not in seen:
        seen.add(style_id)
        size = by_id[style_id].find(f"{qn('w:rPr')}/{qn('w:sz')}")
        if size is not None and (size.get(qn("w:val")) or "").isdigit():
            return int(size.get(qn("w:val")))
        based = by_id[style_id].find(qn("w:basedOn"))
        style_id = based.get(qn("w:val")) if based is not None else None
    size = styles.find(f"{qn('w:docDefaults')}/{qn('w:rPrDefault')}/{qn('w:rPr')}/{qn('w:sz')}")
    if size is not None and (size.get(qn("w:val")) or "").isdigit():
        return int(size.get(qn("w:val")))
    return _DEFAULT_HALF_POINTS


def body_font(doc: Any) -> str:
    """문서 기본 글꼴(동아시아 우선). 없으면 맑은 고딕."""
    try:
        fonts = doc.styles.element.find(f"{qn('w:docDefaults')}/{qn('w:rPrDefault')}/{qn('w:rPr')}/{qn('w:rFonts')}")
    except Exception:  # noqa: BLE001
        fonts = None
    if fonts is not None:
        for key in ("w:eastAsia", "w:ascii", "w:hAnsi"):
            if fonts.get(qn(key)):
                return str(fonts.get(qn(key)))
    return _FONT_FALLBACK


# ---------------------------------------------------------------- 요소 만들기

def element(tag: str, attrs: dict[str, str] | None = None, *children: Any) -> Any:
    node = OxmlElement(tag)
    for key, value in (attrs or {}).items():
        node.set(qn(key), str(value))
    for child in children:
        if child is not None:
            node.append(child)
    return node


def run(text: str, *, bold: bool = False, size: int | None = None, color: str | None = None,
        superscript: bool = False, font: str | None = None) -> Any:
    """글자 런. size는 반 포인트, color는 RRGGBB."""
    properties = element("w:rPr")
    if font:
        properties.append(element("w:rFonts", {"w:ascii": font, "w:hAnsi": font, "w:eastAsia": font}))
    if bold:
        properties.append(element("w:b"))
    if color:
        properties.append(element("w:color", {"w:val": color}))
    if size:
        properties.append(element("w:sz", {"w:val": size}))
        properties.append(element("w:szCs", {"w:val": size}))
    if superscript:
        properties.append(element("w:vertAlign", {"w:val": "superscript"}))
    node = element("w:r", None, properties if len(properties) else None)
    text_node = element("w:t")
    text_node.text = text
    text_node.set("{http://www.w3.org/XML/1998/namespace}space", "preserve")
    node.append(text_node)
    return node


def paragraph(runs: list[Any] = (), *, style: str | None = None, align: str | None = None,
              before: int | None = None, after: int | None = None, keep_next: bool = False,
              page_break: bool = False, border_top: tuple[str, int] | None = None) -> Any:
    """문단. before·after는 twips, border_top은 (색, 1/8pt 굵기)."""
    properties = element("w:pPr")
    if style:
        properties.append(element("w:pStyle", {"w:val": style}))
    if keep_next:
        properties.append(element("w:keepNext"))
    if page_break:
        properties.append(element("w:pageBreakBefore"))
    if border_top:
        properties.append(element("w:pBdr", None, element("w:top", {
            "w:val": "single", "w:sz": border_top[1], "w:space": 8, "w:color": border_top[0]})))
    if before is not None or after is not None:
        spacing = element("w:spacing")
        if before is not None:
            spacing.set(qn("w:before"), str(before))
        if after is not None:
            spacing.set(qn("w:after"), str(after))
        properties.append(spacing)
    if align:
        properties.append(element("w:jc", {"w:val": align}))
    node = element("w:p", None, properties if len(properties) else None)
    for item in runs:
        node.append(item)
    return node


def _border(side: str, value: str = "nil", size: int = 0, color: str = "auto") -> Any:
    attrs = {"w:val": value}
    if value not in ("nil", "none"):
        attrs.update({"w:sz": str(size), "w:space": "0", "w:color": color})
    return element(f"w:{side}", attrs)


def _table(width: int, widths: list[int], borders: list[Any], *, style: str | None = None, look: bool = False) -> Any:
    properties = element("w:tblPr")
    if style:
        properties.append(element("w:tblStyle", {"w:val": style}))
    properties.append(element("w:tblW", {"w:w": width, "w:type": "dxa"}))
    if borders:
        properties.append(element("w:tblBorders", None, *borders))
    properties.append(element("w:tblLayout", {"w:type": "fixed"}))
    properties.append(element("w:tblCellMar", None,
                              element("w:top", {"w:w": 80, "w:type": "dxa"}),
                              element("w:left", {"w:w": _CELL_MARGIN, "w:type": "dxa"}),
                              element("w:bottom", {"w:w": 80, "w:type": "dxa"}),
                              element("w:right", {"w:w": _CELL_MARGIN, "w:type": "dxa"})))
    if look:
        properties.append(element("w:tblLook", {"w:val": "04A0", "w:firstRow": 1, "w:lastRow": 0, "w:firstColumn": 0,
                                                "w:lastColumn": 0, "w:noHBand": 0, "w:noVBand": 1}))
    grid = element("w:tblGrid", None, *[element("w:gridCol", {"w:w": item}) for item in widths])
    return element("w:tbl", None, properties, grid)


def _cell(width: int, paragraphs: list[Any], *, fill: str | None = None, borders: list[Any] = (),
          v_align: str | None = None) -> Any:
    properties = element("w:tcPr", None, element("w:tcW", {"w:w": width, "w:type": "dxa"}))
    if borders:
        properties.append(element("w:tcBorders", None, *borders))
    if fill:
        properties.append(element("w:shd", {"w:val": "clear", "w:color": "auto", "w:fill": fill}))
    if v_align:
        properties.append(element("w:vAlign", {"w:val": v_align}))
    return element("w:tc", None, properties, *(paragraphs or [paragraph()]))


def spacer() -> Any:
    """표 뒤 빈 문단(이웃 표가 한 표로 붙지 않게)."""
    return paragraph()


# ---------------------------------------------------------------- 내장 블록

def add_builtin_callout(doc: Any, anchor: Any, text: str, *, theme: dict[str, str]) -> None:
    """요약 상자: 칸 하나 표, 옅은 음영(lt2) + 위 테두리(accent1). 왼쪽 색 띠 없음. 뒤에 빈 문단."""
    width = body_width(doc)
    tbl = _table(width, [width], [_border("top", "single", _TOP_RULE, theme["accent1"]), _border("left"),
                                  _border("bottom"), _border("right"), _border("insideH"), _border("insideV")])
    tbl.append(element("w:tr", None, _cell(width, [paragraph([run(text)], before=60, after=60)], fill=theme["lt2"])))
    anchor.addprevious(tbl)
    anchor.addprevious(spacer())


def add_builtin_kpi_row(doc: Any, anchor: Any, items: list[dict], *, theme: dict[str, str]) -> None:
    """숫자 강조 행: 한 행 표(항목 1~4개, 넘으면 앞 4개). 값은 본문 2배 굵게(accent1), 라벨은 본문 크기. 칸 사이 흰 세로 선."""
    items = [item for item in items if isinstance(item, dict)][:4] or [{"value": "", "label": ""}]
    width = body_width(doc)
    size = body_half_points(doc)
    count = len(items)
    widths = [width // count] * count
    tbl = _table(width, widths, [_border("top"), _border("left"), _border("bottom"), _border("right"),
                                 _border("insideH"), _border("insideV", "single", 24, "FFFFFF")])
    row = element("w:tr")
    for item, cell_width in zip(items, widths):
        value = paragraph([run(str(item.get("value") or ""), bold=True, size=size * 2, color=theme["accent1"])],
                          align="center", before=80, after=0)
        label = paragraph([run(str(item.get("label") or ""), color=theme["dk2"])], align="center", before=0, after=80)
        row.append(_cell(cell_width, [value, label], fill=theme["lt2"], v_align="center"))
    tbl.append(row)
    anchor.addprevious(tbl)
    anchor.addprevious(spacer())


def _display_width(text: str) -> int:
    return sum(2 if ord(ch) > 0x2E7F else 1 for ch in text)


def column_widths(columns: list[str], rows: list[list[str]], width: int, body_pt: float) -> list[int]:
    """글자 길이 비율 열 폭. 최소 폭 = 본문 폭의 12%와 본문 3자 중 큰 값, 합은 본문 폭(최소 폭 합이 넘치면 똑같이 나눔)."""
    count = max(len(columns), 1)
    weights = [max([_display_width(str(columns[j]))] + [_display_width(str(row[j])) for row in rows if j < len(row)] + [2])
               for j in range(count)]
    floor = max(width * _MIN_RATIO, _MIN_CHARS * body_pt * 20 + 2 * _CELL_MARGIN)
    if floor * count >= width:
        return [width // count] * count
    total = sum(weights)
    raw = [max(width * weight / total, floor) for weight in weights]
    extra = sum(raw) - width
    if extra > 0:  # 최소 폭으로 늘린 만큼 넓은 열에서 덜어 낸다
        wide = [index for index, value in enumerate(raw) if value > floor]
        room = sum(raw[index] - floor for index in wide)
        for index in wide:
            raw[index] -= extra * (raw[index] - floor) / room
    widths = [int(value) for value in raw]
    widths[-1] += width - sum(widths)
    return widths


def add_builtin_table(doc: Any, anchor: Any, columns: list[str], rows: list[list[str]], *, style_map: Any) -> None:
    """표: 틀 표 스타일(사용 빈도 1위)이 있으면 그 스타일(머리 행 조건 서식 켬), 없으면 머리 행 음영(accent1) 표.
    머리 행은 쪽마다 반복(w:tblHeader). 뒤에 빈 문단."""
    theme = docx_theme(doc)
    width = body_width(doc)
    columns = [str(column) for column in columns] or [""]
    rows = [[str(value) for value in row] for row in rows]
    widths = column_widths(columns, rows, width, body_half_points(doc) / 2)
    style = getattr(style_map, "table", None)
    if style:
        tbl = _table(width, widths, [], style=style, look=True)
    else:
        line = theme["accent1"]
        tbl = _table(width, widths, [_border("top", "single", 8, line), _border("left"),
                                     _border("bottom", "single", 8, line), _border("right"),
                                     _border("insideH", "single", 4, "D9D9D9"), _border("insideV")])
    for index, values in enumerate([columns] + rows):
        header = index == 0
        row = element("w:tr", None, element("w:trPr", None, element("w:cantSplit"),
                                            element("w:tblHeader") if header else None))
        cells = list(values[:len(columns)]) + [""] * (len(columns) - len(values))
        for value, cell_width in zip(cells, widths):
            if style:
                body = paragraph([run(value)], before=0, after=0)
                row.append(_cell(cell_width, [body]))
            elif header:
                body = paragraph([run(value, bold=True, color="FFFFFF")], before=0, after=0)
                row.append(_cell(cell_width, [body], fill=theme["accent1"], v_align="center"))
            else:
                body = paragraph([run(value)], before=0, after=0)
                row.append(_cell(cell_width, [body], fill=theme["lt2"] if index % 2 == 0 else None))
        tbl.append(row)
    anchor.addprevious(tbl)
    anchor.addprevious(spacer())


def fitted_size(text: str, *, font: str, start_pt: float, min_pt: float, width_twips: int, height_emu: int) -> float:
    """text가 폭 width_twips·높이 height_emu 안에 들어가는 가장 큰 크기(start_pt에서 1pt씩 줄이되 min_pt 아래로는 줄이지 않음)."""
    size = float(start_pt)
    width_emu = max(width_twips, 1) * _TWIPS_EMU
    while size > min_pt and measure_height(text, font_name=font, size_pt=size, width_emu=width_emu) > height_emu * 1.05:
        size -= 1
    return max(size, float(min_pt))


def add_builtin_cover(doc: Any, anchor: Any, *, title: str, subtitle: str | None, author: str | None, date: str | None,
                      theme: dict[str, str]) -> None:
    """내장 표지: 위 여백 → accent1 굵은 선 위 제목(30pt 굵게, dk2, 본문 폭 3줄을 넘으면 20pt까지 줄임) → 부제(accent1)
    → 아래쪽에 날짜·작성 주체. 값 없는 줄은 넣지 않는다. 다음 내용은 새 쪽에서 시작한다(목차 제목의 쪽 앞 나누기)."""
    width = body_width(doc)
    font = body_font(doc)
    body = body_half_points(doc)
    lines_emu = round(_COVER_TITLE_LINES * _COVER_TITLE_PT * 1.32 * 12700)
    size = fitted_size(title, font=font, start_pt=_COVER_TITLE_PT, min_pt=_COVER_TITLE_MIN_PT, width_twips=width,
                       height_emu=lines_emu)
    anchor.addprevious(paragraph([run(title, bold=True, size=round(size * 2), color=theme["dk2"])],
                                 before=3600, after=240, border_top=(theme["accent1"], 36), keep_next=True))
    if subtitle:
        anchor.addprevious(paragraph([run(subtitle, size=max(body + 10, 30), color=theme["accent1"])], after=120))
    tail = [value for value in (date, author) if value]
    for index, value in enumerate(tail):
        anchor.addprevious(paragraph([run(value, size=max(body + 3, 24), color=theme["dk2"])],
                                     before=4800 if index == 0 else 0, after=60))
