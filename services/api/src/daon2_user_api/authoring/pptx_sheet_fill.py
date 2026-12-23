"""제안서 장표 채우기(설계 2026-12-14 제안서 템플릿 장표 §4.3·4.4).

`clone_slide`로 복제한 장에 칸 번호별 글을 넣는다. 도형·색·글꼴은 그대로 두고 글만 바꾼다.

- 값이 없는 칸은 안내 문구를 남기지 않게 그 칸만 담은 상자째 지운다. 값이 하나도 없는 묶음은 묶음째, 아래가 모두 없어진
  소제목은 소제목째 지운다. 그림 자리는 늘 지운다.
- 가로 묶음은 남은 것이 원래 폭을 채우게 넓히고, 세로 묶음은 위로 당긴다. 그 뒤 본문을 위에서부터 다시 놓으면서 빈 높이를
  묶음·표·상자를 늘려 채운다(`_STRETCH_MAX`배까지, 글자·그림 크기는 그대로).
- 글이 넘치면 1pt까지(서버가 채우는 제목·기관명 칸은 60%까지) 줄이고, 그래도 넘치면 뒤쪽 줄·문장을 통째로 빼서 `dropped`로 돌려준다. 한 문장이 넘치면 자르지 않고
  `overflow`에 적는다.
"""
from __future__ import annotations

import copy
import re
from dataclasses import dataclass, field, replace
from typing import Any, Iterable, Mapping

from lxml import etree

from .pptx_fill import _put_text
from .pptx_sheets import _EMU_PT, GUIDE, Block, Cell, Item, Section, Sheet, SheetTable, bodies_of, common_label, fill_of, frame_of, slide_size, text_height

_A = "http://schemas.openxmlformats.org/drawingml/2006/main"
_STRETCH_MAX = 1.6
_SLACK = 1.05  # 줄 높이 계산 오차
_SMALL_H = 0.045  # 이보다 낮은 도형(한 줄 글·띠)은 늘리지 않는다
_SMALL_W = 0.07
_GAP = 0.02  # 사이에 있던 것이 지워진 두 덩이의 새 간격
_TITLES = frozenset({"title", "subtitle", "chapter_title", "section_title", "agency", "proposer", "page_no", "chapter_no", "date",
                     "requirement", "list"})  # 서버가 채우는 칸. 다시 쓰게 할 수 없으니 더 줄인다
_TITLE_MIN = 0.6
_BULLET = re.compile(r"^\s*([•·▪■\-–○●①-⑩])\s*")
_SENTENCE = re.compile(r"(?<=[가-힣)][.。!?])\s+")

_CONTROL = re.compile("[\x00-\x08\x0b-\x1f\x7f\ud800-\udfff\ufffe\uffff]")  # XML에 넣을 수 없는 글자(PDF에서 옮겨 온 글에 섞인다)


@dataclass
class FillResult:
    dropped: list[str] = field(default_factory=list)  # 칸에 들어가지 않아 뺀 줄·문장
    shrunk: list[str] = field(default_factory=list)  # 글자를 1pt 줄인 칸
    overflow: list[str] = field(default_factory=list)  # 한 문장이 칸보다 긴 칸
    shown: dict[str, int] = field(default_factory=dict)  # spill일 때 행을 다 담지 못한 표와 담은 행 수
    blank_ratio: float = 0.0  # 본문 영역 아래쪽에 남은 빈 높이 비율


class _Canvas:
    """복제한 장의 도형 위치(EMU)를 모아 고친 뒤 한 번에 적용한다."""

    def __init__(self, slide: Any) -> None:
        self.slide = slide
        self.shapes = list(slide.shapes)
        self.width, self.height = slide_size(slide)
        self.old: dict[int, tuple[float, float, float, float]] = {}
        for index, shape in enumerate(self.shapes):
            frame = frame_of(shape)
            if frame is not None:
                self.old[index] = (frame.x, frame.y, frame.w, frame.h)
        self.new = {index: list(place) for index, place in self.old.items()}
        self.gone: set[int] = set()

    def drop(self, indexes: Iterable[int]) -> None:
        self.gone |= set(indexes)

    def left(self, indexes: Iterable[int]) -> list[int]:
        return [index for index in indexes if index not in self.gone and index in self.new]

    def span(self, indexes: Iterable[int], axis: int) -> tuple[float, float]:
        places = [self.new[index] for index in indexes]
        return min(place[axis] for place in places), max(place[axis] + place[axis + 2] for place in places)

    def is_picture(self, index: int) -> bool:
        return etree.QName(self.shapes[index]._element.tag).localname == "pic"

    def apply(self) -> None:
        for index in sorted(self.gone):
            element = self.shapes[index]._element
            if element.getparent() is not None:
                element.getparent().remove(element)
        for index, place in self.new.items():
            if index in self.gone or tuple(place) == self.old[index]:
                continue
            shape = self.shapes[index]
            shape.left, shape.top, shape.width, shape.height = (round(value) for value in place)


