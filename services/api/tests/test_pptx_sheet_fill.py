"""제안서 장표 채우기(설계 2026-12-14 §4.3·4.4)."""
from __future__ import annotations

import re

import pytest
from pptx.util import Pt

from daon2_user_api.authoring.pptx_clone import clone_slide
from daon2_user_api.authoring.pptx_sheet_fill import fill_sheet
from daon2_user_api.authoring.pptx_sheets import fill_of, read_sheets
from pptx_sheet_fixture import opened

GUIDE = re.compile(r"입력하세요|작성하세요|OO|삽입 영역|로고")


def _open(number, *names):
    prs = opened(*names)
    sheet = read_sheets(prs)[number]
    return sheet, clone_slide(prs, prs.slides[sheet.index])


def _values(sheet, text="확정한 내용"):
    """고정 낱말이 아닌 모든 칸과 표를 짧은 글로 채운 값(장 번호 칸은 두 글자만 들어간다)."""
    return {"cells": {cell.id: "IV" if cell.role == "chapter_no" else text for cell in sheet.all_cells() if cell.role != "fixed"},
            "tables": {table.id: {"rows": [["가"] * len(table.limits) for _ in range(table.rows)]} for table in sheet.tables}}


def _texts(slide):
    out = []
    for shape in slide.shapes:
        if shape.has_text_frame:
            out.append(shape.text_frame.text)
        if shape.has_table:
            out += [cell.text for row in shape.table.rows for cell in row.cells]
    return [text for text in out if text]


def _find(slide, text):
    return next(shape for shape in slide.shapes if shape.has_text_frame and shape.text_frame.text == text)


def _without(values, *items):
    """묶음 항목의 값을 뺀다."""
    def cells(item):
        yield from item.cells
        for block in item.blocks:
            for inner in block.items:
                yield from cells(inner)
    for item in items:
        for cell in cells(item):
            values["cells"].pop(cell.id, None)
    return values


@pytest.mark.parametrize("number", range(7))
def test_no_guide_text_or_picture_slot_is_left(number):
    sheet, slide = _open(number)
    fill_sheet(slide, sheet, _values(sheet))
    assert not [text for text in _texts(slide) if GUIDE.search(text) and text != "해당 페이지"]


@pytest.mark.parametrize("number", range(7))
def test_empty_values_leave_no_guide_text(number):
    sheet, slide = _open(number)
    fill_sheet(slide, sheet, {"cells": {"c999": "없는 칸", "없음": "x"}, "tables": {"t999": {"rows": [["x"]]}}})
    assert not [text for text in _texts(slide) if GUIDE.search(text)]
    assert "없는 칸" not in _texts(slide)


def test_only_the_text_changes_in_a_filled_cell():
    sheet, slide = _open(3)
    cell = sheet.blocks[0].items[0].cells[0]
    before = [(shape.left, shape.top, shape.width, shape.height) for shape in slide.shapes]
    values = _values(sheet)
    values["cells"][cell.id] = "1. 수집\n계층"
    fill_sheet(slide, sheet, values)
    shape = _find(slide, "1. 수집\n계층")
    assert [run.font.size for paragraph in shape.text_frame.paragraphs for run in paragraph.runs] == [Pt(12), Pt(12)]
    assert all(run.font.bold for paragraph in shape.text_frame.paragraphs for run in paragraph.runs)
    assert [(shape.left, shape.top, shape.width, shape.height) for shape in slide.shapes] == before


def test_fixed_labels_stay_and_number_marks_are_kept():
    sheet, slide = _open(2)
    fill_sheet(slide, sheet, _values(sheet))
    assert {"Key\nMessage", "[해결 전략 1]", "[해결 전략 3]"} <= set(_texts(slide))
    assert "• 확정한 내용" in _texts(slide)  # 핵심 메시지 칸의 글머리표


def test_two_of_three_cards_fill_the_original_width():
    sheet, slide = _open(4)
    items = sheet.blocks[0].items
    values = _without(_values(sheet), items[1])
    values["cells"][items[0].cells[0].id] = "첫째"
    values["cells"][items[2].cells[0].id] = "셋째"
    fill_sheet(slide, sheet, values)
    cards = [shape for shape in slide.shapes if round(shape.height / 12700) == 90]
    assert len(cards) == 2
    assert round(min(card.left for card in cards) / 12700) == 25
    assert round(max(card.left + card.width for card in cards) / 12700) == 570
    assert _find(slide, "첫째").left < _find(slide, "셋째").left


