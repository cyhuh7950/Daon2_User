from __future__ import annotations

import io

import pytest
from pptx import Presentation
from pptx.chart.data import CategoryChartData
from pptx.enum.chart import XL_CHART_TYPE
from pptx.oxml import parse_xml
from pptx.util import Pt

from daon2_user_api.authoring.pptx_sheet_deck import render_sheets
from daon2_user_api.authoring.pptx_sheets import common_label
from daon2_user_api.authoring.pptx_template_source import load_sheets
from daon2_user_api.authoring.sheet_catalog import full_rows, read_book, value_places, view_of
from pptx_sheet_fixture import template, text


def test_choices_leave_out_front_matrix_and_mostly_empty_sheets():
    book = read_book(template("cover", "section", "matrix", "cards", "layers", "response", "schedule"))
    kinds = [book.sheets[index].kind for index in book.choices]
    assert set(kinds) == {"body"}
    assert 3 not in book.choices  # 화면 시안 자리를 지우면 크게 빈다
    assert book.choices == [4, 5, 6] and book.matrix.index == 2


def test_few_sheets_bring_back_the_mostly_empty_one():
    assert read_book(template("cover", "section", "cards", "layers")).choices == [2, 3]


def test_unreadable_or_bodyless_file_is_none():
    assert read_book(b"not a pptx") is None
    assert read_book(template("cover", "section")) is None


def test_spec_shows_hints_only_for_guide_form():
    book = read_book(template())
    index = next(sheet.index for sheet in book.sheets if sheet.tables and sheet.kind == "body" and not sheet.tables[0].period)
    assert "항목별 대응 방안" in book.spec(index) and '"대응 방안"]' in book.spec(index)
    real = read_book(filled_template())
    assert not real.guide
    assert "한빛" not in real.menu() + "".join(real.spec(i) for i in real.choices)


def filled_template(picture: bytes | None = None) -> bytes:
    """안내 문구를 모두 실제 글로 바꾼 파일(실제 제안서 흉내). 바탕·로고에도 옛 고객이 있다."""
    prs = Presentation(io.BytesIO(template("cover", "section", "layers", "response", "schedule")))
    for slide in prs.slides:
        for shape in slide.shapes:
            frames = [cell.text_frame for row in shape.table.rows for cell in row.cells] if shape.has_table else \
                [shape.text_frame] if shape.has_text_frame else []
            for frame in frames:
                for run in (run for paragraph in frame.paragraphs for run in paragraph.runs):
                    for old, new in (("입력하세요", "한빛병원 사례"), ("OO", "한빛"), ("입력]", "한빛병원]"), ("작성하세요", "한빛병원"),
                                     ("삽입 영역", "한빛병원")):
                        run.text = run.text.replace(old, new)
        if picture:
            slide.shapes.add_picture(io.BytesIO(picture), Pt(30), Pt(803), Pt(60), Pt(20))
            slide.shapes.add_picture(io.BytesIO(picture), Pt(60), Pt(300), Pt(300), Pt(200))
    box = prs.slide_layouts[6].shapes._spTree
    note = prs.slides[0].shapes.add_textbox(Pt(10), Pt(820), Pt(200), Pt(15))
    note.text_frame.text = "한빛병원 차세대 사업"
    box.append(note._element)
    buffer = io.BytesIO()
    prs.save(buffer)
    return buffer.getvalue()


def png() -> bytes:
    from PIL import Image
    buffer = io.BytesIO()
    Image.new("RGB", (30, 20), "red").save(buffer, "PNG")
    return buffer.getvalue()