def fill_sheet(slide: Any, sheet: Sheet, values: Mapping[str, Any], *, spill: bool = False) -> FillResult:
    """values: `cells` {칸 번호: 글(줄바꿈 = 새 문단)}, `tables` {표 번호: {columns, rows, bars}}. 모르는 번호는 무시한다.
    spill이면 표에 넘치는 행을 버리지 않고 담은 행 수를 `shown`에 적는다(다음 장으로 잇기)."""
    result = FillResult()
    canvas = _Canvas(slide)
    bodies = bodies_of(slide)
    texts = {str(name): str(value).strip() for name, value in (values.get("cells") or {}).items()
             if value is not None and str(value).strip()}
    tables = {name: value for name, value in (values.get("tables") or {}).items()
              if isinstance(value, Mapping) and _rows(value)}
    body_shapes = [index for index in canvas.new if index not in set(sheet.frame_shapes)
                   and canvas.new[index][2] * canvas.new[index][3] < 0.85 * canvas.width * canvas.height]
    area = canvas.span(body_shapes, 1) if body_shapes else (0.0, 0.0)

    for picture in sheet.pictures:
        canvas.drop(picture.shapes)
    if not sheet.guide:
        canvas.drop(_old_logos(canvas, sheet))
    for block in sheet.blocks:
        _drop_empty(canvas, block, texts, tables)
        _respace(canvas, block, texts, tables, body_shapes)
    for cell in sheet.cells:
        if cell.role != "fixed" and cell.id not in texts:
            canvas.drop(_message_box(canvas, sheet, cell) if cell.role == "key_message" else cell.shapes)
    for table in sheet.tables:
        if table.id not in tables:
            canvas.drop([table.shape])
        elif table.shape not in canvas.gone:
            _resize_table(canvas, table, tables[table.id])
    _drop_hollow(canvas, sheet, texts)
    _drop_sections(canvas, sheet, texts)
    result.blank_ratio = _reflow(canvas, sheet, body_shapes, area)
    lowest = max(canvas.left(body_shapes), key=lambda index: canvas.new[index][1] + canvas.new[index][3], default=None)
    for table in sheet.tables:  # 글이 긴 맨 아래 표는 남은 빈 높이까지 쓴다
        if table.shape == lowest and tables[table.id].get("full"):
            canvas.new[lowest][3] = max(canvas.new[lowest][3], area[1] - canvas.new[lowest][1])
            result.blank_ratio = 0.0

    for cell in sheet.all_cells():
        body = bodies[cell.body]
        if cell.role == "fixed" or (cell.shapes and cell.shapes[0] in canvas.gone):
            continue
        _write(canvas, cell, body, texts.get(cell.id, ""), result)
    for table in sheet.tables:
        if table.shape not in canvas.gone:
            _fill_table(canvas, table, tables[table.id], result, guide=sheet.guide, spill=spill)
    canvas.apply()
    return result


# ---------------------------------------------------------------- 비우기

def _old_logos(canvas: _Canvas, sheet: Sheet) -> list[int]:
    """실제 제안서의 로고: 표지·장 구분의 그림과, 본문 머리·꼬리 띠의 그림."""
    front = sheet.kind in ("cover", "section")
    return [index for index, place in canvas.new.items() if canvas.is_picture(index)
            and (front or place[1] + place[3] / 2 < 0.12 * canvas.height or place[1] + place[3] / 2 > 0.92 * canvas.height)]


def _rows(value: Mapping[str, Any]) -> list[list[str]]:
    return [["" if cell is None else str(cell).strip() for cell in row] for row in value.get("rows") or []
            if isinstance(row, (list, tuple)) and any(str(cell or "").strip() for cell in row)]


def _present(item: Item, texts: Mapping[str, str], tables: Mapping[str, Any]) -> bool:
    if item.tables:
        return any(name in tables for name in item.tables)
    return any(cell.role != "fixed" and cell.id in texts for cell in item.cells) \
        or any(_present(inner, texts, tables) for block in item.blocks for inner in block.items)


def _drop_empty(canvas: _Canvas, block: Block, texts: Mapping[str, str], tables: Mapping[str, Any]) -> None:
    for item in block.items:
        if not _present(item, texts, tables):
            canvas.drop(item.shapes)
            continue
        for cell in item.cells:
            if cell.role != "fixed" and cell.id not in texts:
                canvas.drop(cell.shapes)
        for inner in item.blocks:
            _drop_empty(canvas, inner, texts, tables)


