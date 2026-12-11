"""패턴 슬라이드 채우기(WO-N11 ③ 작업 4, 설계 §5.3-C).

복제한 패턴 슬라이드(`pptx_clone.clone_slide`)의 슬롯(`pptx_patterns.pattern_layout`)에 헤드라인과 항목을 넣는다.

- 글자: 슬롯마다 첫 문단 첫 런에 넣고 그 슬롯의 나머지 런·문단은 지운다(런 서식 유지). 헤드라인은 title, 항목의
  value는 value, title은 item_title, text는 item_text. 묶음에 item_title 슬롯이 없으면 item_text에 제목 문단(슬롯 서식)과
  설명 문단(같은 런 서식, 굵게 아님) 두 문단으로 넣는다(둘 중 하나만 있으면 한 문단). 설명을 버리지 않는다.
  label 슬롯은 항목에 value가 있을 때(kpi) 그 항목의 title. 같은 묶음에 같은 역할 슬롯이 여럿이면 읽는 순서 첫 슬롯만 쓴다.
- 항목이 묶음보다 적으면 뒤쪽 묶음(항목 상자·그 안 글 상자·장식, 그 묶음 앞 연결선)을 지우고, 남은 묶음을 원래 간격과
  크기 그대로 원래 범위(첫 묶음 왼쪽(위)~마지막 묶음 오른쪽(아래))의 가운데로 함께 옮긴다(가운데 큰 구멍이 생기지 않게).
  2×2 격자는 옮기지 않는다.
- 항목이 묶음보다 많거나, 지워야 할 묶음이 다른 묶음과 한 도형(묶음 도형)에 들어 있으면 슬라이드를 건드리지 않고 False.
- 표 패턴(묶음 없음)은 `slide_spec["table"]`(`columns`, `rows`)로 패턴 표 칸을 채운다. 열 수가 같고 행 수(머리 행 포함)가
  패턴 표 행 수 이하일 때만 칸마다 첫 런에 넣고 남는 행을 지운다(표 높이도 줄인다). 아니면 False.
- 장식: 묶음 범위 안이거나 묶음 크기의 10% 안으로 맞닿은 작은 도형(번호 원·아이콘). 제목 줄(위 20% 안에서 끝남)과
  각주 영역(아래 15%에서 시작)의 도형은 장식이 아니다(로고·출처는 남는다).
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
                            _leaves, pattern_layout)

_A = "http://schemas.openxmlformats.org/drawingml/2006/main"
_P = "http://schemas.openxmlformats.org/presentationml/2006/main"
_LINE_BREAK = re.compile(r"\r\n|[\r\n\v]")
_DECORATION_MAX = 1.5  # 묶음 크기의 1.5배를 넘는 도형(여러 묶음 밑판 등)은 장식이 아니다
_DECORATION_REACH = 0.10  # 묶음 범위 밖으로 묶음 크기의 10% 안에서 맞닿은 도형까지 장식
_HEAD_BAND = 0.20  # 이 높이 안에서 끝나는 도형은 제목 줄
_FOOT_BAND = 0.85  # 이 높이 아래에서 시작하는 도형은 각주 영역
_BLANK_AREA = 0.015  # 채우지 않은 글 상자가 슬라이드 넓이의 이 비율 이상이면 빈 틀로 본다
_EMPTY_BOX = 0.04  # 채운 글이 하나도 들어가지 않은 상자가 이 넓이 이상이면 빈 틀로 본다
_BACKDROP = 0.50  # 이보다 큰 상자는 바탕판이라 보지 않는다


@dataclass
class _Plan:
    """묶음을 지우고 옮길 계획. owners·links는 맨 위 도형 요소 → 묶음 번호(연결선은 뒤쪽 묶음 번호)."""
    extents: list[list[float]]
    direction: str | None  # x·y·None
    slide_h: int = 0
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
    table = None
    if layout.kind == "table":
        table = _pattern_table(slide, slide_spec.get("table"))
        if table is None:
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
            _put_paragraphs(body, text)
            filled.add(body)
    if table is not None:
        _fill_table(table, slide_spec["table"], filled)
    if plan is not None:
        _drop_and_respace(plan, len(items), count)
    _clear_runs(slide._element, filled)
    if _left_blank(slide, filled, table):
        return False  # 채우지 못한 글 칸·표가 남으면 빈 틀이 보이므로 이 패턴을 쓰지 않는다(렌더러가 복제본을 지운다)
    common = slide._element.find(f"{{{_P}}}cSld")
    if common is not None and (common.get("name") or "").startswith(PATTERN_NAME_PREFIX):
        del common.attrib["name"]
    return True


# ---------------------------------------------------------------- 남은 빈 칸

def _left_blank(slide: Any, filled: set[Any], table: Any | None) -> bool:
    """채운 뒤에도 빈 틀이 보이는가: 우리가 채우지 않은(글자를 비운) 글 상자 중 제목 줄·각주 영역 밖에 있고 넓이가
    슬라이드의 `_BLANK_AREA` 이상인 것, 또는 채우지 않은 표가 남았다. 틀의 안내 문구 상자·핵심 메시지 칸·빈 표가
    그대로 보이는 장표를 내지 않기 위해서다(그런 슬라이드는 내장 틀로 그린다). 채운 글이 하나도 안에 들지 않은 큰 상자
    (넓이 `_EMPTY_BOX`~`_BACKDROP`, 화면 시안 자리·빈 카드)도 빈 틀이다."""
    prs = slide.part.package.presentation_part.presentation
    width, height = int(prs.slide_width or 0), int(prs.slide_height or 0)
    if not width or not height:
        return False
    for leaf in _leaves(slide):
        body = leaf.shape._element.find(f"{{{_P}}}txBody")
        if body is None or body in filled or not leaf.has_runs or leaf.text:
            continue
        frame = leaf.frame
        if frame.y + frame.h <= height * _HEAD_BAND or frame.y >= height * _FOOT_BAND:
            continue
        if frame.w * frame.h >= width * height * _BLANK_AREA:
            return True
    centers = [(leaf.cx, leaf.cy) for leaf in _leaves(slide)
               if leaf.text and leaf.shape._element.find(f"{{{_P}}}txBody") in filled]
    for shape in slide.shapes:
        if getattr(shape, "has_table", False) and shape.has_table and (table is None or shape._element is not table._element):
            frame = resolve_frame(shape)
            if frame is not None and (frame.y + frame.h <= height * _HEAD_BAND or frame.y >= height * _FOOT_BAND):
                continue  # 제목 줄·각주 영역의 작은 표(출처 등)는 빈 틀로 보지 않는다
            return True
        if _local(shape._element.tag) not in ("sp", "grpSp") or _ph_type(shape._element) is not None:
            continue
        frame = resolve_frame(shape)
        if frame is None or frame.y + frame.h <= height * _HEAD_BAND or frame.y >= height * _FOOT_BAND:
            continue
        area = frame.w * frame.h
        if not width * height * _EMPTY_BOX <= area <= width * height * _BACKDROP:
            continue
        if not any(frame.x <= x <= frame.x + frame.w and frame.y <= y <= frame.y + frame.h for x, y in centers):
            return True  # 글이 하나도 들어가지 않은 큰 상자(화면 시안 자리 등)
    return False


# ---------------------------------------------------------------- 표

def _pattern_table(slide: Any, spec: Any) -> Any | None:
    """패턴의 가장 큰 표 틀(graphicFrame). spec 열 수가 같고 행 수(머리 행 포함)가 표 행 수 이하일 때만."""
    if not isinstance(spec, dict):
        return None
    columns, rows = list(spec.get("columns") or []), list(spec.get("rows") or [])
    frames = [shape for shape in slide.shapes if getattr(shape, "has_table", False) and shape.has_table]
    if not frames or not columns:
        return None
    frame = max(frames, key=lambda shape: (shape.width or 0) * (shape.height or 0))
    tbl = frame._element.find(f".//{{{_A}}}tbl")
    width = len(tbl.findall(f"{{{_A}}}tblGrid/{{{_A}}}gridCol"))
    if len(columns) != width or 1 + len(rows) > len(tbl.findall(f"{{{_A}}}tr")):
        return None
    if any(not isinstance(row, (list, tuple)) or len(row) > width for row in rows):
        return None
    return frame


def _fill_table(frame: Any, spec: dict, filled: set[Any]) -> None:
    tbl = frame._element.find(f".//{{{_A}}}tbl")
    values = [list(spec.get("columns") or [])] + [list(row) for row in spec.get("rows") or []]
    rows = tbl.findall(f"{{{_A}}}tr")
    for tr, row in zip(rows, values):
        for index, tc in enumerate(tr.findall(f"{{{_A}}}tc")):
            body = tc.find(f"{{{_A}}}txBody")
            if body is None:
                continue
            _put_text(body, _text(row[index]) if index < len(row) else "")
            filled.add(body)
    for tr in rows[len(values):]:
        tbl.remove(tr)
    height = sum(int(tr.get("h") or 0) for tr in rows[:len(values)])
    if height:
        frame.height = height


# ---------------------------------------------------------------- 글자

def _text(value: Any) -> str:
    return "" if value is None else str(value)


def _slot_texts(layout: PatternLayout, headline: str, items: list[dict]) -> list[list[str]]:
    """슬롯마다 넣을 문단 목록."""
    with_title = {slot.group for slot in layout.slots if slot.role == "item_title"}
    used: set[tuple[int | None, str]] = set()
    out: list[list[str]] = []
    for slot in layout.slots:
        key = (slot.group, slot.role)
        texts = [""]
        if key not in used and slot.role == "title":
            texts = [headline]
        elif key not in used and slot.group is not None and slot.group < len(items):
            item = items[slot.group]
            if slot.role == "value":
                texts = [_text(item.get("value"))]
            elif slot.role == "item_title":
                texts = [_text(item.get("title"))]
            elif slot.role == "item_text" and slot.group in with_title:
                texts = [_text(item.get("text"))]
            elif slot.role == "item_text":  # 제목 슬롯이 없는 묶음: 제목 문단 + 설명 문단
                texts = [part for part in (_text(item.get("title")), _text(item.get("text"))) if part] or [""]
            elif slot.role == "label" and item.get("value") not in (None, ""):
                texts = [_text(item.get("title"))]
        if slot.role == "title" or slot.group is not None:
            used.add(key)
        out.append(texts)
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
    _put_lines(first, run, text)


def _put_lines(paragraph: Any, run: Any, text: str) -> None:
    """run(서식 본보기)을 복제해 text 줄마다 런을 만들고 줄 사이에 a:br을 넣는다(문단 끝 서식 앞)."""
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
    end = paragraph.find(f"{{{_A}}}endParaRPr")
    for node in nodes:
        if end is not None:
            end.addprevious(node)
        else:
            paragraph.append(node)


def _put_paragraphs(body: Any, texts: list[str]) -> None:
    """첫 문단은 `_put_text`로, 둘째부터는 첫 문단을 복제해 같은 런 서식(굵게 아님)으로 넣는다."""
    _put_text(body, texts[0] if texts else "")
    first = body.find(f"{{{_A}}}p")
    template = first.find(f"{{{_A}}}r")
    for text in texts[1:]:
        extra = copy.deepcopy(first)
        for child in [child for child in extra if _local(child.tag) in ("r", "fld", "br")]:
            extra.remove(child)
        run = copy.deepcopy(template)
        props = run.find(f"{{{_A}}}rPr")
        if props is not None:
            props.set("b", "0")
        body.append(extra)
        _put_lines(extra, run, text)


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
    plan = _Plan(extents, _direction(layout, extents), _slide_height(slide))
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


def _slide_height(slide: Any) -> int:
    return int(slide.part.package.presentation_part.presentation.slide_height or 6858000)


def _decoration_of(plan: _Plan, frame: Any) -> int | None:
    """묶음 범위 안이거나 묶음 크기의 10% 안으로 맞닿은 작은 도형(번호 원·아이콘 등)의 묶음. 제목 줄·각주 영역은 뺀다."""
    if frame.y + frame.h <= _HEAD_BAND * plan.slide_h or frame.y >= _FOOT_BAND * plan.slide_h:
        return None
    for group, (x0, y0, x1, y1) in enumerate(plan.extents):
        reach_x, reach_y = _DECORATION_REACH * (x1 - x0), _DECORATION_REACH * (y1 - y0)
        touches = (frame.x <= x1 + reach_x and frame.x + frame.w >= x0 - reach_x
                   and frame.y <= y1 + reach_y and frame.y + frame.h >= y0 - reach_y)
        small = frame.w <= _DECORATION_MAX * (x1 - x0) and frame.h <= _DECORATION_MAX * (y1 - y0)
        if touches and small:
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
    # 남은 묶음은 원래 간격 그대로 두고, 원래 범위(첫 묶음 시작~마지막 묶음 끝)의 가운데로 함께 옮긴다.
    start, end = plan.extents[0][lo], plan.extents[count - 1][hi]
    kept_start, kept_end = plan.extents[0][lo], plan.extents[keep - 1][hi]
    delta = (start + end) / 2 - (kept_start + kept_end) / 2
    for key, group in plan.owners.items():
        if group < keep:
            _move(plan.shapes[key], delta, plan.direction)
    for key, j in plan.links.items():
        if j < keep:
            _move(plan.shapes[key], delta, plan.direction)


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
