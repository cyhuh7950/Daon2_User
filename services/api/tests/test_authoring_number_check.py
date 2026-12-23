"""장표 본문·표·대본·헤드라인에 모델이 직접 지어낸 숫자: 근거와 대조해 다시 쓰고, 남으면 숫자만 가린다."""
from __future__ import annotations

import json
import time

import pytest

from daon2_user_api.authoring.number_check import NUMBERS_FLAG, NumberCheck, ground_numbers, ground_table, mask_plan
from test_authoring_storyline import SlideLlm, ppt_session, run

SOURCE = ["2026년 3월 1일 착수, 사업비 1,500,000,000원, 이용자 10,000명, 가용성 99.9% 이상, 24 시간 관제, 3~5건, 창고 2곳. "
          "기간 5개월. 민원 112건", "respond within 3 hours; finish by 2026-12-31"]


@pytest.mark.parametrize("text", [
    "사업비 15억원", "15억 원 규모", "1만명 이용", "이용자 1만 명", "2026. 3. 1. 착수", "3월 1일 착수", "2026년 사업", "가용성 99.9퍼센트", "24시간 관제",
    "3시간 안에 답변", "2026년 12월 31일까지", "3~5건", "창고 2곳", "5개월간",
    # 구성·순서를 세는 숫자와 번호는 사실 주장이 아니다
    "3단계로 진행", "4대 전략", "2가지 방향", "1순위 과제", "1차 검토", "2주차 점검", "1일차 교육", "2분기 점검", "3분의 1", "SFR-001 원칙", "제3장", "Ⅱ-1", "1. 원칙",
    "2원화 구조", "3회차", "ISO 27001 인증"])
def test_grounded_numbers_and_structure_counts_are_left_alone(text):
    check = NumberCheck(SOURCE)
    assert check.invented(text) == [] and check.masked(text) == text


@pytest.mark.parametrize("text, found, masked", [
    ("반복 작업 비중 40%를 줄임", ["40%"], "반복 작업 비중 ○○%를 줄임"),
    ("2시간 걸리던 병목 3곳", ["2시간", "3곳"], "○○시간 걸리던 병목 ○○곳"),
    ("민원 12건", ["12건"], "민원 ○○건"),  # 근거의 112건은 12건의 근거가 아니다
    ("약15억5천만원", ["15억5천만원"], "약○○원"), ("이용자 10만명", ["10만명"], "이용자 ○○명"),
    ("2026년 4월 1일 착수", ["2026년 4월 1일"], "○○년 ○○월 ○○일 착수"), ("2027년 완료", ["2027년"], "○○년 완료"),
    ("12.5% 절감, 99.9% 유지", ["12.5%"], "○○% 절감, 99.9% 유지")])
def test_invented_numbers_are_found_and_only_the_number_is_masked(text, found, masked):
    check = NumberCheck(SOURCE)
    assert check.invented(text) == found and check.masked(text) == masked
    assert check.invented(masked) == []


@pytest.mark.parametrize("source, text", [
    ("구축 12개월", "1년 안에 구축"), ("처리 90분", "1.5시간"), ("'26년 완료", "2026년 완료"), ("2026.1.5 ~ 12.31", "12월 31일까지"), ("2025~2027년", "2025년과 2027년"),
    ("| 지사 | 12 |", "지사 12곳"), ("| 사업비(천원) | 1,500,000 |", "15억원"), ("serve 112 branches", "112곳"), ("three weeks", "3주간"), ("창고 두 곳", "창고 2곳"),
    ("3억~5억원", "3~5억원"), ("９９％ 유지", "99% 유지"), ("1만 5천명", "15,000명"), ("", "1인당 배정, 3 회의 결과, 10 초과, 2 백업, 제2조, 4대 전략, 5만 가지")])
def test_the_same_value_written_differently_is_grounded(source, text):
    assert NumberCheck([source]).invented(text) == []