def _message_box(canvas: _Canvas, sheet: Sheet, cell: Cell) -> list[int]:
    """핵심 메시지가 없으면 이름표·아이콘까지 든 상자 전체."""
    cx, cy = cell.x + cell.w / 2, cell.y + cell.h / 2
    holders = [index for index in sheet.frame_shapes if _holds(canvas.new[index], cx, cy) and index not in cell.shapes]
    if not holders:
        return list(cell.shapes)
    outer = canvas.new[max(holders, key=lambda index: canvas.new[index][2] * canvas.new[index][3])]
    return [index for index in sheet.frame_shapes
            if _holds(outer, canvas.new[index][0] + canvas.new[index][2] / 2, canvas.new[index][1] + canvas.new[index][3] / 2)]


def _holds(place: Any, x: float, y: float) -> bool:
    return place[0] <= x <= place[0] + place[2] and place[1] <= y <= place[1] + place[3]


def _inside(inner: Any, outer: Any) -> bool:
    """inner가 outer 안에 다 들어 있는가(1pt 여유)."""
    return all(inner[axis] >= outer[axis] - _EMU_PT and inner[axis] + inner[axis + 2] <= outer[axis] + outer[axis + 2] + _EMU_PT for axis in (0, 1))


def _drop_hollow(canvas: _Canvas, sheet: Sheet, texts: Mapping[str, str]) -> None:
    """글을 담던 묶음·밑판인데 그 안의 글이 하나도 없으면 뺀다(이어지는 쪽의 빈 띠·빈 상자). 남은 것이 든 밑판은 둔다."""
    inside = {index for block in sheet.blocks for item in block.items for index in item.shapes}
    cells = [cell for cell in sheet.cells if cell.role not in ("fixed", "old")]
    hollow = []
    for index in canvas.left(list(canvas.new)):
        place = canvas.old[index]
        if index in inside or index in sheet.frame_shapes or place[2] * place[3] >= 0.85 * canvas.width * canvas.height:
            continue
        held = [cell for cell in cells if index not in cell.shapes and _holds(place, cell.x + cell.w / 2, cell.y + cell.h / 2)]
        if held and not any(cell.id in texts for cell in held):
            hollow.append(index)
    own = {index for cell in cells for index in cell.shapes}
    for index in hollow:
        within = [other for other, place in canvas.old.items() if other != index and other not in sheet.frame_shapes
                  and _inside(place, canvas.old[index])]
        kept = [other for other in canvas.left(within) if other not in hollow
                and (other in own or other in inside or canvas.is_picture(other)
                     or etree.QName(canvas.shapes[other]._element.tag).localname == "graphicFrame")]
        if not kept:
            canvas.drop([index, *within])


def _drop_sections(canvas: _Canvas, sheet: Sheet, texts: Mapping[str, str]) -> None:
    groups = [{index for item in block.items for index in item.shapes} for block in sheet.blocks] + [{table.shape} for table in sheet.tables]
    for section in sheet.sections:
        under = [group for group in groups if group & set(section.covers)]
        if section.heading not in texts or (section.covers and not canvas.left(section.covers)) \
                or (under and not any(canvas.left(sorted(group)) for group in under)):  # 묶음·표가 모두 비면 소제목도 뺀다
            canvas.drop(section.shapes)


# ---------------------------------------------------------------- 묶음 다시 놓기

def _respace(canvas: _Canvas, block: Block, texts: Mapping[str, str], tables: Mapping[str, Any], body: list[int]) -> None:
    kept = [item for item in block.items if canvas.left(item.shapes)]
    for item in kept:
        for inner in item.blocks:
            _respace(canvas, inner, texts, tables, [])
    if not kept or len(kept) == len(block.items):
        return
    axis = 0 if block.axis == "x" else 1
    spans = [(min(canvas.old[index][axis] for index in item.shapes),
              max(canvas.old[index][axis] + canvas.old[index][axis + 2] for index in item.shapes)) for item in block.items]
    if axis == 0:
        gap = spans[1][0] - spans[0][1]
        width = (spans[-1][1] - spans[0][0] - gap * (len(kept) - 1)) / len(kept)
        for number, item in enumerate(kept):
            start = spans[0][0] + number * (width + gap)
            _scale_x(canvas, canvas.left(item.shapes), spans[block.items.index(item)], (start, start + width))
        return
    for number, item in enumerate(kept):
        shift = spans[number][0] - spans[block.items.index(item)][0]
        for index in canvas.left(item.shapes):
            canvas.new[index][1] += shift
    lost = spans[-1][1] - spans[len(kept) - 1][1]
    members = {index for item in block.items for index in item.shapes}
    for index in canvas.left(body):  # 묶음을 받치는 밑판·세로줄도 같이 줄인다
        _, y, _, h = canvas.new[index]
        if index not in members and h > 0.5 * (spans[-1][1] - spans[0][0]) and y <= spans[0][0] + lost and y + h >= spans[-1][0] - lost:
            canvas.new[index][3] = max(h - lost, 1)


