"""사업 개요에서 온 장표: 작성 지시가 근거 번호를 붙이지 말라고 하므로, 번호가 없어도 숫자가 모두 개요에 있으면 수치 일치로 표시한다(근거 확인은 아니다)."""
import pytest
from daon2_user_api.authoring.storyline import NUMBERS_ONLY_FLAG, OVERVIEW_BASIS, mark_numbers_only, validate_written
from test_authoring_storyline import SlideLlm, item, ppt_session, row, run

OVERVIEW = ("사업명: 정하지 않음\n- purpose: 사업 기간은 2027년 3월 1일부터 2027년 8월 31일까지이고 사업비는 3억 6,000만원이다. "
            "월 평균 검색 요청은 1,200건이다. 내보내기 처리 시간을 40분에서 10분으로 줄인다. 투입 인력은 6명이 6개월 상주하며 선금은 30%이다.")


def marked(items, headline="사업비와 인력을 정리합니다", refs=(), flags=("NO_EVIDENCE",), table=None):
    slide = {"visual": "cards", "headline": headline, "items": items, "table": table, "chart": None, "notes": "", "refs": list(refs), "continued": False}
    slides, marks = {1: slide}, {1: list(flags)}
    mark_numbers_only(slides, marks, OVERVIEW)
    return slides[1].get("basis"), marks[1]


@pytest.mark.parametrize("text", ["6명이 6개월 상주합니다", "처리 시간을 40분에서 10분으로 줄입니다", "2027.03.01~2027.08.31 동안 수행합니다", "총 사업비 3억 6,000만원, 선금 30%"])
def test_numbers_from_the_overview_are_marked_as_matching(text):
    assert marked([item("요약", text)]) == (OVERVIEW_BASIS, [NUMBERS_ONLY_FLAG])


def test_a_table_from_the_overview_is_marked_too():
    assert marked([], table={"columns": ["구분", "값"], "rows": [["인력", "6명"], ["선금", "30%"]]}) == (OVERVIEW_BASIS, [NUMBERS_ONLY_FLAG])


@pytest.mark.parametrize("items,headline", [
    ([item("검색 개선", "검색 결과 필터를 늘립니다")], "검색을 개선합니다"),  # 숫자가 없으면 개요에서 왔는지 알 수 없다
    ([item("1단계", "현황을 분석합니다")], "단계별로 진행합니다"),  # 차례를 매긴 번호는 개요의 숫자가 아니다
    ([item("인력", "6명 중 2명이 검색을 맡습니다")], "인력을 나눕니다"),  # 하나라도 개요에 없으면 남긴다
    ([item("인력", "6명이 상주합니다")], "검색 요청 5,000건을 처리합니다"),
    ([item("인력", "6명이 ○○개월 상주합니다")], "인력을 정리합니다"),  # 가린 값이 있다
    ([item("선금", "30명이 참여합니다")], "참여 인원입니다"),  # 수는 같아도 단위가 다르다
    ([item("서버", "6명이 서버 X-900을 맡습니다")], "인력을 정리합니다")])
def test_anything_else_keeps_the_mark(items, headline):
    assert marked(items, headline) == (None, ["NO_EVIDENCE"])


def test_a_slide_that_cites_a_source_is_left_alone():
    assert marked([item("인력", "6명이 상주합니다")], refs=["S1"], flags=[]) == (None, [])


def test_other_marks_stay():
    assert marked([item("인력", "6명이 상주합니다")], flags=("UNKNOWN_REF", "NO_EVIDENCE", "slide_cut")) == (OVERVIEW_BASIS, ["UNKNOWN_REF", NUMBERS_ONLY_FLAG, "slide_cut"])


def test_the_model_cannot_claim_the_overview_itself():
    data = {"slides": [{"slide_no": 1, "refs": [], "basis": OVERVIEW_BASIS, "items": [item("검색", "필터를 늘립니다")] * 2, "table": None, "chart": None, "notes": ""}]}
    slides, flags, _ = validate_written(data, [row(1, "검색을 개선합니다")], {"S1": "근거"}, set(), OVERVIEW)
    assert "basis" not in slides[1] and "NO_EVIDENCE" in flags[1]


@pytest.mark.parametrize("text,matches", [("6명이 6개월 상주합니다", True), ("보안 대책을 세웁니다", False)])
def test_the_saved_slide_carries_the_source(text, matches):
    class NoRefs(SlideLlm):
        def generate(self, context, prompt, cancel_check=None):
            found = super().generate(context, prompt, cancel_check)
            if prompt.schema_name == "authoring_slide_write":
                for slide in found.data["slides"]:
                    slide.update({"refs": [], "items": [{**row, "text": text} for row in slide["items"]]})
            return found
    session = ppt_session()
    session["inputs"] = {**(session.get("inputs") or {}), "purpose": OVERVIEW}
    rows = [row for unit in run(session, NoRefs()).session["units"] for row in unit["slides"]]
    assert rows and {row["status"] for row in rows} == {"flagged"}
    assert all((row["slide"].get("basis") == OVERVIEW_BASIS) is matches and ("NO_EVIDENCE" in row["flags"]) is not matches for row in rows)
