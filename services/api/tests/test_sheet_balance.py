"""장수·글·모양: 표는 한 쪽에 들어가게 줄이고, 요구가 적은 장은 표가 아니어도 되며, 주제가 다른 예시는 보이지 않는다."""
from __future__ import annotations

import re
from dataclasses import replace
from types import SimpleNamespace

import pytest

from daon2_user_api.authoring.sheet_catalog import about_people, read_book
from daon2_user_api.authoring.sheet_story import sheet_plan_prompt, sheet_write_prompt, short_texts, trimmed_list
from daon2_user_api.authoring.sheet_writer import SheetWriter
from daon2_user_api.authoring.sheet_evidence import BUSINESS
from daon2_user_api.studio_workspace import StudioError
from pptx_sheet_fixture import template
from test_sheet_story import BOOK, LAYERS, RESPONSE, SCHEDULE, UNIT, check, checked, evidence, filled, plan, row_of

TABLE = BOOK.sheets[RESPONSE].tables[0]
LONG = "통합 로그 관리와 접근 권한 점검을 적용하고 단계별 산출물로 결과를 확인함 "


def names(count, start=1):
    return [f"SFR-{n:03d}" for n in range(start, start + count)]


def with_rows(rows):
    data = filled(RESPONSE)
    data["slides"][0]["tables"][0]["rows"] = rows
    return data


def long_rows(count, size=160):
    return [[f"항목 {'가나다라마바사아자차카'[at]}", (LONG * 9)[:size].strip(), (LONG * 9)[:size].strip()] for at in range(count)]


# ---------------------------------------------------------------- 표는 한 쪽에

def test_limits_for_a_row_count_really_fit_one_page():
    for count in (5, 7, 9):
        limits = BOOK.row_limits(RESPONSE, TABLE, count)
        rows = [[(LONG * 3)[:size].strip() for size in limits] for _ in range(count)]
        cells = {cell.id: "가" * int(cell.limit * 0.7) for cell in BOOK.cells(RESPONSE)}
        result = BOOK.probe(RESPONSE, {"cells": cells, "tables": {TABLE.id: {"columns": [], "rows": rows}}})
        assert not result.shown and not result.dropped, count
    assert sum(BOOK.row_limits(RESPONSE, TABLE, 9)) < sum(BOOK.row_limits(RESPONSE, TABLE, 3))


def test_a_table_longer_than_a_page_is_reported():
    result = check(with_rows(long_rows(8)))
    assert result.spill and any("한 쪽" in text and TABLE.id in text for text in result.notes)
    assert not any("한 쪽" in text or "글이 많습니다" in text for text in result.issues)  # 장 전체를 다시 쓸 일은 아니다
    assert not check(filled(RESPONSE)).spill


def test_short_columns_keep_room_for_a_requirement_number():
    book = read_book(template())
    table = book.sheets[RESPONSE].tables[0]
    table.limits[0] = 10
    assert book.row_limits(RESPONSE, table, 9)[0] >= 7


class Llm:
    """answer(칸 번호, 글자 수, 원래 글) → 새 글. 장 쓰기에는 늘 같은 답을 준다."""
    def __init__(self, data, answer, answering=False):
        self.data, self.answer, self.answering, self.prompts = data, answer, answering, []

    def generate(self, context, prompt, cancel_check=None):
        self.prompts.append(prompt)
        if prompt.schema_name == "authoring_sheet_write":
            return SimpleNamespace(data=self.data)
        wanted = "authoring_sheet_answer" if self.answering else "authoring_sheet_table"
        if prompt.schema_name != wanted:
            return SimpleNamespace(data={"cells": []})
        cells = re.findall(r"- (\S+): (\d+)자 이하\n  원래 글: (.*)", prompt.user)
        answer = self.answer(cells) if callable(self.answer) else self.answer
        if isinstance(answer, Exception):
            raise answer
        return SimpleNamespace(data=answer)


NEEDS = {"SFR-001": "침해 사고 예방 대책", "SFR-002": "침해 예방과 장애 복구 절차"}


def write(data, answer, given=None, sheet=RESPONSE, answering=False, needs=(), **row):
    llm = Llm(data, answer, answering)
    writer = SheetWriter(SimpleNamespace(context=None, cancel_check=lambda: None), llm, BOOK, [], [], 0, 9000, lambda passage: passage, {})
    writer.evidence = lambda *_, **__: given or evidence()
    done, _, _ = writer.write({"units": [], "outline": [], "requirements": [{"id": name, "text": NEEDS.get(name, NEEDS["SFR-001"])} for name in needs]}, {**UNIT, "key": "u"}, [row_of(sheet, **row)], label="1. 구성", overview="", glossary=[],
                              gather=lambda _: [])
    return done[1], [prompt.schema_name.removeprefix("authoring_sheet_") for prompt in llm.prompts], llm.prompts