def _scale_x(canvas: _Canvas, indexes: list[int], old: tuple[float, float], new: tuple[float, float]) -> None:
    ratio = (new[1] - new[0]) / max(old[1] - old[0], 1)
    for index in indexes:
        place = canvas.new[index]
        if canvas.is_picture(index) or place[2] < _SMALL_W * canvas.width:
            center = new[0] + (place[0] + place[2] / 2 - old[0]) * ratio
            place[0] = center - place[2] / 2
        else:
            place[0] = new[0] + (place[0] - old[0]) * ratio
            place[2] *= ratio


def _scale_y(canvas: _Canvas, indexes: list[int], top: float, start: float, ratio: float) -> None:
    """위(top)를 start로 옮기며 세로로 ratio배. 낮은 도형과 그림은 크기를 두고, 겹친 낮은 도형끼리는 함께 옮긴다."""
    small = [index for index in indexes if canvas.is_picture(index) or canvas.new[index][3] < _SMALL_H * canvas.height]
    for index in indexes:
        if index not in small:
            place = canvas.new[index]
            place[1], place[3] = start + (place[1] - top) * ratio, place[3] * ratio
    while small:
        group = [small.pop(0)]
        for other in group:
            for index in list(small):
                if _overlap(canvas.new[other], canvas.new[index]):
                    group.append(index)
                    small.remove(index)
        anchor = min(canvas.new[index][1] for index in group)
        shift = start + (anchor - top) * ratio - anchor
        for index in group:
            canvas.new[index][1] += shift


def _overlap(a: Any, b: Any) -> bool:
    return a[0] < b[0] + b[2] and b[0] < a[0] + a[2] and a[1] < b[1] + b[3] and b[1] < a[1] + a[3]


def _reflow(canvas: _Canvas, sheet: Sheet, body: list[int], area: tuple[float, float]) -> float:
    """남은 본문을 위에서부터 다시 놓고 빈 높이를 채운다. 남은 빈 높이의 비율을 돌려준다."""
    left = canvas.left(body)
    if not left or area[1] <= area[0]:
        return 1.0 if body else 0.0
    together = [set(index for item in block.items for index in item.shapes) for block in sheet.blocks
                if not any(item.tables for item in block.items)]  # 표 묶음은 행 수에 따라 높이가 달라 따로 쌓는다
    bands: list[tuple[float, float, list[int]]] = []
    for index in sorted(left, key=lambda number: canvas.new[number][1]):
        y, h = canvas.new[index][1], canvas.new[index][3]
        if bands:
            lo, hi, members = bands[-1]
            glued = any(index in group and group & set(members) for group in together)
            if y < hi - 1 or glued:
                bands[-1] = (lo, max(hi, y + h), [*members, index])
                continue
        bands.append((y, y + h, [index]))
    headings = {index for section in sheet.sections for index in section.shapes}
    fixed = [set(members) <= headings for _, _, members in bands]
    gaps = []
    for before, after in zip(bands, bands[1:]):
        gap = after[0] - before[1]
        gaps.append(gap if gap <= 0.03 * canvas.height else _GAP * canvas.height)
    heights = [hi - lo for lo, hi, _ in bands]
    free = (area[1] - area[0]) - sum(heights) - sum(gaps)
    room = sum(height for height, still in zip(heights, fixed) if not still)
    ratio = min(_STRETCH_MAX, 1 + free / room) \
        if free > 0.01 * canvas.height and room and sheet.kind != "matrix" else 1.0
    start = area[0]
    for number, ((lo, _, members), height, still) in enumerate(zip(bands, heights, fixed)):
        scale = 1.0 if still else ratio
        if scale != 1.0 or abs(start - lo) > 1:
            _scale_y(canvas, members, lo, start, scale)
        start += height * scale + (gaps[number] if number < len(gaps) else 0)
    return max(0.0, (area[1] - start) / (area[1] - area[0]))


# ---------------------------------------------------------------- 글

