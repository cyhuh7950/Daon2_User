"""제안서 점검에서 나온 문제: 빠지는 표 행, 어긋난 목표치, 대응표의 쪽, 회사 정보, 근거 번호, 글 분량, 같은 장표 되풀이."""
from __future__ import annotations

import io

import pytest
from pptx import Presentation

from daon2_user_api.authoring.pptx_sheet_deck import named_requirements, render_sheets
from daon2_user_api.authoring.sheet_evidence import COMMON, goal_conflicts, old_companies, unknown_companies
from daon2_user_api.authoring.sheet_pages import draw
from daon2_user_api.authoring.sheet_story import NUMBER_FLAG, _without_refs, check_sheets, smaller_sheet
from pptx_sheet_fixture import template
from test_sheet_pipeline import BOOK as DECK_BOOK, REQUIREMENTS, SheetLlm, TEMPLATE, exported, generate, session_of
from test_sheet_story import BOOK, LAYERS, RESPONSE, SCHEDULE, check, checked, company, evidence, filled, plan, row_of

TABLE = BOOK.sheets[RESPONSE].tables[0]


def deck(pages):
    made = render_sheets(BOOK.content, pages, title="제안서", agency="기관", proposer="제안사")
    return made, list(Presentation(io.BytesIO(made.content)).slides)


def page(sheet, rows, **more):
    cells = {cell.id: "짧은 글" for cell in BOOK.cells(sheet)}
    table = BOOK.sheets[sheet].tables[0]
    return {"kind": "body", "sheet": sheet, "chapter": 1, "chapter_title": "장", "section_title": "1. 절", "headline": "가. 대응 방안",
            "requirement": "", "values": {"cells": cells, "tables": {table.id: {"columns": [], "rows": rows, **more}}}}


def first_cells(slides):
    return [row.cells[0].text for slide in slides for shape in slide.shapes if shape.has_table for row in list(shape.table.rows)[1:]]


def texts(slide):
    return "\n".join(shape.text_frame.text for shape in slide.shapes if shape.has_text_frame)


LONG = "절차와 담당을 정하고 산출물을 확인하는 긴 설명 " * 4


# ---------------------------------------------------------------- 표 나누기

def test_rows_that_do_not_fit_go_on_the_next_page():
    rows = [[f"SFR-{n:03d}", LONG, LONG] for n in range(1, 11)]
    made, slides = deck([page(RESPONSE, rows), page(RESPONSE, [["SFR-099", "가", "나"]])])
    assert first_cells(slides) == [row[0] for row in rows] + ["SFR-099"]
    assert len(slides) > 2 and made.origins == [0] * (len(slides) - 1) + [1]
    assert "가. 대응 방안 (계속)" in texts(slides[1]) and "(계속)" not in texts(slides[0]) + texts(slides[-1])
    assert not [issue for issue in made.issues if issue["kind"] == "dropped"]
    message = BOOK.sheets[RESPONSE].by_role("key_message")
    assert message is not None and all("짧은 글" in texts(slide) for slide in slides)  # 이어진 장에도 핵심 메시지가 있다
    assert [text for slide in slides for text in texts(slide).split("\n") if text.startswith("I-")] == [f"I-{n}" for n in range(1, len(slides) + 1)]


def test_more_rows_than_the_table_allows_are_not_lost():
    rows = [[f"{n}번", "가", "나"] for n in range(1, TABLE.max_rows * 2 + 2)]
    made, slides = deck([page(RESPONSE, rows)])
    assert first_cells(slides) == [row[0] for row in rows] and made.issues == [issue for issue in made.issues if issue["kind"] == "blank"]


def test_a_single_row_is_not_left_alone_on_the_next_page():
    rows = [[f"{n}번", "가", "나"] for n in range(1, TABLE.max_rows + 2)]
    _, slides = deck([page(RESPONSE, rows)])
    assert len(slides) == 2 and len(first_cells(slides[1:])) >= 2


def test_schedule_bars_stay_with_their_rows():
    table = BOOK.sheets[SCHEDULE].tables[0]
    count = table.max_rows + 3
    rows = [[f"{n}단계" if at not in table.period else "" for at in range(len(table.limits))] for n in range(1, count + 1)]
    last = len(table.period) - 1
    _, slides = deck([page(SCHEDULE, rows, bars=[[0, 0]] * (count - 1) + [[last, last]])])
    assert len(first_cells(slides)) == count

    def fills(row):
        return [cell._tc.xml.split("<a:tcPr", 1)[-1] for at, cell in enumerate(row.cells) if at in table.period]
    tail = [shape.table for shape in slides[-1].shapes if shape.has_table][0]
    before, after = fills(list(tail.rows)[-2]), fills(list(tail.rows)[-1])
    assert before[0] != before[-1] and after[0] == before[-1] and after[-1] == before[0]


