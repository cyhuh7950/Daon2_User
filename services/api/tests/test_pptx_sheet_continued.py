"""표가 길어 이어지는 쪽: 쓸 글이 없는 상자·띠는 남기지 않고 작은 제목은 남긴다(합성 장표)."""
import io

import pytest
from PIL import Image
from pptx import Presentation
from pptx.util import Pt
from pptx_sheet_fixture import H, W, box, cards, layers, table, text

from daon2_user_api.authoring.pptx_sheet_deck import render_sheets
from daon2_user_api.authoring.sheet_catalog import read_book


def _template() -> bytes:
    prs = Presentation()
    prs.slide_width, prs.slide_height = Pt(W), Pt(H)
    slide = prs.slides.add_slide(prs.slide_layouts[6])
    text(slide, 47, 52, 90, 20, "작은 제목")
    box(slide, 32, 80, 476, 100)
    box(slide, 39, 104, 460, 1)
    text(slide, 55, 84, 200, 16, "요약 제목")
    text(slide, 40, 110, 460, 60, "운영 화면과 처리 절차를 정리하고 담당자가 확인할 항목을 설명합니다. 결과는 산출물로 확인합니다.")
    group = slide.shapes.add_group_shape()
    for left, name in ((32, "왼쪽 띠"), (270, "오른쪽 띠")):
        group.shapes.add_shape(1, Pt(left), Pt(200), Pt(230), Pt(23))
        label = group.shapes.add_textbox(Pt(left + 5), Pt(202), Pt(180), Pt(18))
        label.text_frame.text = name
    table(slide, 32, 250, [100, 180, 194], [["구분", "내용", "산출물"]] + [["가", "나", "다"]] * 5, 60)
    for draw in (cards, layers):  # 본문이 한 장뿐이면 작은 제목을 공통 틀로 읽는다
        draw(prs, prs.slides.add_slide(prs.slide_layouts[6]))
    buffer = io.BytesIO()
    prs.save(buffer)
    return buffer.getvalue()


def _pages(count: int):
    book = read_book(_template())
    index = 0
    names = {cell.text: cell.id for cell in book.cells(index)}
    cells = {name: f"새 {old[:5]}" for old, name in names.items()}
    page = {"kind": "body", "sheet": index, "chapter": 1, "chapter_title": "장", "section_title": "절", "headline": "제목",
            "values": {"cells": cells, "tables": {book.sheets[index].tables[0].id: {
                "columns": ["구분", "내용", "산출물"], "rows": [[f"{n}번", "내용", "결과"] for n in range(count)]}}}}
    return Presentation(io.BytesIO(render_sheets(book.content, [page], title="제안서", agency="", proposer="").content)).slides


def _texts(slide) -> str:
    return " ".join(node.text or "" for node in slide._element.iter() if str(node.tag).endswith("}t"))


def test_continued_page_drops_boxes_with_nothing_to_say_and_keeps_the_small_title():
    first, second = list(_pages(14))[:2]
    assert "새 왼쪽 띠" in _texts(first) and "새 작은 제목" in _texts(first)
    assert "새 작은 제목" in _texts(second)
    assert "새 요약 제목" not in _texts(second)
    assert [shape for shape in second.shapes if shape.shape_type == 6] == []
    assert [shape for shape in second.shapes if shape.shape_type == 1] == []
    small = next(shape for shape in second.shapes if shape.has_text_frame and "작은" in shape.text_frame.text)
    grid = next(shape for shape in second.shapes if shape.has_table)
    assert small.top + small.height <= grid.top


def test_single_page_keeps_every_box():
    (page,) = _pages(3)
    assert len([shape for shape in page.shapes if shape.shape_type == 6]) == 1
    assert len([shape for shape in page.shapes if shape.shape_type == 1]) == 2


def test_table_uses_the_room_its_page_has_left_before_going_to_the_next_page():
    """그림을 지운 자리가 남았는데 마지막 행만 다음 쪽으로 넘기지 않는다."""
    prs = Presentation()
    prs.slide_width, prs.slide_height = Pt(W), Pt(H)
    slide = prs.slides.add_slide(prs.slide_layouts[6])
    text(slide, 47, 60, 90, 20, "작은 제목")
    text(slide, 40, 100, 460, 40, "운영 화면과 처리 절차를 정리하고 담당자가 확인할 항목을 설명합니다.")
    photo = io.BytesIO()
    Image.new("RGB", (30, 20), "red").save(photo, "PNG")
    slide.shapes.add_picture(photo, Pt(40), Pt(160), Pt(460), Pt(440))
    table(slide, 32, 620, [100, 180, 194], [["구분", "내용", "산출물"]] + [["가", "나", "다"]] * 3, 28)
    for top in (150, 420):  # 안내 문구가 없어야 실제 제안서로 읽어 그림을 지운다
        other = prs.slides.add_slide(prs.slide_layouts[6])
        text(other, 40, top, 460, 200, "점검 절차와 담당 역할을 나누어 설명하고 결과를 기록합니다. " * 6)
    buffer = io.BytesIO()
    prs.save(buffer)
    book = read_book(buffer.getvalue())
    sheet = book.sheets[0]
    long = "운영 절차와 확인 방법을 정리하고 결과를 산출물로 남겨 담당자가 다시 확인합니다. " * 2
    page = {"kind": "body", "sheet": 0, "chapter": 1, "chapter_title": "장", "section_title": "절", "headline": "제목",
            "values": {"cells": {cell.id: "새 글" for cell in book.cells(0)},
                       "tables": {sheet.tables[0].id: {"columns": ["구분", "내용", "산출물"], "rows": [[f"{n}번", long, long] for n in range(3)]}}}}
    slides = list(Presentation(io.BytesIO(render_sheets(book.content, [page], title="제안서", agency="", proposer="").content)).slides)
    assert len(slides) == 1 and "2번" in _texts(slides[0])
    grid = next(shape for shape in slides[0].shapes if shape.has_table)
    assert grid.top + sum(row.height for row in grid.table.rows) <= Pt(620 + 28 * 4) + Pt(1)


