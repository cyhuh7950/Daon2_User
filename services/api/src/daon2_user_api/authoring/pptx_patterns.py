"""PPTX 슬라이드 구성 유형 분류와 슬롯(WO-N11 ③ 작업 3, 설계 §5.3-B1).

학습 PPTX·제공 템플릿의 슬라이드를 기하 규칙으로 구성 유형(`PATTERN_TYPES`)에 나누고, 패턴 슬라이드의 글 상자마다
역할·읽는 순서·반복 묶음 번호·상속을 푼 위치와 글자 크기(슬롯)를 계산한다. 순수 함수, DB 없음.

글자 내용은 숫자 강조(kpi) 판단에만 쓴다. 템플릿에 남긴 패턴 슬라이드는 글자를 비우므로 다시 분류하지 않고,
남길 때 슬라이드 이름(`p:cSld/@name`)에 `daon:pattern:<유형>`을 적어 `pattern_type_of`로 읽는다. `slots_of`는
이 이름이 있으면 그 유형으로 슬롯을 계산한다(비운 kpi 슬라이드는 빈 큰 글 상자를 숫자 자리로 본다).

규칙(문턱값):
- 같은 크기: 폭·높이가 각각 큰 쪽의 ±10% 안.
- 반복 상자 후보: 자리표시자가 아닌(또는 제목·바닥글이 아닌 자리표시자) 도형·묶음 중 폭 ≥ 슬라이드 폭 8%,
  높이 ≥ 슬라이드 높이 5%, 넓이 ≤ 슬라이드 60%(배경판 제외). 선·커넥터·그림·표·차트는 후보가 아니다.
- 한 줄: 가로 줄은 중심 높이 차가 상자 높이의 25% 이하이고 서로 겹치지 않음, 세로 줄은 같은 방식으로 가로.
- 우선순위: table → steps → timeline → (kpi | grid → compare → cards) → icon_rows → None. 격자·비교·카드 반복
  구조가 있으면 반복 상자마다 큰 숫자가 하나씩 들었을 때만 kpi로 본다(숫자 카드).
- 본문 글자 크기(kpi 기준): 제목 줄처럼 보이는 글 상자(슬라이드 위 20% 안에서 시작하고 폭 ≥ 슬라이드 50%)와
  각주(슬라이드 아래 15% 안에서 시작)를 뺀 글 상자 글자 크기의 최빈값(같으면 작은 값), 18pt 이하로.
"""
from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Any

from lxml import etree

from .pptx_geometry import Frame, resolve_font_name, resolve_font_pt, resolve_frame, theme_fonts

PATTERN_TYPES = ("cards", "icon_rows", "steps", "timeline", "compare", "grid", "kpi", "table")
PATTERN_NAME_PREFIX = "daon:pattern:"
ROLES = ("title", "item_title", "item_text", "value", "label")

_A = "http://schemas.openxmlformats.org/drawingml/2006/main"
_P = "http://schemas.openxmlformats.org/presentationml/2006/main"
_TABLE_URI = "http://schemas.openxmlformats.org/drawingml/2006/table"

_SAME_SIZE = 0.10
_ROW_TOLERANCE = 0.25
_BOX_MIN_W = 0.08
_BOX_MIN_H = 0.05
_BOX_MAX_AREA = 0.60
_ARROWS = frozenset(("rightArrow", "chevron", "homePlate"))
_LINES = frozenset(("line", "straightConnector1"))
_TITLE_TYPES = frozenset(("title", "ctrTitle"))
_SKIP_PLACEHOLDERS = frozenset(("ftr", "dt", "sldNum", "hdr"))
# 큰 숫자: 부호·숫자·쉼표·소수점, 뒤에 %·+·짧은 단위(억·배·건 등). 01·02 같은 서수는 숫자 강조가 아니다.
_NUMBER = re.compile(r"^[+\-~±]?\d[\d,.]*\s*[%％]?\s*[+]?\s*[가-힣A-Za-z]{0,3}[+]?$")
_ORDINAL = re.compile(r"^0\d+$")
_KPI_RATIO = 2.0
_BODY_DEFAULT_PT = 18.0
_HEAD_BAND = 0.20  # 머리 띠: 이 높이 안에서 끝나는 글 상자는 가까운 묶음에 넣지 않는다
_CROSS_MARGIN = 0.10  # 가까운 묶음에 넣을 때 교차 방향 여유(슬라이드 교차 길이 비율)
_COUNTS = {"cards": (2, 4), "icon_rows": (3, 4), "steps": (3, 6), "timeline": (3, 6), "kpi": (1, 4)}