def test_locations_follow_the_added_pages():
    session = session_of()
    content, _, _ = generate(session)
    unit = next(unit for unit in content["units"] if any(BOOK.sheets[row.get("sheet") or 0].tables and row.get("values") for row in unit["slides"]))
    row = next(row for row in unit["slides"] if row.get("values") and row["values"]["tables"])
    name, value = next(iter(row["values"]["tables"].items()))
    value["rows"] = value["rows"] * 12
    value["bars"] = (value.get("bars") or []) * 12
    made, locations = draw(content, DECK_BOOK.content, {})
    assert len(locations) == len(made.origins) == len(Presentation(io.BytesIO(made.content)).slides)
    assert any(location.endswith("(계속)") for location in locations)


# ---------------------------------------------------------------- 대응표

def test_matrix_marks_requirements_the_body_never_names():
    def silent(prompt, data):
        if prompt.schema_name == "authoring_sheet_write":
            for slide in data["slides"]:
                for cell in slide["cells"]:
                    cell["text"] = cell["text"].replace("SFR-002", "점검")
                for table in slide["tables"]:
                    table["rows"] = [["점검" if "SFR-002" in cell else cell for cell in row] for row in table["rows"]]
        return data
    content, _, _ = generate(session_of(), SheetLlm(silent))
    lines = exported(content)[2].split("\n")
    assert "미기재" in lines[lines.index("SFR-002"):][:5] and "미기재" not in lines[lines.index("SFR-001"):][:4]
    items = next(item for item in content["document"]["checks"] if item["id"] == "slide_check")["items"]
    assert any(item["code"] == "sheet_unanswered" and "SFR-002" in item["detail"] for item in items)


def test_every_requirement_must_be_named_even_without_a_table():
    names = ["SFR-001", "SFR-002"]
    given = evidence(allowed=[*names, "응답 3초"])
    result = check_sheets(filled(LAYERS), [row_of(LAYERS, requirements=names)], BOOK, given, kind=COMMON)[1]
    assert any("SFR-001, SFR-002" in text for text in result.issues) and result.unanswered == 2


# ---------------------------------------------------------------- 목표치

RFP = ["발주기관이 제공하는 시험에서 90% 이상의 정확도를 확인", "기술능력평가 배점한도의 85% 이상", "답변 환각률 5% 이하"]


@pytest.mark.parametrize(("text", "wrong"), [
    ("근거 질의응답 정확도 85% 이상", True), ("응답 정확도 90% 이상", False), ("정확도 | 90%", False), ("응답 정확도 99% 이상", True),
    ("환각률 7% 이하", True), ("환각률 5% 이하", False), ("정확도가 85% 미만이면 다시 학습", False), ("자동화율 85% 이상", False),
    ("효율 85% 이상", False), ("85% 이상의 정확도", True)])
def test_goals_are_compared_with_the_same_item(text, wrong):
    assert bool(goal_conflicts(text, RFP, ["근거 제시율 99% 이상"])) is wrong


def test_a_higher_goal_needs_its_own_ground():
    assert not goal_conflicts("정확도 95% 이상", RFP, ["정확도 95% 이상"])
    assert goal_conflicts("근거 제시율 90% 이상", RFP, ["근거 제시율 99% 이상"])


def test_wrong_goal_is_written_again():
    data = filled(RESPONSE)
    data["slides"][0]["tables"][0]["rows"][0] = ["정확도", "질의응답", "85% 이상 달성"]
    given = evidence(allowed=[*RFP, "응답 3초"], request=RFP)
    result = check(data, given=given)
    assert result.wrong and NUMBER_FLAG in result.flags and any("정확도" in text and "90%" in text for text in result.issues)


# ---------------------------------------------------------------- 회사 정보·근거 번호

def test_company_values_come_only_from_the_author():
    rows = [["사업 분야", "데이터", "설립연도", "2010년"]]
    given = evidence(company_known=False, allowed=["대표자 홍길동"])
    result, table = company(["회사명", "한결시스템", "대표자", "홍길동"], rows, given=given)
    assert table["columns"] == ["회사명", "-", "대표자", "-"] and "대표자" in result.slide["notes"]
    given = evidence(allowed=["대표자 홍길동"], own=["회사명: 한결시스템, 설립 2010. 3."])
    _, table = company(["회사명", "한결시스템", "대표자", "홍길동"], rows, given=given)
    assert table["columns"] == ["회사명", "한결시스템", "대표자", "-"] and table["rows"][0][3] == "2010년"