def test_three_of_four_layers_are_stretched_to_the_original_height():
    sheet, slide = _open(3)
    values = _without(_values(sheet), sheet.blocks[0].items[3])
    result = fill_sheet(slide, sheet, values)
    plates = [shape for shape in slide.shapes if round(shape.width / 12700) == 545 and round(shape.top / 12700) > 200
              and round(shape.top / 12700) < 790]
    assert len(plates) == 3
    assert all(shape.height > Pt(100) for shape in plates)
    assert result.blank_ratio < 0.05


def test_three_boxes_in_a_layer_of_four_are_widened():
    sheet, slide = _open(3)
    row = sheet.blocks[0].items[1].blocks[0]
    values = _without(_values(sheet), row.items[3])
    fill_sheet(slide, sheet, values)
    tops = {}
    for shape in slide.shapes:
        if not shape.text_frame.text and shape.height == Pt(75):
            tops.setdefault(shape.top, []).append(shape.width)
    assert sorted(len(widths) for widths in tops.values()) == [3, 4, 4, 4]
    assert min(next(widths for widths in tops.values() if len(widths) == 3)) > Pt(120)


def test_picture_slots_and_their_heading_disappear_and_cards_grow():
    sheet, slide = _open(2)
    values = _values(sheet)
    result = fill_sheet(slide, sheet, values)
    cards = [shape for shape in slide.shapes if shape.width == Pt(173) and not shape.text_frame.text]
    assert len(cards) == 3 and all(Pt(350) < card.height <= Pt(234 * 1.6 + 1) for card in cards)
    assert 0 < result.blank_ratio < 0.4
    assert sum(text == "확정한 내용" for text in _texts(slide)) == sum(
        cell.role not in ("fixed", "chapter_no") for cell in sheet.all_cells()) - 2  # 글머리표를 붙인 핵심 메시지, 지운 소제목


def test_long_text_shrinks_one_point_then_drops_whole_lines():
    sheet, slide = _open(4)
    cell = sheet.blocks[0].items[0].cells[1]
    lines = [f"{number}번째 줄은 빠짐없이 남기거나 통째로 뺍니다." for number in range(1, 7)]
    values = _values(sheet)
    values["cells"][cell.id] = "\n".join(lines)
    result = fill_sheet(slide, sheet, values)
    shown = next(text for text in _texts(slide) if text.startswith("1번째")).split("\n")
    assert shown + result.dropped == lines and 0 < len(shown) < 6
    assert result.shrunk == [cell.id]
    shape = next(shape for shape in slide.shapes if shape.has_text_frame and shape.text_frame.text.startswith("1번째"))
    assert {run.font.size for paragraph in shape.text_frame.paragraphs for run in paragraph.runs} == {Pt(9)}


def test_one_sentence_longer_than_the_cell_is_reported_not_cut():
    sheet, slide = _open(4)
    cell = sheet.blocks[0].items[0].cells[0]
    values = _values(sheet)
    values["cells"][cell.id] = "한 줄 칸에 절대로 들어갈 수 없을 만큼 길게 쓴 제목 문장"
    result = fill_sheet(slide, sheet, values)
    assert result.overflow == [cell.id]
    assert values["cells"][cell.id] in _texts(slide)


def _table(slide):
    return next(shape for shape in slide.shapes if shape.has_table)


def test_table_rows_follow_the_values():
    for count in (3, 5, 8):
        sheet, slide = _open(4)
        values = _values(sheet)
        values["tables"][sheet.tables[0].id] = {"columns": ["관리 항목", "기준", "방안"],
                                               "rows": [[f"항목{n}", "기준", "첫째\n둘째"] for n in range(count)]}
        result = fill_sheet(slide, sheet, values)
        table = _table(slide).table
        assert [cell.text for cell in table.rows[0].cells] == ["관리 항목", "기준", "방안"]
        assert [row.cells[0].text for row in table.rows][1:] == [f"항목{n}" for n in range(count)]
        assert table.rows[1].cells[2].text == "첫째\n둘째"
        assert result.dropped == []


def test_rows_beyond_the_table_height_are_returned():
    sheet, slide = _open(4)
    values = _values(sheet)
    most = sheet.tables[0].max_rows
    values["tables"][sheet.tables[0].id] = {"rows": [[f"항목{n}", "기준", "방안"] for n in range(most + 2)]}
    result = fill_sheet(slide, sheet, values)
    assert len(_table(slide).table.rows) == most + 1
    assert result.dropped == [f"항목{most} | 기준 | 방안", f"항목{most + 1} | 기준 | 방안"]