def test_real_proposal_leaves_no_old_customer_text_logo_or_photo():
    content = filled_template(png())
    book = read_book(content)
    pages = [{"kind": "cover", "project": "새 사업", "date": "2026. 12"},
             {"kind": "section", "chapter": 1, "chapter_title": "새 장"}]
    pages += [{"kind": "body", "sheet": index, "chapter": 1, "chapter_title": "새 장", "section_title": "새 절",
               "values": {"cells": {cell.id: "새 글" for cell in book.cells(index)},
                          "tables": {table.id: {"columns": ["새 머리"] * len(table.limits), "rows": [["새 칸"] * len(table.limits)]}
                                     for table in book.sheets[index].tables}}} for index in book.choices]
    deck = Presentation(io.BytesIO(render_sheets(book.content, pages, title="제안서", agency="", proposer="").content))
    for slide in deck.slides:
        xml = slide._element.xml + slide.slide_layout._element.xml
        assert "한빛" not in xml
        assert not [shape for shape in slide.shapes if shape.shape_type == 13]


def test_view_keeps_every_written_text():
    book = read_book(template())
    sheet = next(sheet for sheet in book.sheets if sheet.tables and sheet.tables[0].period)
    cells = {cell.id: f"글{cell.id}" for cell in book.cells(sheet.index) if cell.role != "heading"}
    tables = full_rows(sheet, {sheet.tables[0].id: {"rows": [["1단계", "분석", "1M"]], "bars": [[0, 1]]}})
    assert tables[sheet.tables[0].id]["rows"] == [["1단계", "분석", "1M", "", "", "", ""]]
    view = view_of(sheet, "일정", {"cells": cells, "tables": tables}, ["S1"], "대본")
    text = " ".join(item["title"] + " " + item["text"] for item in view["items"])
    assert all(value in text for value in cells.values())
    assert view["table"] == {"columns": ["구분", "업무 상세", "기간"], "rows": [["1단계", "분석", "1M"]]}
    assert view["visual"] == "table" and view["refs"] == ["S1"]


class Store:
    def read_bytes(self, tenant, workspace, template_id):
        return b"org:" + template_id.encode()

    def get(self, tenant, workspace, template_id):
        return None


class Reader:
    def read_named(self, context, version, fmt, *, action):
        if version == "gone":
            raise LookupError(version)
        return b"src:" + version.encode(), "a.pptx"


class Context:
    tenant_id = workspace_id = "t"


@pytest.mark.parametrize(("choice", "expected"), [
    ({"origin": "org", "format": "pptx", "template_id": "dt-1"}, b"org:dt-1"),
    ({"origin": "notebook", "format": "pptx", "source_version_id": "v1"}, b"src:v1"),
    ({"origin": "saved", "format": "pptx", "template_id": "dt-2", "source_version_id": "v2"}, b"src:v2"),
    ({"origin": "saved", "format": "pptx", "template_id": "dt-2", "source_version_id": "gone"}, None),
    ({"origin": "org", "format": "docx", "template_id": "dt-1"}, None),
    ({"origin": "none", "format": "pptx"}, None), (None, None)])
def test_load_sheets_reads_the_original(choice, expected):
    assert load_sheets(Context(), choice, store=Store(), reader=Reader()) == expected


def test_company_sheets_are_only_for_company_items():
    book = read_book(template())
    cell = next(cell for cell in book.sheets[book.choices[0]].cells if cell.role == "headline")
    cell.text = "가. 제안사 연혁 및 일반 현황"
    assert book.for_topic(["추진 일정"]).choices == book.choices[1:]
    assert book.for_topic(["제안사 일반 현황과 추진 일정"]).choices == book.choices


def test_form_table_asks_for_values_in_the_header():
    book = read_book(template())
    index = next(sheet.index for sheet in book.sheets if sheet.tables and sheet.kind == "body" and not sheet.tables[0].period)
    book.sheets[index].tables[0].columns = ["회사명", "제안사명을 입력하세요", "대표자"]
    spec = book.spec(index)
    assert '["회사명", "(값)", "대표자"]' in spec and "이름과 값" in spec and "회사명(" not in spec