def test_companies_of_the_past_proposal_are_not_carried_over():
    old = ["1.1 일반현황 및 주요연혁(다온이노)", "한결소프트(주) 소요 기간(주)"]
    given = evidence(old=old, allowed=["응답 3초"])
    result, table = company(["회사명", "-", "대표자", "비고"], [["다온이노", "공동수급자", "대표", "-"], ["사업 분야", "기간", "전화", "-"]], given=given)
    assert [row[0] for row in table["rows"]] == ["-", "사업 분야"] and table["rows"][1][1] == "기간"
    assert result.wrong and any("다온이노" in text for text in result.issues)
    data = filled(RESPONSE)
    data["slides"][0]["cells"][1]["text"] = "한결소프트의 구축 경험"
    assert any("한결소프트" in text for text in check(data, given=given).issues)
    assert not any("한결소프트" in text for text in check(data, given=evidence(old=old, allowed=["응답 3초"], request=["한결소프트"])).issues)


@pytest.mark.parametrize(("text", "kept"), [
    ("색인 구성 (S1 K2)", "색인 구성"), ("색인 구성(S1·K2)", "색인 구성"), ("접근 통제 (S1, K2 근거)", "접근 통제"), ("점검 (K2, PMR-019 근거)", "점검 (PMR-019)"),
    ("기준 (S1, 개요 근거)", "기준"), ("연계 (K2)", "연계"), ("부하분산 (L4)", "부하분산 (L4)"), ("보관소 (S3)", "보관소 (S3)"), ("기능 (SFR-001)", "기능 (SFR-001)")])
def test_evidence_numbers_never_stay_in_the_text(text, kept):
    data = filled(RESPONSE)
    target = data["slides"][0]["cells"][-1]
    target["text"] = text
    data["slides"][0]["tables"][0]["rows"][0][1] = text
    given = evidence(knowledge=[("K2", "SFR-001 PMR-019 지식")], allowed=["SFR-001 PMR-019", "응답 3초"])
    values = check(data, given=given).values
    assert values["cells"][target["id"]] == kept and next(iter(values["tables"].values()))["rows"][0][1] == kept


# ---------------------------------------------------------------- 분량·장표 고르기

def test_the_model_is_shown_shorter_limits():
    cell = max(BOOK.cells(RESPONSE), key=lambda cell: cell.limit)
    assert f"{cell.id}: " in BOOK.spec(RESPONSE) and f", {cell.limit}자" not in BOOK.spec(RESPONSE)