def rows_of(result, table=TABLE):
    return result.values["tables"][table.id]["rows"]


def shorter(text):
    return lambda cells: {"cells": [{"id": name, "text": text} for name, _, _ in cells]}


def test_only_the_long_cells_are_written_again():
    result, calls, prompts = write(with_rows(long_rows(8)), shorter("접근 이력 상시 점검"))
    assert not result.spill and calls[0] == "write" and set(calls[1:]) == {"table"}  # 장 전체를 다시 쓰지 않는다
    assert [row[0] for row in rows_of(result)] == [row[0] for row in long_rows(8)] and rows_of(result)[0][1] == "접근 이력 상시 점검"
    assert all(len(re.findall("원래 글:", prompt.user)) <= 10 for prompt in prompts[1:])


def test_a_table_that_stays_long_is_asked_a_few_times_only():
    result, calls, _ = write(with_rows(long_rows(8)), {"cells": []})
    assert result.spill and len(rows_of(result)) == 8 and calls.count("write") == 1 and calls.count("table") <= 4


def test_a_provider_error_is_not_asked_again():
    _, calls, _ = write(with_rows(long_rows(8)), StudioError("AUTHORING_PROVIDER_FAILED", 502))
    assert calls == ["write", "table"]


def test_a_shorter_cell_keeps_requirement_numbers_and_adds_no_value():
    rows = long_rows(8)
    rows[0][1] = "SFR-001 " + rows[0][1]
    given = evidence(allowed=["SFR-001", "응답 시간 3초 이내. 기간 5개월"])
    result, _, _ = write(with_rows(rows), shorter("접근 점검"), given)
    assert "SFR-001" in rows_of(result)[0][1] and rows_of(result)[1][1] == "접근 점검"
    result, _, _ = write(with_rows(long_rows(8)), shorter("500건 처리"))
    assert "500" not in str(rows_of(result))


@pytest.mark.parametrize("answer", [None, [], {"cells": "x"}, {"cells": [{"id": "r99c9", "text": "가"}, {"id": 3}, "x"]}, {"cells": [{"id": "r1c2", "text": ""}]}])
def test_a_bad_answer_leaves_the_table(answer):
    result, _, _ = write(with_rows(long_rows(8)), answer)
    assert [len(row[1]) for row in rows_of(result)] == [len(row[1]) for row in rows_of(check(with_rows(long_rows(8))))]


def test_bars_stay_with_their_rows():
    table = BOOK.sheets[SCHEDULE].tables[0]
    data = filled(SCHEDULE)
    width = len(data["slides"][0]["tables"][0]["rows"][0])
    rows = [["구분", "업무", "산출물"], *[[f"단계 {'가나다라마바사아자차'[at]}", *[(LONG * 9)[:200].strip()] * (width - 1)] for at in range(6)]]
    data["slides"][0]["tables"][0].update(columns=rows[0], rows=rows, bars=[[0, 0], [1, 1], [2, 2], [3, 3], [0, 1], [1, 2]])
    before = check(data, SCHEDULE).values["tables"][table.id]
    result, calls, _ = write(data, shorter("점검"), sheet=SCHEDULE)
    after = result.values["tables"][table.id]
    assert calls[1:] and len(after["rows"]) == len(after["bars"]) == 6 and "점검" in after["rows"][0]
    assert after["bars"] == before["bars"] and [row[0] for row in after["rows"]] == [row[0] for row in before["rows"]]


def answered(result):
    from daon2_user_api.authoring.pptx_sheet_deck import named_requirements
    return named_requirements(str(result.values))


GIVEN = evidence(allowed=["SFR-001 SFR-002 SFR-003", "응답 시간 3초 이내. 기간 5개월"])


def replies(*pairs):
    """요구 → 고른 칸(차례)과 글."""
    return lambda cells: {"answers": [{"requirement": name, "id": cells[at][0], "text": text} for name, at, text in pairs]}


@pytest.mark.parametrize("sheet", [LAYERS, RESPONSE, SCHEDULE])
def test_a_requirement_without_an_answer_is_asked_again(sheet):
    result, calls, prompts = write(filled(sheet), replies(("SFR-001", 0, "침해 예방 점검"), ("SFR-002", 1, "복구 절차 운영 (SFR-002)")), GIVEN, sheet, True, names(2),
                                   requirements=names(2))
    assert answered(result) == {"SFR-001", "SFR-002"} and result.unanswered == 0 and calls.count("answer") == 1
    assert "침해 예방 점검 (SFR-001)" in str(result.values) and str(result.values).count("SFR-002") == 1  # 번호는 서버가 붙인다
    assert "침해 사고 예방 대책" in next(prompt for prompt in prompts if prompt.schema_name == "authoring_sheet_answer").user


