"""새로 쓴 제안서 점검에서 나온 문제: 요구를 답할 표가 없는 장표, 중간에서 끊긴 문장, 남은 옛 회사 이름."""
from __future__ import annotations

from types import SimpleNamespace

import pytest

from daon2_user_api.authoring.sheet_evidence import old_companies, unknown_numbers
from daon2_user_api.authoring.sheet_story import LONG_FLAG, PENDING_FLAG, smaller_sheet, without_companies
from daon2_user_api.authoring.sheet_writer import SheetWriter
from test_sheet_story import BOOK, LAYERS, RESPONSE, SCHEDULE, UNIT, check, checked, evidence, filled, plan, row_of


def names(count, start=1):
    return [f"SFR-{n:03d}" for n in range(start, start + count)]


# ---------------------------------------------------------------- 요구를 답하는 장표

def test_a_page_with_requirements_gets_a_table():
    rows, issues = checked(plan([LAYERS], requirements=names(3)), 1, requirement_ids=names(3))
    assert rows[0]["sheet"] == RESPONSE and rows[0]["type"] == "table" and rows[0]["requirements"] == names(3)
    assert any("표" in text for text in issues)


def test_a_table_may_follow_a_table_when_there_are_requirements_to_answer():
    rows, issues = checked(plan([RESPONSE], requirements=names(3)), 1, requirement_ids=names(3), previous_sheets=[RESPONSE])
    assert rows[0]["sheet"] == RESPONSE and issues == []
    assert checked(plan([RESPONSE]), 1, previous_sheets=[RESPONSE])[0][0]["sheet"] != RESPONSE


def test_pages_left_over_stay_free_and_carry_no_requirements():
    data = plan([LAYERS, RESPONSE, LAYERS, RESPONSE])
    for at, slide in enumerate(data["slides"]):
        slide["requirements"] = names(3, at * 3 + 1)
    rows, issues = checked(data, 4, requirement_ids=names(12))
    assert issues == [] and [row["sheet"] for row in rows] == [LAYERS, RESPONSE, LAYERS, RESPONSE]
    assert not rows[0]["requirements"] and not rows[2]["requirements"]
    assert sorted(name for row in rows for name in row["requirements"]) == names(12)
    assert [len(row["requirements"]) for row in rows if row["requirements"]] == [6, 6]


def test_many_requirements_take_more_tables():
    data = plan([LAYERS, RESPONSE, LAYERS, RESPONSE])
    for at, slide in enumerate(data["slides"]):
        slide["requirements"] = names(6, at * 6 + 1)
    rows, _ = checked(data, 4, requirement_ids=names(24))
    assert [row["sheet"] == RESPONSE for row in rows].count(True) == 3
    assert all((row["sheet"] == RESPONSE) == bool(row["requirements"]) for row in rows)


def test_one_table_does_not_take_everything():
    for sheets in ([RESPONSE, LAYERS], [RESPONSE, RESPONSE, LAYERS]):
        data = plan(sheets)
        data["slides"][0]["requirements"] = names(16)
        rows, _ = checked(data, len(sheets), requirement_ids=names(16))
        assert [len(row["requirements"]) for row in rows if row["sheet"] == RESPONSE] == [8, 8]
        assert sorted(name for row in rows for name in row["requirements"]) == names(16)


def test_schedules_do_not_take_requirements_of_other_pages():
    data = plan([LAYERS, SCHEDULE])
    data["slides"][0]["requirements"] = names(6)
    rows, _ = checked(data, 2, requirement_ids=names(6))
    assert [(row["sheet"], len(row["requirements"])) for row in rows] == [(RESPONSE, 6), (SCHEDULE, 0)]
    data["slides"] = data["slides"][1:]
    data["slides"][0]["requirements"] = names(2)
    rows, _ = checked(data, 1, requirement_ids=names(2))
    assert rows[0]["sheet"] == SCHEDULE and rows[0]["requirements"] == names(2)  # 일정에 관한 요구는 일정표가 맡는다


def test_numbers_made_by_the_server_do_not_need_a_table():
    rows, issues = checked(plan([LAYERS], requirements=["REQ-001"]), 1, requirement_ids=["REQ-001"])
    assert rows[0]["sheet"] == LAYERS and issues == []


def test_an_empty_table_with_requirements_does_not_move_to_a_diagram():
    result = check({"slides": [{"slide_no": 1, "cells": [], "tables": [], "notes": "", "refs": []}]}, RESPONSE)
    moved = smaller_sheet(BOOK, result, answers=True)
    assert moved is None or BOOK.sheets[moved].tables


