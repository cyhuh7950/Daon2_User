"""제안서 템플릿 장표·칸 읽기(설계 2026-12-14 §4.1)."""
from __future__ import annotations

from pptx import Presentation
from pptx.util import Pt

from daon2_user_api.authoring.pptx_clone import clone_slide
from daon2_user_api.authoring.pptx_sheets import bodies_of, body_text, read_sheets
from pptx_sheet_fixture import frame, opened, text


def _sheets(*names):
    return read_sheets(opened(*names))


def _by_text(sheet, start):
    return next(cell for cell in sheet.all_cells() if cell.text.startswith(start))


def test_every_slide_becomes_a_sheet_with_its_kind():
    assert [sheet.kind for sheet in _sheets()] == ["cover", "section", "body", "body", "body", "body", "matrix"]


def test_repeated_frame_cells_get_server_roles():
    sheet = _sheets()[2]
    found = {cell.role: cell.text for cell in sheet.cells if cell.role != "fixed"}
    assert found["chapter_no"] == "III"
    assert found["chapter_title"] == "서비스 구축"
    assert found["section_title"] == "1. 기능 요구사항"
    assert found["requirement"] == "SFR-001"
    assert found["key_message"].startswith("• 핵심 전략")
    assert found["headline"].startswith("가. ")
    assert found["page_no"] == "III-1"
    assert found["proposer"] == "[제안사 / 컨소시엄 로고]"
    assert [cell.text for cell in sheet.cells if cell.role == "agency"] == ["발주기관명 / 사업부서", "[발주기관 로고 / 기관명]"]
    assert [cell.text for cell in sheet.cells if cell.role == "fixed"] == ["Key\nMessage"]


def test_cards_are_one_block_and_repeated_labels_are_fixed():
    sheet = _sheets()[2]
    assert [(block.axis, len(block.items)) for block in sheet.blocks] == [("x", 3)]
    first = sheet.blocks[0].items[0]
    assert [(cell.role, cell.text.split("\n")[0]) for cell in first.cells] == [
        ("text", "이슈 하나"), ("text", "문제점을"), ("fixed", "[해결 전략 1]"), ("text", "개선 방안을")]


def test_layers_hold_a_nested_row_of_boxes():
    block = _sheets()[3].blocks[0]
    assert (block.axis, len(block.items)) == ("y", 4)
    for item in block.items:
        assert [(inner.axis, len(inner.items)) for inner in item.blocks] == [("x", 4)]
        assert len(item.cells) == 2


def test_far_apart_headings_are_sections_not_a_block():
    sheet = _sheets()[4]
    assert [(block.axis, len(block.items)) for block in sheet.blocks] == [("x", 3)]
    assert [_cell.text for _cell in sheet.cells if _cell.role == "heading"] == ["항목별 대응 방안", "핵심 원칙"]
    assert len(sheet.sections) == 2 and all(section.covers for section in sheet.sections)


def test_schedule_columns_are_period_columns():
    table = _sheets()[5].tables[0]
    assert table.period == [3, 4, 5, 6]
    assert [table.limits[index] for index in table.period] == [0, 0, 0, 0]
    assert table.limits[1] > 10 and table.rows == 6


def test_picture_slots_include_the_label_above():
    sheet = _sheets()[2]
    assert len(sheet.pictures) == 2
    assert all(len(slot.shapes) == 3 for slot in sheet.pictures)
    assert not any("시안" in cell.text and cell.role != "heading" for cell in sheet.all_cells())


def test_single_body_slide_still_finds_the_top_and_bottom_bands():
    sheet = _sheets("layers")[0]
    roles = {cell.role: cell.text for cell in sheet.cells}
    assert roles["chapter_title"] == "서비스 구축"
    assert roles["section_title"] == "1. 기능 요구사항"
    assert roles["page_no"] == "III-2"


def test_limit_follows_the_size_of_the_box_not_the_sample_text():
    sheet = _sheets()[2]
    assert _by_text(sheet, "이슈 하나").limit < 12
    assert 40 <= _by_text(sheet, "문제점을").limit <= 70


def test_guide_text_is_a_hint_only_in_a_guide_template():
    assert _by_text(_sheets()[2], "문제점을").hint == "문제점을 / 작성하세요.!"
    prs = Presentation()
    prs.slide_width, prs.slide_height = Pt(595), Pt(842)
    for number in (1, 2):
        slide = prs.slides.add_slide(prs.slide_layouts[6])
        frame(slide, "II", "전략", f"II-{number}", "1. 추진 전략", "", "• 안정적인 전환을 보장합니다", "가. 단계별 전환")
        text(slide, 25, 230, 500, 200, "가나은행 차세대 사업은 2021년에 마쳤습니다.")
    sheets = read_sheets(prs)
    assert [sheet.guide for sheet in sheets] == [False, False]
    assert all(cell.hint == "" for sheet in sheets for cell in sheet.all_cells())


def test_cell_numbers_point_to_the_same_text_in_a_clone():
    prs = opened()
    for sheet in read_sheets(prs):
        bodies = bodies_of(clone_slide(prs, prs.slides[sheet.index]))
        for cell in sheet.all_cells():
            assert body_text(bodies[cell.body]) == cell.text


def test_grouped_text_keeps_every_cell():
    prs = opened("cards", "layers", "response")
    slide = prs.slides[0]
    grouped = [shape for shape in slide.shapes if Pt(236).emu <= shape.top and shape.top + shape.height <= Pt(471).emu]
    for x in (25, 211, 397):
        members = [shape for shape in grouped if Pt(x).emu <= shape.left < Pt(x + 173).emu]
        slide.shapes.add_group_shape(members)
    before = {cell.text for cell in read_sheets(opened("cards", "layers", "response"))[0].all_cells()}
    sheet = read_sheets(prs)[0]
    assert {cell.text for cell in sheet.all_cells()} == before
    assert [len(block.items) for block in sheet.blocks] == [3]