def test_requirements_that_share_a_text_share_the_box():
    result, calls, _ = write(filled(LAYERS), replies(("SFR-001", 0, "침해 예방 점검"), ("SFR-002", 0, "침해 예방 점검")), GIVEN, LAYERS, True, names(2), requirements=names(2))
    assert "침해 예방 점검 (SFR-001, SFR-002)" in str(result.values) and calls.count("answer") == 1


def test_an_answered_sheet_is_not_asked_again():
    _, calls, _ = write(filled(LAYERS), {"answers": []}, sheet=LAYERS, answering=True)
    assert "answer" not in calls


@pytest.mark.parametrize("answer", [None, [], {"answers": "x"}, {"answers": [3, {"requirement": "SFR-001"}, {"requirement": "SFR-009", "id": "c1", "text": "가나다라마바"}]},
                                    replies(("SFR-001", 0, "500건 처리")), replies(("SFR-001", 0, "SFR-001")), replies(("SFR-001", 0, "")),
                                    replies(("SFR-001", 0, "침해 예방 점검을 자세히 적은 글 " * 20))])
def test_a_bad_answer_for_a_requirement_is_not_taken(answer):
    result, calls, _ = write(filled(LAYERS), answer, GIVEN, LAYERS, True, names(1), requirements=names(1))
    assert result.unanswered == 1 and calls.count("answer") == 2 and result.values == check(filled(LAYERS), LAYERS).values


def test_a_long_answer_is_cut_between_items():
    text = "침해 예방 점검, 복구 절차 운영, " + ", ".join(["담당자 교육과 모의 훈련 결과 보고"] * 8)
    result, _, _ = write(filled(LAYERS), replies(("SFR-001", 0, text)), GIVEN, LAYERS, True, names(1), requirements=names(1))
    assert result.unanswered == 0 and "등 (SFR-001)" in str(result.values)


def test_a_long_answer_in_lines_is_cut_between_lines():
    text = "\n".join(["침해 예방 점검과 권한 통제", *["담당자 교육과 모의 훈련 결과 보고"] * 8])
    result, _, _ = write(filled(LAYERS), replies(("SFR-001", 0, text)), GIVEN, LAYERS, True, names(1), requirements=names(1))
    assert result.unanswered == 0 and "침해 예방 점검과 권한 통제" in str(result.values) and "등 (SFR-001)" in str(result.values)


def test_an_answer_does_not_take_the_place_of_another_answer():
    data = filled(LAYERS)
    big = [cell.id for cell in BOOK.cells(LAYERS) if cell.role == "text" and cell.limit >= 40]
    next(cell for cell in data["slides"][0]["cells"] if cell["id"] == big[0])["text"] = "접근 통제 (SFR-001)"
    result, _, prompts = write(data, replies(("SFR-002", 0, "복구 절차 운영")), GIVEN, LAYERS, True, names(2), requirements=names(2))
    assert answered(result) == {"SFR-001", "SFR-002"} and f"- {big[0]}:" not in next(p for p in prompts if p.schema_name == "authoring_sheet_answer").user


@pytest.mark.parametrize(("text", "limit", "left"), [
    ("권한 등록·변경, 조회 시 검증, 이력 관리, 화면 구성", 22, "권한 등록·변경, 조회 시 검증 등"),
    ("권한 등록·변경, 조회 시 검증, 이력 관리 (SFR-004)", 30, "권한 등록·변경, 조회 시 검증 등 (SFR-004)"),
    ("문서를 자동으로 수집하고, 품질을 점검하며, 결과를 알린다", 20, "문서를 자동으로 수집하고, 품질을 점검하며, 결과를 알린다"),  # 잇는 말에서 끊지 않는다
    ("계정 관리(등록, 변경), 접근 이력 점검, 보고서 작성", 24, "계정 관리(등록, 변경) 등"),
    ("SFR-001 접근 통제, SFR-002 이력 관리, 보고", 16, "SFR-001 접근 통제, SFR-002 이력 관리 등"),  # 요구 번호는 빼지 않는다
    ("짧은 글", 10, "짧은 글")])
def test_a_list_is_cut_between_items(text, limit, left):
    assert trimmed_list(text, limit) == left


def test_the_writer_is_told_how_much_each_row_count_holds():
    prompt = sheet_write_prompt([row_of(RESPONSE, requirements=names(9))], BOOK, unit=UNIT, label="1. 구성", overview="", glossary=[],
                                evidence=evidence(), kind=BUSINESS, requirements={name: "요구" for name in names(9)})
    limits = "·".join(map(str, BOOK.row_limits(RESPONSE, TABLE, 9)))
    assert f"9행이면 {limits}자" in prompt.user and "한 쪽" in prompt.user