FOOTER = ('<p:sp xmlns:p="http://schemas.openxmlformats.org/presentationml/2006/main" xmlns:a="http://schemas.openxmlformats.org/drawingml/2006/main">'
          '<p:nvSpPr><p:cNvPr id="900" name="Footer"/><p:cNvSpPr/><p:nvPr><p:ph type="ftr" idx="11"/></p:nvPr></p:nvSpPr><p:spPr><a:xfrm>'
          '<a:off x="300000" y="10500000"/><a:ext cx="2000000" cy="150000"/></a:xfrm></p:spPr><p:txBody><a:bodyPr/><a:p><a:r>'
          '<a:rPr lang="ko-KR"/><a:t>한빛병원 2019 바닥글</a:t></a:r></a:p></p:txBody></p:sp>')


def saved(prs) -> bytes:
    buffer = io.BytesIO()
    prs.save(buffer)
    return buffer.getvalue()


def real_proposal(*, grouped=False) -> bytes:
    """바닥글 자리표시자·되풀이되는 사업 이름·묶음마다 같은 이름표·그룹 안 표에 옛 고객이 남은 실제 제안서."""
    prs = Presentation(io.BytesIO(filled_template(png())))
    for slide in list(prs.slides)[2:]:
        slide.shapes._spTree.append(parse_xml(FOOTER))
        text(slide, 30, 52, 200, 11, "한빛병원 차세대 구축사업", 8)
    if grouped:
        slide = prs.slides[3]
        frame = next(shape for shape in slide.shapes if shape.has_table)
        group = slide.shapes.add_group_shape()
        group._element.append(frame._element)
    return saved(prs)


def filled_deck(book, **values):
    pages = [{"kind": "body", "sheet": index, "chapter": 1, "chapter_title": "새 장", "section_title": "새 절", "headline": "새 제목",
              "values": {"cells": {cell.id: "새 글" for cell in book.cells(index)},
                         "tables": {table.id: {"rows": [["새 칸"] * len(table.limits)], **values} for table in book.sheets[index].tables}}}
             for index in book.choices]
    return Presentation(io.BytesIO(render_sheets(book.content, pages, title="제안서", agency="", proposer="").content))


@pytest.mark.parametrize("grouped", [False, True])
def test_repeated_names_footers_and_grouped_tables_of_the_old_project_are_gone(grouped):
    book = read_book(real_proposal(grouped=grouped))
    assert not book.guide and len(book.choices) == 3
    assert all("한빛" not in slide._element.xml for slide in filled_deck(book).slides)


def test_same_labels_stay_only_when_they_are_common_words():
    prs = Presentation(io.BytesIO(filled_template()))
    for shape in prs.slides[3].shapes:
        if shape.has_text_frame and shape.text_frame.text.startswith("원칙 "):
            shape.text_frame.paragraphs[0].runs[0].text = "한빛병원 적용"
    book = read_book(saved(prs))
    assert all("한빛" not in slide._element.xml for slide in filled_deck(book).slides)
    assert common_label("문제점") and common_label("KPI 1") and common_label("Key\nMessage")
    assert not common_label("한빛병원 적용") and not common_label("추진 2019")


def test_old_table_heads_are_not_kept():
    prs = Presentation(io.BytesIO(filled_template()))
    table = next(shape.table for shape in prs.slides[3].shapes if shape.has_table)
    table.cell(0, 1).text_frame.paragraphs[0].runs[0].text = "한빛병원 요구(2019)"
    xml = filled_deck(read_book(saved(prs))).slides[1]._element.xml
    assert "한빛병원" not in xml and "구분" in xml


def test_hidden_slides_are_shown_and_sample_charts_are_left_out():
    prs = Presentation(io.BytesIO(template()))
    data = CategoryChartData()
    data.categories, _ = ["1월"], data.add_series("예시", [95])
    for slide in prs.slides:
        slide._element.set("show", "0")
        slide.shapes.add_chart(XL_CHART_TYPE.COLUMN_CLUSTERED, Pt(40), Pt(300), Pt(200), Pt(100), data)
    book = read_book(saved(prs))
    for slide in filled_deck(book).slides:
        assert slide._element.get("show") is None and not any(shape.has_chart for shape in slide.shapes)


