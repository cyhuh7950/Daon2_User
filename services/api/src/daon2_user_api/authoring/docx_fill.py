"""DOCX 패턴 블록 복제·채우기(WO-N11 ④ 작업 3, 설계 §5.4-C·F). 순수 함수, DB 없음.

템플릿에 글자 없이 남긴 표지·장 구분·제목 띠·강조 상자·숫자 강조 행·표 블록을 깊은 복사해(`clone_block`) 글을 채운다(`fill_*`).
- 채운 런의 서식은 그 자리 첫 글자 런 서식을 그대로 쓴다. 나머지 글자 런은 지우지 않고 `w:t`만 비운다.
- 블록 모양이 예상과 다르면 예외 대신 False를 돌려주고 남은 글자만 비운다(작업 4가 내장 블록으로 대신한다).
- 복제본의 패턴 북마크는 지운다. 표지 역할 북마크 `daon_pattern_cover_<역할>`만은 `fill_cover`가 찾아야 하므로
  `daon_fill_cover_<역할>`로 이름을 바꿔 남기고 `fill_cover`가 채운 뒤 지운다(조립 뒤 원본에만 패턴 북마크가 남는다).
- 표지 제목이 자리보다 길어 글자 크기를 줄이는 일(text_fit)은 이 모듈이 하지 않는다(작업 4가 필요할 때 부른다).
"""
from __future__ import annotations

import copy
import re
from typing import Any

from daon2_user_api.authoring.docx_patterns import (
    BOOKMARK_PREFIX,
    COVER_ROLES,
    _in_fallback,
    _owner,
    _w,
    end_with_paragraph,
)

FILL_ROLE_PREFIX = "daon_fill_cover_"
_WP = "{http://schemas.openxmlformats.org/drawingml/2006/wordprocessingDrawing}"
_XML_SPACE = "{http://www.w3.org/XML/1998/namespace}space"
_DEFAULT_GRID = 9000
_KPI_RANGE = (2, 4)
_MIN_SHARE = 0.10


# ---------------------------------------------------------------- 복제

def _max_int(values: Any) -> int:
    best = 0
    for value in values:
        try:
            best = max(best, int(value))
        except (TypeError, ValueError):
            continue
    return best


def _numbering_root(doc: Any) -> Any:
    try:
        return doc.part.numbering_part.element
    except (KeyError, NotImplementedError, AttributeError):
        return None


def _restart_numbering(doc: Any, copies: list[Any]) -> None:
    """복제본의 목록 번호를 새 w:num(같은 abstractNum, 1부터 다시 시작)으로 돌린다."""
    used = {node.get(_w("val")) for element in copies for node in element.iter(_w("numId"))
            if node.getparent() is not None and node.getparent().tag == _w("numPr")}
    used.discard(None)
    used.discard("0")
    if not used:
        return
    root = _numbering_root(doc)
    if root is None:
        return
    nums = {num.get(_w("numId")): num for num in root.iterchildren(_w("num"))}
    next_id = _max_int(nums) + 1
    mapping: dict[str, str] = {}
    for old in sorted(used):
        source = nums.get(old)
        abstract = source.find(_w("abstractNumId")) if source is not None else None
        if abstract is None:
            continue
        num = source.makeelement(_w("num"), {_w("numId"): str(next_id)})
        num.append(copy.deepcopy(abstract))
        for level in range(9):
            override = num.makeelement(_w("lvlOverride"), {_w("ilvl"): str(level)})
            override.append(override.makeelement(_w("startOverride"), {_w("val"): "1"}))
            num.append(override)
        last = list(root.iterchildren(_w("num")))[-1]
        last.addnext(num)
        mapping[old] = str(next_id)
        next_id += 1
    for element in copies:
        for node in element.iter(_w("numId")):
            if node.getparent() is not None and node.getparent().tag == _w("numPr") and node.get(_w("val")) in mapping:
                node.set(_w("val"), mapping[node.get(_w("val"))])


_SIDE_RELS = ("/header", "/footer", "/footnotes", "/endnotes", "/comments")


