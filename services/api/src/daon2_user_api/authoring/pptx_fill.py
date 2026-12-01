"""패턴 슬라이드 채우기(WO-N11 ③ 작업 4, 설계 §5.3-C).

복제한 패턴 슬라이드(`pptx_clone.clone_slide`)의 슬롯(`pptx_patterns.pattern_layout`)에 헤드라인과 항목을 넣는다.

- 글자: 슬롯마다 첫 문단 첫 런에 넣고 그 슬롯의 나머지 런·문단은 지운다(런 서식 유지). 헤드라인은 title, 항목의
  value는 value, title은 item_title, text는 item_text. 묶음에 item_title 슬롯이 없으면 item_text에 title(없으면 text).
  label 슬롯은 항목에 value가 있을 때(kpi) 그 항목의 title. 같은 묶음에 같은 역할 슬롯이 여럿이면 읽는 순서 첫 슬롯만 쓴다.
- 항목이 묶음보다 적으면 뒤쪽 묶음(항목 상자·그 안 글 상자·장식, 그 묶음 앞 연결선)을 지우고, 남은 묶음을 원래 첫 묶음
  왼쪽(위)과 마지막 묶음 오른쪽(아래) 사이에 같은 간격으로 펼친다(묶음 크기 유지, 하나면 가운데). 2×2 격자는 옮기지 않는다.
- 항목이 묶음보다 많거나, 지워야 할 묶음이 다른 묶음과 한 도형(묶음 도형)에 들어 있으면 슬라이드를 건드리지 않고 False.
- 채우지 않은 글자 런(표 칸 포함, 바닥글·날짜·쪽 번호 자리표시자 제외)은 모두 빈 글자로 만든다.
- 채우면 슬라이드 이름의 패턴 표지(`daon:pattern:<유형>`)를 지운다(패턴 원본 지우기에서 복제본이 섞이지 않게).
글자 넘침은 여기서 재지 않는다(작업 7 슬라이드 구성 단계가 같은 슬롯 크기로 미리 줄이거나 나눈다).
"""
from __future__ import annotations

import copy
import re
from dataclasses import dataclass, field
from typing import Any

from lxml import etree
from pptx.oxml.xmlchemy import OxmlElement

from .pptx_geometry import resolve_frame
from .pptx_patterns import (_ARROWS, _LINES, _SKIP_PLACEHOLDERS, _TITLE_TYPES, PATTERN_NAME_PREFIX, PatternLayout,
                            pattern_layout)

_A = "http://schemas.openxmlformats.org/drawingml/2006/main"
_P = "http://schemas.openxmlformats.org/presentationml/2006/main"
_LINE_BREAK = re.compile(r"\r\n|[\r\n\v]")
_DECORATION_MAX = 1.5  # 묶음 축 방향 크기의 1.5배를 넘는 도형(여러 묶음 밑판 등)은 장식이 아니다


@dataclass
class _Plan:
    """묶음을 지우고 옮길 계획. owners·links는 맨 위 도형 요소 → 묶음 번호(연결선은 뒤쪽 묶음 번호)."""
    extents: list[list[float]]
    direction: str | None  # x·y·None
    shapes: dict[int, Any] = field(default_factory=dict)
    owners: dict[int, int] = field(default_factory=dict)
    links: dict[int, int] = field(default_factory=dict)


def fill_pattern(slide: Any, slide_spec: dict) -> bool:
    """slide_spec(`headline`, `items`)을 패턴 슬라이드에 넣는다. 항목이 패턴 묶음보다 많으면 False(슬라이드 그대로)."""
    layout = pattern_layout(slide)
    items = [item if isinstance(item, dict) else {"text": item} for item in slide_spec.get("items") or []]
    count = len(layout.members)
    if len(items) > count:
        return False
    plan = None
    if len(items) < count:
        plan = _plan(slide, layout)
        if plan is None:
            return False
    filled: set[Any] = set()
    texts = _slot_texts(layout, _text(slide_spec.get("headline")), items)
    for slot, shape, text in zip(layout.slots, layout.shapes, texts):
        if slot.group is not None and slot.group >= len(items):
            continue  # 지울 묶음
        body = shape._element.find(f"{{{_P}}}txBody")
        if body is not None:
            _put_text(body, text)
            filled.add(body)
    if plan is not None:
        _drop_and_respace(plan, len(items), count)
    _clear_runs(slide._element, filled)
    common = slide._element.find(f"{{{_P}}}cSld")
    if common is not None and (common.get("name") or "").startswith(PATTERN_NAME_PREFIX):
        del common.attrib["name"]
    return True


# ---------------------------------------------------------------- 글자

def _text(value: Any) -> str:
    return "" if value is None else str(value)


