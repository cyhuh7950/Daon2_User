"""제안서 장표 덱(설계 2026-12-14 §4.5)."""
from __future__ import annotations

import io
import re
import zipfile

from pptx import Presentation
from pptx.util import Pt

from daon2_user_api.authoring.pptx_sheet_deck import render_sheets
from daon2_user_api.authoring.pptx_sheets import read_sheets
from pptx_sheet_fixture import opened, template

GUIDE = re.compile(r"입력하세요|작성하세요|OO|삽입 영역|로고")


def _values(number, text="확정한 내용"):
    sheet = read_sheets(opened())[number]
    return {"cells": {cell.id: text for cell in sheet.all_cells() if cell.role not in ("fixed", "chapter_no")},
            "tables": {table.id: {"rows": [["가"] * len(table.limits)] * table.rows} for table in sheet.tables}}


def _body(sheet, chapter, section, requirement="", **extra):
    return {"kind": "body", "sheet": sheet, "chapter": chapter, "chapter_title": f"{chapter}장 이름", "section_title": section,
            "requirement": requirement, "values": _values(sheet), **extra}


def _pages(**extra):
    return [{"kind": "cover", "subtitle": "안정적인 전환", "date": "2027. 1. 5", "project": "2027 시험 사업"}, {"kind": "toc"},
            {"kind": "matrix", "groups": extra.get("groups") or [{"title": "기능 요구사항 (SFR)", "rows": [
                {"no": "SFR-001", "name": "검색"}, {"no": "SFR-002", "name": "연계"}]}]},
            {"kind": "section", "chapter": 1}, _body(3, 1, "1. 현황", "SFR-001"), _body(4, 1, "2. 전략"),
            {"kind": "section", "chapter": 2}, _body(2, 2, "1. 기능", "SFR-002", notes="발표 메모", refs=["1", "[3]"]),
            _body(5, 2, "1. 기능"), _body(4, 2, "2. 보안")]


def _deck(pages, names=(), **extra):
    result = render_sheets(template(*names), pages, title="제안서", agency="시험기관", proposer="시험제안사", **extra)
    return result, Presentation(io.BytesIO(result.content))


def _texts(slide):
    out = []
    for shape in slide.shapes:
        if shape.has_text_frame:
            out.append(shape.text_frame.text)
        if shape.has_table:
            out += [cell.text for row in shape.table.rows for cell in row.cells]
    return [text for text in out if text]


def test_every_page_is_made_once_and_no_guide_text_is_left():
    pages = _pages()
    result, prs = _deck(pages)
    assert len(prs.slides) == len(pages)
    assert not [text for slide in prs.slides for text in _texts(slide) if GUIDE.search(text)]
    assert len([name for name in zipfile.ZipFile(io.BytesIO(result.content)).namelist()
                if re.fullmatch(r"ppt/slides/slide\d+\.xml", name)]) == len(pages)
    assert result.content == _deck(pages)[0].content


def test_cover_and_section_are_filled_by_the_server():
    _, prs = _deck(_pages())
    assert {"2027 시험 사업\n제안서", "안정적인 전환", "2027. 1. 5", "시험기관", "시험제안사"} <= set(_texts(prs.slides[0]))
    assert {"II", "2장 이름", "1. 기능\n2. 보안"} == set(_texts(prs.slides[6]))


def test_unknown_cover_values_are_removed():
    _, prs = _deck([{"kind": "cover"}, *_pages()[1:]])
    assert set(_texts(prs.slides[0])) == {"제안서", "시험기관", "시험제안사"}


def test_page_numbers_restart_in_each_chapter():
    _, prs = _deck(_pages())
    labels = [next((text for text in _texts(slide) if re.fullmatch(r"[IVX0]+-\d+", text)), "") for slide in prs.slides]
    assert [labels[number] for number in (4, 5, 7, 8, 9)] == ["I-1", "I-2", "II-1", "II-2", "II-3"]


def test_requirement_pill_is_removed_without_a_number():
    _, prs = _deck(_pages())
    assert [any(shape.width == Pt(79) for shape in prs.slides[number].shapes) for number in (4, 5)] == [True, False]


def test_toc_lists_chapters_and_sections_with_pages_in_the_template_frame():
    _, prs = _deck(_pages())
    texts = _texts(prs.slides[1])
    assert "목차" in texts and "Key\nMessage" not in texts
    assert "I. 1장 이름" in texts and "II. 2장 이름" in texts
    assert "1. 현황\tI-1\n2. 전략\tI-2" in texts and "1. 기능\tII-1\n2. 보안\tII-3" in texts
    assert "시험제안사" in texts