# ---------------------------------------------------------------- 장표 모양

def test_a_page_without_a_table_holds_a_few_answers():
    assert BOOK.room(LAYERS) == 2 and BOOK.room(SCHEDULE) == 0
    rows, issues = checked(plan([LAYERS], requirements=names(2)), 1, requirement_ids=names(2))
    assert issues == [] and rows[0]["sheet"] == LAYERS and rows[0]["requirements"] == names(2)
    rows, _ = checked(plan([LAYERS], requirements=names(3)), 1, requirement_ids=names(3))
    assert rows[0]["sheet"] == RESPONSE


def test_a_table_next_to_a_table_changes_when_the_answers_still_fit():
    data = plan([RESPONSE, RESPONSE])
    data["slides"][0]["requirements"], data["slides"][1]["requirements"] = names(5), names(4, 6)
    rows, issues = checked(data, 2, requirement_ids=names(9))
    assert sorted(row["sheet"] for row in rows) == [LAYERS, RESPONSE]
    assert sorted(name for row in rows for name in row["requirements"]) == names(9)
    assert all(len(row["requirements"]) <= (8 if row["sheet"] == RESPONSE else 2) for row in rows)
    assert any("이어집니다" in text for text in issues)


def test_tables_stay_when_every_page_is_needed():
    data = plan([RESPONSE, RESPONSE])
    data["slides"][0]["requirements"], data["slides"][1]["requirements"] = names(8), names(7, 9)
    rows, issues = checked(data, 2, requirement_ids=names(15))
    assert [row["sheet"] for row in rows] == [RESPONSE, RESPONSE] and issues == []


def test_a_single_page_after_a_table_changes_when_it_has_few_answers():
    rows, _ = checked(plan([RESPONSE], requirements=names(2)), 1, requirement_ids=names(2), previous_sheets=[RESPONSE])
    assert rows[0]["sheet"] == LAYERS and rows[0]["requirements"] == names(2)
    rows, issues = checked(plan([RESPONSE], requirements=names(3)), 1, requirement_ids=names(3), previous_sheets=[RESPONSE])
    assert rows[0]["sheet"] == RESPONSE and issues == []


# ---------------------------------------------------------------- 예시의 주제

def organisation(sheet):
    unit = {"title": "수행조직 및 업무분장", "purpose": "조직과 역할"}
    return sheet_write_prompt([row_of(sheet)], BOOK, unit=unit, label="1-3. 수행조직 및 업무분장", overview="", glossary=[], evidence=evidence(),
                              kind=BUSINESS).user


def test_examples_of_another_topic_are_not_shown():
    user = organisation(LAYERS)
    assert "모듈 A0" not in user and "특화 방안" not in user and "다른 주제" in user
    assert all(f"{cell.id}:" in user for cell in BOOK.cells(LAYERS))


def test_examples_of_the_same_topic_are_shown():
    assert BOOK.themed(LAYERS, "시스템 계층 구조") and not BOOK.themed(LAYERS, "수행조직 및 업무분장")
    assert "모듈 A0" in BOOK.spec(LAYERS) and "모듈 A0" not in BOOK.spec(LAYERS, plain=True)
    assert '"세부 요구사항"' in BOOK.spec(RESPONSE, plain=True)  # 표의 머리 글은 주제와 상관없이 쓸모가 있다


def test_words_every_item_has_do_not_make_a_theme():
    assert not BOOK.themed(RESPONSE, "교육 훈련 대응 방안")


def test_the_planner_sees_shapes_not_topics():
    user = sheet_plan_prompt({"title": "수행조직", "purpose": ""}, 1, BOOK, label="1. 수행조직", overview="", glossary=[], previous_sheets=[],
                             used_headlines=[], deck_sheets=[RESPONSE] * 5 + [LAYERS]).user
    assert "모듈 A0" not in user and "계층 구조" not in user and f"장표 {LAYERS}: " in user
    assert f"장표 {RESPONSE} 5장" in user and f"장표 {LAYERS} 1장" in user


def test_company_sheets_always_show_their_examples():
    from daon2_user_api.authoring.sheet_catalog import read_book
    from pptx_sheet_fixture import template
    book = read_book(template())
    sheet = book.sheets[book.choices[1]]
    next(cell for cell in sheet.cells if cell.role == "headline").text = "(주)제안사 연혁 및 일반 현황"
    assert book.company(sheet.index) and book.themed(sheet.index, "용역업체 일반현황")  # 이름표(회사명·대표자)가 있어야 칸에 맞는 값을 쓴다


# ---------------------------------------------------------------- 조직 항목