def _side_roots(doc: Any) -> list[Any]:
    """머리말·꼬리말·각주·미주·메모 파트의 루트 요소(그림 docPr id·북마크 id는 문서 전체에서 유일해야 한다)."""
    roots: list[Any] = []
    for rel in doc.part.rels.values():
        if rel.is_external or not rel.reltype.endswith(_SIDE_RELS):
            continue
        element = getattr(rel.target_part, "element", None)
        if element is not None:
            roots.append(element)
    return roots


def clone_block(doc: Any, elements: list[Any], anchor: Any) -> list[Any]:
    """블록 요소를 깊게 복사해 anchor 앞에 차례로 넣고 복제본 목록을 돌려준다.

    그림 docPr id·북마크 id를 문서에서 유일하게, 목록 번호는 새 w:num으로 다시 시작, 그림 관계(r:embed)는 같은 파트를 공유한다.
    복제본의 패턴 북마크는 지운다(표지 역할 북마크는 `daon_fill_cover_<역할>`로 이름만 바꿔 남김)."""
    body = doc.element.body
    roots = [body] + _side_roots(doc)
    next_doc_pr = _max_int(node.get("id") for root in roots for node in root.iter(_WP + "docPr")) + 1
    next_mark = _max_int(node.get(_w("id")) for root in roots
                         for node in root.iter(_w("bookmarkStart"), _w("bookmarkEnd"))) + 1
    copies = [copy.deepcopy(element) for element in elements]
    for element in copies:
        anchor.addprevious(element)
    for element in copies:
        for node in element.iter(_WP + "docPr"):
            node.set("id", str(next_doc_pr))
            next_doc_pr += 1
    mapping: dict[str, str] = {}
    for element in copies:
        for node in list(element.iter(_w("bookmarkStart"), _w("bookmarkEnd"))):
            name = node.get(_w("name")) or ""
            if node.tag == _w("bookmarkStart") and name.startswith(BOOKMARK_PREFIX):
                role = name[len(BOOKMARK_PREFIX + "cover_"):] if name.startswith(BOOKMARK_PREFIX + "cover_") else None
                if role in COVER_ROLES:
                    node.set(_w("name"), FILL_ROLE_PREFIX + role)
                else:
                    for root in copies:  # Word로 다시 저장한 틀: 끝이 다른(마지막) 요소 안에 있다
                        _drop_bookmark(node, root)
                    continue
            old = node.get(_w("id"))
            if old not in mapping:
                mapping[old] = str(next_mark)
                next_mark += 1
            node.set(_w("id"), mapping[old])
    _restart_numbering(doc, copies)
    return copies


def _drop_bookmark(start: Any, root: Any) -> None:
    """패턴 북마크 시작과 같은 id의 끝을 복제본에서 지운다."""
    mark_id = start.get(_w("id"))
    for end in list(root.iter(_w("bookmarkEnd"))):
        if end.get(_w("id")) == mark_id and end.getparent() is not None:
            end.getparent().remove(end)
    if start.getparent() is not None:
        start.getparent().remove(start)


# ---------------------------------------------------------------- 글자 채우기

def _own_runs(paragraph: Any) -> list[Any]:
    return [run for run in paragraph.iter(_w("r")) if _owner(run, _w("p")) is paragraph and not _in_fallback(run)]


def _set_run_text(run: Any, text: str) -> Any:
    """런의 첫 w:t에 글자를 넣고(없으면 만들고) 나머지 w:t는 비운다. 채운 w:t를 돌려준다."""
    nodes = list(run.iterchildren(_w("t")))
    if nodes:
        target = nodes[0]
    else:
        target = run.makeelement(_w("t"), {})
        properties = run.find(_w("rPr"))
        if properties is not None:
            properties.addnext(target)
        else:
            run.insert(0, target)
    target.text = text
    target.set(_XML_SPACE, "preserve")
    for extra in nodes[1:]:
        extra.text = ""
    return target


