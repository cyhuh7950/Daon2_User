"""사업 개요에서 온 장표: 작성 지시가 근거 번호를 붙이지 말라고 하므로, 번호가 없어도 숫자가 모두 개요에 있으면 출처를 사업 개요로 적는다."""
import pytest
from pptx import Presentation

from daon2_user_api.authoring.checks import evidence_integrity
from daon2_user_api.authoring.pptx_render import _write_notes
from daon2_user_api.authoring.storyline import OVERVIEW_BASIS, credit_overview, slide_paragraphs, validate_written, _leaf_slide
from test_authoring_storyline import SlideLlm, item, ppt_session, row, run

OVERVIEW = ("사업명: 정하지 않음\n- purpose: 사업 기간은 2027년 3월 1일부터 2027년 8월 31일까지이고 사업비는 3억 6,000만원이다. "
            "월 평균 검색 요청은 1,200건이다. 내보내기 처리 시간을 40분에서 10분으로 줄인다. 투입 인력은 6명이 6개월 상주하며 선금은 30%이다.")


def credited(items, headline="사업비와 인력을 정리합니다", refs=(), flags=("NO_EVIDENCE",), table=None):
    slide = {"visual": "cards", "headline": headline, "items": items, "table": table, "chart": None, "notes": "", "refs": list(refs), "continued": False}
    slides, marks = {1: slide}, {1: list(flags)}
    credit_overview(slides, marks, OVERVIEW)
    return slides[1].get("basis"), marks[1]


@pytest.mark.parametrize("text", ["6명이 6개월 상주합니다", "처리 시간을 40분에서 10분으로 줄입니다", "2027.03.01~2027.08.31 동안 수행합니다", "총 사업비 3억 6,000만원, 선금 30%"])
def test_numbers_from_the_overview_are_credited_to_it(text):
    assert credited([item("요약", text)]) == (OVERVIEW_BASIS, [])


def test_a_table_from_the_overview_is_credited_too():
    assert credited([], table={"columns": ["구분", "값"], "rows": [["인력", "6명"], ["선금", "30%"]]}) == (OVERVIEW_BASIS, [])


@pytest.mark.parametrize("items,headline", [
    ([item("검색 개선", "검색 결과 필터를 늘립니다")], "검색을 개선합니다"),  # 숫자가 없으면 개요에서 왔는지 알 수 없다
    ([item("1단계", "현황을 분석합니다")], "단계별로 진행합니다"),  # 차례를 매긴 번호는 개요의 숫자가 아니다
    ([item("인력", "6명 중 2명이 검색을 맡습니다")], "인력을 나눕니다"),  # 하나라도 개요에 없으면 남긴다
    ([item("인력", "6명이 상주합니다")], "검색 요청 5,000건을 처리합니다"),
    ([item("인력", "6명이 ○○개월 상주합니다")], "인력을 정리합니다"),  # 가린 값이 있다
    ([item("선금", "30명이 참여합니다")], "참여 인원입니다"),  # 수는 같아도 단위가 다르다
    ([item("서버", "6명이 서버 X-900을 맡습니다")], "인력을 정리합니다")])
def test_anything_else_keeps_the_mark(items, headline):
    assert credited(items, headline) == (None, ["NO_EVIDENCE"])


def test_a_slide_that_cites_a_source_is_left_alone():
    assert credited([item("인력", "6명이 상주합니다")], refs=["S1"], flags=[]) == (None, [])


def test_other_marks_stay():
    assert credited([item("인력", "6명이 상주합니다")], flags=("UNKNOWN_REF", "NO_EVIDENCE", "slide_cut")) == (OVERVIEW_BASIS, ["UNKNOWN_REF", "slide_cut"])


def test_the_model_cannot_claim_the_overview_itself():
    data = {"slides": [{"slide_no": 1, "refs": [], "basis": OVERVIEW_BASIS, "items": [item("검색", "필터를 늘립니다")] * 2, "table": None, "chart": None, "notes": ""}]}
    slides, flags, _ = validate_written(data, [row(1, "검색을 개선합니다")], {"S1": "근거"}, set(), OVERVIEW)
    assert "basis" not in slides[1] and "NO_EVIDENCE" in flags[1]


def test_the_source_is_shown_in_the_body_the_check_and_the_speaker_notes():
    slide = {"visual": "cards", "headline": "인력을 정리합니다", "items": [item("인력", "6명이 상주합니다")], "table": None, "chart": None, "notes": "대본", "refs": [],
             "continued": False, "basis": OVERVIEW_BASIS}
    paragraphs = slide_paragraphs([slide])
    assert {p["origin"] for p in paragraphs} == {"overview"} and all(p["refs"] == [] for p in paragraphs)
    assert evidence_integrity([{"key": "a", "title": "가", "paragraphs": paragraphs}], {"S1"})["summary"] == {"verified": 2, "unverified": 0}
    spec = _leaf_slide({"slide_no": 1, "headline": slide["headline"], "slide": slide})
    prs = Presentation()
    page = prs.slides.add_slide(prs.slide_layouts[6])
    _write_notes(page, spec, "")
    assert page.notes_slide.notes_text_frame.text == "대본\n근거: 사업 개요"


@pytest.mark.parametrize("text,status", [("6명이 6개월 상주합니다", "done"), ("보안 대책을 세웁니다", "flagged")])
def test_the_saved_slide_carries_the_source(text, status):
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
    assert rows and {row["status"] for row in rows} == {status}
    assert all((row["slide"].get("basis") == OVERVIEW_BASIS) is (status == "done") and ("NO_EVIDENCE" in row["flags"]) is (status == "flagged") for row in rows)