def _book(draw):
    prs = Presentation()
    prs.slide_width, prs.slide_height = Pt(W), Pt(H)
    slide = prs.slides.add_slide(prs.slide_layouts[6])
    text(slide, 47, 60, 90, 20, "작은 제목")
    draw(slide)
    for make in (cards, layers):
        make(prs, prs.slides.add_slide(prs.slide_layouts[6]))
    buffer = io.BytesIO()
    prs.save(buffer)
    return read_book(buffer.getvalue())


def _drawn(book, cells, tables):
    page = {"kind": "body", "sheet": 0, "chapter": 1, "chapter_title": "장", "section_title": "절", "headline": "제목",
            "values": {"cells": cells, "tables": tables}}
    return list(Presentation(io.BytesIO(render_sheets(book.content, [page], title="제안서", agency="", proposer="").content)).slides)


LONG = " 운영 화면과 처리 절차를 정리하고 담당자가 확인할 항목을 설명합니다"


@pytest.mark.parametrize("panel", [(0, 0, W, H), (30, 95, 535, 660)])
def test_background_behind_an_empty_box_stays(panel):
    def draw(slide):
        box(slide, *panel)
        text(slide, 60, 120, 460, 60, "위쪽 글" + LONG)
        box(slide, 40, 260, 515, 330)
        text(slide, 60, 270, 200, 16, "요약 제목")
        text(slide, 60, 320, 460, 60, "요약 본문" + LONG)
        text(slide, 60, 640, 300, 60, "아래 글" + LONG)
    book = _book(draw)
    cells = {cell.id: "새 글" for cell in book.sheets[0].all_cells() if "요약" not in cell.text}
    (slide,) = _drawn(book, cells, {})
    widths = [round(shape.width / 12700) for shape in slide.shapes if shape.shape_type == 1]
    assert widths == [panel[2]]


def test_panel_around_a_continued_table_stays():
    def draw(slide):
        box(slide, 30, 95, 535, 660)
        box(slide, 40, 110, 515, 330)
        text(slide, 60, 120, 200, 16, "요약 제목")
        text(slide, 60, 160, 460, 60, "요약 본문" + LONG)
        table(slide, 40, 460, [200, 300], [["구분", "내용"]] + [["가", "나"]] * 4, 50)
    book = _book(draw)
    grid = book.sheets[0].tables[0].id
    slides = _drawn(book, {cell.id: "새 글" for cell in book.sheets[0].all_cells()},
                    {grid: {"columns": ["구분", "내용"], "rows": [[f"가{n}", "나"] for n in range(30)]}})
    assert len(slides) > 1
    assert all([round(shape.width / 12700) for shape in slide.shapes if shape.shape_type == 1][:1] == [535] for slide in slides)


@pytest.mark.parametrize("count", [3, 6, 8])
def test_schedule_with_merged_columns_can_change_its_period_count(count):
    def draw(slide):
        grid = table(slide, 32, 250, [100] + [40] * 6 + [70, 60], [["업무", *[f"{n}월" for n in range(1, 7)], "비고", "담당"]]
                     + [["가"] + [""] * 6 + ["나", "다"]] * 4, 40).table
        grid.cell(0, 8).text = ""
        grid.cell(0, 7).merge(grid.cell(0, 8))
        grid.cell(2, 8).text = ""
        grid.cell(1, 8).merge(grid.cell(2, 8))
    book = _book(draw)
    names = [f"{n}월" for n in range(1, count + 1)]
    rows = [["분석"] + [""] * 6 + ["a", "김"], ["설계"] + [""] * 6 + ["b", "김"]]
    (slide,) = _drawn(book, {}, {book.sheets[0].tables[0].id: {"columns": ["업무"] + [""] * 6 + ["비고", ""], "rows": rows,
                                                               "bars": [[0, 1], [1, 2]], "periods": names}})
    grid = next(shape.table for shape in slide.shapes if shape.has_table)
    head = [cell.text for cell in grid.rows[0].cells]
    assert head == ["업무", *names, "비고", ""]
    assert grid.cell(0, count + 1).is_merge_origin and grid.cell(1, count + 2).is_merge_origin
    assert [grid.cell(row, count + 1).text for row in (1, 2)] == ["a", "b"]


def test_empty_inner_group_is_not_named_after_another_outer_group():
    def draw(slide):
        grid = table(slide, 32, 250, [100, 100, 150, 124], [["단계", "담당", "내용", "비고"]] + [["가", "나", "다", "라"]] * 4, 40).table
        for top, bottom, column in ((1, 2, 0), (3, 4, 0), (1, 2, 1)):
            grid.cell(bottom, column).text = ""
            grid.cell(top, column).merge(grid.cell(bottom, column))
    book = _book(draw)
    rows = [["분석", "김", "면담", "a"], ["", "", "회의", "b"], ["설계", "", "화면", "c"]]
    (slide,) = _drawn(book, {}, {book.sheets[0].tables[0].id: {"columns": ["단계", "담당", "내용", "비고"], "rows": rows}})
    grid = next(shape.table for shape in slide.shapes if shape.has_table)
    assert grid.cell(1, 1).text == "김" and grid.cell(2, 1).is_spanned
    assert grid.cell(3, 0).text == "설계" and grid.cell(3, 1).text != "김" and not grid.cell(3, 1).is_spanned