def _fill_paragraph(paragraph: Any, text: str, filled: set[Any]) -> None:
    """문단의 첫 글자 런(w:t가 있는 첫 런)에 글자를 넣고 나머지 런의 글자는 비운다. 런이 없으면 문단 부호 서식을 본뜬 런을 만든다."""
    runs = _own_runs(paragraph)
    first = next((run for run in runs if run.find(_w("t")) is not None), runs[0] if runs else None)
    if first is None:
        first = paragraph.makeelement(_w("r"), {})
        mark = paragraph.find(f"{_w('pPr')}/{_w('rPr')}")
        if mark is not None:
            first.append(copy.deepcopy(mark))
        paragraph.append(first)
    filled.add(_set_run_text(first, text))


def _clear_rest(elements: list[Any], filled: set[Any]) -> None:
    for element in elements:
        for node in element.iter(_w("t")):
            if node not in filled:
                node.text = ""


def _text_paragraphs(container: Any) -> list[Any]:
    """컨테이너(표 칸 등) 안 문단 중 자신의 런을 가진 것(안에 든 글 상자 문단은 제외)."""
    return [p for p in container.iter(_w("p")) if _own_runs(p) and not _in_fallback(p)]


def _removable(paragraph: Any) -> bool:
    """줄째 지워도 되는 문단: 구역 설정·쪽 나누기·그림이 없는 문단."""
    if paragraph.find(f"{_w('pPr')}/{_w('sectPr')}") is not None:
        return False
    return not any(True for _ in paragraph.iter(_w("br"), _w("drawing"), _w("pict")))


def _remove_paragraph(paragraph: Any, elements: list[Any]) -> bool:
    parent = paragraph.getparent()
    if parent is None or not _removable(paragraph):
        return False
    if parent.tag in (_w("tc"), _w("txbxContent")) and len(parent.findall(_w("p"))) <= 1:
        return False  # 칸·글 상자에는 문단이 하나 이상 있어야 한다
    parent.remove(paragraph)
    end_with_paragraph(parent)
    if paragraph in elements:
        elements.remove(paragraph)
    return True


_HEADING_ID = re.compile(r"^(heading|제목)\d$|^title$")


def _is_heading(paragraph: Any) -> bool:
    """제목 스타일(스타일 id가 heading N·제목 N·title)이거나 outline 수준이 있는 문단."""
    properties = paragraph.find(_w("pPr"))
    if properties is None:
        return False
    if properties.find(_w("outlineLvl")) is not None:
        return True
    style = properties.find(_w("pStyle"))
    return style is not None and bool(_HEADING_ID.match((style.get(_w("val")) or "").replace(" ", "").lower()))


def _title_paragraph(candidates: list[Any]) -> Any:
    """제목을 넣을 문단: 제목 스타일 문단이 있으면 그것, 없으면 첫 글 문단."""
    return next((p for p in candidates if _is_heading(p)), candidates[0])


def _fill_box(elements: list[Any], text: str) -> bool:
    """칸 하나 표 또는 문단 묶음의 글 문단 중 첫째에 글자를 넣고 나머지 글 문단은 줄째 지운다."""
    candidates = [p for element in elements for p in _text_paragraphs(element)]
    if not candidates:
        _clear_rest(elements, set())
        return False
    filled: set[Any] = set()
    title = _title_paragraph(candidates)
    _fill_paragraph(title, text, filled)
    for extra in [p for element in elements for p in element.iter(_w("p"))
                  if p is not title and _owner(p, _w("p")) is None]:
        _remove_paragraph(extra, elements)
    _clear_rest(elements, filled)
    return True


def fill_callout(elements: list[Any], text: str) -> bool:
    """강조 상자(칸 하나 표·문단 묶음)에 글을 넣는다."""
    return _fill_box(elements, text)


def fill_band(elements: list[Any], text: str) -> bool:
    """제목 띠(1칸 표)에 장 제목을 넣는다."""
    return _fill_box(elements, text)