def test_a_word_after_a_requirement_number_is_not_a_unit():
    assert unknown_numbers("SFR-001 점검\nSFR-12 점검\nSFR-0013 건별 확인", []) == []
    assert unknown_numbers("SFR-001~003 점검, SFR-001·002 점검, SFR-001-02 점검", []) == []
    assert unknown_numbers("TPS-100건", []) and unknown_numbers("AI-95%", [])
    assert unknown_numbers("SFR-001 95 점", []) == ["95 점"] and unknown_numbers("만족도 90점", []) == ["90점"]


# ---------------------------------------------------------------- 끊긴 문장

@pytest.mark.parametrize(("text", "kept"), [
    ("수집 전 구간을\n점검", "수집 전 구간을 점검"), ("색인 구성 및\n검색", "색인 구성 및 검색"), ("연계를 통해\n중단을\n줄임", "연계를 통해 중단을 줄임"),
    ("점검 결과\n개선 계획", "점검 결과\n개선 계획"), ("착수 보고\n중간 회의", "착수 보고\n중간 회의"), ("대외 연계\nOpen API", "대외 연계\nOpen API"),
    ("스마트 마을\n안전 마을", "스마트 마을\n안전 마을"), ("올해 가을\n내년 봄", "올해 가을\n내년 봄")])
def test_a_sentence_broken_over_lines_is_one_line(text, kept):
    data = filled(RESPONSE)
    target = next(cell for cell in BOOK.cells(RESPONSE) if cell.role == "text" or cell.role not in ("heading", "key_message"))
    next(cell for cell in data["slides"][0]["cells"] if cell["id"] == target.id)["text"] = text
    assert check(data).values["cells"][target.id] == kept


class Llm:
    """쓰기는 정해 준 답, 줄이기는 answer(칸 번호, 원래 글)."""

    def __init__(self, data, answer):
        self.data, self.answer, self.prompts = data, answer, []

    def generate(self, context, prompt, cancel_check=None):
        self.prompts.append(prompt)
        if prompt.schema_name == "authoring_sheet_write":
            return SimpleNamespace(data=self.data)
        return SimpleNamespace(data={"cells": [{"id": cell, "text": text} for cell, text in self.answer.items()]})


def write(data, answer, given, **row):
    llm = Llm(data, answer)
    writer = SheetWriter(SimpleNamespace(context=None, cancel_check=lambda: None), llm, BOOK, [], [], 0, 9000, lambda passage: passage, {})
    writer.evidence = lambda *_, **__: given
    done, _, _ = writer.write({"units": [], "outline": []}, {**UNIT, "key": "u"}, [row_of(RESPONSE, **row)], label="1. 구성", overview="", glossary=[],
                              gather=lambda _: [])
    return done[1], [prompt.schema_name for prompt in llm.prompts]


LAST = BOOK.cells(RESPONSE)[-1].id
SENTENCE = "전 구간의 접근 이력을 빠짐없이 기록하고 담당자가 매일 확인하여 이상 징후를 바로 조치하는 체계 " * 6


def with_last(text):
    data = filled(RESPONSE)
    next(cell for cell in data["slides"][0]["cells"] if cell["id"] == LAST)["text"] = text
    return data


def test_text_that_still_does_not_fit_is_shortened_cell_by_cell():
    result, asked = write(with_last(SENTENCE), {LAST: "접근 이력 상시 점검"}, evidence())
    assert result.values["cells"][LAST] == "접근 이력 상시 점검" and not result.long and LONG_FLAG not in result.flags
    assert asked.count("authoring_sheet_tighten") == 1


def test_a_shortened_text_must_keep_the_requirement_numbers():
    given = evidence(allowed=["SFR-001", "응답 3초"])
    result, _ = write(with_last(SENTENCE + "(SFR-001)"), {LAST: "접근 이력 상시 점검"}, given)
    assert "SFR-001" in result.values["cells"][LAST]


@pytest.mark.parametrize("answer", ["가용성 99.9% 달성, 처리 500건", "[확인 필요] 접근 이력", {"a": 1}, ""])
def test_a_bad_shortened_text_is_not_taken(answer):
    result, _ = write(with_last(SENTENCE), {LAST: answer}, evidence())
    assert result.values["cells"][LAST].startswith("전 구간의 접근 이력") and not result.wrong


def test_values_to_confirm_stay_after_shortening():
    result, _ = write(with_last("[확인 필요] 점검 주기\n" + SENTENCE), {LAST: "접근 이력 상시 점검"}, evidence())
    assert result.values["cells"][LAST] == "접근 이력 상시 점검"
    assert PENDING_FLAG in result.flags and "점검 주기" in result.slide["notes"]


def test_text_that_fits_is_not_asked_again():
    assert write(filled(RESPONSE), {}, evidence())[1] == ["authoring_sheet_write"]


# ---------------------------------------------------------------- 옛 회사 이름

