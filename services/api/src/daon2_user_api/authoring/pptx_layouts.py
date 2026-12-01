"""내장 시각 구성 틀(WO-N11 ③ 작업 5, 설계 §5.3-B2·G).

학습 패턴이 맞지 않을 때 슬라이드 하나를 구성 유형(`VISUALS`)대로 python-pptx 도형으로 그린다. 순수 함수, DB 없음.
디자인 규칙은 OfficeCLI v1.0.163 skills/officecli-pptx/SKILL.md(Apache-2.0)의 "Design Principles"·"Deck-level
recipes"에서 아이디어만 참고해 새로 썼다(코드 옮김 없음).

- 좌표: 가장자리 여백 `MARGIN`(1.27cm), 블록 간격 `GAP`(0.76cm) 하나. 칸 폭 = (쓸 폭 − (N−1)×간격) / N. 칸 안쪽 폭이
  본문 18pt로 `MIN_CHARS`자보다 좁으면 글자를 줄이지 않고 줄 수를 늘린다(4:3에서 카드 4장 → 2×2, 단계 6개 → 세로).
- 글자: 제목 36pt(본문 18pt의 2배), 항목 제목 20pt, 본문 18pt, 숫자 강조 60pt, 라벨 14pt. 글꼴은 테마 `+mj`·`+mn`만.
- 색: 테마 accent1~6·dk·lt 값(`theme`). 채움 밝기 30% 미만 위 글자는 `FFFFFF`, 아니면 dk1·dk2 중 어두운 색.
  `dark`(마스터·레이아웃 배경이 어두움)면 배경 위 글자도 `FFFFFF`.
- 덱 모티프: 강조색(accent1) 번호 원(`ellipse`)을 agenda·icon_rows·steps·timeline·section에 같게 쓴다. 단계·타임라인은
  번호 원을 화살표 커넥터(`tailEnd type="triangle"`)로 잇는다. 제목 밑 장식 줄·왼쪽 색 띠·이모지는 쓰지 않는다.
- 제목은 글 상자로 그린다(자리표시자는 모두 지운다). 넘침은 재지 않는다(작업 7이 글자 예산·나누기로 막는다). 제목 높이만
  `text_fit.measure_height`로 재서 그 아래부터 본문 영역을 잡는다.
"""
from __future__ import annotations

from dataclasses import dataclass
from math import ceil
from typing import Any

from lxml import etree
from pptx.chart.data import CategoryChartData
from pptx.dml.color import RGBColor
from pptx.enum.chart import XL_CHART_TYPE, XL_LEGEND_POSITION
from pptx.enum.shapes import MSO_CONNECTOR, MSO_SHAPE
from pptx.enum.text import MSO_ANCHOR, MSO_AUTO_SIZE, PP_ALIGN
from pptx.util import Pt

from .pptx_geometry import luminance, theme_fonts
from .text_fit import measure_height

VISUALS = ("cover", "agenda", "section", "cards", "icon_rows", "steps", "timeline", "compare", "grid", "kpi",
           "table", "chart", "requirements", "text")
MARGIN = 457200
GAP = 274320
CIRCLE = 548640  # 번호 원 지름 1.52cm
PAD = 182880  # 칸 안쪽 여백
MIN_CHARS = 9  # 칸 안쪽 한 줄에 본문(18pt) 한글이 이만큼은 들어가야 한다
FLOW_MIN_CHARS = 6  # 단계·타임라인 칸은 조금 좁아도 가로로 둔다
TITLE_PT, COVER_PT, SECTION_PT = 36, 44, 40
ITEM_PT, BODY_PT, LABEL_PT, KPI_PT, QUOTE_PT, NUMBER_PT = 20, 18, 14, 60, 24, 20
FIT_MIN = 0.5  # 내용에 맞춘 카드 높이의 아래 한도(줄 높이 비율)
DARK = 0.30  # 채움 밝기(상대 휘도) 이 값 미만이면 어두운 채움
# 고정 Daon2 테마(studio_v2_ooxml._THEME과 같은 값). 템플릿 테마에 없는 색도 이 값으로 채운다.
DEFAULT_THEME = {"dk1": "000000", "lt1": "FFFFFF", "dk2": "1F2A44", "lt2": "EEF1F6", "accent1": "3B6FD8",
                 "accent2": "D9534F", "accent3": "3FA37A", "accent4": "8E5BD1", "accent5": "E0A100",
                 "accent6": "2AA3B8"}

