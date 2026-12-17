"""WO-N13 기간 안내와 개인 사례 사실 검증 회귀."""
from dataclasses import replace

import pytest

from daon2_user_api.mcp_client import McpError
from daon2_user_api.question_answerability import WITHDRAWAL_PERIOD_NOTICE, is_withdrawal_period_question
from daon2_user_api.question_external_evidence import NotebookKnowledgeEvidence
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


@pytest.mark.parametrize("message", [
    "남편은 전문금융소비자가 아닙니다. 철회할 수 있나요?",
    "제 아내는 전문금융소비자가 아닙니다",
    "전문금융소비자가 아닙니까? 철회할 수 있나요?",
])
def test_denial_cut_out_of_another_persons_sentence_is_not_used(message):
    """모델이 「남편은」을 떼고 인용해도 본인 사실로 쓰지 않는다."""
    label = "전문금융소비자 해당 여부"
    condition = Condition("p", label, ({"subject": "p", "datatype": "boolean", "operator": "EQUALS", "value": True},))
    quote = "전문금융소비자가 아닙니" + ("까" if "까" in message else "다")
    assert _checked_value({"value": False, "quote": quote}, condition, message, ())[0] is None


def period_service(*names, rows=None, detail=None):
    harness = helpers.ServiceTests()
    service = harness.service(choice=helpers.PICK_R1)
    listed = helpers.rule_list(*([helpers.R1, helpers.R2][:len(names)]))
    for row, name in zip(listed["rulesets"], names):
        row["name"] = name
    harness.connectors.responses.update(ruleset_list=[listed], ruleset_get=detail or helpers.rule_body(evidence=[
        {"resolved": True, "document_id": "policy", "document_version": "v1", "block_id": "block-18", "page_no": 18},
        {"resolved": True, "document_id": "policy", "document_version": "v1", "block_id": "block-19", "page_no": 19},
    ]))
    if rows is not None:
        harness.connectors.responses.update(search_document_evidence=[{"result": rows}])
    harness.transport.answer_text = "승인된 내용에 따라 안내합니다."
    return harness, service


def evidence_row(document, version, block, page, text, similarity=0.7):
    return {"document_id": document, "version_id": version, "block_id": block, "page_no": page, "run_id": "run", "similarity": similarity, "text": text}


def test_period_guidance_uses_only_the_published_rule_document():
    harness, service = period_service("삼성 다모은 건강보험 청약철회 기간·효력", rows=[
        evidence_row("other", "v1", "other-18", 18, PERIOD, 0.99),
        evidence_row("policy", "v1", "block-19", 19, "보험금 지급 효력 예외", 0.9),
        evidence_row("policy", "v1", "block-18", 18, PERIOD)])
    harness.transport.answer_text = "보험증권을 받은 날부터 15일 이내입니다."
    harness.ask(service, question=GENERAL)
    assert harness.connectors.tools() == ["ruleset_list", "ruleset_get", "search_document_evidence"]
    assert harness.connectors.calls[-1][1]["document_id"] == "policy"
    assert WITHDRAWAL_PERIOD_NOTICE in harness.repository.persisted["result"].answer
    assert [item.page for item in harness.repository.persisted["external_citations"]] == [18]


def same_as_without_guidance(monkeypatch, build):
    """기간 안내를 쓰지 못하면 안내가 없을 때와 같은 판정·답이어야 한다."""
    harness, service = build()
    harness.ask(service, question=GENERAL)
    import daon2_user_api.question_answerability as module
    monkeypatch.setattr(module, "is_withdrawal_period_question", lambda _question: False)
    plain, plain_service = build()
    plain.ask(plain_service, question=GENERAL)
    assert harness.repository.persisted["result"].answer == plain.repository.persisted["result"].answer
    assert harness.audits == plain.audits
    return harness


@pytest.mark.parametrize("names", [("계약자 변경",), ("가 보험 청약철회 기간", "나 보험 청약철회 기간")], ids=["no_rule", "two_rules"])
def test_without_one_period_rule_the_question_is_answered_as_before(monkeypatch, names):
    harness = same_as_without_guidance(monkeypatch, lambda: period_service(*names))
    assert harness.audits[-1].get("reason") != "withdrawal_period_guidance"


def test_stale_rule_source_falls_back_to_the_usual_check(monkeypatch):
    same_as_without_guidance(monkeypatch, lambda: period_service("건강보험 청약철회 기간", rows=[
        evidence_row("policy", "stale", "block-18", 18, PERIOD)]))


def test_failed_rule_list_falls_back_to_the_usual_check(monkeypatch):
    def build():
        harness, service = period_service("건강보험 청약철회 기간")
        harness.connectors.responses.update(ruleset_list=[McpError("MCP_TIMEOUT")])
        return harness, service

    same_as_without_guidance(monkeypatch, build)


def test_too_many_packages_do_not_multiply_calls():
    harness, _service = period_service("건강보험 청약철회 기간")
    target = helpers.daon2_target("약관")
    target = replace(target, packages=target.packages * 4)
    assert NotebookKnowledgeEvidence(None, harness.connectors).withdrawal_period_evidence(target) == ()
    assert harness.connectors.tools() == []