def test_too_much_text_on_a_sheet_is_reported():
    data = filled(RESPONSE)
    data["slides"][0]["tables"][0]["rows"] = [["구분", "가나다라 " * (TABLE.limits[1] // 3), "마바사아 " * (TABLE.limits[2] // 3)]] * TABLE.max_rows
    result, good = check(data), check(filled(RESPONSE))
    assert any("글이 많" in text for text in [*result.issues, *result.notes]) and not any("글이 많" in text for text in [*good.issues, *good.notes])


def test_the_same_sheet_never_follows_itself():
    rows, issues = checked(plan([LAYERS, LAYERS, LAYERS]), 3)
    sheets = [row["sheet"] for row in rows]
    assert issues and all(a != b for a, b in zip(sheets, sheets[1:]))
    assert checked(plan([LAYERS]), 1, previous_sheets=[LAYERS])[0][0]["sheet"] != LAYERS


# ---------------------------------------------------------------- 독립 검토에서 나온 것

@pytest.mark.parametrize(("text", "asked", "wrong"), [
    ("정확도 검증을 위해 전체 문서의 10% 표본 점검", "정확도 90% 이상, 10% 표본 점검", False),
    ("만족도 90% 이상", "만족도 조사 결과에 따라 대금의 10% 유보", False),
    ("악성코드 탐지율 95%", "오탐지율 5% 이하", False),
    ("공정률 100% 완료 시 잔금", "공정률 50% 시점 중간보고", False),
    ("정확도를 85%에서 90% 이상으로 높임", "정확도 90% 이상", False),
    ("음성인식 정확도 90% 이상", "음성인식 정확도 95% 이상, 질의응답 정확도 90% 이상", True),
    ("질의응답 정확도 90% 이상", "음성인식 정확도 95% 이상, 질의응답 정확도 90% 이상", False)])
def test_goals_of_other_things_are_not_mixed_up(text, asked, wrong):
    assert bool(goal_conflicts(text, [asked], [asked])) is wrong


OWN = "회사명: (주)한결시스템, 대표 홍길동, 설립 2010. 3. 서울 강남구"


@pytest.mark.parametrize(("name", "value", "kept"), [
    ("임직원 수", "10명", False), ("매출", "3억", False), ("설립연도", "2010년 3월", True), ("회사명", "주식회사 한결시스템", True),
    ("대표자", "홍길동 대표이사", True), ("주소", "서울시 강남구", True), ("대표자", "김철수 대표이사", False), ("대표자", "대표이사", False)])
def test_company_values_are_compared_by_meaning(name, value, kept):
    _, table = company(["회사명", "-", "대표자", "-"], [[name, value, "비고", "-"]], given=evidence(own=[OWN]))
    assert table["rows"][0][1] == (value if kept else "-")


def test_only_real_company_names_count_as_old_companies():
    old = ["작업기간(주) 4", "소요 기간(주) 단계별 산출물", "일반현황(제안사)", "회사소개(주관사)", "㈜다온이노는 협력사다", "㈜한빛"]
    assert old_companies("작업기간 단계별 제안사 주관사", old, []) == []
    assert old_companies("다온이노의 경험", old, []) == ["다온이노"]
    assert old_companies("한빛(주)와 협력", old, []) == ["한빛"] and old_companies("한빛 같은 속도", old, []) == []


def test_runs_of_numbers_stop_at_amounts():
    assert named_requirements("SFR-003, 10초 이내") == {"SFR-003"} and named_requirements("SER-001, 24시간") == {"SER-001"}
    assert named_requirements("SFR-003, 100건 처리") == {"SFR-003"}
    assert named_requirements("SFR-001, 002 개발") == {"SFR-001", "SFR-002"} and named_requirements("SFR-001~003, 005") == {"SFR-001", "SFR-002", "SFR-003", "SFR-005"}
    assert named_requirements("SFR-009-1 대응") == {"SFR-009-1"}


def test_matrix_points_at_the_page_in_charge():
    def body(number, text, names):
        made = page(RESPONSE, [[text, "가", "나"]])
        return {**made, "section_title": f"{number}. 절", "requirement": names[0], "requirements": names}
    rows = [{"no": f"SFR-{n:03d}", "name": "요구"} for n in (1, 2, 3)]
    pages = [{"kind": "matrix", "section_title": "대응표", "groups": [{"title": "기능", "rows": rows}]},
             body(1, "SFR-001~002 전체 이행", ["SFR-001"]), body(2, "SFR-002 상세", ["SFR-002", "SFR-001"]), body(3, "번호 없음", ["SFR-003", "SFR-001"])]
    made = render_sheets(BOOK.content, pages, title="", agency="", proposer="")
    lines = exported_text(made.content)
    assert any("SFR-002" in line and "I-2" in line for line in lines), lines
    assert [issue["text"] for issue in made.issues if issue["kind"] == "unanswered"] == ["SFR-003"]


def exported_text(content):
    slide = list(Presentation(io.BytesIO(content)).slides)[0]
    tables = [" ".join(cell.text for cell in row.cells) for shape in slide.shapes if shape.has_table for row in shape.table.rows]
    return tables + texts(slide).split("\n")


def test_rows_that_go_to_the_next_page_are_not_too_long():
    data = filled(RESPONSE)
    data["slides"][0]["tables"][0]["rows"] = [[f"{n}번", "짧은 글", "짧은 글"] for n in range(TABLE.max_rows + 3)]
    result = check(data)
    assert not result.long and not any("표를 넘습니다" in text or "글이 많습니다" in text for text in result.issues)
    assert len(next(iter(result.values["tables"].values()))["rows"]) == TABLE.max_rows + 3


@pytest.mark.parametrize(("text", "kept"), [
    ("객체 저장소(S3)", "객체 저장소(S3)"), ("기준(S3; K2)", "기준"), ("기준(S3, K2 기반)", "기준"), ("기준(S1, SFR-001~003)", "기준 (SFR-001~003)"),
    ("기준(S1 / SFR-001, 002)", "기준 (SFR-001, 002)")])
def test_evidence_marks_in_other_shapes(text, kept):
    assert _without_refs(text, {"S1": "", "S3": "", "K2": ""}) == kept


def test_a_smaller_sheet_is_not_the_one_next_door():
    result = check({"slides": [{"slide_no": 1, "cells": [], "tables": [], "notes": "", "refs": []}]}, LAYERS)
    first = smaller_sheet(BOOK, result)
    assert first is not None and smaller_sheet(BOOK, result, avoid={first}) != first


def test_every_row_of_a_very_long_table_is_drawn():
    rows = [[f"{n}번", LONG * 3, LONG * 3] for n in range(1, 41)]
    made, slides = deck([page(RESPONSE, rows)])
    assert first_cells(slides) == [row[0] for row in rows]
    assert not [issue for issue in made.issues if issue["kind"] == "blank"]