_A = "http://schemas.openxmlformats.org/drawingml/2006/main"
_P = "http://schemas.openxmlformats.org/presentationml/2006/main"
_EMU_PT = 12700
_INSET_LR, _INSET_TB = 91440, 45720
_FIXED_PH = frozenset(("dt", "ftr", "sldNum", "hdr"))
_CHARTS = {"bar": XL_CHART_TYPE.COLUMN_CLUSTERED, "line": XL_CHART_TYPE.LINE, "pie": XL_CHART_TYPE.PIE}


# ---------------------------------------------------------------- 레이아웃 고르기

def _ph_types(layout: Any) -> list[str]:
    out = []
    for ph in layout._element.iter(f"{{{_P}}}ph"):
        kind = ph.get("type") or "body"
        if kind not in _FIXED_PH:
            out.append(kind)
    return out


def pick_layout(prs: Any, visual: str) -> Any:
    """`cover`는 ctrTitle 레이아웃, `section`은 Section Header(이름·type `secHead`), 그 밖(또는 맞는 레이아웃이 없으면)은
    빈 레이아웃 → 제목만 → 자리표시자(날짜·바닥글·번호 제외)가 가장 적은 레이아웃(같으면 앞)."""
    layouts = [layout for master in prs.slide_masters for layout in master.slide_layouts]
    if visual == "cover":
        found = next((layout for layout in layouts if "ctrTitle" in _ph_types(layout)), None)
        if found is not None:
            return found
    if visual == "section":
        found = next((layout for layout in layouts if is_section_layout(layout)), None)
        if found is not None:
            return found
    for wanted in ("blank", "titleOnly"):
        found = next((layout for layout in layouts if layout._element.get("type") == wanted), None)
        if found is not None:
            return found
    empty = next((layout for layout in layouts if not _ph_types(layout)), None)
    if empty is not None:
        return empty
    return min(layouts, key=lambda layout: len(_ph_types(layout)))


def is_section_layout(layout: Any) -> bool:
    return layout._element.get("type") == "secHead" or "section header" in (layout.name or "").lower()


def has_cover_title(layout: Any) -> bool:
    return "ctrTitle" in _ph_types(layout)


def remove_placeholders(slide: Any, keep: tuple[Any, ...] = ()) -> None:
    """keep에 없는 자리표시자를 모두 지운다."""
    kept = {id(shape._element) for shape in keep}
    for shape in list(slide.placeholders):
        if id(shape._element) not in kept:
            shape._element.getparent().remove(shape._element)


# ---------------------------------------------------------------- 그리기 바탕

@dataclass
class _Ctx:
    slide: Any
    w: int
    h: int
    theme: dict[str, str]
    dark: bool
    major: tuple[str, str | None]
    minor: tuple[str, str | None]

    def color(self, name: str) -> str:
        return (self.theme.get(name) or DEFAULT_THEME[name]).upper()

    def ink(self, fill: str) -> str:
        """채움 위 글자 색."""
        if luminance(fill) < DARK:
            return "FFFFFF"
        darkest = min((self.color("dk1"), self.color("dk2")), key=luminance)
        return darkest if luminance(darkest) < DARK else "000000"

    def bg_ink(self) -> str:
        return "FFFFFF" if self.dark else self.ink(self.color("lt1"))

    def accent_on(self, fill: str) -> str:
        """채움 위 강조 글자: accent1의 대비가 3:1 이상이면 accent1, 아니면 일반 글자 색."""
        accent = self.color("accent1")
        a, b = sorted((luminance(accent), luminance(fill)))
        return accent if (b + 0.05) / (a + 0.05) >= 3 else self.ink(fill)

    @property
    def surface(self) -> str:
        """카드 채움(lt2)."""
        return self.color("lt2")

    def measure(self, text: str, pt: float, width: int, *, major: bool = False) -> int:
        """글 상자(기본 여백 포함) 높이. 빈 글자는 한 줄."""
        latin, ea = self.major if major else self.minor
        inner = max(width - 2 * _INSET_LR, 1)
        height = measure_height(text or " ", font_name=latin, size_pt=pt, width_emu=inner, ea_font_name=ea)
        return max(height, round(pt * 1.32 * _EMU_PT)) + 2 * _INSET_TB


def _strip_style(shape: Any) -> None:
    """테마 도형 서식(그림자·선 등)을 쓰지 않고 채움·선을 직접 정한다."""
    style = shape._element.find(f"{{{_P}}}style")
    if style is not None:
        shape._element.remove(style)