@pytest.mark.parametrize("source, text", [
    ("10만원", "10만명"), ("3단계", "3개월"), ("3. 검토\n4. 완료", "3곳"), ("2026년 3월 1일, 2025년 4월 2일", "2026년 4월 2일"), ("30일", "1개월"), ("10시간", "10분"), ("50명", "5명")])
def test_a_near_miss_is_not_grounded(source, text):
    assert NumberCheck([source]).invented(text) == [text]


@pytest.mark.parametrize("source, text", [
    ("서버 20대 도입", "서버 20대, 스토리지"), ("| 서버 | 20대 |", "서버 20대를"), ("사업비 15억", "15억원"), ("| 사업비(원) | 1,500,000,000 |", "15억원"),
    ("(단위: 원) |a|5000|", "5,000원"), ("금액(백만원, VAT 포함) | 1,500 |", "15억원"), ("2026-03 착수", "2026년 3월"), ("24x365 운영", "24시간 365일"),
    ("2026년 3월 ~ 5월", "2026년 5월"), ("'26.3.1 착수", "2026년 3월 1일"), ("1주일", "7일"), ("5개 지사", "지사 5곳"), ("30여 명", "30여명"), ("₩5,000", "5,000원"),
    ("", "제3회 회의, 제 2회 총회"), ("", "Office 365 users"), ("", "5점 척도와 100점 만점"), ("", "2인 1조로"), ("", "1 주간보고"), ("", "3개 영역, 5개 과제, 2 주로 쓰는")])
def test_grounded_or_conventional_numbers_found_in_review_are_kept(source, text):
    assert NumberCheck([source]).masked(text) == text


@pytest.mark.parametrize("text, masked", [
    ("사업비 15억 투입", "사업비 ○○ 투입"), ("500달러", "○○달러"), ("₩5,000", "₩○○"), ("30여명", "○○여명"), ("200개 기관", "○○개 기관"), ("전국 17개 지사", "전국 ○○개 지사"),
    ("40프로 절감", "○○프로 절감"), ("2주로 단축", "○○주로 단축"), ("5,000TPS", "○○TPS"), ("300ms", "○○ms"), ("3월 착수", "○○월 착수"), ("2025~2028 추진", "○○~○○ 추진"),
    ("서버 20대 도입", "서버 ○○대 도입")])
def test_invented_forms_found_in_review_are_masked(text, masked):
    assert NumberCheck([""]).masked(text) == masked


def test_row_numbers_of_a_table_do_not_ground_a_claim():
    assert NumberCheck(["| 40 | 요구 |\n| 5 | 검색 |"]).invented("5명이 40% 절감") == ["5명", "40%"]


@pytest.mark.parametrize("piece", ["111,", "1만 ", "12 ", "1억2천", "2026.1.", "1", "| 1 "])
def test_long_runs_of_numbers_do_not_hang(piece):
    text = piece * 8000
    start = time.perf_counter()
    NumberCheck([text]).masked(text)
    assert time.perf_counter() - start < 5


def test_a_rewrite_with_another_shape_is_refused():
    kpi = {"visual": "kpi", "items": [{"title": t, "text": "설명", "value": v} for t, v in (("a", "99.9%"), ("b", "2곳"))]}
    for other in ({"items": kpi["items"][:1]}, {"visual": "cards"}, {"table": {"columns": ["a"], "rows": [["b"]]}}):
        slides, flags = {1: slide("", **kpi, notes="2시간 설명")}, {1: []}
        ground_numbers(slides, flags, [{"slide_no": 1}], NumberCheck(SOURCE), lambda *_: ({1: slide("", **{**kpi, **other}, notes="설명")}, {1: []}))
        assert [item["value"] for item in slides[1]["items"]] == ["99.9%", "2곳"] and slides[1]["visual"] == "kpi" and slides[1]["notes"] == "○○시간 설명"