def fill_divider(elements: list[Any], title: str, subtitle: str | None) -> bool:
    """장 구분 페이지: 글 문단 첫째에 제목, 둘째에 부제(없으면 줄째 지움), 셋째 이후는 지운다."""
    candidates = [p for element in elements if element.tag == _w("p") for p in _text_paragraphs(element)
                  if _owner(p, _w("p")) is None]
    if not candidates:
        _clear_rest(elements, set())
        return False
    filled: set[Any] = set()
    head = _title_paragraph(candidates)
    _fill_paragraph(head, title, filled)
    rest = [p for p in candidates if p is not head]
    if subtitle and rest:
        _fill_paragraph(rest[0], subtitle, filled)
        rest = rest[1:]
    for extra in rest:
        _remove_paragraph(extra, elements)
    _clear_rest(elements, filled)
    return True


def fill_cover(elements: list[Any], *, title: str, subtitle: str | None, author: str | None, date: str) -> None:
    """표지 역할 자리(북마크 `daon_pattern_cover_<역할>` 또는 복제본의 `daon_fill_cover_<역할>`)에 글을 넣는다.
    값이 없는 역할 줄은 줄째 지운다(구역 설정·쪽 나누기·그림이 든 문단이면 글자만 비움). 채운 뒤 역할 북마크를 지운다."""
    values = {"title": title, "subtitle": subtitle, "author": author, "date": date}
    roles: dict[str, Any] = {}
    marks: list[Any] = []
    for element in elements:
        for mark in element.iter(_w("bookmarkStart")):
            name = mark.get(_w("name")) or ""
            for prefix in (FILL_ROLE_PREFIX, BOOKMARK_PREFIX + "cover_"):
                if name.startswith(prefix) and name[len(prefix):] in COVER_ROLES:
                    marks.append(mark)
                    paragraph = _owner(mark, _w("p"))
                    if paragraph is not None:
                        roles.setdefault(name[len(prefix):], paragraph)
    filled: set[Any] = set()
    for role in COVER_ROLES:
        paragraph = roles.get(role)
        if paragraph is None:
            continue
        value = values[role]
        if value:
            _fill_paragraph(paragraph, value, filled)
        else:
            _remove_paragraph(paragraph, elements)
    for mark in marks:
        _drop_bookmark(mark, mark.getroottree().getroot())
    _clear_rest(elements, filled)


# ---------------------------------------------------------------- 표

def _grid_total(tbl: Any) -> int:
    grid = tbl.find(_w("tblGrid"))
    widths = [_max_int([col.get(_w("w"))]) for col in grid] if grid is not None else []
    total = sum(widths)
    if total:
        return total
    row = tbl.find(_w("tr"))
    cells = row.findall(_w("tc")) if row is not None else []
    total = sum(_max_int([cell.find(f"{_w('tcPr')}/{_w('tcW')}").get(_w("w"))])
                for cell in cells if cell.find(f"{_w('tcPr')}/{_w('tcW')}") is not None)
    return total or _DEFAULT_GRID


def _set_widths(tbl: Any, widths: list[int]) -> None:
    grid = tbl.find(_w("tblGrid"))
    if grid is None:
        grid = tbl.makeelement(_w("tblGrid"), {})
        properties = tbl.find(_w("tblPr"))
        if properties is not None:
            properties.addnext(grid)
        else:
            tbl.insert(0, grid)
    for col in list(grid):
        grid.remove(col)
    for width in widths:
        grid.append(grid.makeelement(_w("gridCol"), {_w("w"): str(width)}))
    for row in tbl.iterchildren(_w("tr")):
        for cell, width in zip(row.iterchildren(_w("tc")), widths):
            properties = cell.find(_w("tcPr"))
            if properties is None:
                properties = cell.makeelement(_w("tcPr"), {})
                cell.insert(0, properties)
            size = properties.find(_w("tcW"))
            if size is None:
                size = properties.makeelement(_w("tcW"), {})
                properties.insert(0, size)
            size.set(_w("w"), str(width))
            size.set(_w("type"), "dxa")