def _set_run(run: Any, pt: float, color: str, *, bold: bool, major: bool) -> None:
    rpr = run._r.get_or_add_rPr()
    rpr.set("lang", "ko-KR")
    rpr.set("sz", str(int(pt * 100)))
    rpr.set("b", "1" if bold else "0")
    for child in list(rpr):
        rpr.remove(child)
    fill = etree.SubElement(rpr, f"{{{_A}}}solidFill")
    etree.SubElement(fill, f"{{{_A}}}srgbClr", val=color)
    face = "mj" if major else "mn"
    etree.SubElement(rpr, f"{{{_A}}}latin", typeface=f"+{face}-lt")
    etree.SubElement(rpr, f"{{{_A}}}ea", typeface=f"+{face}-ea")


def _write(frame: Any, text: str, pt: float, color: str, *, bold: bool = False, major: bool = False,
           align: Any = PP_ALIGN.LEFT, anchor: Any = MSO_ANCHOR.TOP) -> None:
    frame.word_wrap = True
    frame.auto_size = MSO_AUTO_SIZE.NONE
    frame.vertical_anchor = anchor
    lines = (text or "").replace("\r\n", "\n").replace("\v", "\n").split("\n")
    for index, line in enumerate(lines):
        paragraph = frame.paragraphs[0] if index == 0 else frame.add_paragraph()
        paragraph.alignment = align
        run = paragraph.add_run()
        run.text = line
        _set_run(run, pt, color, bold=bold, major=major)


def _text(ctx: _Ctx, x: int, y: int, w: int, h: int, text: str, pt: float, color: str, **kw: Any) -> Any:
    box = ctx.slide.shapes.add_textbox(x, y, w, max(h, 1))
    _write(box.text_frame, text, pt, color, **kw)
    return box


def _box(ctx: _Ctx, kind: Any, x: int, y: int, w: int, h: int, fill: str) -> Any:
    shape = ctx.slide.shapes.add_shape(kind, x, y, w, h)
    _strip_style(shape)
    shape.fill.solid()
    shape.fill.fore_color.rgb = RGBColor.from_string(fill)
    shape.line.fill.background()
    if kind == MSO_SHAPE.ROUNDED_RECTANGLE:
        shape.adjustments[0] = 0.06
    return shape


def _circle(ctx: _Ctx, x: int, y: int, number: str, diameter: int = CIRCLE, pt: float = NUMBER_PT) -> Any:
    """덱 모티프: 강조색 번호 원."""
    fill = ctx.color("accent1")
    shape = _box(ctx, MSO_SHAPE.OVAL, x, y, diameter, diameter, fill)
    frame = shape.text_frame
    frame.margin_left = frame.margin_right = frame.margin_top = frame.margin_bottom = 0
    _write(frame, number, pt, ctx.ink(fill), bold=True, major=True, align=PP_ALIGN.CENTER, anchor=MSO_ANCHOR.MIDDLE)
    return shape


def _arrow(ctx: _Ctx, x1: int, y1: int, x2: int, y2: int) -> Any:
    connector = ctx.slide.shapes.add_connector(MSO_CONNECTOR.STRAIGHT, x1, y1, x2, y2)
    _strip_style(connector)
    connector.line.color.rgb = RGBColor.from_string(ctx.color("accent1"))
    connector.line.width = Pt(2)
    etree.SubElement(connector.line._get_or_add_ln(), f"{{{_A}}}tailEnd", type="triangle")
    return connector


def _title(ctx: _Ctx, text: str) -> int:
    """제목 글 상자를 그리고 그 아래 끝(EMU)을 돌려준다."""
    width = ctx.w - 2 * MARGIN
    height = min(ctx.measure(text, TITLE_PT, width, major=True), int(ctx.h * 0.3))
    _text(ctx, MARGIN, MARGIN, width, height, text, TITLE_PT, ctx.bg_ink(), bold=True, major=True)
    return MARGIN + height


def _area(ctx: _Ctx, headline: str) -> tuple[int, int, int, int]:
    """제목을 그리고 본문 영역 (x, y, w, h)."""
    top = _title(ctx, headline) + GAP
    return MARGIN, top, ctx.w - 2 * MARGIN, max(ctx.h - MARGIN - top, CIRCLE)


def _min_inner(chars: int, pt: float = BODY_PT) -> int:
    return round(chars * pt * _EMU_PT)


def _columns(n: int, width: int, min_cell: int) -> int:
    """칸 폭이 min_cell 이상이 되는 가장 많은 열 수를 고르고, 줄마다 고르게 나눈다(4개가 3열이면 2×2)."""
    cols = 1
    for c in range(max(n, 1), 0, -1):
        if (width - (c - 1) * GAP) // c >= min_cell:
            cols = c
            break
    rows = ceil(max(n, 1) / cols)
    return ceil(max(n, 1) / rows)