def test_text_in_a_merged_away_cell_is_reported():
    prs = Presentation(io.BytesIO(template()))
    shape = next(shape for shape in prs.slides[5].shapes if shape.has_table)
    shape.table.cell(1, 0).merge(shape.table.cell(2, 0))
    book = read_book(saved(prs))
    table = book.sheets[5].tables[0]
    rows = [[f"행{row}", "가", "나"] for row in range(table.rows)]
    assert "행1" in book.probe(5, {"cells": {}, "tables": {table.id: {"rows": rows}}}).dropped
    assert "2행 1열" in book.spec(5)
    rows[1][0] = ""
    assert "행1" not in book.probe(5, {"cells": {}, "tables": {table.id: {"rows": rows}}}).dropped


def test_control_characters_do_not_break_the_sheet():
    book = read_book(template())
    index = book.choices[0]
    name = book.cells(index)[0].id
    assert book.probe(index, {"cells": {name: "가\x07나\x0c다"}, "tables": {}}).dropped == []


def test_heading_goes_when_all_its_boxes_are_empty():
    book = read_book(template())
    sheet = book.sheets[4]
    heads = [cell for cell in sheet.cells if cell.role == "heading"]
    cells = {cell.id: f"글 {cell.id}" for cell in sheet.cells if cell.role != "fixed"}
    made = render_sheets(book.content, [{"kind": "body", "sheet": 4, "chapter": 1, "headline": "가", "values": {
        "cells": cells, "tables": {sheet.tables[0].id: {"rows": [["가", "나", "다"]]}}}}], title="", agency="", proposer="")
    words = [shape.text_frame.text for shape in Presentation(io.BytesIO(made.content)).slides[0].shapes if shape.has_text_frame]
    assert [f"글 {cell.id}" in words for cell in heads] == [True, False]


def hinted(sample):
    book = read_book(template())
    index = book.choices[1]
    cell = next(cell for cell in book.cells(index) if cell.role not in ("heading", "key_message"))
    cell.text = cell.hint = sample
    return next(part for part in book.spec(index).replace(" | ", "\n").split("\n") if f"{cell.id}:" in part)


def test_sample_numbers_are_hidden_from_the_model():
    shown = hinted("정량 목표를 입력하세요 (예: 응답 속도 3초 이하, 가용성 99.9% 보장)")
    assert "3초" not in shown and "99.9" not in shown and "○○초 이하" in shown and "○○% 보장" in shown


def test_long_samples_are_cut_between_words():
    assert "「객관적 정량…」" in hinted("객관적 정량 진도관리(EVM) 체계 수립")


def test_name_value_table_shows_every_value_place():
    book = read_book(template("cover", "section", "profile"))
    assert '["회사명", "(값)", "대표자", "(값)"]' in book.spec(book.choices[0])


def test_history_sheet_is_left_out_when_the_company_is_unknown():
    book = read_book(template("cover", "section", "profile", "layers", "response", "schedule"))
    history = next(sheet.index for sheet in book.sheets if sheet.kind == "body")
    titles = ["Ⅰ-2 용역업체의 조직 및 인원"]
    assert history in book.for_topic(titles).choices and history not in book.for_topic(titles, company_known=False).choices


def test_only_tables_about_a_company_are_name_value_tables():
    book = read_book(template("cover", "section", "profile"))
    table = book.sheets[book.choices[0]].tables[0]
    assert value_places(table) == [1, 3]
    table.columns[:] = ["구분", "내용", "담당", "예: 산출물"]
    assert value_places(table) == []


def test_roadmap_sheet_stays_when_the_company_is_unknown():
    book = read_book(template("cover", "section", "profile", "layers", "response", "schedule"))
    index = next(sheet.index for sheet in book.sheets if sheet.kind == "body")
    for cell in book.sheets[index].cells:
        if cell.role in ("headline", "section_title"):
            cell.text = "단계별 로드맵"
    assert index in book.for_topic(["추진 전략"], company_known=False).choices