def _slot_texts(layout: PatternLayout, headline: str, items: list[dict]) -> list[str]:
    with_title = {slot.group for slot in layout.slots if slot.role == "item_title"}
    used: set[tuple[int | None, str]] = set()
    out: list[str] = []
    for slot in layout.slots:
        key = (slot.group, slot.role)
        text = ""
        if key not in used and slot.role == "title":
            text = headline
        elif key not in used and slot.group is not None and slot.group < len(items):
            item = items[slot.group]
            if slot.role == "value":
                text = _text(item.get("value"))
            elif slot.role == "item_title":
                text = _text(item.get("title"))
            elif slot.role == "item_text":
                text = _text(item.get("text") if slot.group in with_title else item.get("title") or item.get("text"))
            elif slot.role == "label" and item.get("value") not in (None, ""):
                text = _text(item.get("title"))
        if slot.role == "title" or slot.group is not None:
            used.add(key)
        out.append(text)
    return out


def _local(tag: object) -> str:
    return etree.QName(tag).localname if isinstance(tag, str) else ""


def _put_text(body: Any, text: str) -> None:
    """첫 문단 첫 런에 text를 넣고 나머지 런·문단을 지운다. 런이 없으면 필드·문단 끝 서식으로 런을 만든다."""
    paragraphs = body.findall(f"{{{_A}}}p")
    if paragraphs:
        first = paragraphs[0]
        for paragraph in paragraphs[1:]:
            body.remove(paragraph)
    else:
        first = OxmlElement("a:p")
        body.append(first)
    runs = [child for child in first if _local(child.tag) in ("r", "fld", "br")]
    run = next((child for child in runs if _local(child.tag) == "r"), None)
    if run is None:
        run = OxmlElement("a:r")
        source = next((child for child in runs if _local(child.tag) == "fld"), None)
        props = source.find(f"{{{_A}}}rPr") if source is not None else first.find(f"{{{_A}}}endParaRPr")
        if props is not None:
            props = copy.deepcopy(props)
            props.tag = f"{{{_A}}}rPr"
            run.append(props)
    if run.find(f"{{{_A}}}t") is None:
        run.append(OxmlElement("a:t"))
    for child in runs:
        first.remove(child)
    nodes: list[Any] = []
    for index, line in enumerate(_LINE_BREAK.split(text)):
        current = run if index == 0 else copy.deepcopy(run)
        if index:
            br = OxmlElement("a:br")
            props = run.find(f"{{{_A}}}rPr")
            if props is not None:
                br.append(copy.deepcopy(props))
            nodes.append(br)
        current.find(f"{{{_A}}}t").text = line
        nodes.append(current)
    end = first.find(f"{{{_A}}}endParaRPr")
    for node in nodes:
        if end is not None:
            end.addprevious(node)
        else:
            first.append(node)


def _ph_type(element: Any) -> str | None:
    found = element.find(f"./*[1]/{{{_P}}}nvPr/{{{_P}}}ph")
    if found is None:
        return None
    return found.get("type") or "body"


def _clear_runs(root: Any, filled: set[Any]) -> None:
    for body in [node for node in root.iter() if _local(node.tag) == "txBody"]:
        if body in filled or _ph_type(body.getparent()) in _SKIP_PLACEHOLDERS:
            continue
        for paragraph in body.iter(f"{{{_A}}}p"):
            for child in paragraph:
                if _local(child.tag) in ("r", "fld"):
                    for node in child.iter(f"{{{_A}}}t"):
                        node.text = ""


# ---------------------------------------------------------------- 묶음 지우기·다시 배치

def _direction(layout: PatternLayout, extents: list[list[float]]) -> str | None:
    if layout.axis == "row":
        return "x"
    if layout.axis == "col":
        return "y"
    if layout.axis == "kpi" and extents:
        spread_x = max(e[0] for e in extents) - min(e[0] for e in extents)
        spread_y = max(e[1] for e in extents) - min(e[1] for e in extents)
        return "x" if spread_x >= spread_y else "y"
    return None


def _plan(slide: Any, layout: PatternLayout) -> _Plan | None:
    extents = [[x, y, x + w, y + h] for x, y, w, h, _ in layout.members]
    for slot in layout.slots:
        if slot.group is not None:
            e, f = extents[slot.group], slot.frame
            e[:] = [min(e[0], f.x), min(e[1], f.y), max(e[2], f.x + f.w), max(e[3], f.y + f.h)]
    plan = _Plan(extents, _direction(layout, extents))
    plan.shapes = {id(shape._element): shape for shape in slide.shapes}
    claims = [(member[4], group) for group, member in enumerate(layout.members)]
    claims += [(top, slot.group) for slot, top in zip(layout.slots, layout.tops) if slot.group is not None]
    for element, group in claims:
        if element is None or id(element) not in plan.shapes:
            continue
        if plan.owners.setdefault(id(element), group) != group:
            return None  # 여러 묶음이 한 도형 안에 있다(지우거나 옮길 수 없다)
    for key, shape in plan.shapes.items():
        if key in plan.owners or _ph_type(shape._element) in _TITLE_TYPES | _SKIP_PLACEHOLDERS:
            continue
        frame = resolve_frame(shape)
        if frame is None:
            continue
        link = _link_slot(plan, shape._element, frame) if plan.direction else None
        if link is not None:
            plan.links[key] = link
            continue
        group = _decoration_of(plan, frame)
        if group is not None:
            plan.owners[key] = group
    return plan