def _write(canvas: _Canvas, cell: Cell, body: Any, text: str, result: FillResult) -> None:
    lines = _bulleted(text, cell) if text else [""]
    width, height = _room(canvas, cell, body)
    size = cell.size_pt

    def fits(rows: list[str], pt: float) -> bool:
        return text_height("\n".join(rows), body, pt, width) <= height * _SLACK
    if text and not fits(lines, size):
        least = max(cell.size_pt * _TITLE_MIN if cell.role in _TITLES else cell.size_pt - 1, 1)
        while size > least and not fits(lines, size):
            size = max(size - 1, least)
        result.shrunk.append(cell.id)
        lines, lost = _trim(lines, lambda rows: fits(rows, size))
        result.dropped.extend(lost)
        if not fits(lines, size):
            result.overflow.append(cell.id)
    _put_lines(body, lines)
    if size != cell.size_pt:
        _set_size(body, size)
    props = body.find(f"{{{_A}}}bodyPr")
    auto = props.find(f"{{{_A}}}spAutoFit") if props is not None else None
    if props is not None and auto is not None:
        props.remove(auto)  # 편집할 때 상자가 글에 맞춰 줄어 모양이 어긋나지 않게


def _room(canvas: _Canvas, cell: Cell, body: Any) -> tuple[float, float]:
    props = body.find(f"{{{_A}}}bodyPr")
    get = (lambda name, default: int(props.get(name, default))) if props is not None else (lambda name, default: default)
    ratio_w = ratio_h = 1.0
    if cell.shapes and cell.shapes[0] in canvas.old:
        old, new = canvas.old[cell.shapes[0]], canvas.new[cell.shapes[0]]
        ratio_w, ratio_h = new[2] / max(old[2], 1), new[3] / max(old[3], 1)
    return (max(cell.w * ratio_w - get("lIns", 91440) - get("rIns", 91440), 1),
            max(cell.h * ratio_h - get("tIns", 45720) - get("bIns", 45720), 1))


def _trim(lines: list[str], fits: Any) -> tuple[list[str], list[str]]:
    """들어갈 때까지 뒤쪽 줄을, 한 줄만 남으면 뒤쪽 문장을 통째로 뺀다."""
    lines, lost = list(lines), []
    while len(lines) > 1 and not fits(lines):
        lost.insert(0, _BULLET.sub("", lines.pop()))
    if len(lines) == 1 and not fits(lines):
        parts = _SENTENCE.split(lines[0])
        while len(parts) > 1 and not fits([" ".join(parts)]):
            lost.insert(0, parts.pop())
        lines = [" ".join(parts)]
    return lines, lost


def _bulleted(text: str, cell: Cell) -> list[str]:
    """줄로 나눈 글. 원래 칸이 글머리표를 글자로 쓰면 같은 표를 붙인다(①은 차례로)."""
    lines = [line.strip() for line in re.split(r"\r\n|[\r\n\v]", text) if line.strip()]
    sample = next((match.group(1) for match in map(_BULLET.match, cell.text.split("\n")) if match), None)
    if sample is None:
        return lines
    out = []
    for number, line in enumerate(lines):
        mark = chr(ord("①") + number) if "①" <= sample <= "⑩" and number < 10 else sample
        out.append(f"{mark} {_BULLET.sub('', line)}")
    return out


def _put_lines(body: Any, lines: list[str]) -> None:
    """줄마다 한 문단. k번째 줄은 원래 k번째 문단(모자라면 마지막 문단)의 서식을 쓴다."""
    paragraphs = body.findall(f"{{{_A}}}p")
    originals = [copy.deepcopy(paragraph) for paragraph in paragraphs if paragraph.find(f"{{{_A}}}r") is not None] \
        or [copy.deepcopy(paragraph) for paragraph in paragraphs[:1]]
    for paragraph in paragraphs:
        body.remove(paragraph)
    for number, line in enumerate(lines or [""]):
        if not originals:
            break
        holder = etree.SubElement(body, "holder")
        holder.append(copy.deepcopy(originals[min(number, len(originals) - 1)]))
        _put_text(holder, _CONTROL.sub(" ", line))
        body.append(holder[0])
        body.remove(holder)


def _set_size(body: Any, pt: float) -> None:
    for node in body.iter(f"{{{_A}}}rPr", f"{{{_A}}}endParaRPr"):
        node.set("sz", str(int(round(pt * 100))))


# ---------------------------------------------------------------- 표

def _resize_table(canvas: _Canvas, table: SheetTable, value: Mapping[str, Any]) -> None:
    count = min(len(_rows(value)), table.max_rows)
    if count < table.rows and not value.get("full"):  # full: 글이 길어 행이 적어도 원래 높이를 다 쓴다
        rows = list(canvas.shapes[table.shape].table.rows)
        canvas.new[table.shape][3] = sum(int(row.height) for row in rows[:count + 1])


