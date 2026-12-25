"""내장 시각 구성 틀(WO-N11 ③ 작업 5, 설계 §5.3-B2·G).

학습 패턴이 맞지 않을 때 슬라이드 하나를 구성 유형(`VISUALS`)대로 python-pptx 도형으로 그린다. 순수 함수, DB 없음.
디자인 규칙은 OfficeCLI v1.0.163 skills/officecli-pptx/SKILL.md(Apache-2.0)의 "Design Principles"·"Deck-level
recipes"에서 아이디어만 참고해 새로 썼다(코드 옮김 없음).

- 좌표: 가장자리 여백 `MARGIN`(1.27cm), 블록 간격 `GAP`(0.76cm) 하나. 칸 폭 = (쓸 폭 − (N−1)×간격) / N. 칸 안쪽 폭이
  본문으로 `MIN_CHARS`자(단계·타임라인은 `FLOW_MIN_CHARS`자)보다 좁으면 글자를 줄이지 않고 배치를 바꾼다
  (4:3 카드 4장 → 2×2, 단계 6개 → 두 줄 가로·세로). 칸 배치는 마지막 줄을 비우지 않는다(3장은 3열 또는 세로 한 열).
- 글자 크기: 본문 18~22pt, 제목은 본문의 2배(36~44pt), 항목 제목 본문+2pt, 숫자 강조 60~72pt, 라벨 14~16pt.
  본문 22pt부터 줄여 가며 내용이 본문 영역에 들어가는 가장 큰 크기를 고른다(18pt에서도 넘치면 18pt로 두고, 넘침은
  작업 7이 글자 예산·나누기로 막는다). 글꼴은 테마 `+mj`·`+mn`만.
- 배치: 칸·줄 높이는 내용 높이(같은 줄 카드는 같은 높이)이고, 블록 묶음을 본문 영역 안에서 세로 가운데에 둔다.
  차트만 영역 높이를 채운다. 그리기 함수는 `_Ctx.dry`면 도형을 만들지 않고 쓸 높이만 계산한다(크기 고르기용).
- 색: 테마 accent1~6·dk·lt 값(`theme`). 채움·배경 위 글자는 `text_color_on`: 흰색과 dk1·dk2 중 어두운 색 가운데
  WCAG 대비가 큰 쪽. `dark`(렌더러가 실제 배경에 그 함수를 적용해 흰색이 이김)면 배경 위 글자가 `FFFFFF`.
- 덱 모티프: 강조색(accent1) 번호 원(`ellipse`)을 agenda·icon_rows·steps·timeline·section에 같게 쓴다. 단계·타임라인은
  번호 원을 화살표 커넥터(`tailEnd type="triangle"`)로 잇는다(두 줄·두 열로 나누면 줄·열 안에서만 잇고 번호가 순서를
  보인다). 제목 밑 장식 줄·왼쪽 색 띠·이모지는 쓰지 않는다.
- 제목은 글 상자로 그린다(자리표시자는 모두 지운다). 제목 높이는 `text_fit.measure_height`로 재고 세 줄·슬라이드 높이
  30%를 넘지 않는다. 틀 있는 덱(`template_title`)은 패턴 슬라이드와 같은 틀 제목 모양을 쓴다(`draw` 설명).
"""
from __future__ import annotations

from dataclasses import dataclass, field
from math import ceil
from typing import Any, Callable, Iterable

from lxml import etree
from pptx.chart.data import CategoryChartData
from pptx.dml.color import RGBColor
from pptx.enum.chart import XL_CHART_TYPE, XL_LEGEND_POSITION
from pptx.enum.shapes import MSO_CONNECTOR, MSO_SHAPE
from pptx.enum.text import MSO_ANCHOR, MSO_AUTO_SIZE, PP_ALIGN
from pptx.util import Pt

from . import icons
from .pptx_geometry import luminance, resolve_font_pt, resolve_frame, theme_fonts
from .text_fit import _is_wide, measure_height

VISUALS = ("cover", "agenda", "section", "cards", "icon_rows", "steps", "timeline", "compare", "grid", "kpi",
           "table", "chart", "requirements", "text")
MARGIN = 457200
GAP = 274320
CIRCLE = 548640  # 본문 18pt일 때 번호 원 지름 1.52cm(본문 크기에 비례)
_CARD_ACCENTS = ("accent1", "accent3", "accent5")  # 아이콘 카드 원 색 순환
PAD = 182880  # 칸 안쪽 여백
MIN_CHARS = 9  # 칸 안쪽 한 줄에 본문 한글이 이만큼은 들어가야 한다
FLOW_MIN_CHARS = 8  # 단계·타임라인 칸(원 아래 글)
BODY_PT = 18
TITLE_43, TITLE_169 = 36, 40  # 덱 단위 제목 크기(4:3·16:9, 그 사이 폭은 비례)
TEXT_PT = 28  # text(핵심 메시지) 예외 크기
TEXT_WIDTH = 0.8  # text 줄바꿈 폭(본문 영역 폭 비율)
COVER_PT, SECTION_PT = 44, 40
# 스튜디오 제목(shrink_title): 덱의 모든 제목이 한 줄에 드는 가장 큰 크기 하나를 쓴다. 가장 작은 크기로도 안 드는 제목만 두 줄
STUDIO_TITLES = (32, 30, 28, 26, 24)
STUDIO_COVER, STUDIO_SECTION, STUDIO_STATEMENT = (44, 40, 36, 32), (40, 36, 32, 28), (36, 32, 28)
TITLE_TRACKING = 0.03  # 제목 자간을 글자 크기의 3%만큼 좁힌다
# 제목 폭은 서버 글꼴(나눔고딕)이 아니라 더 넓은 맑은 고딕 굵게로 어림한다(PowerPoint에서도 한 줄). 글꼴 파일에서 잰 글자 폭(em)
_HEAD_EM = {" ": 0.36, "m": 1.0, "w": 0.8, "M": 1.0, "W": 1.01, "%": 0.88,
            "&": 0.86, "@": 0.98, "+": 0.72, "=": 0.72, "~": 0.72, "<": 0.72, ">": 0.72}
# 삽화(디자인 3단계): 표지·장 구분은 글을 왼쪽 55% 폭에, 그림을 오른쪽 40% 폭에 둔다. 그 밖의 장은 옅은 전체 배경(불투명도 12%).
ILLUSTRATION_TEXT, ILLUSTRATION_SIDE = 0.55, 0.40
ILLUSTRATION_ALPHA = 12000  # a:alphaModFix amt(1/1000 %)
TABLE_MIN_CHARS = 3  # 표 열 최소 폭(본문 한글 글자 수)
TABLE_MIN_RATIO = 0.12  # 표 열 최소 폭(표 폭 비율)
_BALANCE_STEP = 200  # 열 폭 재배분 폭 단위(표 폭의 1/200)
_BALANCE_LINES = 12  # 열 폭 재배분이 찾는 칸 줄 수 상한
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
_TITLE_LINES = 3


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
    body: int = BODY_PT
    dry: bool = False  # 참이면 도형을 만들지 않고 높이만 계산한다
    rank: int = 0  # 배치 선호 순위(단계·타임라인: 0 한 줄 가로, 1 두 줄 가로, 2 한 열 세로, 3 두 열 세로)
    # 항목 등장(reveal): 블록이 항목 i를 그리는 동안 part=i. reveal이 정수면 part >= reveal인 도형은 다 그린 뒤 지운다
    # (넘침 자르기 `_clip`이 전체 도형 기준으로 위치를 정하므로, 보이는 도형의 위치가 전체를 그린 것과 같다).
    part: int | None = None
    reveal: int | None = None
    hidden: list = field(default_factory=list)

    # 본문 크기에 따라 정해지는 크기
    @property
    def item(self) -> int:
        return self.body + 2

    title_size: float | None = None  # 틀 제목 글자 크기(틀 있는 덱). 없으면 덱 단위 크기
    title_grow: bool = False  # 최소 크기로도 줄 상한을 넘는 제목은 상자를 키운다(스튜디오 shrink_title)
    # 스튜디오 모양(문서 작성 PPT는 끔): kpi 숫자 그림(막대·도넛, `pptx_figures`), 제목과 차이가 크지 않은 글자 크기 단계, 남색 글자
    figures: bool = False

    @property
    def title_pt(self) -> float:
        return self.title_size or deck_title_pt(self.w)

    @property
    def circle(self) -> int:
        return round(CIRCLE * self.item / (BODY_PT + 2))

    @property
    def kpi_pt(self) -> int:
        return (48 if self.figures else 60) + 3 * (self.body - BODY_PT)

    @property
    def label_pt(self) -> int:
        return 16 if self.figures else 14 + (self.body - BODY_PT) // 2

    def color(self, name: str) -> str:
        return (self.theme.get(name) or DEFAULT_THEME[name]).upper()

    def ink(self, fill: str) -> str:
        """채움 위 글자 색(`text_color_on`). 스튜디오는 검정 자리에 짙은 남색(dk2, 대비 4.5 이상)이나 흰색을 쓴다.
        흰색은 대비 3이면 된다(내장 테마에서 여기 걸리는 중간 밝기 채움은 깔때기처럼 크고 굵은 글자 자리다)."""
        ink = text_color_on(fill, self.theme)
        navy = self.color("dk2")
        if not self.figures or ink != self.color("dk1"):
            return ink
        return navy if contrast(navy, fill) >= 4.5 else "FFFFFF" if contrast("FFFFFF", fill) >= 3 else ink

    def bg_ink(self) -> str:
        """배경 위 글자 색. dark는 렌더러가 실제 배경에 `text_color_on`을 적용한 결과(흰색이 이김)다."""
        return "FFFFFF" if self.dark else self.ink(self.color("lt1"))

    def accent_on(self, fill: str) -> str:
        """채움 위 강조 글자: accent1의 대비가 3:1 이상이면 accent1, 아니면 일반 글자 색."""
        accent = self.color("accent1")
        return accent if contrast(accent, fill) >= 3 else self.ink(fill)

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


def contrast(a: str, b: str) -> float:
    """WCAG 대비(1~21)."""
    low, high = sorted((luminance(a), luminance(b)))
    return (high + 0.05) / (low + 0.05)