def _axis(plan: _Plan) -> tuple[int, int]:
    return (0, 2) if plan.direction == "x" else (1, 3)


def _is_link(element: Any) -> bool:
    name = _local(element.tag)
    if name == "cxnSp":
        return True
    geom = element.find(f"{{{_P}}}spPr/{{{_A}}}prstGeom")
    return name == "sp" and geom is not None and geom.get("prst") in _LINES | _ARROWS


def _link_slot(plan: _Plan, element: Any, frame: Any) -> int | None:
    """묶음 j-1과 j 사이(축 방향 간격 안, 묶음 띠 안)에 있는 연결선·화살표면 j."""
    if not _is_link(element):
        return None
    lo, hi = _axis(plan)
    c_lo, c_hi = (1, 3) if lo == 0 else (0, 2)
    cx, cy = frame.x + frame.w / 2, frame.y + frame.h / 2
    along, across = (cx, cy) if lo == 0 else (cy, cx)
    band = (min(e[c_lo] for e in plan.extents), max(e[c_hi] for e in plan.extents))
    if not band[0] <= across <= band[1]:
        return None
    for j in range(1, len(plan.extents)):
        if plan.extents[j - 1][hi] <= along <= plan.extents[j][lo]:
            return j
    return None


def _decoration_of(plan: _Plan, frame: Any) -> int | None:
    """중심이 묶음 축 범위 안(교차 방향은 묶음 띠를 띠 크기 절반만큼 넓힌 안)에 있는 묶음 장식(번호 원·아이콘 등)."""
    cx, cy = frame.x + frame.w / 2, frame.y + frame.h / 2
    for group, e in enumerate(plan.extents):
        if plan.direction is None:
            inside = e[0] <= cx <= e[2] and e[1] <= cy <= e[3]
            small = frame.w <= _DECORATION_MAX * (e[2] - e[0]) and frame.h <= _DECORATION_MAX * (e[3] - e[1])
        else:
            lo, hi = _axis(plan)
            c_lo, c_hi = (1, 3) if lo == 0 else (0, 2)
            along, across = (cx, cy) if lo == 0 else (cy, cx)
            band_lo = min(x[c_lo] for x in plan.extents)
            band_hi = max(x[c_hi] for x in plan.extents)
            pad = (band_hi - band_lo) / 2
            inside = e[lo] <= along <= e[hi] and band_lo - pad <= across <= band_hi + pad
            small = (frame.w if lo == 0 else frame.h) <= _DECORATION_MAX * (e[hi] - e[lo])
        if inside and small:
            return group
    return None


def _drop_and_respace(plan: _Plan, keep: int, count: int) -> None:
    for key, group in list(plan.owners.items()) + list(plan.links.items()):
        if group >= keep:
            element = plan.shapes[key]._element
            if element.getparent() is not None:
                element.getparent().remove(element)
    if plan.direction is None or keep == 0:
        return
    lo, hi = _axis(plan)
    start, end = plan.extents[0][lo], plan.extents[count - 1][hi]
    sizes = [plan.extents[g][hi] - plan.extents[g][lo] for g in range(keep)]
    if keep == 1:
        starts = [start + (end - start - sizes[0]) / 2]
    else:
        gap = (end - start - sum(sizes)) / (keep - 1)
        starts = [start]
        for size in sizes[:-1]:
            starts.append(starts[-1] + size + gap)
    deltas = [starts[g] - plan.extents[g][lo] for g in range(keep)]
    for key, group in plan.owners.items():
        if group < keep:
            _move(plan.shapes[key], deltas[group], plan.direction)
    for key, j in plan.links.items():
        if j < keep:
            old = (plan.extents[j - 1][hi] + plan.extents[j][lo]) / 2
            new = (starts[j - 1] + sizes[j - 1] + starts[j]) / 2
            _move(plan.shapes[key], new - old, plan.direction)


def _move(shape: Any, delta: float, direction: str) -> None:
    if not round(delta):
        return
    # 위치를 물려받는 자리표시자도 xfrm을 온전히(off·ext) 쓰도록 크기를 먼저 읽어 둔다.
    left, top, width, height = shape.left, shape.top, shape.width, shape.height
    if direction == "x":
        shape.left = round(left + delta)
        shape.top = top
    else:
        shape.left = left
        shape.top = round(top + delta)
    shape.width, shape.height = width, height
