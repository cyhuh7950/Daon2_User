"""WO-N13 기간 안내와 개인 사례 사실 검증 회귀."""
from dataclasses import replace

import pytest

from daon2_user_api.question_answerability import WITHDRAWAL_PERIOD_NOTICE, is_withdrawal_period_question
from daon2_user_api.question_rule_first import Condition, _checked_value
import test_question_answerability as helpers

GENERAL = "청약을 철회할 수 있는 기간은 언제까지인가요?"
PERIOD = "제17조 [청약의 철회] 계약자는 보험증권을 받은 날부터 15일 이내에 청약을 철회할 수 있습니다."


@pytest.mark.parametrize("question, expected", [
    (GENERAL, True),
    ("청약철회 기간을 알려 주세요.", True),
    ("보험증권을 받은 지 10일 됐는데 청약을 철회할 수 있나요?", False),
    ("제 청약철회 기간은 언제까지인가요?", False),
    ("청약철회 기간은 언제까지인가요? 저는 전화로 가입했습니다.", False),
])
def test_period_guidance_only_for_general_questions(question, expected):
    assert is_withdrawal_period_question(question) is expected


@pytest.mark.parametrize("quote, value", [
    ("저는 전문금융소비자가 아닙니다", False),
    ("전문금융소비자가 아닙니다.", False),
    ("남편은 전문금융소비자가 아닙니다", None),
    ("전문금융소비자가 아닙니까?", None),
    ("다른 소비자가 아닙니다", None),
])
def test_explicit_category_denial_must_name_the_condition(quote, value):
    label = "전문금융소비자 해당 여부"
    condition = Condition("p", label, ({"subject": "p", "datatype": "boolean", "operator": "EQUALS", "value": True},))
    assert _checked_value({"value": False, "quote": quote}, condition, quote, ())[0] is value


@pytest.mark.parametrize("version, expect_answer", [("v1", True), ("stale", False)])
def test_period_guidance_uses_only_the_published_rule_document(version, expect_answer):
    harness = helpers.ServiceTests()
    service = harness.service(choice=helpers.PICK_R1)
    connectors = harness.connectors
    listed = helpers.rule_list(helpers.R1)
    listed["rulesets"][0]["name"] = "삼성 다모은 건강보험 청약철회 기간·효력"
    details = helpers.rule_body(evidence=[
        {"resolved": True, "document_id": "policy", "document_version": "v1", "block_id": "block-18", "page_no": 18},
        {"resolved": True, "document_id": "policy", "document_version": "v1", "block_id": "block-19", "page_no": 19},
    ])
    connectors.responses.update(ruleset_list=[listed], ruleset_get=details,
        search_document_evidence=[{"result": [
            {"document_id": "other", "version_id": "v1", "block_id": "other-18",
             "page_no": 18, "run_id": "run", "similarity": 0.99, "text": PERIOD},
            {"document_id": "policy", "version_id": "v1", "block_id": "block-19",
             "page_no": 19, "run_id": "run", "similarity": 0.9, "text": "보험금 지급 효력 예외"},
            {"document_id": "policy", "version_id": version, "block_id": "block-18",
             "page_no": 18, "run_id": "run", "similarity": 0.7, "text": PERIOD},
        ]}])
    harness.transport.answer_text = "보험증권을 받은 날부터 15일 이내입니다."
    harness.ask(service, question=GENERAL)
    assert connectors.tools() == ["ruleset_list", "ruleset_get", "search_document_evidence"]
    assert connectors.calls[-1][1]["document_id"] == "policy"
    result = harness.repository.persisted["result"]
    if expect_answer:
        assert WITHDRAWAL_PERIOD_NOTICE in result.answer
        assert [item.page for item in harness.repository.persisted["external_citations"]] == [18]
    else:
        assert result.insufficient
        assert not harness.repository.persisted.get("external_citations")
