"""제안서 장표로 덱 만들기(설계 2026-12-14 제안서 템플릿 장표 §4.5).

모든 장을 템플릿 장표 복제로 만든다. 본문은 `values`의 칸 번호별 글을 넣고, 공통 틀·표지·목차·장 구분·요구 대응표는
서버가 채운다. 쪽 번호·장의 절 목록·요구의 제안 위치는 `pages`에서 계산한다. 템플릿에 표지·장 구분·조견표 장이 없으면
본문 장의 공통 틀만 남긴 장으로 대신한다.
"""
from __future__ import annotations

import copy
import io
import math
import re
from dataclasses import dataclass, field
from typing import Any, Sequence

from lxml import etree
from pptx import Presentation
from pptx.opc.constants import RELATIONSHIP_TYPE as RT

from .pptx_clone import clone_slide
from .pptx_render import FIXED_TIME, _delete_slide, _normalize_zip, _write_notes
from .pptx_sheet_fill import FillResult, _put_lines, _set_size, fill_sheet, group_names
from .pptx_sheets import Cell, Sheet, bodies_of, read_sheets, text_height

_A = "http://schemas.openxmlformats.org/drawingml/2006/main"
_EMU_PT = 12700
_BLANK_MAX = 0.25
_SMALL_TITLE = 20  # 이 글자 수 이하인 맨 위 칸은 쪽의 작은 제목으로 본다
_ROMAN = ((10, "X"), (9, "IX"), (5, "V"), (4, "IV"), (1, "I"))


@dataclass
class SheetDeck:
    content: bytes
    issues: list[dict] = field(default_factory=list)  # {"page": 쪽(1부터), "kind", "text"}
    pictures: int = 0  # 템플릿에서 따라온 그림 수(같은 그림은 하나로)
    origins: list[int] = field(default_factory=list)  # 만든 쪽마다 받은 pages의 자리. 긴 표를 다음 장으로 이으면 같은 자리가 되풀이된다


@dataclass
class _Chapter:
    number: int | None
    title: str
    sections: list[tuple[str, str]] = field(default_factory=list)  # (절 제목, 첫 쪽 번호)


def render_sheets(template: bytes, pages: list[dict], *, title: str, agency: str, proposer: str,
                  closing_note: str = "") -> SheetDeck:
    """pages: `kind` cover·toc·section·matrix·body.

    - cover: subtitle, project, date
    - section: chapter(번호)
    - body: sheet(템플릿 장 번호), chapter, chapter_title, section_title, headline, requirement(장에 보일 번호), requirements(대응표가
      가리킬 번호들), values, notes, refs
    - matrix: groups [{"title", "rows": [{"no", "name", "place"?, "page"?}]}]
    """
    prs = Presentation(io.BytesIO(template))
    sheets = read_sheets(prs)
    originals = list(prs.slides)
    pages, origins = _continued(template, sheets, pages, title, agency, proposer)
    maker = _Maker(prs, sheets, originals, pages, title, agency, proposer)
    for index, page in enumerate(pages):
        slide, notes = maker.make(index, page)
        spec = {"notes": "\n".join(part for part in (str(page.get("notes") or "").strip(), *notes) if part), "refs": page.get("refs"), "basis": page.get("basis")}
        _write_notes(slide, spec, closing_note if index == len(pages) - 1 else "")
    for original in originals:
        _delete_slide(prs, original)
    for element in list(prs.part._element.iter()):  # 지운 장을 가리키는 구역 목록이 남으면 파일이 깨졌다고 나온다
        if isinstance(element.tag, str) and etree.QName(element.tag).localname in ("custShowLst", "sectionLst"):
            holder = element.getparent()
            (holder.getparent() if etree.QName(holder.tag).localname == "ext" else holder).remove(
                holder if etree.QName(holder.tag).localname == "ext" else element)
    parts = [part for slide in prs.slides for part in (slide.part, slide.slide_layout.part, slide.slide_layout.slide_master.part)]
    pictures = {str(rel.target_part.partname) for part in parts for rel in part.rels.values() if rel.reltype == RT.IMAGE and not rel.is_external}
    core = prs.core_properties
    core.title = title
    core.author = core.last_modified_by = ""
    core.created = core.modified = FIXED_TIME
    core.revision = 1
    buffer = io.BytesIO()
    prs.save(buffer)
    return SheetDeck(_normalize_zip(buffer.getvalue()), maker.issues, len(pictures), origins)