OLD = ["일반현황 및 주요연혁(다온이노)", "한결소프트(주)", "㈜새빛정보"]


@pytest.mark.parametrize(("text", "kept"), [
    ("다온이노는 전담 조직을 둔다", "제안사는 전담 조직을 둔다"), ("다온이노 주관, 한결소프트·새빛정보 참여", "제안사 주관, 제안사 참여"),
    ("㈜새빛정보와 협력", "제안사와 협력"), ("다온이노베이션센터 운영", "다온이노베이션센터 운영"), ("한결소프트과 함께", "제안사와 함께"),
    ("다온이노에서는 매일 점검", "제안사에서는 매일 점검"), ("다온이노만의 강점", "제안사만의 강점"), ("한결소프트으로는 부족", "제안사로는 부족"), ("다온이노측 담당", "제안사측 담당")])
def test_company_names_become_the_proposer(text, kept):
    assert without_companies(text, dict.fromkeys(["다온이노", "한결소프트", "새빛정보"], "제안사")) == kept


def test_a_name_the_model_leaves_is_taken_out_and_marked():
    result, _ = write(with_last("다온이노 전담 조직"), {}, evidence(old=OLD))
    assert "다온이노" not in str(result.values) + str(result.slide) and result.values["cells"][LAST] == "제안사 전담 조직"
    assert PENDING_FLAG in result.flags and "회사 이름" in result.slide["notes"]


def test_a_name_in_the_request_stays():
    result, _ = write(with_last("다온이노 전담 조직"), {}, evidence(old=OLD, request=["다온이노"]))
    assert result.values["cells"][LAST] == "다온이노 전담 조직"


def test_names_in_table_cells_are_taken_out_too():
    data = filled(RESPONSE)
    data["slides"][0]["tables"][0]["rows"][0] = ["수행", "조직", "다온이노가 전담 조직과 절차를 두어 운영"]
    result, _ = write(data, {}, evidence(old=OLD))
    assert "다온이노" not in str(result.values) and "제안사가 전담 조직" in str(result.values)


@pytest.mark.parametrize(("old", "text"), [
    ("㈜데이터 스트림즈", "데이터 수집 체계 구축"), ("일반현황(조직도)", "조직도 기준 보고 체계"), ("회사 연혁(주요실적)", "주요실적 관리"),
    ("운영팀(주)/개발팀(부)", "운영팀이 매일 점검")])
def test_ordinary_words_never_become_the_proposer(old, text):
    result, _ = write(with_last(text), {}, evidence(old=[old]))
    assert result.values["cells"][LAST] == text


def test_words_in_brackets_are_not_companies():
    assert old_companies("조직도 주요실적 운영팀", ["일반현황(조직도)", "회사 연혁(주요실적)", "운영팀(주)/개발팀(부)"], []) == []


def test_one_name_that_stays_does_not_keep_the_others():
    data = with_last("다온이노 전담 조직")
    data["slides"][0]["tables"][0]["rows"][0] = ["센터", "다온이노베이션센터 운영 절차 수립", "대응"]
    data["slides"][0]["notes"] = "다온이노 실적을 설명합니다"
    result, _ = write(data, {}, evidence(old=OLD))
    assert result.values["cells"][LAST] == "제안사 전담 조직" and "제안사 실적을" in result.slide["notes"]
    assert PENDING_FLAG in result.flags and "회사 이름" in result.slide["notes"]


def test_a_company_nobody_mentioned_is_not_called_the_proposer():
    result, _ = write(with_last("㈜한결은 화면 개발"), {}, evidence())
    assert result.values["cells"][LAST] == "전문 업체는 화면 개발" and PENDING_FLAG in result.flags


def test_terms_from_a_sheet_carry_only_numbers_of_this_project():
    """용어집은 다음 장표로 넘어가므로 근거에 없는 숫자와 옛 제안서에만 있는 숫자는 넣지 않는다."""
    rows = [{"term": "처리 시간", "value": "2시간"}, {"term": "옛 사업 규모", "value": "35억"}, {"term": "기간", "value": "5개월"}, {"term": "관제", "value": "상시"}]
    writer = SheetWriter(SimpleNamespace(context=None, cancel_check=lambda: None), Llm({**filled(RESPONSE), "terms": rows}, {}), BOOK, [], [], 0, 9000,
                         lambda passage: passage, {})
    writer.evidence = lambda *_, **__: evidence(past=[("P1", "사업 규모 35억")])
    _, terms, _ = writer.write({"units": [], "outline": []}, {**UNIT, "key": "u"}, [row_of(RESPONSE)], label="1. 구성", overview="", glossary=[],
                               gather=lambda _: [])
    assert {row["term"] for row in terms} == {"기간", "관제"}