@dataclass(frozen=True)
class Slot:
    role: str
    order: int
    group: int | None
    frame: Frame
    font_pt: float
    font_name: str


@dataclass
class _Item:
    shape: Any
    element: Any
    x: int
    y: int
    w: int
    h: int
    kind: str  # box·line·arrow·picture·table·other
    prst: str | None = None
    ph_type: str | None = None

    @property
    def cx(self) -> float:
        return self.x + self.w / 2

    @property
    def cy(self) -> float:
        return self.y + self.h / 2

    @property
    def area(self) -> int:
        return self.w * self.h


@dataclass
class _Leaf:
    """글 상자(묶음 안 포함). frame은 묶음 변환을 푼 절대 위치."""
    shape: Any
    frame: Frame
    font_pt: float
    text: str
    has_runs: bool
    is_title: bool
    top: Any  # 이 글 상자가 속한 맨 위 도형 요소(묶음이면 묶음)

    @property
    def cx(self) -> float:
        return self.frame.x + self.frame.w / 2

    @property
    def cy(self) -> float:
        return self.frame.y + self.frame.h / 2


@dataclass
class _Analysis:
    kind: str | None
    members: list  # 반복 묶음(_Item 또는 _Leaf), 읽는 순서
    axis: str  # row·col·grid·none
    leaves: list


# ---------------------------------------------------------------- 공통

def _local(tag: object) -> str:
    return etree.QName(tag).localname if isinstance(tag, str) else ""


def _slide_size(slide: Any) -> tuple[int, int]:
    presentation = slide.part.package.presentation_part.presentation
    return int(presentation.slide_width or 9144000), int(presentation.slide_height or 6858000)


def _ph_type(element: Any) -> str | None:
    found = etree._Element.xpath(element, "./*[1]/p:nvPr/p:ph", namespaces={"p": _P})
    if not found:
        return None
    return found[0].get("type") or "body"


def _prst(element: Any) -> str | None:
    geom = element.find(f"{{{_P}}}spPr/{{{_A}}}prstGeom")
    return geom.get("prst") if geom is not None else None


def _group_prst(element: Any) -> str | None:
    """묶음의 대표 모양: 가장 큰 자식 도형의 prst."""
    best, best_area = None, -1
    for child in element.iter(f"{{{_P}}}sp"):
        ext = child.find(f"{{{_P}}}spPr/{{{_A}}}xfrm/{{{_A}}}ext")
        area = int(ext.get("cx", 0)) * int(ext.get("cy", 0)) if ext is not None else 0
        if area > best_area:
            best, best_area = _prst(child), area
    return best


def _same_size(a: Any, b: Any) -> bool:
    return (abs(a.w - b.w) <= _SAME_SIZE * max(a.w, b.w, 1)
            and abs(a.h - b.h) <= _SAME_SIZE * max(a.h, b.h, 1))