def _fill_table(canvas: _Canvas, table: SheetTable, value: Mapping[str, Any], result: FillResult, *,
                guide: bool = True, spill: bool = False) -> None:
    grid = canvas.shapes[table.shape].table
    rows = group_names(table, _rows(value))
    columns = [str(name or "").strip() for name in value.get("columns") or []]
    if spill and len(rows) > table.max_rows:
        result.shown[table.id] = table.max_rows
    else:
        result.dropped.extend(" | ".join(cell for cell in row if cell) for row in rows[table.max_rows:])
    rows = rows[:table.max_rows]
    tbl = grid._tbl
    joined = _split_cells(tbl)
    periods = [str(name) for name in value.get("periods") or []]
    if periods and can_refit(table):
        joined = {moved for index in joined if (moved := _moved(table, index, len(periods))) is not None}
        table, (columns, *rows) = _fit_periods(tbl, table, periods, [columns, *rows])
    for tr in list(tbl.tr_lst)[len(rows) + 1:]:
        tbl.remove(tr)
    while len(tbl.tr_lst) < len(rows) + 1:
        tbl.tr_lst[-1].addnext(copy.deepcopy(tbl.tr_lst[-1]))
    width = len(table.limits)
    head = [columns[index] if index < len(columns) and columns[index] else None for index in range(width)]
    bars = list(value.get("bars") or [])
    for number, tr in enumerate(tbl.tr_lst):
        cells = list(tr.tc_lst)
        row = rows[number - 1] if number else []
        for index, tc in enumerate(cells):
            if number == 0:
                name = head[index]
                if index in joined and (name is None or _UNNAMED.match(name)):  # 왼쪽 칸에 합쳐져 있던 이름 없는 머리 칸
                    _put_lines(tc.txBody, [""])
                elif name is not None:  # 머리 글을 주지 않으면 원래 머리 글을 둔다
                    _put_lines(tc.txBody, [name])
                elif GUIDE.search(_cell_text(tc)) or not (guide or index in table.period or common_label(_cell_text(tc))):
                    _put_lines(tc.txBody, [""])
            elif index in table.period:
                _put_lines(tc.txBody, [""])
            else:
                text = row[index] if index < len(row) else ""
                again = number > 1 and _same_group(table, rows[number - 2], row, index)  # 앞 행과 합칠 칸
                _put_lines(tc.txBody, [""] if again else [line.strip() for line in text.split("\n") if line.strip()] or ["-" if row else ""])
        if number and len(row) > width:
            result.dropped.append(" | ".join(row[width:]))
    if table.period:
        _paint_bars(list(tbl.tr_lst)[1:], table.period, bars)
    _fit_rows(canvas, table, grid, result, spill)
    _join_cells(grid, table, rows[:len(tbl.tr_lst) - 1], joined)


_UNNAMED = re.compile(r"^(?:열\s*\d+)?$")


def _split_cells(tbl: Any) -> set[int]:
    """합친 칸을 모두 풀어 칸마다 원래 모양을 준다. 머리 행에서 왼쪽 칸에 합쳐져 있던 열을 돌려준다."""
    lines = [list(tr.tc_lst) for tr in tbl.tr_lst]
    joined = {index for index, tc in enumerate(lines[0]) if tc.get("hMerge") in ("1", "true")}
    for at, cells in enumerate(lines):
        for index, origin in enumerate(cells):
            down, right = int(origin.get("rowSpan") or 1), int(origin.get("gridSpan") or 1)
            if down * right == 1:
                continue
            for name in ("rowSpan", "gridSpan"):
                origin.attrib.pop(name, None)
            for row in range(at, min(at + down, len(lines))):
                for column in range(index, min(index + right, len(cells))):
                    if (row, column) != (at, index):
                        old, new = lines[row][column], copy.deepcopy(origin)
                        old.getparent().replace(old, new)
                        lines[row][column] = new
    return joined


def group_names(table: SheetTable, rows: list[list[str]]) -> list[list[str]]:
    """묶는 열에서 비운 칸은 바로 위 묶음의 이름이다. 다음 장으로 넘어가도 이름이 남게 적어 준다."""
    out: list[list[str]] = []
    for row in rows:
        row = list(row)
        for index in table.groups:
            outer = [at for at in table.groups if at < index]  # 바깥 묶음이 다르면 위 이름은 이 행의 것이 아니다
            if out and index < len(row) and index < len(out[-1]) and not row[index].strip() \
                    and all(row[at].strip() == out[-1][at].strip() for at in outer):
                row[index] = out[-1][index]
        out.append(row)
    return out