def measured_book():
    """지표 이름표(문제점)가 찍힌 장표가 있는 책."""
    from daon2_user_api.authoring.sheet_catalog import read_book
    from pptx_sheet_fixture import template
    book = read_book(template())
    cell = next(cell for block in book.sheets[LAYERS].blocks for item in block.items for cell in item.cells if cell.role == "text")
    cell.role, cell.text = "fixed", "문제점"
    return book


def test_organisation_items_do_not_use_sheets_labelled_for_measures():
    book = measured_book()
    assert LAYERS not in book.for_topic(["수행조직 및 업무분장"]).choices and LAYERS in book.for_topic(["추진 전략"]).choices
    assert LAYERS in BOOK.for_topic(["수행조직 및 업무분장"]).choices  # 지표 이름표가 없으면 조직도로 쓸 수 있다
    assert LAYERS in book.for_topic(["조직문화 진단 시스템"]).choices


def test_organisation_items_are_told_to_write_about_people():
    assert "누가 무엇을 맡는지" in organisation(LAYERS)
    other = sheet_write_prompt([row_of(LAYERS)], BOOK, unit=UNIT, label="1. 구성", overview="", glossary=[], evidence=evidence(), kind=BUSINESS).user
    assert "누가 무엇을 맡는지" not in other


def test_two_sheets_left_for_a_topic_still_take_turns():
    book = BOOK.for_topic(["수행조직 및 업무분장"])
    assert len(book.choices) == 2
    rows, _ = checked(plan([LAYERS]), 1, book, previous_sheets=[LAYERS])
    assert rows[0]["sheet"] == RESPONSE


def test_a_dash_in_a_box_leaves_the_box_empty():
    data = filled(LAYERS)
    target = BOOK.cells(LAYERS)[8].id
    next(cell for cell in data["slides"][0]["cells"] if cell["id"] == target)["text"] = "-"
    assert target not in check(data, LAYERS).values["cells"]


def test_the_other_filters_stay_when_only_a_measure_sheet_is_left():
    book = measured_book()
    book.choices = [LAYERS, SCHEDULE]
    assert book.for_topic(["추진 전략"]).choices == [LAYERS] == book.for_topic(["수행조직 및 업무분장"]).choices


@pytest.mark.parametrize(("title", "people"), [
    ("수행조직 및 업무분장", True), ("용역업체의 조직 및 인원", True), ("투입인력 계획", True), ("조직구성도", True), ("조직 체계도", True), ("역할 분담", True), ("추진체계 및 역할", True),
    ("조직 및 인사관리 시스템 구축", False), ("인력 현황 관리 시스템", False), ("조직도 관리 기능 개발", False), ("투입 인력 교육", False), ("개발인력 투입계획", True), ("구축 조직 및 업무분장", True), ("서비스 운영 조직", True), ("운영 조직 변화관리", False),
    ("추진 전략", False), ("조직문화 진단", False)])
def test_people_items_are_told_from_systems_about_people(title, people):
    assert about_people(title) is people


def test_answers_spread_over_pages_without_tables():
    data = plan([LAYERS, LAYERS])
    data["slides"][0]["requirements"], data["slides"][1]["requirements"] = names(3), []
    book = replace(BOOK, choices=[LAYERS])
    rows, _ = checked(data, 2, book, requirement_ids=names(3))
    assert sorted(len(row["requirements"]) for row in rows) == [1, 2]


@pytest.mark.parametrize(("new", "old", "broken"), [
    ("문서접근권한을 대", "문서접근권한을 대조해 검증한다", True),
    ("캐시 히트율을 높이", "캐시 히트율을 높이고 대기 시간을 줄인다", True),
    ("운영 리스크를", "운영 리스크를 줄인다", True),
    ("접근 통제와", "접근 통제와 암호화", True),
    ("접근권한 등록·변경 관리", "접근권한 등록·변경을 관리하고 이력을 남긴다", False),
    ("접근권한 검증 등", "접근권한 검증 등을 통해 유출 차단", False),
    ("로그 보관", "로그를 보관한다", False),
    ("감사 결과", "감사 결과를 보고한다", False),
    ("응답 3초 이내 (SFR-001)", "응답 3초 이내로 처리한다 (SFR-001)", False)])
def test_a_text_that_stops_in_the_middle_is_seen(new, old, broken):
    from daon2_user_api.authoring.sheet_story import broken_off
    assert broken_off(new, old) is broken


def test_a_text_that_stops_in_the_middle_is_not_taken():
    from daon2_user_api.authoring.sheet_story import short_texts
    old = {"c1": "문서접근권한을 대조해 검증한다", "c2": "접근권한 등록·변경을 관리하고 이력을 남긴다"}
    assert short_texts({"cells": [{"id": "c1", "text": "문서접근권한을 대"}, {"id": "c2", "text": "접근권한 등록·변경 관리"}]}, old) == {"c2": "접근권한 등록·변경 관리"}


