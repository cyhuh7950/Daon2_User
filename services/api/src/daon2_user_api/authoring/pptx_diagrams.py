"""도식 7종(설계 2026-12-11 기본형 보강 §3.1): 순환·깔때기·피라미드·계층도·허브·2×2·전후.

글을 읽지 않고 그림만 보고도 관계가 보이게 도식을 장의 주인공으로 그린다(글은 짧은 낱말). 모두 PowerPoint 기본 도형
(원·사다리꼴·호·연결선·화살표, 글 상자는 편집 가능)이다. 블록 서명은 `pptx_layouts._BLOCKS`와 같다:
`(ctx, spec, x, y, w, h) -> 쓴 높이`. 도형 크기는 영역(w·h)에 맞춰 키우되, 글이 들어갈 최소 크기로도 영역을 넘으면 그
높이를 그대로 돌려줘 넘침으로 잡히게 한다. 높이 계산은 정수 내림만 쓴다(반올림이 쌓여 1 EMU만 넘어도 장이 쪼개진다).

- 항목 i를 그리는 동안 `ctx.part = i`(동영상 항목 등장). 가운데 말·축 이름은 늘 보인다.
- 빈 장식 금지: 이름표도 값도 없는 항목은 그리지 않는다. 허브에 가운데 말이 없으면 가운데 원 없이 선만 가운데에서 만난다.
- 아이콘은 순환·허브 마디만 쓴다(없으면 번호 원).

`pptx_layouts`는 이 파일 끝에서 가져온다(`pptx_layouts`가 끝에서 이 파일의 `BLOCKS`를 `_BLOCKS`에 더하므로 서로 가져오는
순서와 무관하게 동작한다).
"""
from __future__ import annotations

from math import asin, ceil, cos, degrees, hypot, pi, sin
from typing import Any, Callable

from lxml import etree
from pptx.dml.color import RGBColor
from pptx.enum.shapes import MSO_CONNECTOR, MSO_SHAPE
from pptx.enum.text import MSO_ANCHOR, PP_ALIGN
from pptx.util import Pt

DIAGRAM_VISUALS = ("cycle", "funnel", "pyramid", "hierarchy", "hub", "matrix", "before_after")

_A = "http://schemas.openxmlformats.org/drawingml/2006/main"
_EMU_PT = 12700
_INSET_LR = 91440
_ACCENTS = ("accent1", "accent3", "accent5")  # 마디 원 색 순환(아이콘 카드와 같다)
_SIDE = 0.35  # |cos|가 이보다 작으면 마디 이름표를 위·아래에, 크면 옆에 둔다


# ---------------------------------------------------------------- 공통 도우미

def _mix(a: str, b: str, t: float) -> str:
    """두 색 사이(t=0이면 a, 1이면 b)."""
    t = min(max(t, 0.0), 1.0)
    return "".join(f"{int(int(a[i:i + 2], 16) * (1 - t) + int(b[i:i + 2], 16) * t):02X}" for i in (0, 2, 4))


def _line_color(ctx: Any) -> str:
    return _mix(ctx.surface, ctx.color("accent1"), 0.45)


def _filled(items: list[dict]) -> list[dict]:
    """이름표·값이 모두 빈 항목은 뺀다(빈 상자·빈 원을 남기지 않는다)."""
    return [item for item in items if item["title"] or item["text"] or item["value"]]


def _head(item: dict) -> tuple[str, str]:
    """이름표(굵게)와 그 아래 작은 글. 제목이 없으면 설명을 이름표로 쓴다."""
    return (item["title"], item["text"]) if item["title"] else (item["text"], "")


def _label_w(ctx: Any, heads: list[str], low: int, high: int) -> int:
    """이름표 폭: 가장 긴 이름표 글자 수를 low~high자로 묶은 폭(본문 크기, 측정 오차 여유 10%)."""
    chars = min(max(max((L._units(head) for head in heads), default=0), low), high)
    return int(chars * 1.1 * ctx.body * _EMU_PT) + 2 * _INSET_LR


def _label_need(ctx: Any, item: dict, width: int) -> int:
    head, sub = _head(item)
    height = ctx.measure(head, ctx.body, width, major=True) if head else 0
    return height + (ctx.measure(sub, ctx.label_pt, width) if sub else 0)