def _set_table_width(tbl: Any, width: int) -> None:
    """표 폭(w:tblW)을 dxa 값으로 맞춘다(없으면 만든다. 스키마 순서상 tblStyle·tblpPr·tblOverlap·bidiVisual 뒤)."""
    properties = tbl.find(_w("tblPr"))
    if properties is None:
        properties = tbl.makeelement(_w("tblPr"), {})
        tbl.insert(0, properties)
    size = properties.find(_w("tblW"))
    if size is None:
        size = properties.makeelement(_w("tblW"), {})
        before = [child for child in properties
                  if child.tag in {_w(tag) for tag in ("tblStyle", "tblpPr", "tblOverlap", "bidiVisual", "tblStyleRowBandSize",
                                                        "tblStyleColBandSize")}]
        if before:
            before[-1].addnext(size)
        else:
            properties.insert(0, size)
    size.set(_w("w"), str(width))
    size.set(_w("type"), "dxa")


def _simple_grid(tbl: Any) -> bool:
    return not any(True for _ in tbl.iter(_w("gridSpan"), _w("vMerge"), _w("hMerge")))


def _cell_paragraphs(cell: Any) -> list[Any]:
    return list(cell.iterchildren(_w("p")))


def _fill_cell(cell: Any, text: str, filled: set[Any]) -> None:
    """칸의 첫 문단에 글자를 넣고 나머지 문단은 지운다(칸에 문단 하나는 남김)."""
    paragraphs = _cell_paragraphs(cell)
    if not paragraphs:
        paragraph = cell.makeelement(_w("p"), {})
        cell.append(paragraph)
        paragraphs = [paragraph]
    first = next((p for p in paragraphs if _own_runs(p)), paragraphs[0])
    _fill_paragraph(first, text, filled)
    for extra in paragraphs:
        if extra is not first and _removable(extra):
            cell.remove(extra)
    end_with_paragraph(cell)


def _display_width(text: str) -> int:
    return sum(2 if ord(ch) > 0x2E7F else 1 for ch in text)


def _shares(columns: list[str], rows: list[list[str]]) -> list[float]:
    count = len(columns)
    weights = [max(_display_width(str(columns[j])), *(_display_width(str(row[j])) for row in rows if j < len(row)), 4)
               if rows else max(_display_width(str(columns[j])), 4) for j in range(count)]
    total = sum(weights)
    shares = [max(weight / total, min(_MIN_SHARE, 0.6 / count)) for weight in weights]
    scale = sum(shares)
    return [share / scale for share in shares]


def _shape_cells(row: Any, count: int) -> None:
    """행의 칸을 count개로 맞춘다: 부족하면 첫 칸 서식을 지키고 나머지 칸 서식을 반복, 넘치면 앞에서부터 남긴다."""
    cells = list(row.iterchildren(_w("tc")))
    source = len(cells)
    for cell in cells:
        row.remove(cell)
    for index in range(count):
        if index < source:
            template = cells[index]
        else:
            template = cells[1 + (index - 1) % (source - 1)] if source > 1 else cells[0]
        row.append(copy.deepcopy(template))