@pytest.mark.parametrize(("text", "left"), [
    ("망분리와 접근 통제 적용\n운영 리스크를\n간결하게 기재하세요.", "망분리와 접근 통제 적용"),
    ("망분리 적용\n간결하게 기재하세요.", "망분리 적용")])
def test_a_guide_is_taken_out_with_the_words_that_lead_to_it(text, left):
    from daon2_user_api.authoring.sheet_story import _without_pending
    assert _without_pending(text, []) == left


def test_a_guide_of_another_box_is_taken_out_whole():
    from daon2_user_api.authoring.sheet_story import _without_guides
    guides = ["데이터 오류 또는 품질 저하\n관련 주요 리스크를\n간결하게 기재하세요."]
    assert _without_guides(guides[0], guides) == ("", guides[0])
    assert _without_guides("망분리 적용\n관련 주요 리스크를\n간결하게 기재하세요.", guides) == ("망분리 적용", "관련 주요 리스크를\n간결하게 기재하세요.")
    assert _without_guides("망분리 적용", guides) == ("망분리 적용", "")


# ---------------------------------------------------------------- 답을 채울 때 있던 내용을 지킨다

def asked_cells(prompts):
    return re.findall(r"- (\S+): \d+자 이하", next(p.user for p in prompts if p.schema_name == "authoring_sheet_answer"))


def test_a_row_that_answers_in_another_column_is_left_alone():
    data = with_rows([["SFR-001", "접근 통제", "역할별 권한 부여와 접근 이력 점검"], ["복구", "장애 대비", "문서 관리 절차 운영"]])
    result, _, prompts = write(data, replies(("SFR-002", 0, "장애 복구 절차 운영")), GIVEN, RESPONSE, True, names(2), requirements=names(2))
    assert len(asked_cells(prompts)) == 1 and rows_of(result)[0][2] == "역할별 권한 부여와 접근 이력 점검"
    assert rows_of(result)[1][2] == "장애 복구 절차 운영 (SFR-002)"


def test_a_box_with_a_numbered_title_is_left_alone():
    from daon2_user_api.authoring.sheet_story import answer_cells
    data = filled(LAYERS)
    places = answer_cells(check(data, LAYERS), BOOK)
    item, big = next((item, cell.id) for block in BOOK.sheets[LAYERS].blocks for item in block.items for cell in item.cells if cell.id in places and len(item.cells) > 1)
    title = next(cell.id for cell in item.cells if cell.id != big and cell.role not in ("number", "fixed"))
    next(cell for cell in data["slides"][0]["cells"] if cell["id"] == title)["text"] = "(SFR-001)"
    assert big not in answer_cells(check(data, LAYERS, evidence(allowed=["SFR-001", "응답 시간 3초 이내. 기간 5개월"])), BOOK)


def test_one_requirement_changes_one_row_only():
    result, _, _ = write(filled(RESPONSE), replies(("SFR-001", 0, "침해 예방 점검"), ("SFR-001", 1, "침해 예방 훈련")), GIVEN, RESPONSE, True, names(1), requirements=names(1))
    assert str(result.values).count("SFR-001") == 1 and "침해 예방 훈련" not in str(result.values)


def test_an_unrelated_text_does_not_get_the_number():
    result, _, _ = write(filled(RESPONSE), replies(("SFR-001", 0, "과정별 교육 운영")), GIVEN, RESPONSE, True, names(1), requirements=names(1))
    assert result.unanswered == 1 and "과정별" not in str(result.values)


def test_a_refused_text_does_not_keep_the_box():
    result, _, _ = write(filled(RESPONSE), replies(("SFR-001", 0, "침해 예방 500건 처리"), ("SFR-002", 0, "장애 복구 절차 운영")), GIVEN, RESPONSE, True, names(2), requirements=names(2))
    assert "장애 복구 절차 운영 (SFR-002)" in str(result.values)


def test_a_good_answer_stays_when_another_is_refused():
    result, _, _ = write(filled(RESPONSE), replies(("SFR-001", 0, "㈜한결 침해 예방 점검"), ("SFR-002", 1, "장애 복구 절차 운영")), GIVEN, RESPONSE, True, names(2), requirements=names(2))
    assert answered(result) == {"SFR-002"} and "한결" not in str(result.values)