def test_empty_table_cell_shows_a_dash():
    sheet, slide = _open(4)
    values = _values(sheet)
    values["tables"][sheet.tables[0].id] = {"rows": [["항목", "", "방안"]]}
    fill_sheet(slide, sheet, values)
    assert [cell.text for cell in _table(slide).table.rows[1].cells] == ["항목", "-", "방안"]


def test_schedule_bars_are_painted_where_the_values_say():
    sheet, slide = _open(5)
    values = _values(sheet)
    values["tables"][sheet.tables[0].id] = {"rows": [["1단계", "분석", "2M"], ["2단계", "구축", "3M"], ["3단계", "시험", "1M"]],
                                           "bars": [[0, 1], [1, 3], None]}
    fill_sheet(slide, sheet, values)
    rows = list(_table(slide).table.rows)
    painted = [[fill_of(cell._tc) == "8F93E6" for cell in list(row.cells)[3:]] for row in rows[1:]]
    assert painted == [[True, True, False, False], [False, True, True, True], [False] * 4]


def test_schedule_columns_follow_the_project_months():
    sheet, slide = _open(5)
    before = [column.width for column in _table(slide).table.columns]
    values = _values(sheet)
    values["tables"][sheet.tables[0].id] = {"columns": ["구분", "업무", "기간", "", "", "", ""],
                                           "rows": [["1단계", "분석", "2M", "", "", "", ""], ["2단계", "구축", "5M", "", "", "", ""]],
                                           "bars": [[0, 1], [2, 6]], "periods": ["M", *(f"M+{n}" for n in range(1, 7))]}
    result = fill_sheet(slide, sheet, values)
    table = _table(slide).table
    assert not result.dropped
    assert [cell.text for cell in table.rows[0].cells] == ["구분", "업무", "기간", "M", "M+1", "M+2", "M+3", "M+4", "M+5", "M+6"]
    assert [cell.text for cell in table.rows[2].cells] == ["2단계", "구축", "5M"] + [""] * 7
    assert [fill_of(cell._tc) == "8F93E6" for cell in list(table.rows[2].cells)[3:]] == [False, False, True, True, True, True, True]
    widths = [column.width for column in table.columns]
    assert widths[:3] == before[:3] and abs(sum(widths) - sum(before)) < 20


def test_schedule_columns_can_be_fewer():
    sheet, slide = _open(5)
    values = _values(sheet)
    values["tables"][sheet.tables[0].id] = {"rows": [["1단계", "분석", "2M", "", "", "", ""]], "bars": [[0, 2]], "periods": ["M", "M+1", "M+2"]}
    fill_sheet(slide, sheet, values)
    assert [cell.text for cell in _table(slide).table.rows[0].cells][3:] == ["M", "M+1", "M+2"]


def _grouped(*spans: tuple[tuple[int, int], tuple[int, int]]):
    """5번째 장 표의 칸을 합친 템플릿: (장표, 그 장표를 복제한 장)."""
    prs = opened()
    shape = next(item for item in prs.slides[4].shapes if item.has_table)
    for first, last in spans:
        shape.table.cell(*first).merge(shape.table.cell(*last))
    return read_sheets(prs)[4], clone_slide(prs, prs.slides[4])


def _shown(slide) -> list[list[str | None]]:
    """보이는 글(합쳐져 가려진 칸은 None)."""
    return [[None if cell.is_spanned else cell.text for cell in row.cells] for row in _table(slide).table.rows]


def test_merged_table_shows_every_row_and_groups_by_what_was_written():
    sheet, slide = _grouped(((1, 0), (3, 0)), ((4, 0), (5, 0)))
    values = _values(sheet)
    rows = [["설계", "기준1", "방안1"], ["설계", "기준2", "방안2"], ["구축", "기준3", "방안3"], ["", "기준4", "방안4"], ["검증", "기준5", "방안5"]]
    values["tables"][sheet.tables[0].id] = {"columns": ["구분", "기준", "방안"], "rows": rows}
    result = fill_sheet(slide, sheet, values)
    assert result.dropped == []
    assert _shown(slide) == [["구분", "기준", "방안"], ["설계", "기준1", "방안1"], [None, "기준2", "방안2"], ["구축", "기준3", "방안3"],
                             [None, "기준4", "방안4"], ["검증", "기준5", "방안5"]]
    table = _table(slide).table
    assert table.cell(1, 0).span_height == 2 and not table.cell(5, 0).is_merge_origin


