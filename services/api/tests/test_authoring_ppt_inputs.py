"""사용자가 적은 입력(작성 목적 등)이 PPT 기획·작성 요청에 들어가고, 적어 준 숫자가 장표에 남는지."""
import pytest
from daon2_user_api.authoring.storyline import INPUT_CHARS, INPUTS_CHARS, OVERVIEW_CHARS, business_overview, validate_written
from test_authoring_storyline import SlideLlm, ppt_session, run
from test_sheet_pipeline import SheetLlm, generate, session_of

PURPOSE = "사업비는 3억 6,000만원이고 6명이 6개월 상주한다."


class Writer(SlideLlm):
    def generate(self, context, prompt, cancel_check=None):
        found = super().generate(context, prompt, cancel_check)
        if prompt.schema_name == "authoring_slide_write":
            for slide in found.data["slides"]:
                slide["notes"] = "사업비는 3억 6,000만원입니다."
        return found


def test_every_ppt_request_carries_what_the_user_wrote_and_the_number_stays():
    session, llm = ppt_session(), Writer()
    session["inputs"]["purpose"] = PURPOSE
    store = run(session, llm)
    asked = [prompt for prompt in llm.prompts if prompt.schema_name in ("authoring_storyline", "authoring_slide_write")]
    assert asked and all(PURPOSE in prompt.user.split("<overview>")[1].split("</overview>")[0] for prompt in asked)
    slides = [row for unit in store.session["units"] for row in unit["slides"]]
    assert all("3억 6,000만원" in row["slide"]["notes"] and "NUMBER_WITHHELD" not in row["flags"] for row in slides)


def test_template_deck_requests_carry_what_the_user_wrote():
    session, llm = session_of(), SheetLlm()
    session["inputs"]["purpose"] = PURPOSE
    generate(session, llm)
    asked = [prompt for prompt in llm.prompts if "<overview>" in prompt.user]
    assert asked and all(PURPOSE in prompt.user for prompt in asked)


def test_long_inputs_do_not_push_requirements_out():
    session = {"request_text": "요청", "requirements": [{"id": "R1", "text": "보안 요구", "mandatory": True}],
               "inputs": {"purpose": "가" * 5000, "other": "나" * 5000, "more": "다" * 5000, "rfp_document": {"source_version_ids": ["v"]}, "blank": " "}}
    text = business_overview(session, names={"purpose": "작성 목적을 알려 주세요."})
    assert "- 보안 요구" in text and "작성 목적을 알려 주세요.: 가" in text and text.split("주세요.: ")[1].count("가") <= INPUT_CHARS
    assert len(text) <= OVERVIEW_CHARS + INPUTS_CHARS + 20 and "source_version_ids" not in text and "blank" not in text


@pytest.mark.parametrize("inputs", [None, {}, {"purpose": ""}])
def test_no_inputs_leave_the_overview_as_it_was(inputs):
    assert business_overview({"request_text": "요청", "inputs": inputs}) == business_overview({"request_text": "요청"})


@pytest.mark.parametrize("text, flagged", [("사업비는 3억 6,000만원", False), ("사업비는 9억 9,000만원", True)])
def test_a_number_the_user_wrote_is_not_marked_as_different_from_the_evidence(text, flagged):
    row = {"slide_no": 1, "headline": "사업비를 정한다", "type": "cards", "purpose": "", "needs": ""}
    item = {"slide_no": 1, "items": [{"title": "사업비", "text": text}, {"title": "범위", "text": "검색 개선"}], "refs": ["S1"], "notes": "설명"}
    overview = business_overview({"request_text": "요청", "inputs": {"purpose": PURPOSE}})
    _, flags, _ = validate_written({"slides": [item]}, [row], {"S1": "검색을 개선한다."}, set(), overview)
    assert ("ANCHOR_MISMATCH" in flags[1]) is flagged