def test_a_box_holds_a_few_requirements_only():
    from daon2_user_api.authoring.sheet_story import given_answers
    found = check(filled(RESPONSE))
    from daon2_user_api.authoring.sheet_story import answer_cells
    name = next(iter(answer_cells(found, BOOK)))
    data = {"answers": [{"requirement": need, "id": name, "text": "침해 예방 점검"} for need in names(9)]}
    _, tail, size = given_answers(data, found, BOOK, names(9), {need: "침해 사고 예방" for need in names(9)})[name]
    assert tail == " (SFR-001, SFR-002, SFR-003)" and size >= 10


@pytest.mark.parametrize(("text", "left"), [
    ("AES-256 암호화와 접근 통제", "AES-256 암호화와 접근 통제"), ("백업본 보관(AES-256 암호화) 및 훈련", "백업본 보관(AES-256 암호화) 및 훈련"),
    ("SFR-001: 백업본 격리 보관", "백업본 격리 보관"), ("SFR-001~003 통합 로그 점검", "통합 로그 점검"), ("백업본 보관 (SFR-001, SFR-002)", "백업본 보관"),
    ("백업본 보관 (암호화, SFR-001)", "백업본 보관 (암호화)"), ("예방 점검 (SFR-01)", "예방 점검"), ("SFR-003, 10초 이내 처리", "10초 이내 처리")])
def test_only_requirement_numbers_are_taken_out(text, left):
    from daon2_user_api.authoring.sheet_story import without_ids
    assert without_ids(text, ["SFR-001"]) == left


def company_sheet():
    book = read_book(template("cover", "section", "profile", "layers", "response"))
    return book, next(index for index in book.choices if book.company(index))


def company_answer(book, index, columns, rows):
    return {"slides": [{"slide_no": 1, "cells": [{"id": cell.id, "text": "문서 관리 사업 수행"} for cell in book.cells(index)], "notes": "", "refs": ["S1"],
                        "tables": [{"id": book.sheets[index].tables[0].id, "columns": columns, "rows": rows, "bars": []}]}], "terms": []}


def test_company_values_stay_when_the_sheet_is_checked_again():
    from daon2_user_api.authoring.sheet_story import answer_cells, check_sheets, with_cells
    book, index = company_sheet()
    data = company_answer(book, index, ["회사명", "(값)", "대표자", "(값)"], [["회사명", "한결소프트", "대표자", "홍길동"], ["설립연도", "2001", "사업 분야", "공공 소프트웨어 개발"]])
    given = evidence(allowed=["응답 시간 3초 이내"], own=["회사명: 한결소프트, 대표자 홍길동, 설립연도 2001, 사업 분야 공공 소프트웨어 개발"])
    first = check_sheets(data, [row_of(index)], book, given, kind=BUSINESS)[1]
    table = book.sheets[index].tables[0].id
    assert first.values["tables"][table]["columns"] == ["회사명", "한결소프트", "대표자", "홍길동"]
    again = check_sheets({"slides": [{**with_cells(first, {}), "slide_no": 1}]}, [row_of(index)], book, given, kind=BUSINESS)[1]
    assert again.values == first.values and again.pending == first.pending
    assert answer_cells(first, book) == {}  # 회사 정보 칸은 요구의 답을 쓰는 자리가 아니다


def test_a_very_long_table_is_not_asked_without_end():
    _, calls, _ = write(with_rows([[f"항목 {at}번째", LONG * 3, LONG * 3] for at in range(40)]), {"cells": []})
    assert calls.count("table") <= 6


def test_a_provider_error_while_answering_ends_the_asking():
    _, calls, _ = write(with_rows(long_rows(8)), StudioError("AUTHORING_PROVIDER_FAILED", 502), GIVEN, RESPONSE, True, names(1), requirements=names(1))
    assert calls[-1] == "answer" and calls.count("answer") == 1


def test_the_mark_for_repeated_headings_stays():
    data = filled(RESPONSE)
    head = ["구분", "적용 표준과 세부 요구사항", "대응 방안"]
    data["slides"][0]["tables"][0].update(columns=head, rows=[["가", head[1], "문서 관리 하나"], ["나", "표준 둘", "문서 관리 둘"], ["다", "표준 셋", "문서 관리 셋"]])
    result, _, _ = write(data, replies(("SFR-001", 1, "침해 예방 점검")), GIVEN, RESPONSE, True, names(1), requirements=names(1))
    assert result.unanswered == 0 and "SHEET_SAMPLE" in result.flags


# ---------------------------------------------------------------- 다시 쓴 답이 표를 빠뜨려도 앞 답의 표를 잃지 않는다

class Turns(Llm):
    """장 쓰기에 차례로 다른 답을 준다."""
    def generate(self, context, prompt, cancel_check=None):
        if prompt.schema_name == "authoring_sheet_write":
            turn = sum(p.schema_name == "authoring_sheet_write" for p in self.prompts)
            self.prompts.append(prompt)
            return SimpleNamespace(data=self.data[min(turn, len(self.data) - 1)])
        return super().generate(context, prompt, cancel_check)