def test_chart_labels_are_checked():
    chart = {"kind": "bar", "categories": ["2시간 걸림", "나"], "series": [{"name": "70% 향상", "values": [1, 2]}]}
    slides, flags = {1: slide("본문", chart=chart)}, {1: []}
    ground_numbers(slides, flags, [{"slide_no": 1}], NumberCheck(SOURCE), lambda *_: None)
    assert slides[1]["chart"] == {**chart, "categories": ["○○시간 걸림", "나"], "series": [{"name": "○○% 향상", "values": [1, 2]}]} and flags[1] == [NUMBERS_FLAG]


def slide(text, **more):
    return {"visual": "cards", "headline": "결론", "items": [{"title": "비중", "text": text, "value": None}], "table": None, "chart": None, "notes": "대본",
            "refs": ["S1"], **more}


def test_a_rewrite_is_used_only_when_it_has_fewer_invented_numbers_and_a_body():
    rows = [{"slide_no": n} for n in (1, 2, 3, 4)]
    slides = {1: slide("40% 절감"), 2: slide("50% 절감"), 3: slide("60% 절감"), 4: slide("99.9% 유지")}
    flags = {n: [] for n in slides}
    asked = []

    def again(leaked, issues):
        asked.append(([row["slide_no"] for row in leaked], issues))
        return {1: slide("크게 절감"), 2: slide("", items=[]), 3: slide("70% 절감", notes="80% 설명")}, {1: ["A"], 2: [], 3: []}
    ground_numbers(slides, flags, rows, NumberCheck(SOURCE), again)
    assert asked[0][0] == [1, 2, 3] and "40%" in asked[0][1][0] and len(asked) == 1
    assert [slides[n]["items"][0]["text"] for n in slides] == ["크게 절감", "○○% 절감", "○○% 절감", "99.9% 유지"]
    assert flags == {1: ["A"], 2: [NUMBERS_FLAG], 3: [NUMBERS_FLAG], 4: []}


def test_every_visible_place_is_checked_and_a_failed_rewrite_still_masks():
    found = {1: slide("본문", headline="30% 절감", notes="2시간 설명", table={"columns": ["항목", "7건"], "rows": [["비용", "9원"]]},
                      items=[{"title": "40%", "text": "50%", "value": "60%"}])}
    flags = {1: []}
    ground_numbers(found, flags, [{"slide_no": 1}], NumberCheck(SOURCE), lambda *_: None)
    assert not any(n in json.dumps(found, ensure_ascii=False) for n in ("30%", "2시간", "7건", "9원", "40%", "50%", "60%"))
    assert flags == {1: [NUMBERS_FLAG]}


def test_the_plan_loses_invented_numbers_without_leaving_a_mark_the_body_could_copy():
    rows = [{"headline": "창고 2곳을 40% 줄입니다", "purpose": "비중 40% 설명", "needs": "병목 3곳, 창고 2곳", "flags": ["A"]},
            {"headline": "창고 2곳", "purpose": "", "needs": "작업 2시간을 1시간으로 단축", "flags": []}]
    mask_plan(rows, NumberCheck(SOURCE))
    for row in rows:
        row.pop("headline_source", None)  # 근거가 추가되면 되돌릴 원문
    assert rows == [{"headline": "창고 2곳을 ○○% 줄입니다", "purpose": "비중 설명", "needs": "병목, 창고 2곳", "flags": ["A", NUMBERS_FLAG]},
                    {"headline": "창고 2곳", "purpose": "", "needs": "작업 단축", "flags": []}]


def test_a_blank_mark_the_model_wrote_itself_is_reported():
    slides, flags = {1: slide("병목 ○○곳"), 2: slide("본문")}, {1: [], 2: []}
    ground_numbers(slides, flags, [{"slide_no": 1}, {"slide_no": 2}], NumberCheck(SOURCE), lambda *_: pytest.fail("다시 묻지 않는다"))
    assert flags == {1: [NUMBERS_FLAG], 2: []}


