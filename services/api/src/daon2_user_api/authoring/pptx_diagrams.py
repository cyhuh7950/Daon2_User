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
_LABEL_MAX, _CENTER_MAX = 22, 26  # 도식을 키워도 이름표·가운데 말이 제목(24~32pt)보다 커 보이지 않게 하는 상한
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


def _label_w(pt: float, chars: int) -> int:
    """이름표 폭: chars자(측정 오차 여유 20%: 딱 맞는 폭은 측정에서 줄바꿈된다)."""
    return int(chars * 1.2 * pt * _EMU_PT) + 2 * _INSET_LR


def _label_need(ctx: Any, item: dict, width: int, pt: float | None = None, sub_pt: float | None = None) -> int:
    head, sub = _head(item)
    height = ctx.measure(head, pt or ctx.body, width, major=True) if head else 0
    return height + (ctx.measure(sub, sub_pt or ctx.label_pt, width) if sub else 0)


def _capped(ctx: Any, pt: int, limit: int) -> int:
    """스튜디오 모양(`ctx.figures`)에서만 글자 크기 상한을 건다."""
    return min(pt, limit) if ctx.figures else pt


def _label(ctx: Any, x: int, y: int, width: int, item: dict, align: Any, color: str, pt: float | None = None,
           sub_pt: float | None = None) -> None:
    head, sub = _head(item)
    pt, sub_pt = pt or ctx.body, sub_pt or ctx.label_pt
    # 옆 이름표는 어림한 줄 수보다 적게 나와도 짝이 되는 도형의 가운데에 온다(스튜디오 모양)
    middle = MSO_ANCHOR.MIDDLE if ctx.figures and not sub and align != PP_ALIGN.CENTER else MSO_ANCHOR.TOP
    if head:
        head_h = ctx.measure(head, pt, width, major=True)
        L._text(ctx, x, y, width, head_h, head, pt, color, bold=True, major=True, align=align,
                anchor=middle)
        y += head_h
    if sub:
        L._text(ctx, x, y, width, ctx.measure(sub, sub_pt, width), sub, sub_pt, color, align=align)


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

def _side(angle: float, below: bool = False) -> str:
    """이름표 쪽. below(세로로 긴 영역)면 옆에 두지 않고 위쪽 마디는 위, 나머지는 아래(옆 마디는 바깥쪽으로 비켜
    호·선과 겹치지 않게)."""
    if below:
        if sin(angle) < -0.5 or abs(cos(angle)) < _SIDE:
            return "top" if sin(angle) < 0 else "bottom"
        return "below_right" if cos(angle) > 0 else "below_left"
    if abs(cos(angle)) < _SIDE:
        return "top" if sin(angle) < 0 else "bottom"
    return "right" if cos(angle) > 0 else "left"