def copied_sample():
    """표는 잘 썼지만 한 칸에 예시 글을 옮긴 답."""
    data = with_rows([[name, "침해 예방", "침해 예방 점검 운영"] for name in names(3)])
    cell = next(cell for cell in BOOK.cells(RESPONSE) if cell.role == "text" and cell.text.startswith("설명"))
    next(entry for entry in data["slides"][0]["cells"] if entry["id"] == cell.id)["text"] = cell.text
    assert check(data, given=GIVEN).copied
    return data


def write_turns(*data, **row):
    llm = Turns(list(data), {"cells": []})
    writer = SheetWriter(SimpleNamespace(context=None, cancel_check=lambda: None), llm, BOOK, [], [], 0, 9000, lambda passage: passage, {})
    writer.evidence = lambda *_, **__: GIVEN
    done, _, _ = writer.write({"units": [], "outline": [], "requirements": []}, {**UNIT, "key": "u"}, [row_of(RESPONSE, **row)], label="1. 구성", overview="", glossary=[],
                              gather=lambda _: [])
    return done[1]


@pytest.mark.parametrize("rows", [None, [], [["가", "침해 예방", "문서 관리 하나"], ["나", "복구", "문서 관리 둘"]]])
def test_the_table_of_the_first_answer_stays_when_the_rewrite_loses_it(rows):
    second = filled(RESPONSE)
    second["slides"][0]["tables"] = [] if rows is None else [{**second["slides"][0]["tables"][0], "rows": rows}]
    result = write_turns(copied_sample(), second, requirements=names(3))
    assert [row[0] for row in rows_of(result)] == names(3) and not result.copied and result.unanswered == 0


def test_a_better_table_in_the_rewrite_is_taken():
    result = write_turns(copied_sample(), with_rows([[name, "침해 예방", "복구 훈련과 점검 운영"] for name in names(3)]), requirements=names(3))
    assert rows_of(result)[0][2] == "복구 훈련과 점검 운영"


def test_an_empty_table_is_written_again_even_without_requirements():
    first = filled(RESPONSE)
    first["slides"][0]["tables"] = []
    result = write_turns(first, first, filled(RESPONSE))
    assert rows_of(result)


# ---------------------------------------------------------------- 모델이 글 대신 쓴 말·기호

def cell_text(text, role="text"):
    """장표의 한 칸에 text를 쓴 결과."""
    data = filled(RESPONSE)
    cell = next(cell for cell in BOOK.cells(RESPONSE) if cell.role == role and (role != "text" or cell.text.startswith("설명")))
    next(entry for entry in data["slides"][0]["cells"] if entry["id"] == cell.id)["text"] = text
    return check(data).values["cells"].get(cell.id, "")


@pytest.mark.parametrize("text", ["요약 유지", "기존 내용 유지", "원문 그대로 유지함", "• 문구 유지."])
def test_an_answer_to_the_instruction_is_not_a_text(text):
    assert cell_text(text) == ""


@pytest.mark.parametrize("text", ["기존 시스템 유지", "데이터 일관성 유지", "기존 인력 유지 및 보강"])
def test_a_text_about_keeping_something_stays(text):
    assert cell_text(text) == text


def test_a_shorter_text_that_only_says_keep_is_refused():
    assert short_texts({"cells": [{"id": "a", "text": "요약 유지"}]}, {"a": "전처리 인덱스 품질 기준을 수립하고 정기 점검"}) == {}


@pytest.mark.parametrize("raw, shown", [("검색 손실 가능$\\n등급 미분류 시 $권한 노출", "검색 손실 가능\n등급 미분류 시 권한 노출"),
                                        ("월 $500 이하 $ 기준", "월 $500 이하 $ 기준"),
                                        ("경로 D:\\data\\new 사용", "경로 D:\\data\\new 사용")])
def test_a_written_line_break_mark_is_a_line_break(raw, shown):
    assert cell_text(raw) == shown


def test_the_name_of_the_place_is_not_part_of_the_heading():
    assert cell_text("구역 제목: 이관 자료 관리", role="heading") == "이관 자료 관리"


@pytest.mark.parametrize("written, shown", [("제공사 대응 방안", "제안사 대응 방안"), ("제시사 대응 방안", "제안사 대응 방안"), ("자료 제공사 대응", "자료 제공사 대응")])
def test_a_misspelt_proposer_in_the_table_head_is_put_right(written, shown):
    data = filled(RESPONSE)
    data["slides"][0]["tables"][0]["columns"] = ["구분", "세부 요구", written]
    assert next(iter(check(data).values["tables"].values()))["columns"][2] == shown