def _same_group(table: SheetTable, above: list[str], row: list[str], index: int) -> bool:
    """묶는 열의 칸이 앞 행과 한 묶음인가. 바깥(왼쪽) 묶음이 갈리면 안쪽 묶음도 갈린다."""
    def name(line: list[str], at: int) -> str:
        return line[at].strip() if at < len(line) else ""
    return index in table.groups and name(row, index).strip(" -") != "" and all(name(above, at) == name(row, at) for at in table.groups if at <= index)


def _join_cells(grid: Any, table: SheetTable, rows: list[list[str]], joined: set[int]) -> None:
    """이름 없는 머리 칸과 같은 묶음의 칸을 합친다(가려질 칸의 글은 이미 비웠다)."""
    for index in sorted(joined, reverse=True):
        if index and not _cell_text(grid.cell(0, index)._tc) and not grid.cell(0, index).is_merge_origin:
            first = index - 1
            while first in joined and first and not _cell_text(grid.cell(0, first)._tc):
                first -= 1
            if not grid.cell(0, index).is_spanned:
                grid.cell(0, first).merge(grid.cell(0, index))
    for index in table.groups:
        start = 0
        for at in range(1, len(rows) + 1):
            if at == len(rows) or not _same_group(table, rows[at - 1], rows[at], index):
                if at - start > 1:
                    grid.cell(start + 1, index).merge(grid.cell(at, index))
                start = at


def can_refit(table: SheetTable) -> bool:
    """일정 열 수를 바꿀 수 있는 표: 일정 열이 이어져 있다."""
    return bool(table.period) and table.period == list(range(table.period[0], table.period[-1] + 1))


def _moved(table: SheetTable, index: int, count: int) -> int | None:
    """일정 열을 count개로 바꾼 뒤의 열 번호. 일정 열이면 None(이름을 새로 쓴다)."""
    if index in table.period:
        return None
    return index + count - len(table.period) if index > table.period[-1] else index


def _fit_periods(tbl: Any, table: SheetTable, names: list[str], lines: list[list[str]]) -> tuple[SheetTable, list[list[str]]]:
    """일정 열을 names 수만큼 두고 원래 일정 열 폭을 똑같이 나눈다. (열이 바뀐 표, 새 열 수에 맞춘 머리 글·행)."""
    first, last, count = table.period[0], table.period[-1], len(names)
    cols = list(tbl.tblGrid.gridCol_lst)
    width = sum(int(col.w) for col in cols[first:last + 1]) // count
    groups = [cols, *(list(tr.tc_lst) for tr in tbl.tr_lst)]
    for group in groups:
        for node in group[first + count:last + 1]:
            node.getparent().remove(node)
        for _ in range(count - len(table.period)):
            twin = copy.deepcopy(group[last])
            for ext in twin.findall(f"{{{_A}}}extLst"):  # 열 id가 겹치면 파일을 고쳐 열라는 창이 뜬다
                twin.remove(ext)
            group[last].addnext(twin)
    for col in list(tbl.tblGrid.gridCol_lst)[first:first + count]:
        col.w = width
    room = width / _EMU_PT
    for number, tr in enumerate(tbl.tr_lst):
        for tc, name in zip(list(tr.tc_lst)[first:first + count], names):
            props = tc.get_or_add_tcPr()
            props.set("marL", "0")
            props.set("marR", "0")
            if number:
                continue
            _put_lines(tc.txBody, [name])
            most = max(6, int(room / (max(map(len, names)) * 0.62)))
            for node in tc.iter(f"{{{_A}}}rPr"):
                if int(node.get("sz") or 1000) > most * 100:
                    node.set("sz", str(most * 100))
    period = list(range(first, first + count))
    lines = [[*line[:first], *[""] * count, *line[last + 1:]] if line else line for line in lines]
    return replace(table, period=period, limits=[*table.limits[:first], *[0] * count, *table.limits[last + 1:]], period_names=names,
                   groups=[moved for index in table.groups if (moved := _moved(table, index, count)) is not None]), lines