def test_merged_table_can_have_fewer_rows():
    sheet, slide = _grouped(((1, 0), (5, 0)))
    values = _values(sheet)
    values["tables"][sheet.tables[0].id] = {"rows": [["가", "나", "다"], ["라", "마", "바"]]}
    assert fill_sheet(slide, sheet, values).dropped == []
    assert [row for row in _shown(slide)[1:]] == [["가", "나", "다"], ["라", "마", "바"]]


def test_group_of_an_inner_column_does_not_cross_the_outer_group():
    sheet, slide = _grouped(((1, 0), (5, 0)), ((1, 1), (2, 1)))
    values = _values(sheet)
    values["tables"][sheet.tables[0].id] = {"rows": [["가", "공통", "1"], ["나", "공통", "2"], ["나", "공통", "3"]]}
    fill_sheet(slide, sheet, values)
    assert _shown(slide)[1:] == [["가", "공통", "1"], ["나", "공통", "2"], [None, None, "3"]]


def test_sideways_merged_cells_open_when_both_have_text():
    sheet, slide = _grouped(((0, 0), (0, 1)), ((1, 1), (1, 2)))
    values = _values(sheet)
    table = sheet.tables[0].id
    values["tables"][table] = {"columns": ["구분", "", "방안"], "rows": [["가", "나", "다"], ["라", "마", "바"]]}
    assert fill_sheet(slide, sheet, values).dropped == []
    assert _shown(slide) == [["구분", None, "방안"], ["가", "나", "다"], ["라", "마", "바"]]
    sheet, slide = _grouped(((0, 0), (0, 1)))
    values["tables"][table] = {"columns": ["구분", "세부", "방안"], "rows": [["가", "나", "다"]]}
    fill_sheet(slide, sheet, values)
    assert _shown(slide)[0] == ["구분", "세부", "방안"]


def test_missing_requirement_removes_the_pill():
    sheet, slide = _open(2)
    values = _values(sheet)
    del values["cells"][sheet.by_role("requirement").id]
    fill_sheet(slide, sheet, values)
    assert not [shape for shape in slide.shapes if shape.width == Pt(79)]


def test_table_that_stays_too_high_gives_back_its_last_rows():
    sheet, slide = _open(4)
    values = _values(sheet)
    most = sheet.tables[0].max_rows
    long = "칸 안에서 여러 줄로 접히는 긴 한 문단을 씁니다 " * 4
    values["tables"][sheet.tables[0].id] = {"rows": [[f"항목{n}", long.strip(), "방안"] for n in range(most)]}
    height = _table(slide).height
    result = fill_sheet(slide, sheet, values)
    table = _table(slide).table
    assert sum(row.height for row in table.rows) <= height * 1.06
    assert 2 < len(table.rows) < most + 1
    assert [text.split(" | ")[0] for text in result.dropped] == [f"항목{n}" for n in range(len(table.rows) - 1, most)]
    assert sheet.tables[0].id not in result.overflow


def _spaced(line=1.35, before=0):
    prs = opened()
    for shape in prs.slides[4].shapes:
        if shape.has_text_frame:
            for paragraph in shape.text_frame.paragraphs:
                paragraph.line_spacing = line
                paragraph.space_before = Pt(before)
    sheet = read_sheets(prs)[4]
    return sheet, clone_slide(prs, prs.slides[4])


@pytest.mark.parametrize("line, before", [(1.8, 0), (1.0, 8), (Pt(20), 0)])
def test_paragraph_spacing_of_the_template_counts_as_height(line, before):
    plain, slide = _open(4)
    cell = plain.blocks[0].items[0].cells[1]
    values = _values(plain)
    values["cells"][cell.id] = "첫째 줄\n둘째 줄\n셋째 줄"
    assert fill_sheet(slide, plain, values).dropped == []
    sheet, slide = _spaced(line, before)
    assert fill_sheet(slide, sheet, values).dropped != []


def test_line_spacing_lowers_the_limit():
    plain, _ = _open(4)
    sheet, _ = _spaced(1.8)
    assert sheet.blocks[0].items[0].cells[1].limit < plain.blocks[0].items[0].cells[1].limit


def test_guide_text_in_a_table_head_is_removed():
    prs = opened()
    next(shape for shape in prs.slides[4].shapes if shape.has_table).table.cell(0, 1).text_frame.text = "(주)이름을 입력하세요"
    sheet = read_sheets(prs)[4]
    slide = clone_slide(prs, prs.slides[4])
    fill_sheet(slide, sheet, _values(sheet))
    assert [cell.text for cell in _table(slide).table.rows[0].cells] == ["구분", "", "대응 방안"]