def _items(slide: Any) -> list[_Item]:
    """맨 위 도형들(묶음은 하나로)."""
    out: list[_Item] = []
    for shape in slide.shapes:
        element = shape._element
        name = _local(element.tag)
        frame = resolve_frame(shape)
        if frame is None:
            continue
        ph = _ph_type(element)
        item = _Item(shape, element, frame.x, frame.y, frame.w, frame.h, "other", ph_type=ph)
        if name == "cxnSp":
            item.kind = "line"
        elif name == "sp":
            item.prst = _prst(element)
            if ph in _TITLE_TYPES or ph in _SKIP_PLACEHOLDERS:
                item.kind = "other"
            elif item.prst in _LINES:
                item.kind = "line"
            elif item.prst in _ARROWS:
                item.kind = "arrow"
            else:
                item.kind = "box"
        elif name == "grpSp":
            item.prst = _group_prst(element)
            item.kind = "arrow" if item.prst in _ARROWS else "box"
        elif name == "pic":
            item.kind = "picture"
        elif name == "graphicFrame":
            data = element.find(f".//{{{_A}}}graphicData")
            item.kind = "table" if data is not None and data.get("uri") == _TABLE_URI else "other"
        out.append(item)
    return out


def _group_transform(group: Any) -> tuple[float, float, float, float, float, float] | None:
    xfrm = group.find(f"{{{_P}}}grpSpPr/{{{_A}}}xfrm")
    if xfrm is None:
        return None
    try:
        off, ext = xfrm.find(f"{{{_A}}}off"), xfrm.find(f"{{{_A}}}ext")
        ch_off, ch_ext = xfrm.find(f"{{{_A}}}chOff"), xfrm.find(f"{{{_A}}}chExt")
        sx = int(ext.get("cx")) / int(ch_ext.get("cx")) if int(ch_ext.get("cx")) else 1.0
        sy = int(ext.get("cy")) / int(ch_ext.get("cy")) if int(ch_ext.get("cy")) else 1.0
        return (int(off.get("x")), int(off.get("y")), int(ch_off.get("x")), int(ch_off.get("y")), sx, sy)
    except (AttributeError, TypeError, ValueError):
        return None


def _absolute(frame: Frame, groups: list[Any]) -> Frame:
    """묶음 안 도형의 위치를 바깥 묶음까지 풀어 슬라이드 좌표로."""
    x, y, w, h = float(frame.x), float(frame.y), float(frame.w), float(frame.h)
    for group in reversed(groups):  # 가장 안쪽 묶음부터
        t = _group_transform(group)
        if t is None:
            continue
        ox, oy, cx, cy, sx, sy = t
        x, y, w, h = ox + (x - cx) * sx, oy + (y - cy) * sy, w * sx, h * sy
    return Frame(round(x), round(y), round(w), round(h), frame.inset_l, frame.inset_t, frame.inset_r, frame.inset_b)


def _text_shapes(shapes: Any, groups: list[Any], top: Any | None):  # type: ignore[no-untyped-def]
    for shape in shapes:
        element = shape._element
        name = _local(element.tag)
        if name == "grpSp":
            yield from _text_shapes(shape.shapes, groups + [element], top if top is not None else element)
        elif name == "sp":
            yield shape, groups, top if top is not None else element


def _leaves(slide: Any) -> list[_Leaf]:
    out: list[_Leaf] = []
    for shape, groups, top in _text_shapes(slide.shapes, [], None):
        element = shape._element
        ph = _ph_type(element)
        if ph in _SKIP_PLACEHOLDERS or element.find(f"{{{_P}}}txBody") is None:
            continue
        frame = resolve_frame(shape)
        if frame is None:
            continue
        body = element.find(f"{{{_P}}}txBody")
        has_runs = body.find(f".//{{{_A}}}r") is not None or body.find(f".//{{{_A}}}fld") is not None
        text = "".join(node.text or "" for node in body.iter(f"{{{_A}}}t")).strip()
        out.append(_Leaf(shape, _absolute(frame, groups), resolve_font_pt(shape, 0), text, has_runs,
                         ph in _TITLE_TYPES, top))
    return out