def text_color_on(fill: str, theme: dict[str, str]) -> str:
    """바탕(fill) 위 글자 색: 흰색(FFFFFF)과 어두운 글자색(테마 dk1·dk2 중 어두운 것) 중 WCAG 대비가 큰 쪽(같으면
    어두운 색). 내장 틀의 채움·배경 글자와 틀 레이아웃 표지·장 구분 글자가 모두 이 함수로 고른다."""
    dark = min(((theme.get(name) or DEFAULT_THEME[name]).upper() for name in ("dk1", "dk2")), key=luminance)
    return "FFFFFF" if contrast("FFFFFF", fill) > contrast(dark, fill) else dark


def _dry_run(ctx: _Ctx, fn: Callable[[], int]) -> int:
    saved, ctx.dry = ctx.dry, True
    try:
        return fn()
    finally:
        ctx.dry = saved


def _tag(ctx: _Ctx, shape: Any) -> Any:
    """지금 그리는 항목이 아직 보이지 않을 차례면 나중에 지울 도형으로 적는다."""
    if ctx.reveal is not None and ctx.part is not None and ctx.part >= ctx.reveal:
        ctx.hidden.append(shape)
    return shape


def _strip_style(shape: Any) -> None:
    """테마 도형 서식(그림자·선 등)을 쓰지 않고 채움·선을 직접 정한다."""
    style = shape._element.find(f"{{{_P}}}style")
    if style is not None:
        shape._element.remove(style)


def _set_run(run: Any, pt: float, color: str, *, bold: bool, major: bool, tracking: float = 0) -> None:
    rpr = run._r.get_or_add_rPr()
    if tracking:
        rpr.set("spc", str(-round(pt * 100 * tracking)))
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
           align: Any = PP_ALIGN.LEFT, anchor: Any = MSO_ANCHOR.TOP, wrap: bool = True, tracking: float = 0) -> None:
    frame.word_wrap = wrap
    frame.auto_size = MSO_AUTO_SIZE.NONE
    frame.vertical_anchor = anchor
    lines = (text or "").replace("\r\n", "\n").replace("\v", "\n").split("\n")
    for index, line in enumerate(lines):
        paragraph = frame.paragraphs[0] if index == 0 else frame.add_paragraph()
        paragraph.alignment = align
        run = paragraph.add_run()
        run.text = line
        _set_run(run, pt, color, bold=bold, major=major, tracking=tracking)


def _text(ctx: _Ctx, x: int, y: int, w: int, h: int, text: str, pt: float, color: str, **kw: Any) -> None:
    if ctx.dry:
        return
    box = _tag(ctx, ctx.slide.shapes.add_textbox(x, y, w, max(h, 1)))
    _write(box.text_frame, text, pt, color, **kw)


def _box(ctx: _Ctx, kind: Any, x: int, y: int, w: int, h: int, fill: str) -> Any:
    if ctx.dry:
        return None
    shape = _tag(ctx, ctx.slide.shapes.add_shape(kind, x, y, w, h))
    _strip_style(shape)
    shape.fill.solid()
    shape.fill.fore_color.rgb = RGBColor.from_string(fill)
    shape.line.fill.background()
    if kind == MSO_SHAPE.ROUNDED_RECTANGLE:
        shape.adjustments[0] = 0.06
    return shape


def _circle(ctx: _Ctx, x: int, y: int, number: str, diameter: int | None = None, pt: float | None = None) -> None:
    """덱 모티프: 강조색 번호 원."""
    fill = ctx.color("accent1")
    diameter = diameter or ctx.circle
    shape = _box(ctx, MSO_SHAPE.OVAL, x, y, diameter, diameter, fill)
    if shape is None:
        return
    frame = shape.text_frame
    frame.margin_left = frame.margin_right = frame.margin_top = frame.margin_bottom = 0
    _write(frame, number, pt or ctx.item, ctx.ink(fill), bold=True, major=True, align=PP_ALIGN.CENTER,
           anchor=MSO_ANCHOR.MIDDLE)


def _icon_png(ctx: _Ctx, name: str | None, fill: str) -> bytes | None:
    """원(fill) 위에 얹을 아이콘 그림. 이름이 없거나 그림을 못 얻으면 None(호출부가 번호 원으로 대신한다)."""
    if not name:
        return None
    try:
        return icons.icon_png(name, "FFFFFF")
    except Exception:  # noqa: BLE001 - 아이콘 실패가 슬라이드 그리기를 막지 않는다
        return None


def icon_fill(fill: str) -> str:
    """흰 아이콘이 읽히도록 원 채움을 흰색 대비 3.0 이상이 될 때까지 검정 쪽으로 조금씩 어둡게 한다."""
    color = fill.upper()
    for step in range(1, 101):
        if contrast("FFFFFF", color) >= 3.0:
            break
        mix = step / 100
        color = "".join(f"{round(int(fill[i:i + 2], 16) * (1 - mix)):02X}" for i in (0, 2, 4))
    return color


def _has_icon(ctx: _Ctx, item: dict) -> bool:
    return _icon_png(ctx, item.get("icon"), ctx.color("accent1")) is not None


def _icon_size(ctx: _Ctx) -> int:
    """아이콘 원 지름: 번호 원의 1.4배(올림 오차가 영역을 넘지 않게 내림)."""
    return ctx.circle * 14 // 10


def _icon_disc(ctx: _Ctx, x: int, y: int, d: int, name: str | None, fill: str) -> bool:
    """채운 원 위에 흰(대비색) 아이콘 그림(원 지름의 55%). 그렸으면 True, 이름이 없거나 그림이 없으면 아무것도 그리지 않고 False."""
    png = _icon_png(ctx, name, fill)
    if png is None:
        return False
    if ctx.dry:
        return True
    import io
    _box(ctx, MSO_SHAPE.OVAL, x, y, d, d, icon_fill(fill))
    side = d * 55 // 100
    off = (d - side) // 2
    _tag(ctx, ctx.slide.shapes.add_picture(io.BytesIO(png), x + off, y + off, side, side))
    return True