def _ring_boxes(n: int, radius: int, d: int, gap: int, lw: int, lhs: list[int], phase: float = 0.0,
                below: bool = False, arcs: int = 0) -> list[tuple]:
    """가운데(0,0) 기준 마디·이름표 상자 (마디 x, 마디 y, 이름표 x, 이름표 y, 이름표 쪽). arcs(순환: 반지름 바깥으로 띠가
    차지하는 폭 + 틈, 0이면 허브)면 가로줄보다 위에 있는 옆 마디의 아래 이름표를 띠 바깥(반지름 + arcs)에서 시작해, 그 아래로
    바깥쪽에 불룩한 띠 호와 겹치지 않게 한다."""
    out = []
    for i in range(n):
        angle = -pi / 2 + 2 * pi * (i + phase) / n
        nx, ny = int(radius * cos(angle)) - d // 2, int(radius * sin(angle)) - d // 2
        side = _side(angle, below)
        outer = radius + arcs if arcs and sin(angle) < 0 else 0
        if side == "below_right":
            lx, ly = max(nx + d // 2, outer), ny + d + gap
        elif side == "below_left":
            lx, ly = min(nx + d // 2, -outer) - lw, ny + d + gap
        elif side == "top":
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


_SCALES = (2.0, 1.8, 1.6, 1.4, 1.2, 1.0)  # 마디 지름 배율(아이콘 원 기준). 큰 것부터 들어가는지 본다
_BAND = 16  # 순환 띠 호 두께 = 마디 지름의 16%(견본: 굵은 연한 띠 + 화살촉)
_HEAD_LEN, _HEAD_W = 17, 20  # 화살촉 길이·밑변 = 띠 두께의 1.7배·2.0배(10분의 1 단위)


def _grow(base: float, k: float, share: float) -> int:
    """배율 k의 share만큼 키운 글자 크기(내림)."""
    return int(base * (1 + (k - 1) * share))


def _ring_plan(ctx: Any, items: list[dict], center: str, hub: bool, k: float, chars: int, spoke: int) -> dict:
    """배율 k·이름표 chars자 폭일 때의 크기들과 최소 반지름. spoke는 허브 가운데 원과 마디 사이(잇는 선 자리)."""
    d = int(L._icon_size(ctx) * k)
    pt = _capped(ctx, _grow(ctx.body, k, 0.4), _LABEL_MAX)
    sub_pt = ctx.label_pt if ctx.figures else _grow(ctx.label_pt, k, 0.4)
    lw = _label_w(pt, chars)
    lhs = [_label_need(ctx, item, lw, pt, sub_pt) for item in items]
    # 순환 가운데 말은 짧으면(4자 이하) 크게, 길면 항목 제목 크기 +2
    base = ctx.item if hub else ctx.item + (8 if L._units(center) <= 4 else 2)
    center_pt = _capped(ctx, _grow(base, k, 0.5), _CENTER_MAX)
    core = cw = ch = 0  # 가운데 말(허브는 가운데 원)의 반지름, 가운데 말 상자 폭·높이
    if center:
        # 원 글 영역은 안에 든 네모(지름의 70%)이므로 반지름은 글 상자 긴 변의 0.71배.
        # 허브 가운데 원은 작게(한 줄 3자에서 줄바꿈) 두어 잇는 선이 보이게 한다. 순환은 4자에서 줄바꿈
        limit = 3 if hub else 4
        cw = min(int(L._units(center) * 1.1 * center_pt * _EMU_PT), int(limit * 1.1 * center_pt * _EMU_PT))
        cw += 2 * _INSET_LR
        ch = ctx.measure(center, center_pt, cw, major=True)
        core = max(d * 3 // 4, max(cw, ch) * 71 // 100 + L.PAD // 2) if hub else int(hypot(cw, ch)) // 2
    n = len(items)
    # 이웃 마디 사이: 순환은 호와 삼각형이 보이도록 지름의 60%, 허브는 간격 하나
    spacing = d * 6 // 10 if not hub else L.GAP
    chord = int((d + spacing) / (2 * sin(pi / n))) + 1 if n > 1 else 0
    band = 0 if hub else max(d * _BAND // 100, 2)  # 순환 띠 호 두께(짝수: 반지름 양쪽으로 같게)
    band -= band % 2
    # 가운데 말과 마디 사이: 허브는 잇는 선이 보이게 spoke(간격 둘, 좁으면 하나까지), 순환은 작은 틈 하나
    r_min = max(chord, core + (spoke if hub else L.GAP // 3) + d // 2, d)
    return {"d": d, "pt": pt, "sub_pt": sub_pt, "lw": lw, "lhs": lhs, "center_pt": center_pt, "core": core,
            "cw": cw, "ch": ch, "r_min": r_min, "k": k, "band": band}


def _ring(ctx: Any, spec: dict, x: int, y: int, w: int, h: int, *, hub: bool) -> int:
    """원 둘레 마디(12시부터 시계 방향) + 바깥쪽 이름표. 순환은 마디 사이를 화살 호로, 허브는 가운데에서 선으로 잇는다.

    도식이 장의 주인공이므로 영역에 맞춰 키운다: 이름표가 줄바꿈되지 않는 폭부터 좁혀 가며(최대 8자, 최소 3자),
    그 폭마다 마디 배율 2.0→1.0 중 들어가는 가장 큰 배율을 고른다(이름표·가운데 말 글자도 함께 커진다). 반지름은 그
    크기로 영역에 들어가는 가장 큰 값. 가장 작은 크기로도 가로가 넘치면 영역 높이보다 큰 값을 돌려줘 넘침으로 보고한다."""
    items = _filled(L._items(spec, True))
    n = len(items)
    if not n:
        return 0
    center = str(spec.get("center") or "").strip()
    gap = L.GAP // 3

    def outer(plan: dict) -> int:
        """순환 띠가 반지름 바깥으로 차지하는 폭 + 틈(이름표가 띠와 떨어지게). 허브는 0."""
        return 0 if hub else plan["band"] // 2 + gap

    def extent(plan: dict, radius: int) -> tuple[int, int, int, int]:
        # 순환의 띠 호는 원 전체 크기 틀(±(반지름 + 띠 두께/2))에 그려지므로 그 틀도 영역 안에 둔다
        core = plan["core"] if hub else max(plan["core"], radius + plan["band"] // 2)
        boxes = _ring_boxes(n, radius, plan["d"], gap, plan["lw"], plan["lhs"], plan["phase"], plan["below"],
                            outer(plan))
        return _ring_extent(boxes, plan["d"], plan["lw"], plan["lhs"], core)

    def clear(plan: dict, radius: int) -> bool:
        """이름표가 마디·가운데 말·다른 이름표와 겹치지 않는가(상자 기준)."""
        d, lw, core = plan["d"], plan["lw"], plan["core"]
        boxes = _ring_boxes(n, radius, d, gap, lw, plan["lhs"], plan["phase"], plan["below"], outer(plan))
        labels = [(lx, ly, lx + lw, ly + lh) for (_, _, lx, ly, _), lh in zip(boxes, plan["lhs"]) if lh]
        solids = [(nx, ny, nx + d, ny + d) for nx, ny, *_ in boxes]
        if core and hub:
            solids.append((-core, -core, core, core))
        if not hub and plan["cw"]:  # 순환 가운데 말 상자도 마디와 겹치지 않게
            labels.append((-(plan["cw"] // 2), -(plan["ch"] // 2), plan["cw"] - plan["cw"] // 2,
                           plan["ch"] - plan["ch"] // 2))
        for i, a in enumerate(labels):
            for b in solids + labels[i + 1:]:
                if min(a[2], b[2]) > max(a[0], b[0]) and min(a[3], b[3]) > max(a[1], b[1]):
                    return False
        return True

    def fits(plan: dict, radius: int) -> bool:
        x1, y1, x2, y2 = extent(plan, radius)
        return x2 - x1 <= w and y2 - y1 <= h and clear(plan, radius)

    longest = max(max(int(L._units(_head(item)[0]) + 0.99) for item in items), 3)

    def choose(widest: int, spoke: int) -> dict | None:
        # 첫 마디는 12시. 위·아래 마디의 이름표가 세로로 넘치면 반 칸 돌려(위·아래 마디 없이) 이름표를 옆에 둔다.
        # 옆 이름표 때문에 가로가 좁으면(A4 세로) 이름표를 마디 아래(위쪽 마디는 위)에 둬 더 크게 그린다.
        for chars in range(min(longest, widest), 2, -1):
            for k in _SCALES:
                plan = _ring_plan(ctx, items, center, hub, k, chars, spoke)
                for phase, below in ((0.0, False), (0.5, False), (0.0, True), (0.5, True)):
                    plan = {**plan, "phase": phase, "below": below}
                    if fits(plan, plan["r_min"]):
                        return plan
        return None

    chosen = choose(8, 2 * L.GAP)
    if chosen is None and ctx.body <= L.BODY_PT:
        # 가장 작은 글자에서도 안 들어가면 이름표를 한 줄로 펴 보고(세로를 아낀다), 허브는 잇는 선도 조금 줄인다
        chosen = choose(12, 2 * L.GAP) or (choose(12, L.GAP * 3 // 2) or choose(12, L.GAP) if hub else None)
    plan = chosen or {**_ring_plan(ctx, items, center, hub, 1.0, 3, 2 * L.GAP), "phase": 0.0, "below": False}
    phase = plan["phase"]
    radius = plan["r_min"]
    if chosen:
        low, high = radius, max(w, h)
        while low < high:
            middle = (low + high + 1) // 2
            low, high = (middle, high) if fits(plan, middle) else (low, middle - 1)
        radius = low
    x1, y1, x2, y2 = extent(plan, radius)
    need = y2 - y1 if chosen else max(y2 - y1, h + 1)  # 가로만 넘쳐도 넘침으로 보고(장 나누기)
    if ctx.dry:
        return need
    d, lw, lhs, core = plan["d"], plan["lw"], plan["lhs"], plan["core"]
    cx, cy = x + (w - (x2 - x1)) // 2 - x1, y - y1
    line = _line_color(ctx)
    ink = ctx.bg_ink()
    ctx.part = None
    if center and hub:
        fill = ctx.color("dk2")
        shape = L._box(ctx, MSO_SHAPE.OVAL, cx - core, cy - core, 2 * core, 2 * core, fill)
        frame = shape.text_frame
        frame.margin_left = frame.margin_right = frame.margin_top = frame.margin_bottom = 0
        L._write(frame, center, plan["center_pt"], ctx.ink(fill), bold=True, major=True, align=PP_ALIGN.CENTER,
                 anchor=MSO_ANCHOR.MIDDLE)
    elif center:
        color = ink if ctx.dark else ctx.accent_on(ctx.color("lt1"))
        L._text(ctx, cx - plan["cw"] // 2, cy - plan["ch"] // 2, plan["cw"], plan["ch"], center, plan["center_pt"],
                color, bold=True, major=True, align=PP_ALIGN.CENTER, anchor=MSO_ANCHOR.MIDDLE)
    trim = degrees(asin(min(1.0, (d / 2 + gap) / radius)))
    step = 360 / n
    aligns = {"top": PP_ALIGN.CENTER, "bottom": PP_ALIGN.CENTER, "right": PP_ALIGN.LEFT, "left": PP_ALIGN.RIGHT,
              "below_right": PP_ALIGN.LEFT, "below_left": PP_ALIGN.RIGHT}
    weight = 2.25 * min(plan["k"], 1.6)
    boxes = _ring_boxes(n, radius, d, gap, lw, lhs, phase, plan["below"], outer(plan))
    band_color, head_color = _mix(ctx.surface, ctx.color("accent1"), 0.3), ctx.color("accent1")
    for i, (item, (nx, ny, lx, ly, side_name)) in enumerate(zip(items, boxes)):
        ctx.part = i
        angle = -pi / 2 + 2 * pi * (i + phase) / n
        if hub:
            start = core + gap if center else 0
            end = radius - d // 2 - gap
            _line(ctx, cx + int(start * cos(angle)), cy + int(start * sin(angle)), cx + int(end * cos(angle)),
                  cy + int(end * sin(angle)), line, weight)
        elif n > 1 and step - 2 * trim > 4:
            # 앞 마디(i-1)에서 이 마디로 오는 호(마지막 호는 처음 마디로 돌아온다)
            begin = -90 + step * (i - 1 + phase) + trim
            _band_arrow(ctx, cx, cy, radius, begin, step - 2 * trim, plan["band"], band_color, head_color)
        fill = ctx.color(_ACCENTS[i % len(_ACCENTS)])
        if not L._icon_disc(ctx, cx + nx, cy + ny, d, item["icon"], fill):
            L._circle(ctx, cx + nx, cy + ny, str(i + 1), d, _grow(ctx.item, plan["k"], 0.6))
        if lhs[i]:
            _label(ctx, cx + lx, cy + ly, lw, item, aligns[side_name], ink, plan["pt"], plan["sub_pt"])
    ctx.part = None
    return need


def _band_arrow(ctx: Any, cx: int, cy: int, radius: int, start: float, span: float, band: int, band_color: str,
                head_color: str) -> None:
    """원(가운데 cx·cy, 반지름) 둘레를 start°부터 시계 방향으로 span°만큼 도는 굵은 띠 화살표(0°=3시): 채운 띠 호
    (blockArc, 반지름을 가운데로 두께 band) + 끝의 채운 화살촉(삼각형, 진행 방향으로 돌림). 호가 짧으면 화살촉을 줄여
    띠가 호 길이의 1/3 이상 남게 한다. 띠 틀은 늘 ±(반지름 + band/2)(높이 계산 `extent`와 같다)."""
    length = radius * span * pi / 180  # 호 길이
    head = min(band * _HEAD_LEN // 10, int(length * 2 / 3))
    head_w = max(head * _HEAD_W // _HEAD_LEN, band)
    head_deg = degrees(head / radius)
    outer = radius + band // 2
    shape = L._box(ctx, MSO_SHAPE.BLOCK_ARC, cx - outer, cy - outer, 2 * outer, 2 * outer, band_color)
    if shape is not None:  # 각도 조정값은 1/60000°, python-pptx는 1/100000 단위로 적는다
        shape.adjustments[0] = (start % 360) * 0.6
        shape.adjustments[1] = ((start + span - head_deg) % 360) * 0.6
        shape.adjustments[2] = band / (2 * outer)
    mid = start + span - head_deg / 2  # 화살촉 가운데 각도
    hx, hy = cx + int(radius * cos(mid * pi / 180)), cy + int(radius * sin(mid * pi / 180))
    tip = L._box(ctx, MSO_SHAPE.ISOSCELES_TRIANGLE, hx - head_w // 2, hy - head // 2, head_w, head, head_color)
    if tip is not None:
        tip.rotation = (mid + 180) % 360  # 꼭짓점(기본 위쪽)을 시계 방향 진행 쪽으로


def _cycle(ctx: Any, spec: dict, x: int, y: int, w: int, h: int) -> int:
    return _ring(ctx, spec, x, y, w, h, hub=False)


def _hub(ctx: Any, spec: dict, x: int, y: int, w: int, h: int) -> int:
    return _ring(ctx, spec, x, y, w, h, hub=True)


# ---------------------------------------------------------------- 깔때기·피라미드(층)

def _layers(ctx: Any, spec: dict, x: int, y: int, w: int, h: int, *, funnel: bool) -> int:
    """사다리꼴 층을 위에서부터 쌓는다. 깔때기는 위가 넓고(사다리꼴 180° 회전) 층 안에 값, 오른쪽에 이름표.
    피라미드는 아래가 넓고 층 안에 이름표(설명은 오른쪽). 색은 lt2→accent1 단계(피라미드는 꼭대기가 진하다).
    가장 작은 글자에서도 넘치면 글자는 그대로 두고 층 안팎 여백을 줄이고, 그래도 넘치면 피라미드 꼭대기를 넓혀(이름표가
    덜 꺾인다) 넣는다."""
    items = _filled(L._items(spec))
    n = len(items)
    if not n:
        return 0
    if funnel:
        inside = [item["value"] or _head(item)[0] for item in items]
        sides = [{"title": item["title"] if item["value"] else "",
                  "text": item["text"] if item["value"] and item["title"] else ""} for item in items]
        in_pt = _capped(ctx, ctx.item * 3 // 2, _CENTER_MAX)  # 층 안 숫자가 주인공
    else:
        inside = [_head(item)[0] for item in items]
        sides = [{"title": "", "text": item["text"] if item["title"] else ""} for item in items]
        in_pt = ctx.item
    has_side = any(side["title"] or side["text"] for side in sides)
    if has_side:
        lw = w * 3 // 10 if any(side["text"] for side in sides) else \
            _label_w(ctx.body, min(max(max(L._units(side["title"]) for side in sides), 3), 8))
    else:
        lw = 0
    cap = 62 if has_side else (70 if funnel else 80)
    sw = min(w - (lw + L.GAP if has_side else 0), w * cap // 100)
    side_h = [_label_need(ctx, side, lw) if side["title"] or side["text"] else 0 for side in sides]
    # (층 사이 틈, 층 안 여백, 피라미드 꼭대기 폭 %): 둘째부터는 가장 작은 글자에서 넘칠 때만
    spacings = [(L.GAP // 3, L.PAD, 30)]
    if ctx.body <= L.BODY_PT:
        spacings += [(L.GAP // 6, L.PAD // 3, peak) for peak in ((30,) if funnel else (30, 42, 50))]
    for gap, pad, peak in spacings:
        top_w, bottom_w = (sw, sw * 34 // 100) if funnel else (sw * peak // 100, sw)

        def width_at(fraction: float) -> int:
            return int(top_w + (bottom_w - top_w) * fraction)

        text_w = [width_at((i + 0.5) / n) * 8 // 10 for i in range(n)]
        natural = max(max(ctx.measure(text, in_pt, text_w[i], major=True), side_h[i]) for i, text in enumerate(inside))
        natural = max(natural + pad, ctx.circle)
        if n * natural + (n - 1) * gap <= h:
            break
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

_TREE_GROW = 2  # 계층도 상자·간격을 영역에 맞춰 키우는 상한(자연 높이의 배수)


def _words_fit(ctx: Any, item: dict, width: int) -> bool:
    """상자(폭 width) 안에서 낱말이 중간에 끊기지 않는가(제목은 항목 제목 크기, 설명은 본문 크기, 측정 여유 20%)."""
    inner = width - 2 * L.PAD - 2 * _INSET_LR
    for text, pt in ((item["title"], ctx.item), (item["text"], ctx.body)):
        if any(L._units(word) * 1.2 * pt * _EMU_PT > inner for word in text.split()):
            return False
    return True


def _scaler(natural: int, h: int) -> Callable[[int], int]:
    """자연 높이 natural을 영역 h까지(상한 _TREE_GROW배) 늘리는 내림 배율. 늘린 값의 합은 h를 넘지 않는다."""
    if natural <= 0 or natural >= h:
        return lambda value: value
    target = min(h, natural * _TREE_GROW)
    return lambda value: value * target // natural


def _tree_across(ctx: Any, top: dict, kids: list[dict], x: int, y: int, w: int, h: int, *,
                 strict: bool = True) -> int | None:
    """위 상자 하나, 아래 상자 한 줄, 꺾인 연결선. 아래 칸이 좁거나(항목 제목 4자 미만) 낱말이 칸 안에서 끊기면(strict)
    None."""
    m = len(kids)
    cw = min((w - (m - 1) * L.GAP) // m, w * 3 // 10)
    if cw < L._min_inner(4, ctx.item) + 2 * L.PAD:
        return None
    tw = min(w, max(cw, w // 3))
    if strict and not all(_words_fit(ctx, item, width) for item, width in [(top, tw)] + [(kid, cw) for kid in kids]):
        return None
    grow = _scaler(_box_need(ctx, top, tw) + 2 * L.GAP + max(_box_need(ctx, kid, cw) for kid in kids), h)
    top_h = grow(_box_need(ctx, top, tw))
    kid_h = grow(max(_box_need(ctx, kid, cw) for kid in kids))
    drop = grow(2 * L.GAP)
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
    kid_w = w - indent
    natural = [_box_need(ctx, kid, kid_w) for kid in kids]
    grow = _scaler(_box_need(ctx, top, tw) + sum(natural) + len(kids) * (L.GAP // 2), h)
    top_h = grow(_box_need(ctx, top, tw))
    heights = [grow(height) for height in natural]
    step = grow(L.GAP // 2)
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
    """첫 항목이 위 상자, 나머지가 아래 상자. 가로 한 줄이 들어가고 낱말이 끊기지 않으면 가로, 아니면 세로(들어가는
    것이 없으면 낱말이 끊기는 가로, 그래도 없으면 낮은 쪽). 상자·간격은 영역에 맞춰 자연 높이의 2배까지 키운다."""
    items = _filled(L._items(spec))
    if not items:
        return 0
    top, kids = items[0], items[1:]
    candidates: list[Callable[[], int | None]] = []
    if kids:
        candidates.append(lambda: _tree_across(ctx, top, kids, x, y, w, h))
    candidates.append(lambda: _tree_down(ctx, top, kids, x, y, w, h))
    if kids:  # 세로로도 넘치면 낱말이 끊겨도 가로 한 줄(넘침보다 낫다)
        candidates.append(lambda: _tree_across(ctx, top, kids, x, y, w, h, strict=False))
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
    value_pt = ctx.kpi_pt * 5 // 6 if ctx.figures else ctx.kpi_pt * 2 // 3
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