def _label(ctx: Any, x: int, y: int, width: int, item: dict, align: Any, color: str) -> None:
    head, sub = _head(item)
    if head:
        head_h = ctx.measure(head, ctx.body, width, major=True)
        L._text(ctx, x, y, width, head_h, head, ctx.body, color, bold=True, major=True, align=align)
        y += head_h
    if sub:
        L._text(ctx, x, y, width, ctx.measure(sub, ctx.label_pt, width), sub, ctx.label_pt, color, align=align)


def _line(ctx: Any, x1: int, y1: int, x2: int, y2: int, color: str, width: float, *, arrow: bool = False) -> None:
    if ctx.dry or (x1 == x2 and y1 == y2):
        return
    connector = L._tag(ctx, ctx.slide.shapes.add_connector(MSO_CONNECTOR.STRAIGHT, x1, y1, x2, y2))
    L._strip_style(connector)
    connector.line.color.rgb = RGBColor.from_string(color)
    connector.line.width = Pt(width)
    if arrow:
        etree.SubElement(connector.line._get_or_add_ln(), f"{{{_A}}}tailEnd", type="triangle")


def _box_need(ctx: Any, item: dict, width: int, *, value_pt: float | None = None) -> int:
    """상자 안 제목·(값)·설명 높이 + 위아래 여백."""
    inner = width - 2 * L.PAD
    need = L._stack_need(ctx, item, inner) if item["title"] or item["text"] else 0
    if value_pt and item["value"]:
        need += ctx.measure(item["value"], value_pt, inner, major=True)
    return need + 2 * L.PAD


def _box_text(ctx: Any, x: int, y: int, w: int, h: int, item: dict, fill: str, *, title_color: str,
              value_pt: float | None = None) -> None:
    """상자 안 가운데 정렬 제목·(큰 값)·설명, 세로 가운데."""
    inner = w - 2 * L.PAD
    need = _box_need(ctx, item, w, value_pt=value_pt) - 2 * L.PAD
    top = y + (h - need) // 2
    ink = ctx.ink(fill)
    if item["title"]:
        title_h = ctx.measure(item["title"], ctx.item, inner, major=True)
        L._text(ctx, x + L.PAD, top, inner, title_h, item["title"], ctx.item, title_color, bold=True, major=True,
                align=PP_ALIGN.CENTER)
        top += title_h
    if value_pt and item["value"]:
        value_h = ctx.measure(item["value"], value_pt, inner, major=True)
        L._text(ctx, x + L.PAD, top, inner, value_h, item["value"], value_pt, title_color, bold=True, major=True,
                align=PP_ALIGN.CENTER)
        top += value_h
    if item["text"]:
        L._text(ctx, x + L.PAD, top, inner, ctx.measure(item["text"], ctx.body, inner), item["text"], ctx.body, ink,
                align=PP_ALIGN.CENTER)


# ---------------------------------------------------------------- 순환·허브(원 둘레 마디)

def _side(angle: float) -> str:
    if abs(cos(angle)) < _SIDE:
        return "top" if sin(angle) < 0 else "bottom"
    return "right" if cos(angle) > 0 else "left"


def _ring_boxes(n: int, radius: int, d: int, gap: int, lw: int, lhs: list[int]) -> list[tuple]:
    """가운데(0,0) 기준 마디·이름표 상자 (마디 x, 마디 y, 이름표 x, 이름표 y, 이름표 쪽)."""
    out = []
    for i in range(n):
        angle = -pi / 2 + 2 * pi * i / n
        nx, ny = int(radius * cos(angle)) - d // 2, int(radius * sin(angle)) - d // 2
        side = _side(angle)
        if side == "top":
            lx, ly = nx + d // 2 - lw // 2, ny - gap - lhs[i]
        elif side == "bottom":
            lx, ly = nx + d // 2 - lw // 2, ny + d + gap
        elif side == "right":
            lx, ly = nx + d + gap, ny + d // 2 - lhs[i] // 2
        else:
            lx, ly = nx - gap - lw, ny + d // 2 - lhs[i] // 2
        out.append((nx, ny, lx, ly, side))
    return out


