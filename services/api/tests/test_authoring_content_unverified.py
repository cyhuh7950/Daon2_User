"""수치 일치와 문장 근거 확인은 다르다: 장표의 문장이 자료와 같은 뜻인지는 아무도 확인하지 않으므로, 숫자가 맞거나 근거 번호가 있어도 「근거 확인」으로 세지 않는다."""
import pytest
from pptx import Presentation

from daon2_user_api.authoring.checks import evidence_integrity
from daon2_user_api.authoring.pptx_render import _write_notes
from daon2_user_api.authoring.storyline import NUMBERS_ONLY_FLAG, _leaf_slide, mark_numbers_only, slide_paragraphs
from test_authoring_storyline import SlideLlm, item, ppt_session, run

OVERVIEW = ("사업명: 정하지 않음\n- purpose: 사업 기간은 2027년 3월 1일부터 2027년 8월 31일까지이고 사업비는 3억 6,000만원이다. "
            "월 평균 검색 요청은 1,200건이다. 내보내기 처리 시간을 40분에서 10분으로 줄인다. 투입 인력은 6명이 6개월 상주하며 선금은 30%이다.")
# 숫자는 개요에 있지만 개요와 다른 말을 하는 글
OTHER_MEANING = ["처리 시간을 30% 단축합니다", "이용자 6명이 불편을 신고했습니다", "장애를 10분 안에 복구합니다", "하자 보수 기간은 6개월입니다", "월 1,200건의 민원이 들어옵니다"]
UNFOUNDED = "특허받은 색인 기술로 국내 도서관 점유율 1위를 지킵니다".replace("1위", "선두")


def made(items, refs=(), flags=(), headline="인력과 비용을 정리합니다"):
    slide = {"visual": "cards", "headline": headline, "items": items, "table": None, "chart": None, "notes": "대본", "refs": list(refs), "continued": False}
    slides, marks = {1: slide}, {1: [*flags, *([] if refs else ["NO_EVIDENCE"])]}
    mark_numbers_only(slides, marks, OVERVIEW)
    row = {"slide_no": 1, "headline": headline, "slide": slides[1], "flags": marks[1]}
    paragraphs = slide_paragraphs([row])
    return row, paragraphs, evidence_integrity([{"key": "a", "title": "가", "paragraphs": paragraphs}], {"S1"})


@pytest.mark.parametrize("refs", [(), ("S1",)])
@pytest.mark.parametrize("text", OTHER_MEANING)
def test_the_same_number_with_another_meaning_is_never_counted_as_verified(text, refs):
    row, paragraphs, check = made([item("요약", text)], refs)
    assert check["summary"]["verified"] == 0 and check["summary"]["numbers_only"] == 1
    assert paragraphs[1]["support"] == "numbers"
    assert row["flags"] == ([] if refs else [NUMBERS_ONLY_FLAG])


def test_an_unfounded_sentence_beside_matching_numbers_stays_unconfirmed():
    row, paragraphs, check = made([item("인력", "6명이 6개월 상주합니다"), item("강점", UNFOUNDED)])
    assert row["flags"] == [NUMBERS_ONLY_FLAG]
    assert [p.get("support") for p in paragraphs] == [None, "numbers", None]  # 숫자가 없는 문장까지 수치 일치로 부르지 않는다
    assert check["summary"] == {"verified": 0, "unverified": 2, "numbers_only": 1, "content_unverified": 0}
    assert UNFOUNDED in check["items"][1]["text"] and check["items"][1]["reason"] == "no_ref"


def test_an_unfounded_sentence_on_a_cited_slide_is_not_verified_by_the_citation():
    _, paragraphs, check = made([item("인력", "6명이 상주합니다"), item("강점", UNFOUNDED)], ["S1"])
    assert [p["support"] for p in paragraphs] == ["content", "numbers", "content"]
    assert check["summary"] == {"verified": 0, "unverified": 0, "numbers_only": 1, "content_unverified": 2}


def test_one_paragraph_that_mixes_both_is_only_a_number_match():
    _, paragraphs, check = made([item("인력", f"6명이 상주하고 {UNFOUNDED}")])
    assert paragraphs[1]["support"] == "numbers" and check["summary"]["verified"] == 0


@pytest.mark.parametrize("flag,text", [("ANCHOR_MISMATCH", "9명이 상주합니다"), ("UNSUPPORTED_NUMBER", "9명이 상주합니다"), ("SHEET_NUMBER", "9명이 상주합니다"), ("NUMBER_WITHHELD", "○○명이 상주합니다")])
def test_a_number_that_does_not_match_is_not_called_a_match(flag, text):
    _, paragraphs, check = made([item("인력", text)], ["S1"], [flag])
    assert paragraphs[1]["support"] == "mismatch"
    assert check["summary"]["numbers_only"] == 0 and check["summary"]["unverified"] == 1 and check["items"][0]["reason"] == "grounding_mismatch"


def test_the_speaker_notes_do_not_call_it_evidence():
    row, _, _ = made([item("선금", "처리 시간을 30% 단축합니다")])
    prs = Presentation()
    page = prs.slides.add_slide(prs.slide_layouts[6])
    _write_notes(page, _leaf_slide(row), "")
    assert page.notes_slide.notes_text_frame.text == "대본\n사업 개요와 수치 일치·내용 미검증"


def test_word_paragraphs_are_counted_as_before():
    check = evidence_integrity([{"key": "a", "title": "가", "paragraphs": [{"text": "문장", "refs": ["S1"], "origin": "sourced"}]}], {"S1"})
    assert check["summary"] == {"verified": 1, "unverified": 0}


def test_a_written_deck_keeps_the_slide_on_the_review_list():
    class SameNumber(SlideLlm):
        def generate(self, context, prompt, cancel_check=None):
            found = super().generate(context, prompt, cancel_check)
            if prompt.schema_name == "authoring_slide_write":
                for slide in found.data["slides"]:
                    slide.update({"refs": [], "items": [{**one, "text": "처리 시간을 30% 단축합니다"} for one in slide["items"]]})
            return found
    session = ppt_session()
    session["inputs"] = {**(session.get("inputs") or {}), "purpose": OVERVIEW}
    rows = [row for unit in run(session, SameNumber()).session["units"] for row in unit["slides"]]
    assert rows and all(row["status"] == "flagged" and NUMBERS_ONLY_FLAG in row["flags"] and "NO_EVIDENCE" not in row["flags"] for row in rows)