CONTINUED = " (계속)"
_LEAST_ROWS = 3  # 이어지는 장의 표에 적어도 이만큼은 둔다


def _continued(template: bytes, sheets: list[Sheet], pages: list[dict], title: str, agency: str, proposer: str) -> tuple[list[dict], list[int]]:
    """표가 길어 한 장에 다 들어가지 않는 쪽을 같은 장표의 다음 쪽으로 잇는다. (새 쪽 목록, 쪽마다 원래 자리)."""
    prs = Presentation(io.BytesIO(template))
    maker = _Maker(prs, sheets, list(prs.slides), pages, title, agency, proposer)
    out: list[dict] = []
    origins: list[int] = []
    for index, page in enumerate(pages):
        rest: dict | None = page
        count = sum(len(table.get("rows") or []) for table in ((page.get("values") or {}).get("tables") or {}).values())
        for _ in range(1 + count if page["kind"] == "body" else 0):  # 한 장에 적어도 한 행은 들어간다
            assert rest is not None
            now, rest = _split_page(maker, index, rest, sheets[int(page["sheet"])])
            out.append(now)
            origins.append(index)
            if rest is None:
                break
        if rest is not None:
            out.append(rest)
            origins.append(index)
    return out, origins


def _split_page(maker: _Maker, index: int, page: dict, sheet: Sheet) -> tuple[dict, dict | None]:
    """(이 장에 들어가는 만큼, 다음 장에 이을 나머지). 실제로 넣어 보고 나눈다."""
    values = page.get("values") or {}
    tables = values.get("tables") or {}
    if any(table.groups for table in sheet.tables):  # 묶음 이름은 다음 장 첫 행에도 있어야 한다
        shapes = {table.id: table for table in sheet.tables}
        tables = {name: {**table, "rows": group_names(shapes[name], [[str(cell or "") for cell in row] for row in table.get("rows") or []])}
                  if name in shapes else table for name, table in tables.items()}
        values = {**values, "tables": tables}
        page = {**page, "values": values}
    if not any(len(table.get("rows") or []) > 1 for table in tables.values()):
        return page, None

    def probe(wanted: dict) -> dict[str, int]:
        slide = clone_slide(maker.prs, maker.originals[sheet.index])
        try:
            return fill_sheet(slide, sheet, maker.body_values(index, wanted), spill=True).shown
        finally:
            _delete_slide(maker.prs, slide)
    first = probe(page)
    if not first:
        return page, None
    tables = {name: {**table, "full": True} if name in first else table for name, table in tables.items()}
    page = {**page, "values": {**values, "tables": tables}}
    shown = probe(page)
    if not shown:
        return page, None
    now, later = {}, {}
    for name, table in tables.items():
        rows, bars = list(table.get("rows") or []), list(table.get("bars") or [])
        at = shown.get(name, len(rows))
        if len(rows) - at < _LEAST_ROWS and at < len(rows):  # 한두 행만 남으면 앞 장에서 더 넘긴다
            at = min(at, max(len(rows) - _LEAST_ROWS, (len(rows) + 1) // 2))
        now[name] = {**table, "rows": rows[:at], "bars": bars[:at]}
        if at < len(rows):
            later[name] = {**{key: value for key, value in table.items() if key != "full"}, "rows": rows[at:], "bars": bars[at:]}
    kept = {cell.id for cell in sheet.all_cells() if cell.role in ("heading", "key_message")}  # 핵심 메시지를 빼면 그 자리가 휑하게 빈다
    plain = [cell for cell in sheet.cells if cell.role == "text" and cell.shapes]
    first = min(plain, key=lambda cell: cell.y, default=None)
    if first is not None and first.limit <= _SMALL_TITLE:  # 맨 위 작은 제목은 이어지는 쪽에도 있어야 어느 쪽의 표인지 안다
        kept.add(first.id)
    headline = str(page.get("headline") or "")
    more = {**page, "headline": headline if headline.endswith(CONTINUED) or not headline else headline + CONTINUED, "notes": "",
            "values": {**values, "cells": {name: text for name, text in (values.get("cells") or {}).items() if name in kept}, "tables": later}}
    return {**page, "values": {**values, "tables": now}}, more


class _Maker:
    def __init__(self, prs: Any, sheets: list[Sheet], originals: list[Any], pages: list[dict], title: str, agency: str,
                 proposer: str) -> None:
        self.prs, self.sheets, self.originals = prs, sheets, originals
        self.title, self.agency, self.proposer = title, agency, proposer
        self.issues: list[dict] = []
        self.continued = {index: str(page.get("headline") or "").endswith(CONTINUED) for index, page in enumerate(pages)}  # 남은 행만 있는 장은 비어 보여도 된다
        self.by_kind = {sheet.kind: sheet for sheet in reversed(sheets)}
        bodies = [sheet for sheet in sheets if sheet.kind in ("body", "matrix")]
        if not bodies:
            raise ValueError("template has no body sheet")
        wanted = ("chapter_no", "chapter_title", "section_title", "headline", "key_message", "page_no")
        self.frame = max(bodies, key=lambda sheet: sum(sheet.by_role(role) is not None for role in wanted))
        sample = " ".join(cell.text for sheet in sheets for cell in sheet.cells if cell.role in ("chapter_no", "page_no"))
        self.style = "unicode" if re.search(r"[Ⅰ-Ⅻ]", sample) else "ascii" if re.search(r"\b[IVX]+\b", sample) else "digit"
        self.labels: dict[int, str] = {}
        self.chapters: dict[int, _Chapter] = {}
        self._number(pages)
        self.toc = self._split_toc(sum(page["kind"] == "toc" for page in pages))
        self.matrix = self._split_matrix([page for page in pages if page["kind"] == "matrix"], pages)

    # ------------------------------------------------------------ 번호

    def roman(self, number: int) -> str:
        if number == 0 or self.style == "digit":
            return str(number)
        if self.style == "unicode" and number <= 12:
            return chr(ord("Ⅰ") + number - 1)
        out = ""
        for value, mark in _ROMAN:
            while number >= value:
                out, number = out + mark, number - value
        return out

    def _number(self, pages: list[dict]) -> None:
        counts: dict[int, int] = {}
        for index, page in enumerate(pages):
            if page["kind"] == "matrix":
                number = 0
            elif page["kind"] == "body":
                number = int(page["chapter"])
            else:
                continue
            counts[number] = counts.get(number, 0) + 1
            self.labels[index] = f"{self.roman(number)}-{counts[number]}"
            if page["kind"] == "body":
                chapter = self.chapters.setdefault(number, _Chapter(number, str(page.get("chapter_title") or "")))
                name = str(page.get("section_title") or "")
                if name and name not in [known for known, _ in chapter.sections]:
                    chapter.sections.append((name, self.labels[index]))

    # ------------------------------------------------------------ 장 만들기

    def make(self, index: int, page: dict) -> tuple[Any, list[str]]:
        kind = page["kind"]
        if kind == "cover":
            return self._cover(index, page)
        if kind == "toc":
            return self._index_page(index, "목차", self.toc.pop(0) if self.toc else [])
        if kind == "section":
            return self._section(index, page)
        if kind == "matrix":
            return self._matrix(index, page)
        return self._body(index, page)

    def _frame_values(self, sheet: Sheet, index: int, number: int | None, chapter: str, section: str, requirement: str = "") -> dict:
        given = {"chapter_no": self.roman(number) if number is not None else "", "chapter_title": chapter, "section_title": section,
                 "requirement": requirement, "page_no": self.labels.get(index, ""), "agency": self.agency, "proposer": self.proposer}
        return {cell.id: given.get(cell.role, "") for cell in sheet.cells if cell.role in given}

    def _fill(self, index: int, slide: Any, sheet: Sheet, values: dict, body: bool = False) -> list[str]:
        return self._report(index, fill_sheet(slide, sheet, values), body and not self.continued.get(index, False))

    def _report(self, index: int, result: FillResult, body: bool) -> list[str]:
        for text in result.dropped:
            self.issues.append({"page": index + 1, "kind": "dropped", "text": text})
        for name in result.overflow:
            self.issues.append({"page": index + 1, "kind": "overflow", "text": name})
        if body and result.blank_ratio > _BLANK_MAX:
            self.issues.append({"page": index + 1, "kind": "blank", "text": f"{result.blank_ratio:.0%}"})
        return ["장표에 넣지 못한 글: " + " / ".join(result.dropped)] if result.dropped else []

    def _cover(self, index: int, page: dict) -> tuple[Any, list[str]]:
        sheet = self.by_kind.get("cover")
        if sheet is None:
            return self._index_page(index, self.title, [])
        slide = clone_slide(self.prs, self.originals[sheet.index])
        name = "\n".join(part for part in (str(page.get("project") or "").strip(), self.title) if part)
        given = {"title": name, "subtitle": page.get("subtitle"), "date": page.get("date"), "agency": self.agency,
                 "proposer": self.proposer}
        return slide, self._fill(index, slide, sheet, {"cells": {cell.id: given.get(cell.role) for cell in sheet.cells}})

    def _section(self, index: int, page: dict) -> tuple[Any, list[str]]:
        number = int(page["chapter"])
        chapter = self.chapters.get(number) or _Chapter(number, str(page.get("chapter_title") or ""))
        sheet = self.by_kind.get("section")
        if sheet is None:
            return self._index_page(index, chapter.title, [chapter], number)
        slide = clone_slide(self.prs, self.originals[sheet.index])
        given = {"chapter_no": self.roman(number), "title": chapter.title, "list": "\n".join(name for name, _ in chapter.sections)}
        cells: dict[str, Any] = {}
        for cell in sheet.cells:
            cells[cell.id] = given.pop(cell.role, "")  # 같은 역할이 둘이면 첫 칸만
        return slide, self._fill(index, slide, sheet, {"cells": cells})

    def _body(self, index: int, page: dict) -> tuple[Any, list[str]]:
        sheet = self.sheets[int(page["sheet"])]
        slide = clone_slide(self.prs, self.originals[sheet.index])
        return slide, self._fill(index, slide, sheet, self.body_values(index, page), body=True)

    def body_values(self, index: int, page: dict) -> dict:
        sheet = self.sheets[int(page["sheet"])]
        values = page.get("values") or {}
        frame = self._frame_values(sheet, index, int(page["chapter"]), str(page.get("chapter_title") or ""),
                                   str(page.get("section_title") or ""), str(page.get("requirement") or ""))
        headline = sheet.by_role("headline")
        if headline is not None and page.get("headline"):
            frame[headline.id] = str(page["headline"])
        return {"cells": {**(values.get("cells") or {}), **frame}, "tables": values.get("tables")}

    # ------------------------------------------------------------ 요구 대응표

    def _split_matrix(self, matrices: list[dict], pages: list[dict]) -> list[list[tuple[str, list[dict]]]]:
        """모든 대응표 장의 표에 요구 묶음을 차례로 나눈다. 들어가지 않은 요구는 마지막 장의 남는 목록으로."""
        sheet = self.by_kind.get("matrix")
        groups = [(str(group.get("title") or ""), list(group.get("rows") or [])) for page in matrices for group in page.get("groups") or []]
        places = self._places(pages)
        groups = [(name, [{**places.get(str(row.get("no") or ""), {}), **row} for row in rows]) for name, rows in groups if rows]
        self.left_over: list[dict] = []
        if not matrices:
            return []
        if sheet is None:  # 조견표 장이 없는 템플릿: 목차와 같은 모양의 목록으로 나눠 싣는다
            lines = sum(len(rows) + 2 for _, rows in groups)
            packed = pack_groups(groups, max(4, math.ceil(lines / len(matrices))), merge=False)
            return self._share([_Chapter(None, title, [(_listed(row), str(row.get("page") or "-")) for row in rows])
                                for title, rows in packed], len(matrices))
        out: list[list[tuple[str, list[dict]]]] = []
        size = min((table.max_rows for table in sheet.tables), default=1)
        apart = pack_groups(groups, size, merge=False)
        groups = apart if len(apart) <= len(matrices) * len(sheet.tables) else pack_groups(groups, size)
        for _ in matrices:
            tables: list[tuple[str, list[dict]]] = []
            for table in sheet.tables:
                if not groups:
                    break
                name, rows = groups.pop(0)
                tables.append((name, rows))
            out.append(tables)
        self.left_over = [row for _, rows in groups for row in rows]
        return out

    def _places(self, pages: list[dict]) -> dict[str, dict]:
        """요구마다 답하는 자리. 맡은 장의 글에 번호가 없으면 다른 장을 찾고, 어디에도 없으면 쪽 대신 「미기재」."""
        given: dict[str, dict] = {}
        named: dict[str, dict] = {}
        others: list[tuple[str, dict]] = []
        for index, page in enumerate(pages):
            if page["kind"] != "body":
                continue
            here = {"place": str(page.get("section_title") or ""), "page": self.labels[index]}
            mine = [number for number in page.get("requirements") or re.split(r"[,\s]+", str(page.get("requirement") or "")) if number]
            shown = named_requirements(" ".join(_texts_of(page.get("values") or {})))
            for number in mine:
                given.setdefault(number, here)
                if number in shown or number.startswith("REQ-") or mine == [number]:  # REQ-는 원문에 없던 번호라 글에 쓰지 않는다. 한 요구만 맡은 장은 머리에 번호가 있다
                    named.setdefault(number, here)
            others += [(number, here) for number in sorted(shown)]
        for number, here in others:  # 맡은 장을 다 본 뒤에 다른 장을 찾는다
            named.setdefault(number, here)
        self.unanswered = [number for number in given if number not in named]
        return {**{number: {**given[number], "page": UNANSWERED} for number in self.unanswered}, **named}

    def _matrix(self, index: int, page: dict) -> tuple[Any, list[str]]:
        sheet = self.by_kind.get("matrix")
        name = str(page.get("section_title") or "요구사항 대응표")
        tables = self.matrix.pop(0) if self.matrix else []
        notes = []
        if not self.matrix and self.unanswered:
            self.issues.append({"page": index + 1, "kind": "unanswered", "text": ", ".join(self.unanswered)})
        if not self.matrix and self.left_over:
            missing = ", ".join(str(row.get("no") or row.get("name") or "") for row in self.left_over)
            self.issues.append({"page": index + 1, "kind": "matrix_left", "text": missing})
            notes.append("대응표에 넣지 못한 요구: " + missing)
            self.left_over = []
        if sheet is None:
            slide, more = self._index_page(index, name, tables, 0)
            return slide, notes + more
        slide = clone_slide(self.prs, self.originals[sheet.index])
        values: dict[str, Any] = {"cells": self._frame_values(sheet, index, 0, name, name), "tables": {}}
        headings = sorted((cell for cell in sheet.all_cells() if cell.role in ("heading", "text")), key=lambda cell: cell.y)
        for table, (title, rows) in zip(sheet.tables, tables):
            shape = slide.shapes[table.shape]
            above = [cell for cell in headings if cell.y < shape.top]
            if above:
                values["cells"][above[-1].id] = title
            head = [cell.text for cell in shape.table.rows[0].cells]
            values["tables"][table.id] = {"rows": [[_matrix_cell(column, row) for column in head] for row in rows]}
        return slide, notes + self._fill(index, slide, sheet, values)

    # ------------------------------------------------------------ 목차(본문 틀만 남긴 장)

    def _split_toc(self, count: int) -> list[list[_Chapter]]:
        chapters = [self.chapters[number] for number in sorted(self.chapters)]
        return self._share(chapters, count)

    @staticmethod
    def _share(chapters: list[_Chapter], count: int) -> list[list[_Chapter]]:
        out: list[list[_Chapter]] = []
        for left in range(count, 0, -1):
            total = sum(len(chapter.sections) + 2 for chapter in chapters)
            taken: list[_Chapter] = []
            size = 0
            while chapters and (left == 1 or not taken or size + (len(chapters[0].sections) + 2) / 2 <= total / left):
                size += len(chapters[0].sections) + 2
                taken.append(chapters.pop(0))
            out.append(taken)
        return out

    def _index_page(self, index: int, name: str, chapters: list[_Chapter], number: int | None = None) -> tuple[Any, list[str]]:
        sheet = self.frame
        slide = clone_slide(self.prs, self.originals[sheet.index])
        shapes = list(slide.shapes)
        bar = sheet.by_role("headline") or sheet.by_role("section_title")
        entry = sheet.by_role("key_message") or bar
        bars = [copy.deepcopy(shapes[at]._element) for at in sorted(bar.shapes)] if bar else []
        entries = [copy.deepcopy(shapes[entry.shapes[0]]._element)] if entry and entry.shapes else []
        notes = self._fill(index, slide, sheet, {"cells": self._frame_values(sheet, index, number, name, name if not chapters else "")})
        if not chapters or not bars or not entries or bar is None or entry is None:
            return slide, notes
        section = sheet.by_role("section_title")
        top = (section.y if section else bar.y)
        foot = min((cell.y for cell in sheet.cells if cell.role in ("page_no", "proposer")), default=0.94 * int(self.prs.slide_height))
        room = foot - top - 0.02 * int(self.prs.slide_height)
        scale = 1.25  # 장이 적으면 조금 크게
        while scale > 0.65 and self._toc_height(chapters, bar, entry, scale) > room:
            scale -= 0.05
        if self._toc_height(chapters, bar, entry, scale) > room:
            self.issues.append({"page": index + 1, "kind": "overflow", "text": name})
        tree = slide.shapes._spTree
        y = top
        for chapter in chapters:
            for element in bars:
                box = self._append(slide, tree, element)
                if box.has_text_frame and box.text_frame.text.strip():
                    _put_lines(_body_of(box), [chapter.title if chapter.number is None else f"{self.roman(chapter.number)}. {chapter.title}"])
                    _set_size(_body_of(box), bar.size_pt * scale)
                box.top, box.height = round(y + (box.top - bar.y) * scale), round(box.height * scale)
            y += bar.h * scale + 3 * _EMU_PT
            if chapter.sections:
                box = self._append(slide, tree, entries[0])
                box.left, box.top = round(bar.x), round(y)
                box.width, box.height = round(bar.w), round(self._list_height(chapter, entry, bar.w, scale))
                body = _body_of(box)
                _put_lines(body, [f"{title}\t{label}" for title, label in chapter.sections])
                _set_size(body, entry.size_pt * scale)
                _right_tab(body, round(bar.w - 12 * _EMU_PT))
                y += box.height
            y += 9 * _EMU_PT * scale
        return slide, notes

    def _list_height(self, chapter: _Chapter, entry: Cell, width: float, scale: float) -> float:
        text = "\n".join(title for title, _ in chapter.sections)
        body = bodies_of(self.originals[self.frame.index])[entry.body]
        return text_height(text, body, entry.size_pt * scale, width * 0.85) + 6 * _EMU_PT

    def _toc_height(self, chapters: list[_Chapter], bar: Cell, entry: Cell, scale: float) -> float:
        return sum(bar.h * scale + 3 * _EMU_PT + 9 * _EMU_PT * scale
                   + (self._list_height(chapter, entry, bar.w, scale) if chapter.sections else 0) for chapter in chapters)

    def _append(self, slide: Any, tree: Any, element: Any) -> Any:
        new = copy.deepcopy(element)
        used = [int(node.get("id")) for node in tree.iter() if isinstance(node.tag, str) and node.tag.endswith("}cNvPr")]
        for number, node in enumerate((node for node in new.iter() if str(node.tag).endswith("}cNvPr")), 1):
            node.set("id", str(max(used) + number))
        tree.append(new)
        return list(slide.shapes)[-1]


def _body_of(shape: Any) -> Any:
    return shape.text_frame._txBody


def _right_tab(body: Any, position: int) -> None:
    """문단마다 오른쪽 정렬 탭(쪽 번호 자리). 글머리표 들여쓰기는 없앤다."""
    for paragraph in body.findall(f"{{{_A}}}p"):
        props = paragraph.get_or_add_pPr()
        for old in props.findall(f"{{{_A}}}tabLst"):
            props.remove(old)
        tabs = etree.SubElement(props, f"{{{_A}}}tabLst")
        etree.SubElement(tabs, f"{{{_A}}}tab", pos=str(position), algn="r")
        after = [node for node in props if etree.QName(node.tag).localname in ("defRPr", "extLst")]
        if after:
            after[0].addprevious(tabs)


MATRIX_NAME = 40
UNANSWERED = "미기재"  # 본문 어디에도 번호가 없는 요구의 쪽 칸
_REQUIREMENT = re.compile(r"(?<![A-Za-z0-9])([A-Z]{2,5}-)(\d{1,4})(-\d{1,3})?(?!\d)")
_AMOUNT = r"(?:%|초|분|시간|일|개|명|건|회|년|월|종|식|대|원|억|만|배|점|[GMTK]B)"
_NEXT_ID = re.compile(rf"\s*([~∼〜～,·/])\s*([A-Z]{{2,5}}-)?(\d{{2,4}})(?!\d)(?!{_AMOUNT}|\s+{_AMOUNT}(?![가-힣]))")


def named_requirements(text: str) -> set[str]:
    """글에 적은 요구 번호. 「SFR-001~003」·「SFR-001, 002」처럼 줄여 적은 것도 푼다."""
    found = set()
    for first in _REQUIREMENT.finditer(text):
        found.add(first[0])
        last, width, at = int(first[2]), len(first[2]), first.end()
        while not first[3]:
            after = _NEXT_ID.match(text, at)
            span = after is not None and after[1] in "~∼〜～"
            if after is None or after[2] not in (None, first[1]) or not (span or after[2] or len(after[3]) == width):
                break  # 「SFR-003, 10초」의 10은 번호가 아니다
            end = int(after[3])
            found.update(f"{first[1]}{number:0{width}d}" for number in (range(last, end + 1) if span and last <= end <= last + 200 else [end]))
            last, at = end, after.end()
    return found


def _texts_of(values: dict) -> list[str]:
    tables = (values.get("tables") or {}).values()
    return [*map(str, (values.get("cells") or {}).values()),
            *(str(cell) for table in tables for line in [table.get("columns") or [], *(table.get("rows") or [])] for cell in line)]


def pack_groups(groups: Sequence[tuple[str, list[dict]]], size: int, *, merge: bool = True) -> list[tuple[str, list[dict]]]:
    """요구 묶음을 표 크기(size행)에 맞춘다: 큰 묶음은 나누고, merge면 작은 묶음은 이웃끼리 한 표에 모은다."""
    size = max(1, size)
    out: list[tuple[list[str], list[dict]]] = []
    for name, rows in groups:
        if merge and out and len(out[-1][1]) + len(rows) <= size:
            out[-1][0].append(name)
            out[-1][1].extend(rows)
            continue
        out += [([name if start == 0 else f"{name} (계속)".strip()], list(rows[start:start + size])) for start in range(0, len(rows), size)]
    return [(_joined(names), rows) for names, rows in out]


def _joined(names: list[str]) -> str:
    if len(names) == 1:
        return names[0]
    short = [re.sub(r"\s*(요구사항)?\s*(\([A-Z]+\))?\s*(\(계속\))?$", "", name).strip() for name in names]
    return "·".join(name for name in short if name) + " 요구사항"


def _listed(row: dict) -> str:
    return " ".join(part for part in (str(row.get("no") or ""), _matrix_cell("명칭", row)) if part)


def _matrix_cell(column: str, row: dict) -> str:
    if "번호" in column:
        field_name = "no"
    elif "페이지" in column or "쪽" in column:
        field_name = "page"
    elif "명칭" in column or "요구" in column:
        field_name = "name"
    elif "제안" in column or "목차" in column or "위치" in column:
        field_name = "place"
    else:
        return ""
    text = str(row.get(field_name) or "")
    if "명칭" in column:  # 「검색: 규정을 …해야 한다」의 앞부분이 요구 이름이다
        head = re.split(r"\s*[:：]\s+", text, maxsplit=1)[0]
        text = head if 2 <= len(head) < len(text) else text
        text = text if len(text) <= MATRIX_NAME else text[:MATRIX_NAME - 1].rstrip() + "…"
    return text