def _ring_extent(boxes: list[tuple], d: int, lw: int, lhs: list[int], core: int) -> tuple[int, int, int, int]:
    xs, ys = [-core, core], [-core, core]
    for (nx, ny, lx, ly, _), lh in zip(boxes, lhs):
        xs += [nx, nx + d] + ([lx, lx + lw] if lh else [])
        ys += [ny, ny + d] + ([ly, ly + lh] if lh else [])
    return min(xs), min(ys), max(xs), max(ys)


def _ring(ctx: Any, spec: dict, x: int, y: int, w: int, h: int, *, hub: bool) -> int:
    """원 둘레 마디(12시부터 시계 방향) + 바깥쪽 이름표. 순환은 마디 사이를 화살 호로, 허브는 가운데에서 선으로 잇는다.
    반지름은 영역에 들어가는 가장 큰 값(마디가 겹치지 않고 가운데 말이 들어가는 최소 반지름 이상)."""
    items = _filled(L._items(spec, True))
    n = len(items)
    if not n:
        return 0
    center = str(spec.get("center") or "").strip()
    d = L._icon_size(ctx)
    gap = L.GAP // 3
    lw = _label_w(ctx, [_head(item)[0] for item in items], 3, 6)
    lhs = [_label_need(ctx, item, lw) for item in items]
    center_pt = ctx.item if hub else ctx.item + 8
    core = cw = ch = 0  # 가운데 말(허브는 가운데 원)의 반지름, 가운데 말 상자 폭·높이
    if center:
        # 원 글 영역은 안에 든 네모(지름의 70%)이므로 반지름은 글 상자 긴 변의 0.71배.
        # 허브 가운데 원은 작게(한 줄 3자에서 줄바꿈) 두어 잇는 선이 보이게 한다
        chars = 3 if hub else 5
        cw = min(int(L._units(center) * 1.1 * center_pt * _EMU_PT), int(chars * 1.1 * center_pt * _EMU_PT))
        cw += 2 * _INSET_LR
        ch = ctx.measure(center, center_pt, cw, major=True)
        core = max(d * 3 // 4, max(cw, ch) * 71 // 100 + L.PAD // 2) if hub else int(hypot(cw, ch)) // 2
    chord = int((d + L.GAP) / (2 * sin(pi / n))) + 1 if n > 1 else 0
    r_min = max(chord, core + (2 * L.GAP if hub else L.GAP) + d // 2, d)

    def extent(radius: int) -> tuple[int, int, int, int]:
        # 순환의 호는 원 전체 크기 틀에 그려지므로 그 틀(±반지름)도 영역 안에 둔다
        return _ring_extent(_ring_boxes(n, radius, d, gap, lw, lhs), d, lw, lhs, core if hub else max(core, radius))

    def fits(radius: int) -> bool:
        x1, y1, x2, y2 = extent(radius)
        return x2 - x1 <= w and y2 - y1 <= h

    radius = r_min
    if fits(r_min):
        low, high = r_min, max(w, h)
        while low < high:
            middle = (low + high + 1) // 2
            low, high = (middle, high) if fits(middle) else (low, middle - 1)
        radius = low
    x1, y1, x2, y2 = extent(radius)
    cx, cy = x + (w - (x2 - x1)) // 2 - x1, y - y1
    if ctx.dry:
        return y2 - y1
    line = _line_color(ctx)
    ink = ctx.bg_ink()
    ctx.part = None
    if center and hub:
        fill = ctx.color("dk2")
        shape = L._box(ctx, MSO_SHAPE.OVAL, cx - core, cy - core, 2 * core, 2 * core, fill)
        frame = shape.text_frame
        frame.margin_left = frame.margin_right = frame.margin_top = frame.margin_bottom = 0
        L._write(frame, center, center_pt, ctx.ink(fill), bold=True, major=True, align=PP_ALIGN.CENTER,
                 anchor=MSO_ANCHOR.MIDDLE)
    elif center:
        color = ink if ctx.dark else ctx.accent_on(ctx.color("lt1"))
        L._text(ctx, cx - cw // 2, cy - ch // 2, cw, ch, center, center_pt, color, bold=True, major=True,
                align=PP_ALIGN.CENTER, anchor=MSO_ANCHOR.MIDDLE)
    trim = degrees(asin(min(1.0, (d / 2 + gap) / radius)))
    step = 360 / n
    aligns = {"top": PP_ALIGN.CENTER, "bottom": PP_ALIGN.CENTER, "right": PP_ALIGN.LEFT, "left": PP_ALIGN.RIGHT}
    for i, (item, (nx, ny, lx, ly, side_name)) in enumerate(zip(items, _ring_boxes(n, radius, d, gap, lw, lhs))):
        ctx.part = i
        angle = -pi / 2 + 2 * pi * i / n
        if hub:
            start = core + gap if center else 0
            end = radius - d // 2 - gap
            _line(ctx, cx + int(start * cos(angle)), cy + int(start * sin(angle)), cx + int(end * cos(angle)),
                  cy + int(end * sin(angle)), line, 2.25)
        elif n > 1 and step - 2 * trim > 4:
            # 앞 마디(i-1)에서 이 마디로 오는 호(마지막 호는 처음 마디로 돌아온다)
            begin = -90 + step * (i - 1) + trim
            _arc(ctx, cx, cy, radius, begin, begin + step - 2 * trim, line)
        fill = ctx.color(_ACCENTS[i % len(_ACCENTS)])
        if not L._icon_disc(ctx, cx + nx, cy + ny, d, item["icon"], fill):
            L._circle(ctx, cx + nx, cy + ny, str(i + 1), d, ctx.item)
        if lhs[i]:
            _label(ctx, cx + lx, cy + ly, lw, item, aligns[side_name], ink)
    ctx.part = None
    return y2 - y1


def _arc(ctx: Any, cx: int, cy: int, radius: int, start: float, end: float, color: str) -> None:
    """원(가운데 cx·cy, 반지름) 둘레의 호 start°→end°(시계 방향, 0°=3시), 끝에 진행 방향 삼각형."""
    shape = L._box(ctx, MSO_SHAPE.ARC, cx - radius, cy - radius, 2 * radius, 2 * radius, color)
    if shape is None:
        return
    shape.fill.background()
    shape.adjustments[0] = (start % 360) * 0.6  # 각도 조정값은 1/60000°, python-pptx는 1/100000 단위로 적는다
    shape.adjustments[1] = (end % 360) * 0.6
    shape.line.color.rgb = RGBColor.from_string(color)
    shape.line.width = Pt(3)
    etree.SubElement(shape.line._get_or_add_ln(), f"{{{_A}}}tailEnd", type="triangle", w="med", len="med")


def _cycle(ctx: Any, spec: dict, x: int, y: int, w: int, h: int) -> int:
    return _ring(ctx, spec, x, y, w, h, hub=False)


def _hub(ctx: Any, spec: dict, x: int, y: int, w: int, h: int) -> int:
    return _ring(ctx, spec, x, y, w, h, hub=True)


# ---------------------------------------------------------------- 깔때기·피라미드(층)

def _layers(ctx: Any, spec: dict, x: int, y: int, w: int, h: int, *, funnel: bool) -> int:
    """사다리꼴 층을 위에서부터 쌓는다. 깔때기는 위가 넓고(사다리꼴 180° 회전) 층 안에 값, 오른쪽에 이름표.
    피라미드는 아래가 넓고 층 안에 이름표(설명은 오른쪽). 색은 lt2→accent1 단계(피라미드는 꼭대기가 진하다)."""
    items = _filled(L._items(spec))
    n = len(items)
    if not n:
        return 0
    gap = L.GAP // 3
    if funnel:
        inside = [item["value"] or _head(item)[0] for item in items]
        sides = [{"title": item["title"] if item["value"] else "",
                  "text": item["text"] if item["value"] and item["title"] else ""} for item in items]
        in_pt = ctx.item * 3 // 2  # 층 안 숫자가 주인공
    else:
        inside = [_head(item)[0] for item in items]
        sides = [{"title": "", "text": item["text"] if item["title"] else ""} for item in items]
        in_pt = ctx.item
    has_side = any(side["title"] or side["text"] for side in sides)
    if has_side:
        lw = w * 3 // 10 if any(side["text"] for side in sides) else \
            _label_w(ctx, [side["title"] for side in sides], 3, 8)
    else:
        lw = 0
    cap = 62 if has_side else (70 if funnel else 80)
    sw = min(w - (lw + L.GAP if has_side else 0), w * cap // 100)
    top_w, bottom_w = (sw, sw * 34 // 100) if funnel else (sw * 20 // 100, sw)

    def width_at(fraction: float) -> int:
        return int(top_w + (bottom_w - top_w) * fraction)

    text_w = [width_at((i + 0.5) / n) * 8 // 10 for i in range(n)]
    side_h = [_label_need(ctx, side, lw) if side["title"] or side["text"] else 0 for side in sides]
    natural = max(max(ctx.measure(text, in_pt, text_w[i], major=True), side_h[i]) for i, text in enumerate(inside))
    natural = max(natural + L.PAD, ctx.circle)
    layer = max(natural, min((h - (n - 1) * gap) // n, natural * 5 // 2))
    total = n * layer + (n - 1) * gap
    group = sw + (L.GAP + lw if has_side else 0)
    gx = x + (w - group) // 2
    for i, item in enumerate(items):
        ctx.part = i
        top = y + i * (layer + gap)
        upper, lower = width_at(i * (layer + gap) / total), width_at((i * (layer + gap) + layer) / total)
        box_w = max(upper, lower)
        t = 0.2 + 0.8 * (i / (n - 1) if n > 1 else 1.0)
        fill = _mix(ctx.surface, ctx.color("accent1"), t if funnel else 1.2 - t)
        shape = L._box(ctx, MSO_SHAPE.TRAPEZOID, gx + (sw - box_w) // 2, top, box_w, layer, fill)
        if shape is not None:
            shape.adjustments[0] = abs(upper - lower) / 2 / min(box_w, layer)
            if funnel:
                shape.rotation = 180
        L._text(ctx, gx + (sw - text_w[i]) // 2, top, text_w[i], layer, inside[i], in_pt, ctx.ink(fill), bold=True,
                major=True, align=PP_ALIGN.CENTER, anchor=MSO_ANCHOR.MIDDLE)
        if side_h[i]:
            _label(ctx, gx + sw + L.GAP, top + (layer - side_h[i]) // 2, lw, sides[i], PP_ALIGN.LEFT, ctx.bg_ink())
    ctx.part = None
    return total


def _funnel(ctx: Any, spec: dict, x: int, y: int, w: int, h: int) -> int:
    return _layers(ctx, spec, x, y, w, h, funnel=True)


def _pyramid(ctx: Any, spec: dict, x: int, y: int, w: int, h: int) -> int:
    return _layers(ctx, spec, x, y, w, h, funnel=False)


# ---------------------------------------------------------------- 계층도

def _tree_across(ctx: Any, top: dict, kids: list[dict], x: int, y: int, w: int, h: int) -> int | None:
    """위 상자 하나, 아래 상자 한 줄, 꺾인 연결선. 아래 칸이 좁으면(항목 제목 4자 미만) None."""
    m = len(kids)
    cw = min((w - (m - 1) * L.GAP) // m, w * 3 // 10)
    if cw < L._min_inner(4, ctx.item) + 2 * L.PAD:
        return None
    tw = min(w, max(cw, w // 3))
    top_h = _box_need(ctx, top, tw)
    kid_h = max(_box_need(ctx, kid, cw) for kid in kids)
    drop = 2 * L.GAP
    total = top_h + drop + kid_h
    if ctx.dry:
        return total
    fill = ctx.color("accent1")
    ctx.part = 0
    L._box(ctx, MSO_SHAPE.ROUNDED_RECTANGLE, x + (w - tw) // 2, y, tw, top_h, fill)
    _box_text(ctx, x + (w - tw) // 2, y, tw, top_h, top, fill, title_color=ctx.ink(fill))
    trunk, bar, below = x + w // 2, y + top_h + drop // 2, y + top_h + drop
    row = m * cw + (m - 1) * L.GAP
    line, surface = _line_color(ctx), ctx.surface
    for i, kid in enumerate(kids):
        ctx.part = i + 1
        kx = x + (w - row) // 2 + i * (cw + L.GAP)
        middle = kx + cw // 2
        if i == 0:
            _line(ctx, trunk, y + top_h, trunk, bar, line, 1.75)
        _line(ctx, trunk, bar, middle, bar, line, 1.75)
        _line(ctx, middle, bar, middle, below, line, 1.75)
        L._box(ctx, MSO_SHAPE.ROUNDED_RECTANGLE, kx, below, cw, kid_h, surface)
        _box_text(ctx, kx, below, cw, kid_h, kid, surface, title_color=ctx.accent_on(surface))
    ctx.part = None
    return total


def _tree_down(ctx: Any, top: dict, kids: list[dict], x: int, y: int, w: int, h: int) -> int:
    """좁은 쪽(세로): 위 상자 아래로 왼쪽 세로줄, 아래 상자를 들여 세로로 쌓고 가지 선으로 잇는다."""
    indent = 2 * L.GAP
    tw = w * 6 // 10 if kids else w
    top_h = _box_need(ctx, top, tw)
    kid_w = w - indent
    heights = [_box_need(ctx, kid, kid_w) for kid in kids]
    step = L.GAP // 2
    total = top_h + sum(heights) + len(kids) * step
    if ctx.dry:
        return total
    fill = ctx.color("accent1")
    ctx.part = 0
    L._box(ctx, MSO_SHAPE.ROUNDED_RECTANGLE, x, y, tw, top_h, fill)
    _box_text(ctx, x, y, tw, top_h, top, fill, title_color=ctx.ink(fill))
    spine = x + indent // 2
    line, surface = _line_color(ctx), ctx.surface
    ky = y + top_h + step
    previous = y + top_h
    for i, (kid, kid_h) in enumerate(zip(kids, heights)):
        ctx.part = i + 1
        middle = ky + kid_h // 2
        _line(ctx, spine, previous, spine, middle, line, 1.75)
        _line(ctx, spine, middle, x + indent, middle, line, 1.75)
        L._box(ctx, MSO_SHAPE.ROUNDED_RECTANGLE, x + indent, ky, kid_w, kid_h, surface)
        _box_text(ctx, x + indent, ky, kid_w, kid_h, kid, surface, title_color=ctx.accent_on(surface))
        previous = middle
        ky += kid_h + step
    ctx.part = None
    return total


def _hierarchy(ctx: Any, spec: dict, x: int, y: int, w: int, h: int) -> int:
    """첫 항목이 위 상자, 나머지가 아래 상자. 가로 한 줄이 들어가면 가로, 아니면 세로(들어가는 것이 없으면 낮은 쪽)."""
    items = _filled(L._items(spec))
    if not items:
        return 0
    top, kids = items[0], items[1:]
    candidates: list[Callable[[], int | None]] = []
    if kids:
        candidates.append(lambda: _tree_across(ctx, top, kids, x, y, w, h))
    candidates.append(lambda: _tree_down(ctx, top, kids, x, y, w, h))
    heights = [L._dry_run(ctx, fn) for fn in candidates]
    usable = [i for i, height in enumerate(heights) if height is not None]
    fitting = [i for i in usable if heights[i] <= h]  # type: ignore[operator]
    chosen = fitting[0] if fitting else min(usable, key=lambda i: heights[i])  # type: ignore[arg-type, return-value]
    return candidates[chosen]()  # type: ignore[return-value]


# ---------------------------------------------------------------- 2×2·전후

def _matrix(ctx: Any, spec: dict, x: int, y: int, w: int, h: int) -> int:
    """2×2 칸(항목 순서: 왼쪽 위·오른쪽 위·왼쪽 아래·오른쪽 아래). `axes`=[가로축, 세로축]이 있으면 왼쪽에 위로 가는
    세로축 화살표와 그 위 이름, 아래에 오른쪽으로 가는 가로축 화살표와 그 아래 오른쪽 끝 이름."""
    items = _filled(L._items(spec))
    n = len(items)
    if not n:
        return 0
    raw = spec.get("axes")
    axes = [str(a or "").strip() for a in raw[:2]] if isinstance(raw, (list, tuple)) and len(raw) >= 2 else []
    if not all(axes):
        axes = []
    gap = L.GAP // 3
    cols = 2 if n > 1 else 1
    rows = ceil(n / cols)
    grid_x = x + (L.GAP if axes else 0)
    grid_w = w - (L.GAP if axes else 0)
    cw = (grid_w - (cols - 1) * L.GAP) // cols
    natural = max(_box_need(ctx, item, cw) for item in items)
    y_label = ctx.measure(axes[1], ctx.body, grid_w // 2, major=True) if axes else 0
    x_label = ctx.measure(axes[0], ctx.body, grid_w // 2, major=True) if axes else 0
    above = y_label + gap if axes else 0
    below = 2 * gap + x_label if axes else 0
    ch = max(natural, min((h - above - below - (rows - 1) * L.GAP) // rows, natural * 3 // 2))
    grid_h = rows * ch + (rows - 1) * L.GAP
    total = above + grid_h + below
    if ctx.dry:
        return total
    grid_y = y + above
    if axes:
        ctx.part = None
        origin_x, origin_y = x + L.GAP // 3, grid_y + grid_h + gap
        L._arrow(ctx, origin_x, origin_y, origin_x, grid_y)
        L._arrow(ctx, origin_x, origin_y, grid_x + grid_w, origin_y)
        ink = ctx.bg_ink()
        L._text(ctx, x, y, grid_w // 2, y_label, axes[1], ctx.body, ink, bold=True, major=True)
        L._text(ctx, grid_x + grid_w - grid_w // 2, origin_y + gap, grid_w // 2, x_label, axes[0], ctx.body, ink,
                bold=True, major=True, align=PP_ALIGN.RIGHT)
    fill = ctx.surface
    for i, item in enumerate(items):
        ctx.part = i
        cx, cy = grid_x + (i % cols) * (cw + L.GAP), grid_y + (i // cols) * (ch + L.GAP)
        L._box(ctx, MSO_SHAPE.ROUNDED_RECTANGLE, cx, cy, cw, ch, fill)
        _box_text(ctx, cx, cy, cw, ch, item, fill, title_color=ctx.accent_on(fill))
    ctx.part = None
    return total


def _before_after(ctx: Any, spec: dict, x: int, y: int, w: int, h: int) -> int:
    """왼쪽 전(옅은 채움), 오른쪽 후(강조색 채움), 가운데 오른쪽 화살표. 값이 있으면 크게 보인다."""
    items = _filled(L._items(spec))[:2]
    if not items:
        return 0
    arrow = ctx.circle
    pw = (w - arrow - 2 * L.GAP) // 2
    value_pt = ctx.kpi_pt * 2 // 3
    natural = max(_box_need(ctx, item, pw, value_pt=value_pt) for item in items)
    ph = max(natural, min(h, natural * 3 // 2))
    if ctx.dry:
        return ph
    for i, item in enumerate(items):
        ctx.part = i
        px = x + i * (pw + arrow + 2 * L.GAP)
        fill = ctx.surface if i == 0 else ctx.color("accent1")
        title = ctx.ink(fill) if i else ctx.accent_on(fill)
        L._box(ctx, MSO_SHAPE.ROUNDED_RECTANGLE, px, y, pw, ph, fill)
        _box_text(ctx, px, y, pw, ph, item, fill, title_color=title, value_pt=value_pt)
        if i == 1:
            arrow_h = arrow * 3 // 4
            L._box(ctx, MSO_SHAPE.RIGHT_ARROW, x + pw + L.GAP, y + (ph - arrow_h) // 2, arrow, arrow_h,
                   ctx.color("accent1"))
    ctx.part = None
    return ph


BLOCKS: dict[str, Callable[..., int]] = {
    "cycle": _cycle, "funnel": _funnel, "pyramid": _pyramid, "hierarchy": _hierarchy, "hub": _hub,
    "matrix": _matrix, "before_after": _before_after}

from . import pptx_layouts as L  # noqa: E402  (서로 가져오기: 위 정의를 마친 뒤 가져온다)