def fill_table(elements: list[Any], columns: list[str], rows: list[list[str]], *, max_width: int | None = None) -> bool:
    """머리 행·본문 행 서식을 복제해 행·열을 맞추고 글을 채운다. 열 폭은 글자 길이 비례(최소 폭 보장), 표 폭 합 유지.
    max_width(twips)가 주어지면 열 폭 합을 그 안으로 줄인다. 표 모양이 아니거나 병합 칸·머리 행 뒤 본문 행이 없으면 False(글자만 비움)."""
    tbl = elements[0] if elements and elements[0].tag == _w("tbl") else None
    trs = list(tbl.iterchildren(_w("tr"))) if tbl is not None else []
    if tbl is None or len(trs) < 2 or not columns or not _simple_grid(tbl):
        _clear_rest(elements, set())
        return False
    total = _grid_total(tbl)
    if max_width:
        total = min(total, max_width)
    header, body_rows = trs[0], trs[1:]
    for row in trs:
        tbl.remove(row)
    count = len(columns)
    filled: set[Any] = set()
    new_rows = [copy.deepcopy(header)] + [copy.deepcopy(body_rows[index % len(body_rows)]) for index in range(len(rows))]
    values = [list(columns)] + [list(row) for row in rows]
    for row, cells_text in zip(new_rows, values):
        _shape_cells(row, count)
        for cell, index in zip(row.iterchildren(_w("tc")), range(count)):
            _fill_cell(cell, str(cells_text[index]) if index < len(cells_text) else "", filled)
        tbl.append(row)
    widths = [max(int(total * share), 1) for share in _shares([str(c) for c in columns], [[str(v) for v in row] for row in rows])]
    _set_widths(tbl, widths)
    if max_width:
        _set_table_width(tbl, sum(widths))  # 표 폭(tblW)이 더 넓으면 Word가 표를 늘려 점검한 모습과 달라진다
    _clear_rest(elements, filled)
    return True


def _append_label(paragraph: Any, label: str, filled: set[Any]) -> None:
    """칸 문단이 하나뿐일 때 숫자 뒤에 줄바꿈과 설명 런을 덧붙인다(숫자 런 서식 복제, 글자 크기는 문단 스타일 크기로)."""
    runs = [run for run in _own_runs(paragraph) if run.find(_w("t")) is not None]
    if not runs:
        return
    source = runs[0]
    line = source.makeelement(_w("r"), {})
    line.append(line.makeelement(_w("br"), {}))
    text_run = copy.deepcopy(source)
    properties = text_run.find(_w("rPr"))
    if properties is not None:
        for tag in ("sz", "szCs"):
            for node in properties.findall(_w(tag)):
                properties.remove(node)
    filled.add(_set_run_text(text_run, label))
    runs[-1].addnext(line)
    line.addnext(text_run)


def fill_kpi_row(elements: list[Any], items: list[dict]) -> bool:
    """숫자 강조 행: 칸 수를 항목 수에 맞추고(같은 서식으로 늘리거나 뒤 칸을 지움) 칸마다 숫자(첫 문단)·설명(둘째 문단)을 넣는다.
    항목이 2~4개가 아니거나 한 행 표가 아니면 False(글자만 비움)."""
    tbl = elements[0] if elements and elements[0].tag == _w("tbl") else None
    trs = list(tbl.iterchildren(_w("tr"))) if tbl is not None else []
    count = len(items)
    if (tbl is None or len(trs) != 1 or not _simple_grid(tbl)
            or not _KPI_RANGE[0] <= count <= _KPI_RANGE[1] or not trs[0].findall(_w("tc"))):
        _clear_rest(elements, set())
        return False
    row = trs[0]
    total = _grid_total(tbl)
    cells = row.findall(_w("tc"))
    for extra in cells[count:]:
        row.remove(extra)
    cells = row.findall(_w("tc"))
    while len(cells) < count:
        row.append(copy.deepcopy(cells[-1]))
        cells = row.findall(_w("tc"))
    _set_widths(tbl, [total // count] * count)
    filled: set[Any] = set()
    for cell, item in zip(cells, items):
        paragraphs = [p for p in _cell_paragraphs(cell) if _own_runs(p)] or _cell_paragraphs(cell)
        if not paragraphs:
            paragraph = cell.makeelement(_w("p"), {})
            cell.append(paragraph)
            paragraphs = [paragraph]
        _fill_paragraph(paragraphs[0], str(item.get("value", "")), filled)
        label = str(item.get("label") or "")
        if len(paragraphs) == 1 and label:
            _append_label(paragraphs[0], label, filled)
        if len(paragraphs) > 1:
            if label:
                _fill_paragraph(paragraphs[1], label, filled)
            elif _removable(paragraphs[1]):
                cell.remove(paragraphs[1])
            for extra in paragraphs[2:]:
                if _removable(extra):
                    cell.remove(extra)
        end_with_paragraph(cell)
    _clear_rest(elements, filled)
    return True