def _reading_order(things: list, key=lambda thing: thing) -> list:  # type: ignore[no-untyped-def]
    """위→아래, 왼→오른. 위쪽이 첫 줄 높이의 절반 안이면 같은 줄로 본다."""
    remaining = sorted(things, key=lambda t: (_y(key(t)), _x(key(t))))
    ordered: list = []
    while remaining:
        first = remaining[0]
        limit = _y(key(first)) + max(_h(key(first)), 1) / 2
        row = [t for t in remaining if _y(key(t)) < limit]
        row.sort(key=lambda t: _x(key(t)))
        ordered.extend(row)
        taken = {id(t) for t in row}
        remaining = [t for t in remaining if id(t) not in taken]
    return ordered


def _x(thing: Any) -> float:
    return thing.frame.x if isinstance(thing, _Leaf) else thing.x


def _y(thing: Any) -> float:
    return thing.frame.y if isinstance(thing, _Leaf) else thing.y


def _h(thing: Any) -> float:
    return thing.frame.h if isinstance(thing, _Leaf) else thing.h


# ---------------------------------------------------------------- 배치

def _clusters(boxes: list) -> list[list]:
    clusters: list[list] = []
    for box in boxes:
        for cluster in clusters:
            if _same_size(cluster[0], box):
                cluster.append(box)
                break
        else:
            clusters.append([box])
    return [cluster for cluster in clusters if len(cluster) >= 2]


def _in_row(cluster: list) -> bool:
    ordered = sorted(cluster, key=lambda b: b.x)
    h = max(b.h for b in cluster)
    if max(b.cy for b in cluster) - min(b.cy for b in cluster) > _ROW_TOLERANCE * h:
        return False
    return all(b.x >= a.x + a.w * 0.9 for a, b in zip(ordered, ordered[1:]))


def _in_col(cluster: list) -> bool:
    ordered = sorted(cluster, key=lambda b: b.y)
    w = max(b.w for b in cluster)
    if max(b.cx for b in cluster) - min(b.cx for b in cluster) > _ROW_TOLERANCE * w:
        return False
    return all(b.y >= a.y + a.h * 0.9 for a, b in zip(ordered, ordered[1:]))


def _is_grid(cluster: list) -> bool:
    if len(cluster) != 4:
        return False
    ordered = sorted(cluster, key=lambda b: b.cy)
    top, bottom = sorted(ordered[:2], key=lambda b: b.x), sorted(ordered[2:], key=lambda b: b.x)
    if not (_in_row(top) and _in_row(bottom)):
        return False
    if bottom[0].y < top[0].y + top[0].h * 0.9:
        return False
    tolerance = _ROW_TOLERANCE * max(b.w for b in cluster)
    return all(abs(a.cx - b.cx) <= tolerance for a, b in zip(top, bottom))


def _count_ok(kind: str, n: int) -> bool:
    low, high = _COUNTS.get(kind, (1, 99))
    return low <= n <= high


def _links_between(cluster: list, items: list[_Item], axis: str) -> int:
    """반복 상자 사이(줄 띠 안, 첫 상자와 끝 상자 사이)에 있는 화살표·커넥터 수."""
    members = {id(b) for b in cluster}
    if axis == "row":
        lo, hi = min(b.x for b in cluster), max(b.x + b.w for b in cluster)
        top, bottom = min(b.y for b in cluster), max(b.y + b.h for b in cluster)
        inside = lambda i: lo <= i.cx <= hi and top <= i.cy <= bottom  # noqa: E731
    else:
        lo, hi = min(b.y for b in cluster), max(b.y + b.h for b in cluster)
        left, right = min(b.x for b in cluster), max(b.x + b.w for b in cluster)
        inside = lambda i: lo <= i.cy <= hi and left <= i.cx <= right  # noqa: E731
    return sum(1 for i in items if id(i) not in members and i.kind in ("line", "arrow") and inside(i))