class InventingLlm(SlideLlm):
    def __init__(self, stubborn):
        super().__init__()
        self.stubborn = stubborn

    def generate(self, context, prompt, cancel_check=None):
        found = super().generate(context, prompt, cancel_check)
        if prompt.schema_name == "authoring_storyline":
            found.data["slides"][0].update({"headline": "업무 시간을 35% 줄입니다", "needs": "절감률 35%"})
        if prompt.schema_name == "authoring_slide_write" and (self.stubborn or "근거에 없는 숫자" not in prompt.user):
            for row in found.data["slides"]:
                row["items"][0]["text"] = "보안 대책 40%"
                row["notes"] = "24시간 관제로 2시간을 줄입니다."
        return found


@pytest.mark.parametrize("stubborn", [False, True])
def test_the_saved_deck_has_no_invented_numbers_and_keeps_its_shape(stubborn):
    def deck(llm):
        session = ppt_session()
        session["request_text"] = "24시간 관제 제안"
        return run(session, llm)
    clean = deck(SlideLlm()).session["units"]
    llm = InventingLlm(stubborn)
    units = deck(llm).session["units"]
    rows = [row for unit in units for row in unit["slides"]]
    saved = json.dumps([[row["headline"], row["slide"]] for row in rows], ensure_ascii=False)
    assert not any(n in saved for n in ("35%", "40%", "2시간을"))
    assert ("○○% " in saved or "○○%" in saved) and ("24시간" in saved) is stubborn
    assert [[(row["slide_no"], row["type"], len(row["slide"]["items"])) for row in unit["slides"]] for unit in units] \
        == [[(row["slide_no"], row["type"], len(row["slide"]["items"])) for row in unit["slides"]] for unit in clean]
    assert all((NUMBERS_FLAG in row["flags"]) is (stubborn or row["slide_no"] == 1) for row in rows)
    assert all(row["headline"] == row["slide"]["headline"] for row in rows)
    writes = [p for p in llm.prompts if p.schema_name == "authoring_slide_write"]
    assert "절감률 35%" not in "".join(p.user for p in writes)


@pytest.mark.parametrize("value, shown", [("1,200건", "1,200건"), ("1,200.5건", "○○건"), ("9,900건", "○○건")])
def test_a_number_with_a_comma_is_read_whole_under_a_column_with_another_unit(value, shown):
    """열 이름의 「(월)」을 「1,200건」의 앞 숫자에만 붙여 「1월」로 읽으면 맞는 값이 「○○,200건」이 된다."""
    check = NumberCheck(["월 평균 검색 요청은 1,200건, 내보내기 요청은 800건이다."])
    table = {"columns": ["단계", "검색 요청(월)", "내보내기 요청(월)"], "rows": [["사전검토", value, "800건"]]}
    assert ground_table(table, check)["rows"] == [["사전검토", shown, "800건"]]


@pytest.mark.parametrize("text, invented", [
    ("3억6천", []), ("3억 6천", []), ("3억 6,000", []), ("3억 6000 규모", []), ("총 3억 6천으로 추진", []), ("3억6천만원", []), ("3.6억", []),
    ("3억", ["3억"]), ("3억 7천", ["3억 7천"]), ("3억6백", ["3억6백"]), ("4억 6,000", ["4억 6,000"]), ("3억 6천 건", ["3억 6천 건"])])
def test_an_amount_written_short_is_read_as_ten_thousands(text, invented):
    """「3억 6,000만원」을 줄여 쓴 「3억6천」은 앞의 「3억」만 떼어 읽지 않는다. 다른 금액은 통째로 가린다."""
    check = NumberCheck(["사업비는 3억 6,000만원이다."])
    assert check.invented(text) == invented
    assert check.masked(text) == (text if not invented else "○○ 건" if "건" in text else "○○")


def test_a_short_amount_in_the_sources_supports_the_full_one():
    check = NumberCheck(["사업비는 3억 6천으로 한다."])
    assert check.invented("사업비 3억 6,000만원") == [] and check.invented("사업비 3억원") == ["3억원"]