def test_long_toc_is_split_and_stays_above_the_footer():
    pages = [{"kind": "toc"}, {"kind": "toc"}]
    for chapter in range(1, 9):
        pages += [_body(4, chapter, f"{number}. 절 이름") for number in range(1, 7)]
    result, prs = _deck(pages)
    found = [sum(bool(re.match(r"[IVX]+\. ", text)) for text in _texts(prs.slides[number])) for number in (0, 1)]
    assert sum(found) == 8 and min(found) >= 3
    for number in (0, 1):
        assert max(shape.top + shape.height for shape in prs.slides[number].shapes
                   if shape.has_text_frame and "\t" in shape.text_frame.text) < Pt(805)
    assert not [issue for issue in result.issues if issue["page"] <= 2]


def test_matrix_rows_point_to_the_page_that_answers_them():
    _, prs = _deck(_pages())
    tables = [shape.table for shape in prs.slides[2].shapes if shape.has_table]
    assert [[cell.text for cell in row.cells] for row in tables[0].rows][1:] == [
        ["SFR-001", "검색", "1. 현황", "I-1"], ["SFR-002", "연계", "1. 기능", "II-1"]]
    assert len(tables) == 1 and "기능 요구사항 (SFR)" in _texts(prs.slides[2])


def test_short_matrix_tables_are_stacked_without_a_hole():
    groups = [{"title": name, "rows": [{"no": "A-1", "name": "이름"}, {"no": "A-2", "name": "이름"}]} for name in ("기능", "보안")]
    _, prs = _deck(_pages(groups=groups))
    first, second = [shape for shape in prs.slides[2].shapes if shape.has_table]
    heading = next(shape for shape in prs.slides[2].shapes if shape.has_text_frame and shape.text_frame.text == "보안")
    assert first.top + first.height < heading.top < first.top + first.height + Pt(30) < second.top + Pt(30)
    assert all(row.height <= Pt(40) for row in first.table.rows)


def test_requirements_that_do_not_fit_are_reported():
    most = [table.max_rows for table in read_sheets(opened())[6].tables]
    rows = [{"no": f"SFR-{n:03}", "name": "이름"} for n in range(sum(most) + 2)]
    result, prs = _deck(_pages(groups=[{"title": "기능", "rows": rows}]))
    assert {"기능", "기능 (계속)"} <= set(_texts(prs.slides[2]))
    assert [issue for issue in result.issues if issue["kind"] == "matrix_left"] == [
        {"page": 3, "kind": "matrix_left", "text": f"{rows[-2]['no']}, {rows[-1]['no']}"}]
    assert rows[-1]["no"] in prs.slides[2].notes_slide.notes_text_frame.text


def test_notes_hold_references_and_dropped_text():
    pages = _pages()
    sheet = read_sheets(opened())[4]
    cell = sheet.blocks[0].items[0].cells[1]
    pages[5]["values"]["cells"][cell.id] = "\n".join(f"{n}번째 줄은 통째로 남깁니다." for n in range(9))
    result, prs = _deck(pages, closing_note="참고 자료 목록")
    assert prs.slides[7].notes_slide.notes_text_frame.text == "발표 메모\n근거: [1] [3]"
    assert "장표에 넣지 못한 글: " in prs.slides[5].notes_slide.notes_text_frame.text
    assert any(issue["page"] == 6 and issue["kind"] == "dropped" for issue in result.issues)
    assert prs.slides[9].notes_slide.notes_text_frame.text == "참고 자료 목록"


def test_template_without_cover_section_or_matrix_uses_the_body_frame():
    sheet = read_sheets(opened("cards", "layers", "response"))[1]
    values = {"cells": {cell.id: "내용" for cell in sheet.all_cells() if cell.role not in ("fixed", "chapter_no")}}
    body = {"kind": "body", "sheet": 1, "chapter": 1, "chapter_title": "현황", "section_title": "1. 개요", "values": values}
    result, prs = _deck([{"kind": "cover"}, {"kind": "toc"}, {"kind": "section", "chapter": 1}, body], ("cards", "layers", "response"))
    assert len(prs.slides) == 4
    assert "제안서" in _texts(prs.slides[0]) and "I. 현황" in _texts(prs.slides[2])
    assert not [text for slide in prs.slides for text in _texts(slide) if GUIDE.search(text)]


def test_long_server_titles_shrink_to_fit_the_frame():
    pages = _pages()
    pages[0]["project"] = "2027년 생성형 인공지능 기반 민원 상담 지능화 및 통합 데이터 플랫폼 구축 사업"
    result, _ = _deck(pages)
    assert not [issue for issue in result.issues if issue["page"] == 1]