def _paint_bars(rows: list[Any], period: list[int], bars: list[Any]) -> None:
    """일정 막대: 원본의 막대 색(그 줄의 다른 칸과 다른 바탕색)을 그 줄의 시작~끝 열에 칠하고 나머지는 지운다."""
    def solid(tc: Any) -> Any | None:
        return tc.find(f"{{{_A}}}tcPr/{{{_A}}}solidFill")

    plain, active = [], []
    for tr in rows:
        cells = list(tr.tc_lst)
        base = next((cells[index] for index in range(len(cells)) if index not in period), cells[0])
        off = [cells[index] for index in period if fill_of(cells[index]) == fill_of(base)]
        on = [cells[index] for index in period if fill_of(cells[index]) != fill_of(base)]
        if len(on) == len(period) and len({fill_of(tc) for tc in on}) > 1:  # 바탕이 따로인 표: 가장 흔한 색이 바탕
            shades = [fill_of(tc) for tc in on]
            common = max(set(shades), key=shades.count)
            off, on = [tc for tc in on if fill_of(tc) == common], [tc for tc in on if fill_of(tc) != common]
        plain.append(copy.deepcopy(solid(off[0] if off else base)))
        active.append(copy.deepcopy(solid(on[0])) if on else None)
    spare = next((paint for paint in active if paint is not None), None)
    for number, tr in enumerate(rows):
        bar = bars[number] if number < len(bars) else None
        valid = isinstance(bar, (list, tuple)) and len(bar) == 2 and all(isinstance(end, int) for end in bar)
        first, last = (bar[0], bar[1]) if valid else (1, 0)
        for position, index in enumerate(period):
            tc = list(tr.tc_lst)[index]
            paint = (active[number] if active[number] is not None else spare) if first <= position <= last else plain[number]
            old = solid(tc)
            if old is None or paint is None:
                continue
            old.getparent().replace(old, copy.deepcopy(paint))


def _cell_text(tc: Any) -> str:
    return " ".join("".join(node.text or "" for node in p.iter(f"{{{_A}}}t")) for p in tc.txBody.findall(f"{{{_A}}}p")).strip()


def _fit_rows(canvas: _Canvas, table: SheetTable, grid: Any, result: FillResult, spill: bool = False) -> None:
    """행 높이를 글에 맞춘다. 표가 자리보다 높아지면 글자를 1pt 줄이고, 그래도 높으면 긴 칸의 뒤쪽 줄, 그다음 마지막 행을 뺀다.
    spill이면 줄을 빼기 전에 마지막 행부터 다음 장으로 넘긴다."""
    room = canvas.new[table.shape][3]
    widths = [int(column.width) for column in grid.columns]
    rows = list(grid._tbl.tr_lst)
    sizes = [int(node.get("sz")) / 100 for node in grid._tbl.iter(f"{{{_A}}}rPr") if node.get("sz")] or [10.0]

    def need(tc: Any, width: int) -> float:
        sz = next((int(node.get("sz")) / 100 for node in tc.iter(f"{{{_A}}}rPr") if node.get("sz")), sizes[0])
        props = tc.find(f"{{{_A}}}tcPr")
        margin = {name: int(props.get(name, default)) if props is not None else default
                  for name, default in (("marL", 91440), ("marR", 91440), ("marT", 45720), ("marB", 45720))}
        text = "\n".join("".join(node.text or "" for node in p.iter(f"{{{_A}}}t")) for p in tc.txBody.findall(f"{{{_A}}}p"))
        return text_height(text, tc.txBody, sz, width - margin["marL"] - margin["marR"]) + margin["marT"] + margin["marB"]

    def heights() -> list[float]:
        return [max(need(tc, width) for tc, width in zip(tr.tc_lst, widths)) for tr in rows]
    wanted = heights()
    if sum(wanted) > room * _SLACK:
        for node in grid._tbl.iter(f"{{{_A}}}rPr", f"{{{_A}}}endParaRPr"):
            if node.get("sz"):
                node.set("sz", str(int(node.get("sz")) - 100))
        result.shrunk.append(table.id)
        wanted = heights()
    lost: list[str] = []
    while spill and sum(wanted) > room * _SLACK and len(rows) > 2:
        grid._tbl.remove(rows.pop())
        wanted = heights()
        result.shown[table.id] = len(rows) - 1
    while sum(wanted) > room * _SLACK:
        number = max(range(len(rows)), key=lambda index: wanted[index])
        longest = max(zip(rows[number].tc_lst, widths), key=lambda pair: need(*pair))[0]
        paragraphs = longest.txBody.findall(f"{{{_A}}}p")
        if len(paragraphs) < 2:
            if len(rows) <= 2:
                result.overflow.append(table.id)
                break
            last = rows.pop()  # 줄을 더 뺄 수 없으면 마지막 행을 통째로 뺀다
            lost.insert(0, " | ".join(text for text in map(_cell_text, last.tc_lst) if text))
            grid._tbl.remove(last)
            wanted = heights()
            continue
        result.dropped.append(_BULLET.sub("", "".join(node.text or "" for node in paragraphs[-1].iter(f"{{{_A}}}t"))))
        longest.txBody.remove(paragraphs[-1])
        wanted = heights()
    result.dropped.extend(lost)
    spare = max(room - sum(wanted), 0)
    even = room / len(rows)
    grow = [max(even - height, 0) for height in wanted]
    total = sum(grow)
    for tr, height, extra in zip(rows, wanted, grow):
        tr.set("h", str(round(height + (spare * extra / total if total else 0))))
