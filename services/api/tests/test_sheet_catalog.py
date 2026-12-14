from __future__ import annotations

import io

import pytest
from pptx import Presentation
from pptx.util import Pt

from daon2_user_api.authoring.pptx_sheet_deck import render_sheets
from daon2_user_api.authoring.pptx_template_source import load_sheets
from daon2_user_api.authoring.sheet_catalog import full_rows, read_book, view_of
from pptx_sheet_fixture import template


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
    assert book.for_topic(["추진 배경과 목표"]).choices == book.choices[1:]
    assert book.for_topic(["제안사 일반 현황"]).choices == book.choices


def test_form_table_asks_for_values_in_the_header():
    book = read_book(template())
    index = next(sheet.index for sheet in book.sheets if sheet.tables and sheet.kind == "body" and not sheet.tables[0].period)
    book.sheets[index].tables[0].columns = ["회사명", "제안사명을 입력하세요", "대표자"]
    spec = book.spec(index)
    assert '["회사명", "(값)", "대표자"]' in spec and "이름과 값" in spec and "회사명(" not in spec