def _badge(ctx: _Ctx, x: int, y: int, d: int, number: str) -> None:
    """아이콘 원 오른쪽 위 작은 번호 원(원 지름의 40%). 아이콘 원과 구분되게 바탕색 채움에 강조색 테두리."""
    bd = d * 40 // 100
    fill = ctx.color("lt1")
    shape = _box(ctx, MSO_SHAPE.OVAL, x + d - bd * 2 // 3, y - bd // 3, bd, bd, fill)
    if shape is None:
        return
    shape.line.color.rgb = RGBColor.from_string(ctx.color("accent1"))
    shape.line.width = Pt(1.25)
    frame = shape.text_frame
    frame.margin_left = frame.margin_right = frame.margin_top = frame.margin_bottom = 0
    _write(frame, number, max(8.0, bd / _EMU_PT * 0.55), ctx.accent_on(fill), bold=True, major=True,
           align=PP_ALIGN.CENTER, anchor=MSO_ANCHOR.MIDDLE)


def _marker(ctx: _Ctx, x: int, y: int, d: int, item: dict, number: str, *, badge: bool) -> None:
    """항목 표식: 아이콘이 있으면 아이콘 원(badge면 번호 작은 원 더함), 없으면 번호 원."""
    if _icon_disc(ctx, x, y, d, item.get("icon"), ctx.color("accent1")):
        if badge:
            _badge(ctx, x, y, d, number)
    else:
        _circle(ctx, x, y, number, d)


def _arrow(ctx: _Ctx, x1: int, y1: int, x2: int, y2: int) -> None:
    if ctx.dry:
        return
    connector = _tag(ctx, ctx.slide.shapes.add_connector(MSO_CONNECTOR.STRAIGHT, x1, y1, x2, y2))
    _strip_style(connector)
    connector.line.color.rgb = RGBColor.from_string(ctx.color("accent1"))
    connector.line.width = Pt(2)
    etree.SubElement(connector.line._get_or_add_ln(), f"{{{_A}}}tailEnd", type="triangle")


def _headline_em(text: str) -> float:
    """제목 한 줄 폭(글자 크기의 배수): 맑은 고딕 굵게 글자 폭에서 자간을 뺀 값."""
    return sum(_HEAD_EM.get(ch) or (1.0 if _is_wide(ch) or ord(ch) > 0x2000 else 0.8 if ch.isupper() else 0.63)
               for ch in text) - TITLE_TRACKING * len(text)


def _headline_lines(text: str, pt: float, width: int) -> int:
    """글 상자 폭 width에서 제목이 몇 줄인가(낱말 단위 줄바꿈)."""
    limit = (width - 2 * _INSET_LR) / _EMU_PT / pt
    lines = 0
    for paragraph in (text or " ").replace("\r\n", "\n").replace("\v", "\n").split("\n"):
        current = ""
        lines += 1
        for word in paragraph.split():
            joined = f"{current} {word}".strip()
            if current and _headline_em(joined) > limit:
                lines += 1
                joined = word
            lines += int(_headline_em(joined) / limit) if joined == word else 0  # 폭보다 긴 낱말은 글자 단위로 넘어간다
            current = joined
    return lines


def studio_title_pt(headlines: Iterable[str], width: int) -> int:
    """덱 전체가 함께 쓰는 제목 크기(슬라이드 폭 width): 한 줄로 쓸 수 있는 제목이 모두 한 줄에 드는 가장 큰 크기."""
    box = width - 2 * MARGIN
    single = [text for text in headlines if _headline_lines(text, STUDIO_TITLES[-1], box) == 1]
    return next((pt for pt in STUDIO_TITLES if all(_headline_lines(text, pt, box) == 1 for text in single)), STUDIO_TITLES[-1])


def one_line_chars(text: str, width: int) -> int | None:
    """가장 작은 덱 제목 크기로도 한 줄에 들지 않는 제목이면 한 줄에 드는 글자 수(여유 10%), 들면 None."""
    box = width - 2 * MARGIN
    if _headline_lines(text, STUDIO_TITLES[-1], box) == 1:
        return None
    limit = (box - 2 * _INSET_LR) / _EMU_PT / STUDIO_TITLES[-1]
    return int(len(text) * limit / max(_headline_em(text), limit) * 0.9)


def _balanced_width(text: str, pt: float, width: int) -> int:
    """줄 수를 늘리지 않는 가장 좁은 상자 폭(여유 4%). 마지막 줄에 낱말 하나만 남지 않게 한다. 한 줄이면 그대로."""
    lines = _headline_lines(text, pt, width)
    if lines == 1:
        return width
    low, high = width // 3, width
    while high - low > 12700:
        middle = (low + high) // 2
        low, high = (low, middle) if _headline_lines(text, pt, middle) <= lines else (middle, high)
    return min(width, high * 104 // 100)


def _headline_height(ctx: _Ctx, text: str, pt: float, width: int) -> int:
    lines = _headline_lines(text, pt, width)
    height = round(lines * pt * 1.32 * _EMU_PT) + 2 * _INSET_TB
    return height if lines == 1 else max(height, ctx.measure(text, pt, width, major=True))


def _headline_fit(ctx: _Ctx, text: str, sizes: tuple[int, ...], width: int, limit: int) -> tuple[float, int, int]:
    """표지·장 구분·핵심 메시지 제목의 (크기, 상자 폭, 높이). 한 줄에 드는 가장 큰 크기, 없으면 가운데 크기부터 높이
    limit 안에 들 때까지 줄여 고르게 나눈 여러 줄."""
    for pt in sizes:
        if _headline_lines(text, pt, width) == 1:
            return pt, width, _headline_height(ctx, text, pt, width)
    pt = sizes[len(sizes) // 2]
    while pt > TITLE_MIN_PT and _headline_height(ctx, text, pt, _balanced_width(text, pt, width)) > limit:
        pt -= 2
    box = _balanced_width(text, pt, width)
    return pt, box, min(_headline_height(ctx, text, pt, box), limit)


def _title_width(ctx: _Ctx, text: str) -> int:
    width = ctx.w - 2 * MARGIN
    return _balanced_width(text, ctx.title_pt, width) if ctx.title_grow else width


def _title_height(ctx: _Ctx, text: str) -> int:
    if ctx.title_grow:  # 글이 상자 밖으로 넘쳐 본문과 겹치지 않게 상자를 키운다(본문 영역은 그만큼 줄고, 안 들어가면 넘침 보고)
        return min(_headline_height(ctx, text, ctx.title_pt, _title_width(ctx, text)), int(ctx.h * 0.5))
    width = ctx.w - 2 * MARGIN
    need = ctx.measure(text, ctx.title_pt, width, major=True)
    cap = round(ctx.title_pt * 1.32 * _TITLE_LINES * _EMU_PT) + 2 * _INSET_TB
    return min(need, cap, int(ctx.h * 0.3))


TITLE_MIN_PT = 20  # 긴 헤드라인을 줄일 수 있는 가장 작은 제목 크기


def _fit_title_pt(ctx: _Ctx, text: str, deck_pt: float) -> float:
    """스튜디오 제목 크기: 한 줄에 들면 덱이 함께 쓰는 크기(deck_pt), 아니면 가장 작은 덱 제목 크기. 그래도 줄 상한(_TITLE_LINES)을
    넘는 긴 헤드라인은 상자 밖으로 넘쳐 아래 카드와 겹치지 않게 2pt씩 더 줄인다."""
    width = ctx.w - 2 * MARGIN
    if _headline_lines(text, deck_pt, width) == 1:
        return deck_pt
    pt = float(STUDIO_TITLES[-1])
    while pt > TITLE_MIN_PT:
        cap = round(pt * 1.32 * _TITLE_LINES * _EMU_PT) + 2 * _INSET_TB
        if ctx.measure(text, pt, width, major=True) <= min(cap, int(ctx.h * 0.3)):
            break
        pt -= 2
    return max(pt, TITLE_MIN_PT)


def is_statement(spec: dict) -> bool:
    """항목 없는 핵심 메시지 장(제목만 따로 정한 크기로 크게 그린다)."""
    return spec.get("visual") == "text" and not any(_label(item) for item in _items(spec))


def _statement(ctx: _Ctx, headline: str) -> None:
    """항목 없는 핵심 메시지 장: 헤드라인을 메시지로 삼아 세로·가로 가운데에 크게 둔다."""
    width = round((ctx.w - 2 * MARGIN) * TEXT_WIDTH)
    if ctx.title_grow:
        pt, width, height = _headline_fit(ctx, headline, STUDIO_STATEMENT, width, ctx.h - 2 * MARGIN)
        _text(ctx, (ctx.w - width) // 2, (ctx.h - height) // 2, width, height, headline, pt, ctx.bg_ink(),
              bold=True, major=True, align=PP_ALIGN.CENTER, tracking=TITLE_TRACKING)
        return
    pt = float(ctx.title_pt)
    while pt > TITLE_MIN_PT and ctx.measure(headline, pt, width, major=True) > ctx.h - 2 * MARGIN:
        pt -= 2
    height = min(ctx.measure(headline, pt, width, major=True), ctx.h - 2 * MARGIN)
    _text(ctx, (ctx.w - width) // 2, (ctx.h - height) // 2, width, height, headline, pt, ctx.bg_ink(),
          bold=True, major=True, align=PP_ALIGN.CENTER)


def deck_title_pt(width: int) -> int:
    """덱 단위 제목 크기: 4:3(9,144,000) 36pt, 16:9(12,192,000) 40pt, 그 사이는 폭에 비례(범위 밖은 끝값)."""
    ratio = (width - 9144000) / (12192000 - 9144000)
    return round(TITLE_43 + (TITLE_169 - TITLE_43) * min(max(ratio, 0.0), 1.0))


def _min_inner(chars: int, pt: float) -> int:
    return round(chars * pt * _EMU_PT)


def _columns(n: int, width: int, min_cell: int) -> int:
    """칸 폭이 min_cell 이상이 되는 가장 많은 열 수. 마지막 줄이 비지 않는 열 수(n 또는 n의 약수)만 고른다
    (3개는 3열 또는 1열, 4개는 4열·2×2·1열). 어느 것도 안 되면 1열."""
    n = max(n, 1)
    for c in range(n, 0, -1):
        if n % c == 0 and (width - (c - 1) * GAP) // c >= min_cell:
            return c
    return 1


def _card_columns(ctx: _Ctx, n: int, width: int) -> int:
    """카드 열 수(`_columns`). 스튜디오(`ctx.figures`)는 다섯·일곱 개가 한 열로 쌓여 넘치지 않게 두 줄로 나눈다(3+2, 4+3)."""
    min_cell = _min_inner(MIN_CHARS, ctx.body) + 2 * PAD
    cols = _columns(n, width, min_cell)
    if ctx.figures and cols == 1 and n > 4:
        return next((c for c in range(ceil(n / 2), 1, -1) if (width - (c - 1) * GAP) // c >= min_cell), 1)
    return cols


def _card_x(index: int, n: int, cols: int, x: int, cell: int) -> int:
    """index번째 카드의 왼쪽 자리. 다 차지 않은 마지막 줄은 가운데에 둔다(열 수가 n의 약수면 그런 줄이 없다)."""
    missing = cols - n % cols if n % cols and index >= n - n % cols else 0
    return x + (index % cols) * (cell + GAP) + missing * (cell + GAP) // 2


def _items(spec: dict, icons_on: bool = False) -> list[dict]:
    """항목 목록. 아이콘은 icon_rows·cards·steps만 쓰므로 icons_on일 때만 `icon`을 남긴다."""
    out = []
    for item in spec.get("items") or []:
        if not isinstance(item, dict):
            item = {"text": item}
        out.append({"title": str(item.get("title") or "").strip(), "text": str(item.get("text") or "").strip(),
                    "value": str(item.get("value") or "").strip(), "icon": icons.normalize(item.get("icon")) if icons_on else None})
    return out


def _label(item: dict) -> str:
    return item["title"] or item["text"]


def _stack_need(ctx: _Ctx, item: dict, width: int) -> int:
    """항목 제목(본문+2pt, 굵게) 위 설명(본문) 높이. 제목만 있으면 제목, 설명만 있으면 설명."""
    height = 0
    if item["title"]:
        height += ctx.measure(item["title"], ctx.item, width, major=True)
    if item["text"] or not item["title"]:
        height += ctx.measure(item["text"], ctx.body, width)
    return height


def _stack(ctx: _Ctx, x: int, y: int, width: int, item: dict, *, title_color: str, text_color: str) -> None:
    if item["title"]:
        title_h = ctx.measure(item["title"], ctx.item, width, major=True)
        _text(ctx, x, y, width, title_h, item["title"], ctx.item, title_color, bold=True, major=True)
        y += title_h
    if item["text"]:
        _text(ctx, x, y, width, ctx.measure(item["text"], ctx.body, width), item["text"], ctx.body, text_color)


def _first_line_offset(ctx: _Ctx, width: int, d: int | None = None) -> int:
    """번호 원 오른쪽 글의 첫 줄 가운데를 원 가운데에 맞추는 내림 폭."""
    return max(0, ((d or ctx.circle) - ctx.measure("가", ctx.item, width, major=True)) // 2)


# ---------------------------------------------------------------- 표지·장 구분(슬라이드 전체)

def _paint_background(ctx: _Ctx, fill: str) -> None:
    """슬라이드 배경(p:bg 단색)을 칠한다. 전체 크기 상자와 달리 마스터 도형(로고 등)이 그 위에 그대로 보인다."""
    if ctx.dry:
        return
    background = ctx.slide.background.fill
    background.solid()
    background.fore_color.rgb = RGBColor.from_string(fill)


def _side_picture(ctx: _Ctx, png: bytes) -> None:
    """표지·장 구분 삽화: 오른쪽 `ILLUSTRATION_SIDE` 폭, 슬라이드 높이 전체에 비율을 지켜 채운다(넘치면 자른다)."""
    if ctx.dry:
        return
    width = int(ctx.w * ILLUSTRATION_SIDE)
    _cropped_picture(ctx.slide, png, ctx.w - width, 0, width, ctx.h)


def _text_width(ctx: _Ctx, spec: dict, x: int) -> int:
    """표지·장 구분 글 폭. 삽화가 있으면 왼쪽 `ILLUSTRATION_TEXT` 폭까지만 쓴다(넘침도 이 폭으로 잰다)."""
    if isinstance(spec.get("illustration"), bytes) or spec.get("stage"):
        return MARGIN + int(ctx.w * ILLUSTRATION_TEXT) - x
    return ctx.w - MARGIN - x


def _side_title_pt(ctx: _Ctx, spec: dict, text: str, pt: float, width: int) -> float:
    """삽화가 있는 표지·장 구분 제목 크기: 좁아진 글 폭에서 슬라이드 높이 40% 안에 들 때까지 2pt씩 줄인다(TITLE_MIN_PT까지)."""
    if not isinstance(spec.get("illustration"), bytes):
        return pt
    while pt > TITLE_MIN_PT and ctx.measure(text, pt, width, major=True) > int(ctx.h * 0.4):
        pt -= 2
    return max(pt, TITLE_MIN_PT)


def _stage_motif(ctx: _Ctx, headline: str) -> None:
    """동영상 표지·장 구분(내부 키 `stage`): 삽화가 없으면 오른쪽에 겹친 강조색 원과 제목에 맞는 아이콘을 둔다."""
    big, small = int(ctx.h * 0.9), int(ctx.h * 0.52)
    x, middle = int(ctx.w * 0.8), ctx.h // 2
    _box(ctx, MSO_SHAPE.OVAL, x - big // 2, middle - big // 2, big, big, _mixed(ctx.color("accent1"), ctx.color("dk2"), 0.35))
    fill = ctx.color("accent1")
    if not _icon_disc(ctx, x - small // 2, middle - small // 2, small, icons.pick(None, headline) or "presentation", fill):
        _box(ctx, MSO_SHAPE.OVAL, x - small // 2, middle - small // 2, small, small, fill)


def _mixed(color: str, base: str, share: float) -> str:
    """base 위에 color를 share만큼 섞은 색."""
    return "".join(f"{round(int(color[i:i + 2], 16) * share + int(base[i:i + 2], 16) * (1 - share)):02X}" for i in (0, 2, 4))


def _cover(ctx: _Ctx, spec: dict) -> None:
    """dk2 슬라이드 배경 + 흰 큰 제목 + 작성 주체·날짜. 삽화가 있으면 오른쪽에 둔다."""
    fill = ctx.color("dk2")
    _paint_background(ctx, fill)
    if isinstance(spec.get("illustration"), bytes):
        _side_picture(ctx, spec["illustration"])
    elif spec.get("stage"):
        _stage_motif(ctx, str(spec.get("headline") or ""))
    ink = ctx.ink(fill)
    width = _text_width(ctx, spec, MARGIN)
    headline = str(spec.get("headline") or "")
    if ctx.title_grow:
        pt, box, title_h = _headline_fit(ctx, headline, STUDIO_COVER, width, int(ctx.h * 0.4))
        top = max(MARGIN, int(ctx.h * 0.45) - title_h // 2)
    else:
        pt, box = _side_title_pt(ctx, spec, headline, COVER_PT, width), width
        title_h = min(ctx.measure(headline, pt, width, major=True), int(ctx.h * 0.4))
        top = max(MARGIN, int(ctx.h * 0.36) - title_h // 2)
    _text(ctx, MARGIN, top, box, title_h, headline, pt, ink, bold=True, major=True,
          tracking=TITLE_TRACKING if ctx.title_grow else 0)
    items = _items(spec)
    subtitle = items[0]["text"] or items[0]["title"] if items else ""
    if subtitle:
        sub_h = min(ctx.measure(subtitle, ctx.item, width), ctx.h - MARGIN - (top + title_h + GAP))
        _text(ctx, MARGIN, top + title_h + GAP, width, sub_h, subtitle, ctx.item, ink)


def _section(ctx: _Ctx, spec: dict) -> None:
    """dk2 슬라이드 배경 + 강조색 번호 원(장 번호) + 흰 장 제목. 삽화가 있으면 오른쪽에 둔다."""
    fill = ctx.color("dk2")
    _paint_background(ctx, fill)
    if isinstance(spec.get("illustration"), bytes):
        _side_picture(ctx, spec["illustration"])
    ink = ctx.ink(fill)
    diameter = 2 * CIRCLE
    if spec.get("stage") and not isinstance(spec.get("illustration"), bytes):
        _stage_motif(ctx, str(spec.get("headline") or ""))
    number = str(spec.get("number") or "").strip()
    x = MARGIN
    if number:
        _circle(ctx, MARGIN, (ctx.h - diameter) // 2, number, diameter, SECTION_PT)
        x = MARGIN + diameter + GAP
    width = _text_width(ctx, spec, x)
    headline = str(spec.get("headline") or "")
    if ctx.title_grow:
        pt, box, title_h = _headline_fit(ctx, headline, STUDIO_SECTION, width, int(ctx.h * 0.4))
    else:
        pt, box = _side_title_pt(ctx, spec, headline, SECTION_PT, width), width
        title_h = min(ctx.measure(headline, pt, width, major=True), int(ctx.h * 0.4))
    items = _items(spec)
    sub = items[0]["text"] or items[0]["title"] if items else ""
    sub_h = ctx.measure(sub, ctx.item, width) if sub else 0
    top = max(MARGIN, (ctx.h - title_h - (sub_h + GAP if sub else 0)) // 2)
    _text(ctx, x, top, box, title_h, headline, pt, ink, bold=True, major=True,
          tracking=TITLE_TRACKING if ctx.title_grow else 0)
    if sub:
        _text(ctx, x, top + title_h + GAP, width, min(sub_h, ctx.h - MARGIN - top - title_h - GAP), sub,
              ctx.item, ink)


# ---------------------------------------------------------------- 본문 블록(제목 아래, 쓴 높이를 돌려준다)

def _agenda(ctx: _Ctx, spec: dict, x: int, y: int, w: int, h: int) -> int:
    """번호 원 + 항목. 5개부터 두 열(열 순서로 읽음)."""
    items = _items(spec)
    n = len(items)
    cols = 1 if n <= 4 else 2
    per = ceil(n / cols) if n else 1
    cw = (w - (cols - 1) * GAP) // cols
    d = ctx.circle
    tw = cw - d - GAP
    rh = max([d] + [ctx.measure(_label(item), ctx.body, tw) for item in items])
    for index, item in enumerate(items):
        col, row = divmod(index, per)
        cx, cy = x + col * (cw + GAP), y + row * (rh + GAP)
        ctx.part = index
        _circle(ctx, cx, cy + (rh - d) // 2, str(index + 1))
        _text(ctx, cx + d + GAP, cy, tw, rh, _label(item), ctx.body, ctx.bg_ink(), anchor=MSO_ANCHOR.MIDDLE)
    ctx.part = None
    return per * rh + (per - 1) * GAP


def _card_need(ctx: _Ctx, items: list[dict], width: int, *, icon_h: int = 0) -> int:
    """가장 긴 항목의 제목·설명 높이 + 안쪽 여백(+ 아이콘 원 자리)."""
    return max((_stack_need(ctx, item, width - 2 * PAD) for item in items), default=0) + 2 * PAD + icon_h


def _cards(ctx: _Ctx, spec: dict, x: int, y: int, w: int, h: int, *, cols: int | None = None,
           icons: bool = False) -> int:
    items = _items(spec, icons)
    n = max(len(items), 1)
    fixed = cols
    cols = cols or _card_columns(ctx, n, w)
    if cols == 1 and n > 1:  # 세로 한 열은 마지막 수단: 글자를 18pt까지 줄여 여러 열이 되는 크기를 먼저 고른다
        ctx.rank = max(ctx.rank, 1)
    rows = ceil(n / cols)
    cw = (w - (cols - 1) * GAP) // cols
    d = _icon_size(ctx)
    lead = d + GAP // 2 if any(_has_icon(ctx, item) for item in items) else 0  # 아이콘이 있는 장은 모든 카드 글을 같은 높이에서 시작
    ch = _card_need(ctx, items, cw, icon_h=lead)
    fill = ctx.surface
    for index, item in enumerate(items):
        cx, cy = x + (index % cols) * (cw + GAP) if fixed else _card_x(index, n, cols, x, cw), y + (index // cols) * (ch + GAP)
        ctx.part = index
        _box(ctx, MSO_SHAPE.ROUNDED_RECTANGLE, cx, cy, cw, ch, fill)
        if lead and not _icon_disc(ctx, cx + PAD, cy + PAD, d, item.get("icon"), ctx.color(_CARD_ACCENTS[index % 3])):
            _circle(ctx, cx + PAD, cy + PAD, str(index + 1), d)  # 아이콘이 섞인 장에서 빈자리를 남기지 않는다
        _stack(ctx, cx + PAD, cy + PAD + lead, cw - 2 * PAD, item, title_color=ctx.accent_on(fill),
               text_color=ctx.ink(fill))
    ctx.part = None
    return rows * ch + (rows - 1) * GAP


def _cards_icons(ctx: _Ctx, spec: dict, x: int, y: int, w: int, h: int) -> int:
    return _cards(ctx, spec, x, y, w, h, icons=True)


def _grid4(ctx: _Ctx, spec: dict, x: int, y: int, w: int, h: int) -> int:
    return _cards(ctx, spec, x, y, w, h, cols=2)


def _circle_rows(ctx: _Ctx, items: list[dict], x: int, y: int, w: int, h: int, *, cols: int, arrows: bool,
                 start: int = 1, grow: bool = False) -> int:
    """번호 원 + 오른쪽 제목·설명 줄. cols열(열 순서), arrows면 같은 열 안 원을 아래로 잇는다.
    아이콘 항목은 아이콘 원으로 바꾼다(grow면 원을 키우고 번호는 없앤다, 아니면 번호 작은 원을 더한다)."""
    n = max(len(items), 1)
    per = ceil(n / cols)
    colw = (w - (cols - 1) * GAP) // cols
    d = _icon_size(ctx) if grow and any(_has_icon(ctx, item) for item in items) else ctx.circle
    tw = colw - d - GAP
    offset = _first_line_offset(ctx, tw, d)
    rh = max([d] + [offset + _stack_need(ctx, item, tw) for item in items])
    ink = ctx.bg_ink()
    for index, item in enumerate(items):
        col, row = divmod(index, per)
        cx, ry = x + col * (colw + GAP), y + row * (rh + GAP)
        ctx.part = index
        _marker(ctx, cx, ry, d, item, str(start + index), badge=not grow)
        if arrows and row:
            _arrow(ctx, cx + d // 2, ry - GAP - rh + d, cx + d // 2, ry)
        _stack(ctx, cx + d + GAP, ry + offset, tw, item, title_color=ink, text_color=ink)
    ctx.part = None
    return per * rh + (per - 1) * GAP


def _icon_columns(ctx: _Ctx, items: list[dict], x: int, y: int, w: int, h: int) -> int:
    """이름표만 있는 2~4개(견본 2번): 가로 한 줄 칸마다 큰 채운 원(흰 아이콘, 아이콘이 없으면 번호) + 원 아래 가운데
    이름표. 원 지름은 칸 폭의 60%·목록 아이콘 원의 2.5배·영역 높이 가운데 작은 값(목록 아이콘 원보다 작아지지 않는다:
    그때는 영역을 넘는 높이를 돌려줘 호출부가 세로 목록을 쓴다). 칸 폭이 목록 아이콘 원보다 좁으면 호출부가 쓰지 않는다."""
    n = len(items)
    colw = (w - (n - 1) * GAP) // n
    small = _icon_size(ctx)
    label_h = max(ctx.measure(item["title"], ctx.item, colw, major=True) for item in items)
    d = max(min(colw * 6 // 10, small * 25 // 10, h - GAP // 2 - label_h), small)
    ink = ctx.bg_ink()
    for index, item in enumerate(items):
        cx = x + index * (colw + GAP)
        dx = cx + (colw - d) // 2
        ctx.part = index
        if not _icon_disc(ctx, dx, y, d, item.get("icon"), ctx.color(_CARD_ACCENTS[index % 3])):
            _circle(ctx, dx, y, str(index + 1), d, d * 4 // 10 / _EMU_PT)
        _text(ctx, cx, y + d + GAP // 2, colw, label_h, item["title"], ctx.item, ink, bold=True, major=True,
              align=PP_ALIGN.CENTER)
    ctx.part = None
    return d + GAP // 2 + label_h


def _icon_rows(ctx: _Ctx, spec: dict, x: int, y: int, w: int, h: int) -> int:
    """번호 원 + 제목·설명 줄 3~4개. 스튜디오(figures)에서 설명 없이 이름표만 있는 2~4개는 가로 큰 원 칸
    (`_icon_columns`)으로 그리고, 영역에 안 들어가면 세로 목록으로 돌아간다. 문서 작성 PPT(figures 꺼짐)는 늘 세로 목록."""
    items = _items(spec, True)
    if ctx.figures and 2 <= len(items) <= 4 and all(item["title"] and not item["text"] for item in items):
        colw = (w - (len(items) - 1) * GAP) // len(items)
        if colw >= _icon_size(ctx) and _dry_run(ctx, lambda: _icon_columns(ctx, items, x, y, w, h)) <= h:
            return _icon_columns(ctx, items, x, y, w, h)
    return _circle_rows(ctx, items, x, y, w, h, cols=1, arrows=False, grow=True)


def _flow_rows(ctx: _Ctx, items: list[dict], x: int, y: int, w: int, *, rows: int, label_above: bool) -> int:
    """가로 흐름: rows줄에 나눠 번호 원을 같은 줄 안에서 화살표로 잇고, 원 아래(타임라인은 시기를 원 위)에 글."""
    n = max(len(items), 1)
    per = ceil(n / rows)
    cw = (w - (per - 1) * GAP) // per
    d = ctx.circle
    ink = ctx.bg_ink()
    label_color = ctx.accent_on(ctx.color("lt1")) if not ctx.dark else ink
    label_h = max((ctx.measure(item["title"], ctx.item, cw, major=True) for item in items if item["title"]),
                  default=0) if label_above else 0
    if label_above:
        text_h = max((ctx.measure(item["text"], ctx.body, cw) for item in items if item["text"]), default=0)
    else:
        text_h = max((_stack_need(ctx, item, cw) for item in items), default=0)
    band = (label_h + GAP if label_h else 0) + d + GAP + text_h
    for index, item in enumerate(items):
        row, col = divmod(index, per)
        cx, top = x + col * (cw + GAP), y + row * (band + GAP)
        circle_y = top + (label_h + GAP if label_h else 0)
        ctx.part = index
        _marker(ctx, cx, circle_y, d, item, str(index + 1), badge=True)
        if col:
            _arrow(ctx, cx - GAP - cw + d, circle_y + d // 2, cx, circle_y + d // 2)
        body_y = circle_y + d + GAP
        if label_above:
            if item["title"]:
                _text(ctx, cx, top, cw, label_h, item["title"], ctx.item, label_color, bold=True, major=True)
            if item["text"]:
                _text(ctx, cx, body_y, cw, text_h, item["text"], ctx.body, ink)
        else:
            _stack(ctx, cx, body_y, cw, item, title_color=ink, text_color=ink)
    ctx.part = None
    rows_used = ceil(n / per)
    return rows_used * band + (rows_used - 1) * GAP


def _flow(ctx: _Ctx, spec: dict, x: int, y: int, w: int, h: int, *, label_above: bool, icons: bool = False) -> int:
    """단계·타임라인. 배치 후보를 차례로 보고 본문 영역에 들어가는 첫 배치를 쓴다(없으면 가장 낮은 배치):
    한 줄 가로 → 두 줄 가로(원 아래 칸이 본문 `FLOW_MIN_CHARS`자 이상일 때만) → 한 열 세로 → 두 열 세로."""
    items = _items(spec, icons)
    n = max(len(items), 1)
    min_cell = _min_inner(FLOW_MIN_CHARS, ctx.body) + 2 * _INSET_LR
    candidates: list[tuple[int, Callable[[], int]]] = []
    for rank, rows in ((0, 1), (1, 2)):
        per = ceil(n / rows)
        if rows <= n and (w - (per - 1) * GAP) // per >= min_cell:
            candidates.append((rank, lambda rows=rows: _flow_rows(ctx, items, x, y, w, rows=rows,
                                                                  label_above=label_above)))
    for rank, cols in ((2, 1), (3, 2)):
        candidates.append((rank, lambda cols=cols: _circle_rows(ctx, items, x, y, w, h, cols=cols, arrows=True)))
    heights = [_dry_run(ctx, fn) for _, fn in candidates]
    fitting = [i for i, height in enumerate(heights) if height <= h]
    chosen = fitting[0] if fitting else min(range(len(heights)), key=lambda i: heights[i])
    ctx.rank = candidates[chosen][0]
    return candidates[chosen][1]()


def _steps(ctx: _Ctx, spec: dict, x: int, y: int, w: int, h: int) -> int:
    return _flow(ctx, spec, x, y, w, h, label_above=False, icons=True)


def _timeline(ctx: _Ctx, spec: dict, x: int, y: int, w: int, h: int) -> int:
    return _flow(ctx, spec, x, y, w, h, label_above=True)


def _compare(ctx: _Ctx, spec: dict, x: int, y: int, w: int, h: int) -> int:
    """두 칸: 칸마다 강조색 머리(항목 제목) + 설명. 칸 높이는 긴 쪽 내용."""
    items = _items(spec)[:2]
    n = max(len(items), 1)
    colw = (w - (n - 1) * GAP) // n
    inner = colw - 2 * PAD
    head_fill, body_fill = ctx.color("accent1"), ctx.surface
    head_h = max((ctx.measure(item["title"], ctx.item, inner, major=True) for item in items if item["title"]),
                 default=0)
    body_h = max((ctx.measure(item["text"] if head_h else _label(item), ctx.body, inner) for item in items),
                 default=0)
    head_band = head_h + 2 * PAD if head_h else 0
    ch = head_band + body_h + 2 * PAD
    for index, item in enumerate(items):
        cx = x + index * (colw + GAP)
        ctx.part = index
        _box(ctx, MSO_SHAPE.ROUNDED_RECTANGLE, cx, y, colw, ch, body_fill)
        if head_h:
            _box(ctx, MSO_SHAPE.RECTANGLE, cx, y, colw, head_band, head_fill)
            _text(ctx, cx + PAD, y + PAD, inner, head_h, item["title"], ctx.item, ctx.ink(head_fill),
                  bold=True, major=True)
        text = item["text"] if head_h else _label(item)
        _text(ctx, cx + PAD, y + head_band + PAD, inner, body_h, text, ctx.body, ctx.ink(body_fill))
    ctx.part = None
    return ch


def _kpi_value_pt(ctx: _Ctx, items: list[dict], inner: int) -> int:
    """숫자 카드 값 크기. 「340가구」가 꺾이지 않게 모든 값이 한 줄에 드는 크기로 함께 줄인다.
    가장 작은 크기(항목 제목 크기)로도 안 드는 긴 값은 빼고 나머지에 맞춘다. 문서 작성 PPT는 기본 크기로
    넘칠 때만 줄인다(`_kpi_cards`)."""
    return _one_line_value_pt(ctx, items, inner) if ctx.figures else ctx.kpi_pt


def _one_line_value_pt(ctx: _Ctx, items: list[dict], inner: int) -> int:
    from .pptx_figures import _one_line, _value_w
    sizes = range(ctx.kpi_pt, int(ctx.item) - 1, -2)
    fits = [next((pt for pt in sizes if _one_line(ctx, item["value"], pt, inner) and _value_w(item["value"], pt) <= inner), ctx.kpi_pt)
            for item in items if item["value"]]
    return min(fits, default=ctx.kpi_pt)


def _kpi_heights(ctx: _Ctx, item: dict, inner: int, value_pt: int) -> tuple[int, int, int]:
    """값·라벨·설명 높이."""
    value_h = ctx.measure(item["value"], value_pt, inner, major=True) if item["value"] else 0
    label = item["title"] if item["value"] else ""
    text = item["text"] if item["value"] else _label(item)
    return (value_h, ctx.measure(label, ctx.label_pt, inner) if label else 0,
            ctx.measure(text, ctx.body, inner) if text else 0)


def _kpi(ctx: _Ctx, spec: dict, x: int, y: int, w: int, h: int) -> int:
    """숫자 그림 옵션(`ctx.figures`, 스튜디오)이 켜져 있고 그림(`pptx_figures`: 같은 단위 시점 값은 막대, % 하나는
    도넛)이 가장 작은 본문 크기에서 영역에 들어가면 그림으로, 아니면 기존 숫자 카드로 그린다."""
    from . import pptx_figures
    items = _items(spec)
    kind = pptx_figures.figure_kind(items) if ctx.figures else None
    if kind and pptx_figures.figure_fits(ctx, items, kind, w, h):
        return pptx_figures.draw_figure(ctx, items, kind, x, y, w, h)
    return _kpi_cards(ctx, items, x, y, w, h)


def _kpi_cards(ctx: _Ctx, items: list[dict], x: int, y: int, w: int, h: int, *,
               parts: list[int] | None = None) -> int:
    """숫자 카드 1~4개: 값 60~72pt(강조색) + 라벨 14~16pt(+ 설명). parts는 카드마다 항목 등장 번호(기본: 차례)."""
    n = max(len(items), 1)
    cols = _card_columns(ctx, n, w)
    rows = ceil(n / cols)
    cw = (w - (cols - 1) * GAP) // cols
    iw = cw - 2 * PAD
    value_pt = _kpi_value_pt(ctx, items, iw)
    ch = max((sum(_kpi_heights(ctx, item, iw, value_pt)) for item in items), default=0) + 4 * PAD
    if not ctx.figures and rows * ch + (rows - 1) * GAP > h:  # 기본 크기로 넘칠 때만 "3억 6,000만원"이 한 줄에 들게 줄인다
        value_pt = _one_line_value_pt(ctx, items, iw)
        ch = max((sum(_kpi_heights(ctx, item, iw, value_pt)) for item in items), default=0) + 4 * PAD
    fill = ctx.surface
    for index, item in enumerate(items):
        cx, cy = _card_x(index, n, cols, x, cw), y + (index // cols) * (ch + GAP)
        ctx.part = parts[index] if parts else index
        _box(ctx, MSO_SHAPE.ROUNDED_RECTANGLE, cx, cy, cw, ch, fill)
        value_h, label_h, text_h = _kpi_heights(ctx, item, iw, value_pt)
        top = cy + (ch - value_h - label_h - text_h) // 2
        if item["value"]:
            _text(ctx, cx + PAD, top, iw, value_h, item["value"], value_pt, ctx.accent_on(fill), bold=True,
                  major=True, align=PP_ALIGN.CENTER)
        if label_h:
            _text(ctx, cx + PAD, top + value_h, iw, label_h, item["title"], ctx.label_pt, ctx.ink(fill),
                  align=PP_ALIGN.CENTER)
        if text_h:
            text = item["text"] if item["value"] else _label(item)
            _text(ctx, cx + PAD, top + value_h + label_h, iw, text_h, text, ctx.body, ctx.ink(fill),
                  align=PP_ALIGN.CENTER)
    ctx.part = None
    return rows * ch + (rows - 1) * GAP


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


def _units(text: str) -> float:
    """글자 폭 어림(한글·한자 1, 그 밖 0.55)."""
    return sum(1.0 if _is_wide(ch) else 0.55 for ch in text)


def column_widths(columns: list[str], rows: list[list[str]], width: int, body_pt: float = BODY_PT) -> list[int]:
    """열마다 가장 긴 칸(머리 포함, 30자 상한)의 글자 폭 비율로 나눈다. 열 최소 폭은 표 폭의 12%와 본문
    `TABLE_MIN_CHARS`자 중 큰 값(열이 많아 최소 폭 합이 표 폭을 넘으면 똑같이 나눈다)."""
    count = len(columns)
    weights = [max(min(max(_units(row[c]) for row in [columns] + rows), 30.0), 1.0) for c in range(count)]
    floor = max(width * TABLE_MIN_RATIO, _min_inner(TABLE_MIN_CHARS, body_pt) + 2 * _INSET_LR)
    if floor * count >= width:
        return [width // count] * (count - 1) + [width - width // count * (count - 1)]
    fixed: dict[int, float] = {}
    while True:
        free = [c for c in range(count) if c not in fixed]
        rest = width - sum(fixed.values())
        total = sum(weights[c] for c in free)
        shares = {c: rest * weights[c] / total for c in free}
        low = [c for c in free if shares[c] < floor]
        if not low:
            break
        for c in low:
            fixed[c] = floor
    raw = [fixed.get(c, shares.get(c, floor)) for c in range(count)]
    out = [round(value) for value in raw[:-1]]
    return out + [width - sum(out)]


def _balance_widths(ctx: _Ctx, columns: list[str], rows: list[list[str]], widths: list[int], width: int) -> list[int]:
    """열 폭 재배분(글자 크기는 그대로). 모든 칸이 L줄 안에 드는 가장 작은 L을 찾는다: 열마다 그 열의 모든 칸이 L줄
    안에 드는 가장 좁은 폭(열 최소 폭은 `column_widths`와 같다)을 구하고, 그 합이 표 폭 안이면 남는 폭을 그 폭 비율로
    나눠 준다. 그렇게 얻은 표 높이(행마다 가장 높은 칸의 합)가 글자 길이 비율 폭(widths)보다 낮을 때만 쓴다."""
    count = len(columns)
    floor = round(max(width * TABLE_MIN_RATIO, _min_inner(TABLE_MIN_CHARS, ctx.body) + 2 * _INSET_LR))
    if count < 2 or floor * count >= width:
        return widths
    values = [columns] + rows
    step = max(width // _BALANCE_STEP, 1)
    cache: dict[tuple[int, int], int] = {}

    def column_h(c: int, w: int) -> int:
        if (c, w) not in cache:
            cache[(c, w)] = max(ctx.measure(row[c], ctx.body, w, major=r == 0) for r, row in enumerate(values))
        return cache[(c, w)]

    def total(ws: list[int]) -> int:
        return sum(max(ctx.measure(row[c], ctx.body, ws[c], major=r == 0) for c in range(count))
                   for r, row in enumerate(values))

    def narrowest(c: int, limit: int) -> int | None:
        """이 열의 모든 칸이 limit 높이 안에 드는 가장 좁은 폭(step 단위, floor 이상). 표 폭으로도 안 되면 None."""
        if column_h(c, width) > limit:
            return None
        low, high = 0, (width - floor) // step  # floor + k*step
        while low < high:
            middle = (low + high) // 2
            if column_h(c, floor + middle * step) <= limit:
                high = middle
            else:
                low = middle + 1
        return floor + low * step

    line = ctx.body * 1.32 * _EMU_PT
    for lines in range(1, _BALANCE_LINES + 1):
        limit = round(lines * line) + 2 * _INSET_TB
        need = [narrowest(c, limit) for c in range(count)]
        if any(w is None for w in need) or sum(need) > width:  # type: ignore[arg-type]
            continue
        spare = width - sum(need)  # type: ignore[arg-type]
        out = [w + spare * w // sum(need) for w in need]  # type: ignore[operator, arg-type]
        out[-1] += width - sum(out)
        return out if total(out) < total(widths) else widths
    return widths


def _draw_table(ctx: _Ctx, data: tuple[list[str], list[list[str]]], x: int, y: int, w: int, h: int) -> int:
    """머리 행 강조색 채움 + 줄마다 lt1·lt2 번갈아. 열 폭은 글자 길이 비율에서 표 높이가 가장 낮게 재배분(`_balance_widths`). 행 높이는 그 행의 가장 긴 칸 + 위아래
    여백(PAD)이고, 영역이 남으면 행마다 그 칸 높이의 2배까지 늘린다(영역을 넘지 않게)."""
    columns, rows = data
    widths = _balance_widths(ctx, columns, rows, column_widths(columns, rows, w, ctx.body), w)
    needs = [max(ctx.measure(value, ctx.body, widths[c], major=r == 0) for c, value in enumerate(values)) + PAD
             for r, values in enumerate([columns] + rows)]
    spare = max(h - sum(needs), 0)
    room = sum(needs)  # 각 행이 늘 수 있는 최대(자기 높이만큼)
    grow = min(spare / room, 1.0) if room else 0.0
    heights = [int(need * (1 + grow)) for need in needs]  # 내림: 반올림이 쌓여 영역을 넘으면 넘침으로 잡힌다
    total = sum(heights)
    if ctx.dry:
        return total
    frame = ctx.slide.shapes.add_table(len(heights), len(columns), x, y, w, total)
    table = frame.table
    table.horz_banding = False
    for column, width in zip(table.columns, widths):
        column.width = width
    for row, height in zip(table.rows, heights):
        row.height = height
    head, light, band = ctx.color("accent1"), ctx.color("lt1"), ctx.surface
    for r, values in enumerate([columns] + rows):
        fill = head if r == 0 else (light if r % 2 else band)
        for c, value in enumerate(values):
            cell = table.cell(r, c)
            cell.fill.solid()
            cell.fill.fore_color.rgb = RGBColor.from_string(fill)
            cell.vertical_anchor = MSO_ANCHOR.MIDDLE
            _write(cell.text_frame, value, ctx.body, ctx.ink(fill), bold=r == 0, major=r == 0,
                   anchor=MSO_ANCHOR.MIDDLE)
    return total


def _table(ctx: _Ctx, spec: dict, x: int, y: int, w: int, h: int) -> int:
    data = _table_data(spec)
    return _draw_table(ctx, data, x, y, w, h) if data else _text_slide(ctx, spec, x, y, w, h)


def _requirements(ctx: _Ctx, spec: dict, x: int, y: int, w: int, h: int) -> int:
    data = _table_data(spec, requirements=True)
    return _draw_table(ctx, data, x, y, w, h) if data else _text_slide(ctx, spec, x, y, w, h)


def _chart_ok(spec: dict) -> bool:
    chart = spec.get("chart")
    return isinstance(chart, dict) and chart.get("kind") in _CHARTS and bool(chart.get("series"))


def _chart(ctx: _Ctx, spec: dict, x: int, y: int, w: int, h: int) -> int:
    """막대·선·원 차트(테마 색, 영역 높이를 채움). 설명 항목이 있으면 오른쪽 1/3 칸(내용 높이, 차트와 세로 가운데)."""
    if not _chart_ok(spec):
        return _cards(ctx, spec, x, y, w, h)
    items = [item for item in _items(spec) if _label(item)]
    chart_w = w if not items else (w - GAP) * 2 // 3
    if items:
        cx, cw = x + chart_w + GAP, w - chart_w - GAP
        ch = min(_card_need(ctx, items[:1], cw), h)
        cy = y + (h - ch) // 2
        fill = ctx.surface
        _box(ctx, MSO_SHAPE.ROUNDED_RECTANGLE, cx, cy, cw, ch, fill)
        _stack(ctx, cx + PAD, cy + PAD, cw - 2 * PAD, items[0], title_color=ctx.accent_on(fill),
               text_color=ctx.ink(fill))
    if ctx.dry:
        return h
    chart_spec = spec["chart"]
    data = CategoryChartData()
    data.categories = [str(c) for c in chart_spec.get("categories") or []]
    for series in chart_spec["series"][:3]:
        data.add_series(str(series.get("name") or ""), [float(v) for v in series.get("values") or []])
    kind = chart_spec["kind"]
    chart = ctx.slide.shapes.add_chart(_CHARTS[kind], x, y, chart_w, h, data).chart
    chart.font.size = Pt(ctx.label_pt)
    chart.font.name = "+mn-lt"
    chart.font.color.rgb = RGBColor.from_string(ctx.bg_ink())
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
        plot.data_labels.font.size = Pt(ctx.label_pt)
    chart.has_legend = kind == "pie" or len(plot.series) > 1
    if chart.has_legend:
        chart.legend.position = XL_LEGEND_POSITION.BOTTOM
        chart.legend.include_in_layout = False
    return h


def _text_slide(ctx: _Ctx, spec: dict, x: int, y: int, w: int, h: int) -> int:
    """핵심 메시지(예외): 28pt, 본문 영역 폭의 80% 안에서 줄바꿈해 가운데. 제목 2배 규칙의 예외다."""
    text = "\n".join(item["text"] or item["title"] for item in _items(spec) if _label(item))
    if not text:
        return 0
    width = round(w * TEXT_WIDTH)
    height = ctx.measure(text, TEXT_PT, width)
    _text(ctx, x + (w - width) // 2, y, width, height, text, TEXT_PT, ctx.bg_ink(), align=PP_ALIGN.CENTER)
    return height


_FULL = {"cover": _cover, "section": _section}
_BLOCKS: dict[str, Callable[..., int]] = {
    "agenda": _agenda, "cards": _cards_icons, "icon_rows": _icon_rows, "steps": _steps, "timeline": _timeline,
    "compare": _compare, "grid": _grid4, "kpi": _kpi, "table": _table, "chart": _chart,
    "requirements": _requirements, "text": _text_slide}


# 항목을 하나씩 보여 줄 수 있는 유형(동영상 항목 등장). 이 밖의 유형은 reveal을 무시한다.
REVEAL_VISUALS = frozenset({"agenda", "cards", "icon_rows", "steps", "timeline", "compare", "grid", "kpi",
                            "cycle", "funnel", "pyramid", "hierarchy", "hub", "matrix", "before_after"})


def draw(slide: Any, slide_spec: dict, *, theme: dict[str, str], dark: bool, size: tuple[int, int],
         template_title: bool = False, shrink_title: bool = False, reveal: int | None = None,
         figures: bool = False, title_pt: float | None = None) -> bool:
    """`_draw`로 그린 뒤, 표지·장 구분이 아닌 장에 삽화(선택 키 `illustration`, PNG 바이트)가 있으면 옅은 전체 배경으로 맨 뒤에 깐다.
    표지·장 구분의 삽화는 `_cover`·`_section`이 오른쪽에 넣는다."""
    fits = _draw(slide, slide_spec, theme=theme, dark=dark, size=size, template_title=template_title,
                 shrink_title=shrink_title, reveal=reveal, figures=figures, title_pt=title_pt)
    png = slide_spec.get("illustration")
    if isinstance(png, bytes) and str(slide_spec.get("visual") or "") not in _FULL:
        faded_background(slide, png, size)
    return fits


def _cropped_picture(slide: Any, png: bytes, x: int, y: int, w: int, h: int) -> Any:
    """그림을 (x, y, w, h)에 비율을 지켜 꽉 채운다. 넘치는 쪽은 양끝을 같게 잘라 낸다."""
    import io

    from PIL import Image
    with Image.open(io.BytesIO(png)) as image:
        pw, ph = image.size
    picture = slide.shapes.add_picture(io.BytesIO(png), x, y, w, h)
    if pw and ph and w and h:
        box, pic = w / h, pw / ph
        if pic > box:  # 그림이 더 넓다: 좌우를 자른다
            cut = (1 - box / pic) / 2
            picture.crop_left = picture.crop_right = cut
        elif pic < box:  # 그림이 더 높다: 위아래를 자른다
            cut = (1 - pic / box) / 2
            picture.crop_top = picture.crop_bottom = cut
    return picture


def faded_background(slide: Any, png: bytes, size: tuple[int, int]) -> None:
    """삽화를 슬라이드 전체 배경 그림으로 맨 뒤에 넣고 `a:alphaModFix`로 옅게 한다.
    변환기가 alphaModFix를 무시하면 여기서 그림 자체를 옅게 만든 뒤 넣도록 바꾼다(이 함수 하나만 고치면 된다)."""
    picture = _cropped_picture(slide, png, 0, 0, int(size[0]), int(size[1]))
    blip = picture._element.find(f".//{{{_A}}}blip")
    if blip is not None:
        etree.SubElement(blip, f"{{{_A}}}alphaModFix", amt=str(ILLUSTRATION_ALPHA))
    tree = slide.shapes._spTree
    tree.remove(picture._element)
    tree.insert(2, picture._element)  # nvGrpSpPr·grpSpPr 다음 = 맨 뒤


def _draw(slide: Any, slide_spec: dict, *, theme: dict[str, str], dark: bool, size: tuple[int, int],
          template_title: bool = False, shrink_title: bool = False, reveal: int | None = None,
          figures: bool = False, title_pt: float | None = None) -> bool:
    """slide_spec(`visual`, `headline`, `items`, `table`, `chart`)을 내장 틀로 그린다. 자리표시자는 모두 지운다.
    `section`은 렌더러가 넣는 내부 키 `number`(장 번호)가 있으면 번호 원에 쓴다. 모르는 유형은 `text`로 그린다.
    제목은 덱 단위 크기(`deck_title_pt`). 본문은 제목의 절반부터 18pt까지 내용이 본문 영역에 들어가는 가장 큰
    크기를 고르고 블록을 세로 가운데에 둔다. 어떤 크기·배치로도 들어가지 않으면 가장 낮은 배치로 그리되 아래 여백선을
    넘는 도형을 영역 끝에서 자르고(글자는 그대로, 작업 7이 나눈다) False를 돌려준다. 들어가면 True.

    template_title(틀 있는 덱, 표지·장 구분 제외): 패턴 슬라이드와 제목 모양을 맞춘다. 고른 레이아웃에 제목 자리표시자가
    있으면 그것을 남겨 헤드라인을 넣고(위치·크기·글꼴은 틀), 없으면 틀 마스터 제목 자리표시자의 위치·크기·정렬·글자
    크기로 글 상자를 그린다. 헤드라인이 그 높이를 넘으면 위치·폭은 그대로 두고 높이만 늘린다(세 줄·슬라이드 30%까지).
    본문 영역은 그 제목 아래부터다.

    reveal(정수, `REVEAL_VISUALS`만): 항목 `i >= reveal`의 도형(글·상자·원·선)을 남기지 않는다. 글자 크기·배치는 항목
    전체로 정하므로 보이는 도형은 전체를 그린 것과 위치·크기가 같다(동영상에서 장면을 겹쳐 바꿔 항목이 차례로 나타난다).
    제목은 늘 그린다.

    figures: 스튜디오 모양(kpi 숫자 그림, 글자 크기 단계). 기본은 꺼짐(문서 작성 PPT는 이전 그대로), 스튜디오가 켠다.
    title_pt: shrink_title일 때 덱이 함께 쓰는 제목 크기(`studio_title_pt`). 없으면 이 장 제목만 보고 정한다."""
    visual = str(slide_spec.get("visual") or "")
    title = _template_title(slide) if template_title and visual not in _FULL else None
    remove_placeholders(slide, (title.placeholder,) if title is not None and title.placeholder is not None else ())
    prs = slide.part.package.presentation_part.presentation
    fonts = theme_fonts(prs)
    ctx = _Ctx(slide, int(size[0]), int(size[1]), {**DEFAULT_THEME, **theme}, dark,
               (fonts.major_latin or fonts.major_ea, fonts.major_ea or None),
               (fonts.minor_latin or fonts.minor_ea, fonts.minor_ea or None))
    ctx.figures, ctx.title_grow = figures, shrink_title and not template_title
    if visual in _FULL:
        _FULL[visual](ctx, slide_spec)
        return True
    block = _BLOCKS.get(visual, _text_slide)
    headline = str(slide_spec.get("headline") or "")
    if slide_spec.get("stage"):  # 동영상 장면: 왼쪽 끝 강조 띠
        _box(ctx, MSO_SHAPE.RECTANGLE, 0, 0, MARGIN // 4, ctx.h, ctx.color("accent1"))
    width = ctx.w - 2 * MARGIN
    title_h = 0
    if title is not None:
        ctx.title_size = title.pt
        title_h = _template_title_height(ctx, title, headline)
        if title.y + title_h > ctx.h // 2:  # 제목이 아래쪽에 있는 틀은 그 아래로 본문 영역을 잡을 수 없다(덱 제목으로)
            if title.placeholder is not None:
                remove_placeholders(slide)
            title, ctx.title_size = None, None

    if title is None and is_statement(slide_spec):
        _statement(ctx, headline)
        return True
    if title is None and shrink_title:  # 스튜디오: 줄일 수 없는 긴 헤드라인은 글자를 줄여 상자 안에(문서 작성은 모델이 줄인다)
        ctx.title_grow = True
        ctx.title_size = _fit_title_pt(ctx, headline, title_pt or studio_title_pt([headline], ctx.w))

    def area() -> tuple[int, int]:
        top = (title.y + title_h if title is not None else MARGIN + _title_height(ctx, headline)) + GAP
        return top, max(ctx.h - MARGIN - top, ctx.circle)

    # (배치 순위, 큰 글자) 순으로 들어가는 크기를 고른다. 단계·타임라인은 글자를 키우려고 줄을 나누지 않는다.
    trials = []
    # 본문 상한은 덱 단위 제목 크기의 절반(틀 제목 크기를 따르면 4:3 틀 덱에서 22pt까지 커져 칸 배치가 무너진다).
    for body in range(max(deck_title_pt(ctx.w) // 2, BODY_PT), BODY_PT - 1, -1):
        ctx.body, ctx.rank = body, 0
        top, avail = area()
        need = _dry_run(ctx, lambda: block(ctx, slide_spec, MARGIN, top, width, avail))
        trials.append((need > avail, ctx.rank, -body, need))
    fits = any(not t[0] for t in trials)
    _, _, body, need = min(trials) if fits else trials[-1]
    ctx.body = -body
    top, avail = area()
    if title is None:
        _text(ctx, MARGIN, MARGIN, _title_width(ctx, headline), _title_height(ctx, headline), headline, ctx.title_pt,
              ctx.bg_ink(), bold=True, major=True, tracking=TITLE_TRACKING if ctx.title_grow else 0)
    else:
        _put_template_title(ctx, title, headline, title_h)
    before = len(slide.shapes)
    ctx.reveal = reveal if visual in REVEAL_VISUALS else None
    block(ctx, slide_spec, MARGIN, top + max(0, (avail - need) // 2), width, avail)
    if not fits:
        _clip(list(slide.shapes)[before:], top, ctx.h - MARGIN)
    for shape in ctx.hidden:  # 자르기까지 마친 뒤 지워야 보이는 도형 위치가 전체 그림과 같다
        shape._element.getparent().remove(shape._element)
    return fits


# ---------------------------------------------------------------- 틀 제목(틀 있는 덱)

_ALIGN = {"l": PP_ALIGN.LEFT, "ctr": PP_ALIGN.CENTER, "r": PP_ALIGN.RIGHT, "just": PP_ALIGN.JUSTIFY,
          "dist": PP_ALIGN.DISTRIBUTE}
_ANCHOR = {"t": MSO_ANCHOR.TOP, "ctr": MSO_ANCHOR.MIDDLE, "b": MSO_ANCHOR.BOTTOM}


@dataclass
class _Title:
    x: int
    y: int
    w: int
    h: int
    pt: float
    align: str = "l"
    bold: bool = False
    anchor: str = "t"
    insets: tuple[int, int, int, int] = (_INSET_LR, _INSET_TB, _INSET_LR, _INSET_TB)
    placeholder: Any = None  # 남겨 쓸 슬라이드 제목 자리표시자(고른 레이아웃에 있을 때)


def _is_title_ph(ph: Any) -> bool:
    return ph is not None and ph.get("type") in ("title", "ctrTitle")


def _slide_size(slide: Any) -> tuple[int, int]:
    prs = slide.part.package.presentation_part.presentation
    return int(prs.slide_width or 0), int(prs.slide_height or 0)


def _inside(size: tuple[int, int], x: int, y: int, w: int, h: int) -> bool:
    """상자가 슬라이드 안에 들어가는가. 틀 마스터·레이아웃이 다른 쪽 크기(예: 4:3 가로 기본 마스터에 A4 세로 쪽)로
    남아 있으면 자리표시자가 쪽 밖으로 나가 제목이 잘리므로 그 모양은 쓰지 않는다."""
    width, height = size
    return w > 0 and h > 0 and x >= 0 and y >= 0 and (not width or x + w <= width) and (not height or y + h <= height)


def placeholders_fit(slide: Any) -> bool:
    """슬라이드의 (날짜·바닥글·번호 밖) 자리표시자가 모두 쪽 안에 있는가(표지·장 구분 틀 레이아웃을 쓸지 정할 때)."""
    size = _slide_size(slide)
    for shape in slide.placeholders:
        ph = shape._element.find(f".//{{{_P}}}ph")
        if ph is not None and ph.get("type") in _FIXED_PH:
            continue
        frame = resolve_frame(shape)
        if frame is None or not _inside(size, frame.x, frame.y, frame.w, frame.h):
            return False
    return True


def _template_title(slide: Any) -> _Title | None:
    """고른 레이아웃의 제목 자리표시자(슬라이드에 생긴 것), 없으면 마스터 제목 자리표시자의 모양. 쪽 밖으로 나가는
    모양(`_inside`)은 쓰지 않는다(None이면 덱 제목으로 그린다)."""
    size = _slide_size(slide)
    for shape in slide.placeholders:
        if not _is_title_ph(shape._element.find(f".//{{{_P}}}ph")):
            continue
        frame = resolve_frame(shape)
        if frame is not None and not _inside(size, frame.x, frame.y, frame.w, frame.h):
            return None
        if frame is not None and frame.w > 0 and frame.h > 0:
            return _Title(frame.x, frame.y, frame.w, frame.h, resolve_font_pt(shape),
                          insets=(frame.inset_l, frame.inset_t, frame.inset_r, frame.inset_b), placeholder=shape)
    master = slide.slide_layout.slide_master._element
    for sp in master.iter(f"{{{_P}}}sp"):
        if not _is_title_ph(sp.find(f"{{{_P}}}nvSpPr/{{{_P}}}nvPr/{{{_P}}}ph")):
            continue
        off = sp.find(f"{{{_P}}}spPr/{{{_A}}}xfrm/{{{_A}}}off")
        ext = sp.find(f"{{{_P}}}spPr/{{{_A}}}xfrm/{{{_A}}}ext")
        if off is None or ext is None or not int(ext.get("cx") or 0) or not int(ext.get("cy") or 0):
            return None
        if not _inside(size, int(off.get("x")), int(off.get("y")), int(ext.get("cx")), int(ext.get("cy"))):
            return None
        levels = [sp.find(f"{{{_P}}}txBody/{{{_A}}}lstStyle/{{{_A}}}lvl1pPr"),
                  master.find(f"{{{_P}}}txStyles/{{{_P}}}titleStyle/{{{_A}}}lvl1pPr")]
        levels = [level for level in levels if level is not None]
        props = [prop for prop in (level.find(f"{{{_A}}}defRPr") for level in levels) if prop is not None]
        size = next((int(prop.get("sz")) for prop in props if (prop.get("sz") or "").isdigit()), 4400)
        align = next((level.get("algn") for level in levels if level.get("algn")), "l")
        bold = next((prop.get("b") in ("1", "true") for prop in props if prop.get("b") is not None), False)
        body = sp.find(f"{{{_P}}}txBody/{{{_A}}}bodyPr")

        def inset(name: str, default: int) -> int:
            value = body.get(name) if body is not None else None
            return int(value) if value and value.lstrip("-").isdigit() else default
        anchor = (body.get("anchor") if body is not None else None) or "t"
        return _Title(int(off.get("x")), int(off.get("y")), int(ext.get("cx")), int(ext.get("cy")), size / 100,
                      align, bold, anchor,
                      (inset("lIns", _INSET_LR), inset("tIns", _INSET_TB), inset("rIns", _INSET_LR),
                       inset("bIns", _INSET_TB)))
    return None


def _template_title_height(ctx: _Ctx, title: _Title, headline: str) -> int:
    """틀 제목 높이. 헤드라인이 더 길면 세 줄·슬라이드 높이 30%까지 늘린다(줄이지는 않는다)."""
    latin, ea = ctx.major
    inner = max(title.w - title.insets[0] - title.insets[2], 1)
    need = measure_height(headline or " ", font_name=latin, size_pt=title.pt, width_emu=inner, ea_font_name=ea)
    need += title.insets[1] + title.insets[3]
    cap = min(round(title.pt * 1.32 * _TITLE_LINES * _EMU_PT) + title.insets[1] + title.insets[3], int(ctx.h * 0.3))
    return max(title.h, min(need, cap))


def _put_template_title(ctx: _Ctx, title: _Title, headline: str, height: int) -> None:
    if title.placeholder is not None:
        shape = title.placeholder
        if height != title.h:  # 늘린 높이를 이 슬라이드에만 적는다(위치·폭은 틀 그대로)
            shape.left, shape.top, shape.width, shape.height = title.x, title.y, title.w, height
        shape.text_frame.text = headline.replace("\r\n", "\n").replace("\v", "\n")
        if ctx.dark:  # 흰색 대비가 더 큰 배경이면 흰색(틀 레이아웃 표지·장 구분과 같은 규칙)
            for paragraph in shape.text_frame.paragraphs:
                for run in paragraph.runs:
                    run.font.color.rgb = RGBColor(0xFF, 0xFF, 0xFF)
        return
    box = ctx.slide.shapes.add_textbox(title.x, title.y, title.w, height)
    frame = box.text_frame
    frame.margin_left, frame.margin_top, frame.margin_right, frame.margin_bottom = title.insets
    _write(frame, headline, title.pt, ctx.bg_ink(), bold=title.bold, major=True,
           align=_ALIGN.get(title.align, PP_ALIGN.LEFT), anchor=_ANCHOR.get(title.anchor, MSO_ANCHOR.TOP))


def _clip(shapes: list[Any], top: int, limit: int) -> None:
    """넘친 블록을 본문 영역(top~limit) 안으로 세로로 줄인다(글자 크기는 그대로, 글 상자가 잘린다).
    도형 위치를 top 기준으로 같은 비율로 당기고, 글 상자·선·표 높이도 그 비율로 줄인다. 번호 원·카드 같은 도형은
    크기를 지키되 아래 끝이 limit을 넘지 않게 올린다. 표는 행 높이를 같은 비율로 줄인다."""
    bottom = max((shape.top + shape.height for shape in shapes), default=limit)
    if bottom <= limit:
        return
    ratio = (limit - top) / max(bottom - top, 1)
    for shape in shapes:
        new_top = top + int((shape.top - top) * ratio)
        element = shape._element
        textbox = element.find(f"{{{_P}}}nvSpPr/{{{_P}}}cNvSpPr[@txBox='1']") is not None
        line = etree.QName(element).localname == "cxnSp"
        if getattr(shape, "has_table", False):
            rows = list(shape.table.rows)
            heights = [max(int(row.height * ratio), 1) for row in rows]
            for row, height in zip(rows, heights):
                row.height = height
            new_height = sum(heights)
        elif textbox or line:
            new_height = max(int(shape.height * ratio), 1)
        else:
            new_height = min(shape.height, limit - top)
            new_top = min(new_top, limit - new_height)
        shape.top, shape.height = new_top, min(new_height, limit - new_top)


# 도식 7종(순환·깔때기·피라미드·계층도·허브·2×2·전후)은 pptx_diagrams에 있다. VISUALS(작성 스키마)는 그대로 둔다.
from .pptx_diagrams import BLOCKS as _DIAGRAM_BLOCKS  # noqa: E402

_BLOCKS.update(_DIAGRAM_BLOCKS)