def _grid(n: int, cols: int, x: int, y: int, w: int, h: int,
          need: Any = None) -> list[tuple[int, int, int, int]]:
    """n칸을 cols열로 놓는다(간격 GAP). need(칸 폭 → 내용 높이)가 있으면 칸 높이를 내용에 맞추되 줄 높이의
    `FIT_MIN`~1배로 한다(빈 칸이 길게 늘어지지 않게, 남는 곳은 아래 여백)."""
    rows = ceil(max(n, 1) / cols)
    cw = (w - (cols - 1) * GAP) // cols
    rh = (h - (rows - 1) * GAP) // rows
    if need is not None:
        rh = min(rh, max(need(cw), round(rh * FIT_MIN)))
    return [(x + (i % cols) * (cw + GAP), y + (i // cols) * (rh + GAP), cw, rh) for i in range(n)]


def _items(spec: dict) -> list[dict]:
    out = []
    for item in spec.get("items") or []:
        if not isinstance(item, dict):
            item = {"text": item}
        out.append({"title": str(item.get("title") or "").strip(), "text": str(item.get("text") or "").strip(),
                    "value": str(item.get("value") or "").strip()})
    return out


def _label(item: dict) -> str:
    return item["title"] or item["text"]


# ---------------------------------------------------------------- 유형별 그리기

def _cover(ctx: _Ctx, spec: dict) -> None:
    """dk2 배경판 + 흰 큰 제목 + 작성 주체·날짜."""
    fill = ctx.color("dk2")
    _box(ctx, MSO_SHAPE.RECTANGLE, 0, 0, ctx.w, ctx.h, fill)
    ink = ctx.ink(fill)
    width = ctx.w - 2 * MARGIN
    headline = str(spec.get("headline") or "")
    title_h = min(ctx.measure(headline, COVER_PT, width, major=True), int(ctx.h * 0.4))
    top = max(MARGIN, int(ctx.h * 0.36) - title_h // 2)
    _text(ctx, MARGIN, top, width, title_h, headline, COVER_PT, ink, bold=True, major=True)
    items = _items(spec)
    subtitle = items[0]["text"] or items[0]["title"] if items else ""
    if subtitle:
        sub_h = min(ctx.measure(subtitle, ITEM_PT, width), ctx.h - MARGIN - (top + title_h + GAP))
        _text(ctx, MARGIN, top + title_h + GAP, width, sub_h, subtitle, ITEM_PT, ink)


def _section(ctx: _Ctx, spec: dict) -> None:
    """dk2 배경판 + 강조색 번호 원(장 번호) + 흰 장 제목."""
    fill = ctx.color("dk2")
    _box(ctx, MSO_SHAPE.RECTANGLE, 0, 0, ctx.w, ctx.h, fill)
    ink = ctx.ink(fill)
    diameter = 2 * CIRCLE
    number = str(spec.get("number") or "").strip()
    x = MARGIN
    if number:
        _circle(ctx, MARGIN, (ctx.h - diameter) // 2, number, diameter, SECTION_PT)
        x = MARGIN + diameter + GAP
    width = ctx.w - MARGIN - x
    headline = str(spec.get("headline") or "")
    title_h = min(ctx.measure(headline, SECTION_PT, width, major=True), int(ctx.h * 0.4))
    items = _items(spec)
    sub = items[0]["text"] or items[0]["title"] if items else ""
    sub_h = ctx.measure(sub, ITEM_PT, width) if sub else 0
    top = max(MARGIN, (ctx.h - title_h - (sub_h + GAP if sub else 0)) // 2)
    _text(ctx, x, top, width, title_h, headline, SECTION_PT, ink, bold=True, major=True)
    if sub:
        _text(ctx, x, top + title_h + GAP, width, min(sub_h, ctx.h - MARGIN - top - title_h - GAP), sub, ITEM_PT, ink)


def _agenda(ctx: _Ctx, spec: dict) -> None:
    """번호 원 + 항목. 5개부터 두 열(열 순서로 읽음)."""
    x, y, w, h = _area(ctx, str(spec.get("headline") or ""))
    items = _items(spec)
    n = len(items)
    cols = 1 if n <= 4 else 2
    per = ceil(n / cols) if n else 1
    cw = (w - (cols - 1) * GAP) // cols
    rh = min((h - (per - 1) * GAP) // per, 2 * CIRCLE)
    for index, item in enumerate(items):
        col, row = divmod(index, per)
        cx, cy = x + col * (cw + GAP), y + row * (rh + GAP)
        _circle(ctx, cx, cy, str(index + 1))
        tx = cx + CIRCLE + GAP
        label = _label(item)
        if ctx.measure(label, BODY_PT, cx + cw - tx) <= CIRCLE:  # 한 줄이면 원 가운데에 맞춘다
            _text(ctx, tx, cy, cx + cw - tx, CIRCLE, label, BODY_PT, ctx.bg_ink(), anchor=MSO_ANCHOR.MIDDLE)
        else:
            _text(ctx, tx, cy, cx + cw - tx, rh, label, BODY_PT, ctx.bg_ink())


def _card_need(ctx: _Ctx, items: list[dict]) -> Any:
    """칸 폭 → 가장 긴 항목의 제목·설명 높이 + 안쪽 여백."""
    def need(width: int) -> int:
        inner = width - 2 * PAD
        heights = []
        for item in items:
            if item["title"] and item["text"]:
                heights.append(ctx.measure(item["title"], ITEM_PT, inner, major=True)
                               + ctx.measure(item["text"], BODY_PT, inner))
            else:
                heights.append(ctx.measure(_label(item), ITEM_PT, inner))
        return max(heights, default=0) + 2 * PAD
    return need


def _card_text(ctx: _Ctx, x: int, y: int, w: int, h: int, item: dict, fill: str) -> None:
    """칸 안: 항목 제목(20pt, 강조색) + 설명(18pt)."""
    ix, iy, iw, bottom = x + PAD, y + PAD, w - 2 * PAD, y + h - PAD
    if item["title"] and item["text"]:
        title_h = min(ctx.measure(item["title"], ITEM_PT, iw, major=True), bottom - iy)
        _text(ctx, ix, iy, iw, title_h, item["title"], ITEM_PT, ctx.accent_on(fill), bold=True, major=True)
        iy += title_h
    text = item["text"] if item["title"] and item["text"] else _label(item)
    pt = BODY_PT if item["title"] and item["text"] else ITEM_PT
    _text(ctx, ix, iy, iw, max(bottom - iy, 1), text, pt, ctx.ink(fill), bold=pt == ITEM_PT and not item["text"])


def _cards(ctx: _Ctx, spec: dict, *, cols: int | None = None) -> None:
    x, y, w, h = _area(ctx, str(spec.get("headline") or ""))
    items = _items(spec)
    n = max(len(items), 1)
    cols = cols or _columns(n, w, _min_inner(MIN_CHARS) + 2 * PAD)
    fill = ctx.surface
    for (cx, cy, cw, ch), item in zip(_grid(n, cols, x, y, w, h, _card_need(ctx, items)), items):
        _box(ctx, MSO_SHAPE.ROUNDED_RECTANGLE, cx, cy, cw, ch, fill)
        _card_text(ctx, cx, cy, cw, ch, item, fill)


def _grid4(ctx: _Ctx, spec: dict) -> None:
    _cards(ctx, spec, cols=2)


def _beside_circle(ctx: _Ctx, x: int, y: int, w: int, h: int, item: dict) -> None:
    """번호 원 오른쪽 줄: 첫 줄(20pt)의 가운데를 원 가운데에 맞춘다."""
    offset = max(0, (CIRCLE - ctx.measure("가", ITEM_PT, w)) // 2)
    _row_text(ctx, x, y + offset, w, max(h - offset, 1), item)


def _row_text(ctx: _Ctx, x: int, y: int, w: int, h: int, item: dict) -> None:
    """배경 위 줄: 항목 제목(20pt) + 설명(18pt)."""
    ink = ctx.bg_ink()
    top = y
    if item["title"] and item["text"]:
        title_h = min(ctx.measure(item["title"], ITEM_PT, w, major=True), h)
        _text(ctx, x, y, w, title_h, item["title"], ITEM_PT, ink, bold=True, major=True)
        top += title_h
        _text(ctx, x, top, w, max(y + h - top, 1), item["text"], BODY_PT, ink)
    else:
        _text(ctx, x, y, w, h, _label(item), ITEM_PT, ink, bold=True, major=True)


def _icon_rows(ctx: _Ctx, spec: dict) -> None:
    """번호 원 + 제목·설명 줄 3~4개."""
    x, y, w, h = _area(ctx, str(spec.get("headline") or ""))
    items = _items(spec)
    n = max(len(items), 1)
    rh = (h - (n - 1) * GAP) // n
    for index, item in enumerate(items):
        ry = y + index * (rh + GAP)
        _circle(ctx, x, ry, str(index + 1))
        tx = x + CIRCLE + GAP
        _beside_circle(ctx, tx, ry, x + w - tx, rh, item)


def _flow(ctx: _Ctx, spec: dict, *, label_above: bool) -> None:
    """단계·타임라인: 번호 원을 화살표 커넥터로 잇는다. 칸이 좁으면 세로로 늘어놓는다.
    label_above(타임라인)면 항목 제목(시기)을 원 위에, 아니면(단계) 원 아래에 둔다."""
    x, y, w, h = _area(ctx, str(spec.get("headline") or ""))
    items = _items(spec)
    n = max(len(items), 1)
    cw = (w - (n - 1) * GAP) // n
    ink = ctx.bg_ink()
    if cw >= _min_inner(FLOW_MIN_CHARS):
        label_h = max((ctx.measure(item["title"], ITEM_PT, cw, major=True) for item in items if item["title"]),
                      default=0) if label_above else 0
        circle_y = y + (label_h + GAP if label_h else 0)
        for index, item in enumerate(items):
            cx = x + index * (cw + GAP)
            _circle(ctx, cx, circle_y, str(index + 1))
            if index:
                prev = x + (index - 1) * (cw + GAP)
                _arrow(ctx, prev + CIRCLE, circle_y + CIRCLE // 2, cx, circle_y + CIRCLE // 2)
            body_y = circle_y + CIRCLE + GAP
            if label_above:
                if item["title"]:
                    _text(ctx, cx, y, cw, label_h, item["title"], ITEM_PT, ctx.accent_on(ctx.color("lt1"))
                          if not ctx.dark else ink, bold=True, major=True)
                _text(ctx, cx, body_y, cw, max(y + h - body_y, 1), item["text"], BODY_PT, ink)
            else:
                _row_text(ctx, cx, body_y, cw, max(y + h - body_y, 1), item)
        return
    rh = (h - (n - 1) * GAP) // n
    for index, item in enumerate(items):
        ry = y + index * (rh + GAP)
        _circle(ctx, x, ry, str(index + 1))
        if index:
            prev_bottom = y + (index - 1) * (rh + GAP) + CIRCLE
            _arrow(ctx, x + CIRCLE // 2, prev_bottom, x + CIRCLE // 2, ry)
        tx = x + CIRCLE + GAP
        _beside_circle(ctx, tx, ry, x + w - tx, rh, item)


def _steps(ctx: _Ctx, spec: dict) -> None:
    _flow(ctx, spec, label_above=False)


def _timeline(ctx: _Ctx, spec: dict) -> None:
    _flow(ctx, spec, label_above=True)


def _compare(ctx: _Ctx, spec: dict) -> None:
    """두 칸: 칸마다 강조색 머리(항목 제목) + 설명."""
    x, y, w, h = _area(ctx, str(spec.get("headline") or ""))
    items = _items(spec)[:2]
    n = max(len(items), 1)
    head_fill, body_fill = ctx.color("accent1"), ctx.surface
    inner = (w - (n - 1) * GAP) // n - 2 * PAD
    head_h = max((ctx.measure(item["title"], ITEM_PT, inner, major=True) for item in items
                  if item["title"]), default=0)
    body_need = max((ctx.measure(item["text"] if head_h else _label(item), BODY_PT, inner) for item in items),
                    default=0)
    cells = _grid(n, n, x, y, w, h, lambda _w: (head_h + 2 * PAD if head_h else 0) + body_need + 2 * PAD)
    for (cx, cy, cw, ch), item in zip(cells, items):
        _box(ctx, MSO_SHAPE.ROUNDED_RECTANGLE, cx, cy, cw, ch, body_fill)
        top = cy
        if head_h:
            _box(ctx, MSO_SHAPE.RECTANGLE, cx, cy, cw, head_h + 2 * PAD, head_fill)
            _text(ctx, cx + PAD, cy + PAD, cw - 2 * PAD, head_h, item["title"], ITEM_PT, ctx.ink(head_fill),
                  bold=True, major=True)
            top = cy + head_h + 2 * PAD
        text = item["text"] if head_h else _label(item)
        _text(ctx, cx + PAD, top + PAD, cw - 2 * PAD, max(cy + ch - top - 2 * PAD, 1), text, BODY_PT,
              ctx.ink(body_fill))


def _kpi_heights(ctx: _Ctx, item: dict, inner: int) -> tuple[int, int, int, int]:
    """값·라벨·설명 높이와 합."""
    value_h = ctx.measure(item["value"], KPI_PT, inner, major=True) if item["value"] else 0
    label = item["title"] if item["value"] else ""
    text = item["text"] if item["value"] else _label(item)
    label_h = ctx.measure(label, LABEL_PT, inner) if label else 0
    text_h = ctx.measure(text, BODY_PT, inner) if text else 0
    return value_h, label_h, text_h, value_h + label_h + text_h


def _kpi(ctx: _Ctx, spec: dict) -> None:
    """숫자 카드 1~4개: 값 60pt(강조색) + 라벨 14pt(+ 설명 18pt)."""
    x, y, w, h = _area(ctx, str(spec.get("headline") or ""))
    items = _items(spec)
    n = max(len(items), 1)
    cols = _columns(n, w, _min_inner(MIN_CHARS) + 2 * PAD)
    fill = ctx.surface

    def need(width: int) -> int:
        return max((_kpi_heights(ctx, item, width - 2 * PAD)[3] for item in items), default=0) + 4 * PAD

    for (cx, cy, cw, ch), item in zip(_grid(n, cols, x, y, w, h, need), items):
        _box(ctx, MSO_SHAPE.ROUNDED_RECTANGLE, cx, cy, cw, ch, fill)
        iw = cw - 2 * PAD
        label = item["title"] if item["value"] else ""
        text = item["text"] if item["value"] else _label(item)
        value_h, label_h, text_h, total = _kpi_heights(ctx, item, iw)
        top = cy + max(PAD, (ch - total) // 2)
        bottom = cy + ch - PAD
        if item["value"]:
            _text(ctx, cx + PAD, top, iw, min(value_h, bottom - top), item["value"], KPI_PT, ctx.accent_on(fill),
                  bold=True, major=True, align=PP_ALIGN.CENTER)
            top += value_h
        if label and top < bottom:
            _text(ctx, cx + PAD, top, iw, min(label_h, bottom - top), label, LABEL_PT, ctx.ink(fill),
                  align=PP_ALIGN.CENTER)
            top += label_h
        if text and top < bottom:
            _text(ctx, cx + PAD, top, iw, bottom - top, text, BODY_PT, ctx.ink(fill), align=PP_ALIGN.CENTER)


def _table_data(spec: dict, *, requirements: bool = False) -> tuple[list[str], list[list[str]]] | None:
    table = spec.get("table")
    if isinstance(table, dict) and table.get("columns"):
        columns = [str(c) for c in table["columns"]]
        rows = [[str(cell) for cell in row][:len(columns)] + [""] * (len(columns) - len(row))
                for row in table.get("rows") or []]
        return columns, rows
    items = _items(spec)
    if not items:
        return None
    if requirements:
        return ["요구사항", "대응"], [[item["title"], item["text"]] for item in items]
    return ["항목", "내용"], [[item["title"], item["text"]] for item in items]


def _draw_table(ctx: _Ctx, spec: dict, data: tuple[list[str], list[list[str]]]) -> None:
    """머리 행 강조색 채움 + 줄마다 lt1·lt2 번갈아."""
    x, y, w, h = _area(ctx, str(spec.get("headline") or ""))
    columns, rows = data
    count = len(rows) + 1
    row_h = min(h // count, round(BODY_PT * 1.32 * _EMU_PT) * 2 + 2 * _INSET_TB)
    frame = ctx.slide.shapes.add_table(count, len(columns), x, y, w, row_h * count)
    table = frame.table
    table.horz_banding = False
    col_w = w // len(columns)
    for index, column in enumerate(table.columns):
        column.width = col_w if index < len(columns) - 1 else w - col_w * (len(columns) - 1)
    for row in table.rows:
        row.height = row_h
    head, light, band = ctx.color("accent1"), ctx.color("lt1"), ctx.surface
    for r, values in enumerate([columns] + rows):
        fill = head if r == 0 else (light if r % 2 else band)
        for c, value in enumerate(values):
            cell = table.cell(r, c)
            cell.fill.solid()
            cell.fill.fore_color.rgb = RGBColor.from_string(fill)
            cell.vertical_anchor = MSO_ANCHOR.MIDDLE
            _write(cell.text_frame, value, BODY_PT, ctx.ink(fill), bold=r == 0, major=r == 0,
                   anchor=MSO_ANCHOR.MIDDLE)


def _table(ctx: _Ctx, spec: dict) -> None:
    data = _table_data(spec)
    if data is None:
        _text_slide(ctx, spec)
        return
    _draw_table(ctx, spec, data)


def _requirements(ctx: _Ctx, spec: dict) -> None:
    data = _table_data(spec, requirements=True)
    if data is None:
        _text_slide(ctx, spec)
        return
    _draw_table(ctx, spec, data)


def _chart(ctx: _Ctx, spec: dict) -> None:
    """막대·선·원 차트(테마 색). 설명 항목이 있으면 오른쪽 1/3 칸에 둔다."""
    chart_spec = spec.get("chart")
    if not isinstance(chart_spec, dict) or chart_spec.get("kind") not in _CHARTS or not chart_spec.get("series"):
        _cards(ctx, spec)
        return
    x, y, w, h = _area(ctx, str(spec.get("headline") or ""))
    items = [item for item in _items(spec) if _label(item)]
    chart_w = w if not items else (w - GAP) * 2 // 3
    data = CategoryChartData()
    data.categories = [str(c) for c in chart_spec.get("categories") or []]
    for series in chart_spec["series"][:3]:
        data.add_series(str(series.get("name") or ""), [float(v) for v in series.get("values") or []])
    kind = chart_spec["kind"]
    chart = ctx.slide.shapes.add_chart(_CHARTS[kind], x, y, chart_w, h, data).chart
    ink = ctx.bg_ink()
    chart.font.size = Pt(LABEL_PT)
    chart.font.name = "+mn-lt"
    chart.font.color.rgb = RGBColor.from_string(ink)
    accents = [ctx.color(f"accent{i}") for i in range(1, 7)]
    plot = chart.plots[0]
    if kind == "pie":
        for index, point in enumerate(plot.series[0].points):
            point.format.fill.solid()
            point.format.fill.fore_color.rgb = RGBColor.from_string(accents[index % 6])
    for index, series in enumerate(plot.series):
        if kind == "line":
            series.format.line.color.rgb = RGBColor.from_string(accents[index])
            series.format.line.width = Pt(2.5)
            series.smooth = False
        elif kind == "bar":
            series.format.fill.solid()
            series.format.fill.fore_color.rgb = RGBColor.from_string(accents[index])
    if kind != "line":
        plot.has_data_labels = True
        plot.data_labels.font.size = Pt(LABEL_PT)
    chart.has_legend = kind == "pie" or len(plot.series) > 1
    if chart.has_legend:
        chart.legend.position = XL_LEGEND_POSITION.BOTTOM
        chart.legend.include_in_layout = False
    if items:
        cx, cw = x + chart_w + GAP, w - chart_w - GAP
        fill = ctx.surface
        _box(ctx, MSO_SHAPE.ROUNDED_RECTANGLE, cx, y, cw, h, fill)
        _card_text(ctx, cx, y, cw, h, items[0], fill)  # 설명 칸은 첫 항목(작업 7이 글자 예산으로 맞춘다)


def _text_slide(ctx: _Ctx, spec: dict) -> None:
    """예외용 짧은 문단(인용)."""
    x, y, w, h = _area(ctx, str(spec.get("headline") or ""))
    text = "\n".join(item["text"] or item["title"] for item in _items(spec) if _label(item))
    if text:
        _text(ctx, x, y, w, h, text, QUOTE_PT, ctx.bg_ink())


_DRAWERS = {"cover": _cover, "agenda": _agenda, "section": _section, "cards": _cards, "icon_rows": _icon_rows,
            "steps": _steps, "timeline": _timeline, "compare": _compare, "grid": _grid4, "kpi": _kpi,
            "table": _table, "chart": _chart, "requirements": _requirements, "text": _text_slide}


def draw(slide: Any, slide_spec: dict, *, theme: dict[str, str], dark: bool, size: tuple[int, int]) -> None:
    """slide_spec(`visual`, `headline`, `items`, `table`, `chart`)을 내장 틀로 그린다. 자리표시자는 모두 지운다.
    `section`은 렌더러가 넣는 내부 키 `number`(장 번호)가 있으면 번호 원에 쓴다. 모르는 유형은 `text`로 그린다."""
    remove_placeholders(slide)
    prs = slide.part.package.presentation_part.presentation
    fonts = theme_fonts(prs)
    ctx = _Ctx(slide, int(size[0]), int(size[1]), {**DEFAULT_THEME, **theme}, dark,
               (fonts.major_latin or fonts.major_ea, fonts.major_ea or None),
               (fonts.minor_latin or fonts.minor_ea, fonts.minor_ea or None))
    _DRAWERS.get(str(slide_spec.get("visual") or ""), _text_slide)(ctx, slide_spec)