def _timeline(items: list[_Item], slide_w: int, slide_h: int) -> list[_Item] | None:
    """가로선(슬라이드 폭 40% 이상) 위 같은 크기 점·날짜 상자 3~6개."""
    lines = [i for i in items if i.kind == "line" and i.w >= 0.4 * slide_w and i.h <= 0.05 * max(i.w, 1)]
    for line in lines:
        on_line = [i for i in items if i is not line and i.kind in ("box", "arrow", "picture")
                   and i.w <= 0.25 * slide_w and line.x <= i.cx <= line.x + line.w
                   and abs(i.cy - line.cy) <= max(i.h / 2, 0.03 * slide_h)]
        for cluster in _clusters(on_line):
            if _count_ok("timeline", len(cluster)) and _in_row(cluster):
                return sorted(cluster, key=lambda b: b.x)
    return None


def _body_area(items: list[_Item], slide_w: int, slide_h: int) -> int:
    titles = [i for i in items if i.ph_type in _TITLE_TYPES]
    bottom = max((i.y + i.h for i in titles), default=0)
    return slide_w * max(slide_h - bottom, slide_h // 2)


def _headline(leaf: _Leaf, slide_w: int, slide_h: int) -> bool:
    return leaf.frame.y < 0.2 * slide_h and leaf.frame.w >= 0.5 * slide_w


def _footnote(leaf: _Leaf, slide_h: int) -> bool:
    return leaf.frame.y >= 0.85 * slide_h


def _kpi(leaves: list[_Leaf], slide_w: int, slide_h: int, *, allow_empty: bool = False) -> list[_Leaf]:
    """본문의 2배 이상 큰 숫자 글 상자. allow_empty면(비운 kpi 패턴 슬라이드) 빈 글자도 숫자 자리로 본다."""
    texts = [leaf for leaf in leaves if not leaf.is_title and leaf.has_runs and not _headline(leaf, slide_w, slide_h)]
    core = [leaf.font_pt for leaf in texts if not _footnote(leaf, slide_h)]
    if not texts:
        return []
    body = min(min(core, key=lambda pt: (-core.count(pt), pt)) if core else _BODY_DEFAULT_PT, _BODY_DEFAULT_PT)
    return [leaf for leaf in texts if leaf.font_pt >= _KPI_RATIO * body
            and ((allow_empty and leaf.text == "") or (_NUMBER.match(leaf.text) and not _ORDINAL.match(leaf.text)))]


def _numbers_fill(members: list[_Item], numbers: list[_Leaf]) -> bool:
    """반복 상자마다 큰 숫자가 하나씩 들었는지(숫자 카드)."""
    if len(members) != len(numbers):
        return False
    return all(sum(1 for n in numbers if m.x <= n.cx <= m.x + m.w and m.y <= n.cy <= m.y + m.h) == 1 for m in members)


def _analyze(slide: Any, forced: str | None = None) -> _Analysis:
    """forced(남긴 패턴 슬라이드의 유형)가 있으면 그 유형의 반복 묶음을 찾는다(없으면 묶음 없이 그 유형)."""
    analysis = _detect(slide, forced)
    if forced is not None and analysis.kind != forced:
        return _Analysis(forced, [], "none", analysis.leaves)
    return analysis


def _detect(slide: Any, forced: str | None) -> _Analysis:
    slide_w, slide_h = _slide_size(slide)
    items = _items(slide)
    leaves = _leaves(slide)
    tables = [i for i in items if i.kind == "table"]
    if tables and max(i.area for i in tables) >= 0.5 * _body_area(items, slide_w, slide_h) and forced in (None, "table"):
        return _Analysis("table", [], "none", leaves)
    boxes = [i for i in items if i.kind in ("box", "arrow") and i.w >= _BOX_MIN_W * slide_w
             and i.h >= _BOX_MIN_H * slide_h and i.area <= _BOX_MAX_AREA * slide_w * slide_h]
    found: dict[str, tuple[list, str]] = {}
    for cluster in sorted(_clusters(boxes), key=lambda c: -c[0].area):
        n = len(cluster)
        if _in_row(cluster) or _in_col(cluster):
            axis = "row" if _in_row(cluster) else "col"
            ordered = sorted(cluster, key=(lambda b: b.x) if axis == "row" else (lambda b: b.y))
            linked = (all(b.kind == "arrow" for b in cluster)
                      or _links_between(cluster, items, axis) >= n - 1)
            if linked and _count_ok("steps", n):
                found.setdefault("steps", (ordered, axis))
            if axis == "row" and n == 2 and all(b.w >= 0.35 * slide_w and b.h >= 0.3 * slide_h for b in cluster):
                found.setdefault("compare", (ordered, axis))
            if axis == "row" and _count_ok("cards", n):
                found.setdefault("cards", (ordered, axis))
            if axis == "col" and _count_ok("icon_rows", n) and _has_icons(ordered, items):
                found.setdefault("icon_rows", (ordered, axis))
        elif _is_grid(cluster):
            found.setdefault("grid", (_reading_order(cluster), "grid"))
    if forced is not None and forced in found:
        return _Analysis(forced, *found[forced], leaves)
    if "steps" in found and forced in (None, "steps"):
        return _Analysis("steps", *found["steps"], leaves)
    timeline = _timeline(items, slide_w, slide_h)
    if timeline and forced in (None, "timeline"):
        return _Analysis("timeline", timeline, "row", leaves)
    numbers = _kpi(leaves, slide_w, slide_h, allow_empty=forced == "kpi")
    if numbers and _count_ok("kpi", len(numbers)) and forced in (None, "kpi"):
        structure = next((kind for kind in ("grid", "compare", "cards") if kind in found), None)
        if forced == "kpi" or structure is None or _numbers_fill(found[structure][0], numbers):
            return _Analysis("kpi", _reading_order(numbers), "kpi", leaves)
    for kind in ("grid", "compare", "cards", "icon_rows"):
        if kind in found:
            return _Analysis(kind, *found[kind], leaves)
    return _Analysis(None, [], "none", leaves)


def _has_icons(rows: list[_Item], items: list[_Item]) -> bool:
    """각 줄 앞(상자 왼쪽 25% 안쪽까지)에 그 줄 높이 안의 작은 도형·그림이 있다."""
    members = {id(b) for b in rows}
    for box in rows:
        if not any(id(i) not in members and i.kind in ("box", "arrow", "picture")
                   and i.area <= 0.5 * box.area and i.cx <= box.x + 0.25 * box.w
                   and box.y <= i.cy <= box.y + box.h for i in items):
            return False
    return True


def classify_slide(slide: Any) -> str | None:
    """슬라이드의 구성 유형(`PATTERN_TYPES` 중 하나). 제목+본문뿐이거나 맞는 규칙이 없으면 None.
    원본(글자가 있는) 슬라이드용이다. 템플릿에 남긴 패턴 슬라이드는 `pattern_type_of`를 쓴다."""
    return _analyze(slide).kind


def pattern_type_of(slide: Any) -> str | None:
    """템플릿에 남긴 패턴 슬라이드의 유형(슬라이드 이름 `daon:pattern:<유형>`). 패턴 슬라이드가 아니면 None."""
    common = slide._element.find(f"{{{_P}}}cSld")
    name = common.get("name") if common is not None else None
    if not name or not name.startswith(PATTERN_NAME_PREFIX):
        return None
    kind = name[len(PATTERN_NAME_PREFIX):]
    return kind if kind in PATTERN_TYPES else None


# ---------------------------------------------------------------- 슬롯

def _member_frame(member: Any) -> tuple[float, float, float, float]:
    if isinstance(member, _Leaf):
        return member.frame.x, member.frame.y, member.frame.w, member.frame.h
    return member.x, member.y, member.w, member.h


def _assign(leaf: _Leaf, members: list, axis: str, slide_w: int, slide_h: int) -> int | None:
    """글 상자가 속한 반복 묶음 번호. 묶음 안(묶음 도형의 자식이거나 중심이 상자 안)이면 그 묶음, 아니면 배치 축으로
    가장 가까운 묶음(간격의 절반 안, 글 상자가 묶음 여럿에 걸치지 않을 때). 가까운 묶음으로 넣을 때는 각주 영역과
    머리 띠(슬라이드 위 20% 안에서 끝나는 글 상자)를 빼고, 교차 방향으로 묶음 띠(모든 묶음의 교차 범위)를 슬라이드
    교차 길이의 10%만큼 넓힌 범위와 겹쳐야 한다(타임라인·숫자 아래 라벨은 들고, 카드 열 위 꼬리표·아래 각주는 빠진다)."""
    for index, member in enumerate(members):
        if member is leaf or (not isinstance(member, _Leaf) and member.element is leaf.top
                              and _local(member.element.tag) == "grpSp"):
            return index
    for index, member in enumerate(members):
        x, y, w, h = _member_frame(member)
        if x <= leaf.cx <= x + w and y <= leaf.cy <= y + h:
            return index
    if axis not in ("row", "col", "kpi") or not members:
        return None
    if _footnote(leaf, slide_h) or leaf.frame.y + leaf.frame.h <= _HEAD_BAND * slide_h:
        return None
    frames = [_member_frame(member) for member in members]
    centers = [(x + w / 2, y + h / 2, w, h) for x, y, w, h in frames]
    spread_x = max(c[0] for c in centers) - min(c[0] for c in centers)
    spread_y = max(c[1] for c in centers) - min(c[1] for c in centers)
    horizontal = axis == "row" or (axis == "kpi" and spread_x >= spread_y)
    if horizontal:
        band = (min(f[1] for f in frames), max(f[1] + f[3] for f in frames))
        margin, near = _CROSS_MARGIN * slide_h, (leaf.frame.y, leaf.frame.y + leaf.frame.h)
    else:
        band = (min(f[0] for f in frames), max(f[0] + f[2] for f in frames))
        margin, near = _CROSS_MARGIN * slide_w, (leaf.frame.x, leaf.frame.x + leaf.frame.w)
    if near[1] < band[0] - margin or near[0] > band[1] + margin:
        return None  # 교차 방향으로 묶음 띠 밖(머리 꼬리표·각주 등)
    pos = (lambda c: c[0]) if horizontal else (lambda c: c[1])
    size = (lambda c: c[2]) if horizontal else (lambda c: c[3])
    leaf_pos = leaf.cx if horizontal else leaf.cy
    leaf_size = leaf.frame.w if horizontal else leaf.frame.h
    spots = sorted(pos(c) for c in centers)
    gap = min((b - a for a, b in zip(spots, spots[1:])), default=size(centers[0]) * 2)
    if leaf_size > 1.5 * max(gap, size(centers[0])):
        return None  # 여러 묶음에 걸친 글 상자(제목 줄 등)
    best = min(range(len(centers)), key=lambda i: abs(pos(centers[i]) - leaf_pos))
    if abs(pos(centers[best]) - leaf_pos) > max(gap / 2, size(centers[best]) / 2):
        return None
    return best


@dataclass(frozen=True)
class PatternLayout:
    """채우기(pptx_fill)가 쓰는 패턴 슬라이드 배치. slots와 shapes·tops는 같은 순서(읽는 순서)다.
    members는 반복 묶음마다 (x, y, w, h, 맨 위 도형 요소 또는 None), axis는 row·col·grid·kpi·none."""
    kind: str | None
    axis: str
    slots: list[Slot]
    shapes: list[Any]
    tops: list[Any]
    members: list[tuple[float, float, float, float, Any]]


def pattern_layout(slide: Any) -> PatternLayout:
    """슬롯과 그 글 상자 도형, 반복 묶음 위치. 템플릿에 남긴 패턴 슬라이드면 이름의 유형으로 계산한다."""
    analysis = _analyze(slide, pattern_type_of(slide))
    slide_w, slide_h = _slide_size(slide)
    theme = theme_fonts(slide.part.package.presentation_part.presentation)
    leaves = [leaf for leaf in analysis.leaves if leaf.is_title or leaf.has_runs]
    has_title = any(leaf.is_title for leaf in leaves)
    groups: dict[int, int | None] = {}
    for leaf in leaves:
        # 제목 자리표시자가 없을 때 제목 줄 글 상자(위쪽·폭 넓은 글 상자)는 묶음에 넣지 않는다.
        loose = leaf.is_title or (not has_title and _headline(leaf, slide_w, slide_h))
        groups[id(leaf)] = None if loose else _assign(leaf, analysis.members, analysis.axis, slide_w, slide_h)
    roles: dict[int, str] = {}
    for leaf in leaves:
        if leaf.is_title:
            roles[id(leaf)] = "title"
        elif groups[id(leaf)] is None:
            roles[id(leaf)] = "label"
    for group in set(g for g in groups.values() if g is not None):
        members = _reading_order([leaf for leaf in leaves if groups[id(leaf)] == group])
        if analysis.kind == "kpi":
            value = analysis.members[group]
            for leaf in members:
                roles[id(leaf)] = "value" if leaf is value else "label"
        elif len(members) == 1:
            roles[id(members[0])] = "item_text"
        else:
            head = max(members, key=lambda leaf: leaf.font_pt)  # 같으면 읽는 순서 앞
            for leaf in members:
                roles[id(leaf)] = "item_title" if leaf is head else "item_text"
    if not has_title:
        loose = [leaf for leaf in leaves if roles[id(leaf)] == "label"]
        # 제목 줄 글 상자 중 가장 큰 글자(같으면 읽는 순서 앞)를 제목으로 본다. 없으면 묶음 밖 맨 위 줄에서 가장 큰 글자.
        headlines = [leaf for leaf in _reading_order(loose) if _headline(leaf, slide_w, slide_h)]
        if headlines:
            roles[id(max(headlines, key=lambda leaf: leaf.font_pt))] = "title"
        elif loose:
            top_row = _reading_order(loose)[0]
            biggest = max((leaf for leaf in loose if leaf.frame.y <= top_row.frame.y + top_row.frame.h / 2),
                          key=lambda leaf: leaf.font_pt)
            roles[id(biggest)] = "title"
    ordered = _reading_order(leaves)
    slots = [Slot(roles[id(leaf)], order, groups[id(leaf)], leaf.frame, leaf.font_pt,
                  resolve_font_name(leaf.shape, theme)) for order, leaf in enumerate(ordered)]
    members = [(*_member_frame(member), member.top if isinstance(member, _Leaf) else member.element)
               for member in analysis.members]
    return PatternLayout(analysis.kind, analysis.axis, slots, [leaf.shape for leaf in ordered],
                         [leaf.top for leaf in ordered], members)


def slots_of(slide: Any) -> list[Slot]:
    """패턴 슬라이드의 슬롯(읽는 순서). 제목 자리표시자는 언제나, 그 밖 글 상자는 런(글자 서식)이 있을 때만 슬롯이다.
    제목 자리표시자가 없으면 제목 줄 글 상자(위 20% 안에서 시작하고 폭 ≥ 슬라이드 50%) 중 가장 큰 글자가 제목이다.
    템플릿에 남긴 패턴 슬라이드면 이름의 유형으로 계산한다."""
    return pattern_layout(slide).slots


def item_count(slide: Any) -> int:
    """반복 묶음 수(표는 0). 같은 유형 대표를 고를 때 모양이 다른지 본다. 패턴 슬라이드면 표지의 유형으로 센다."""
    return len(_analyze(slide, pattern_type_of(slide)).members)
