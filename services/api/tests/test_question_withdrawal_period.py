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
@pytest.mark.parametrize("label", ["전문금융소비자 해당 여부", "전문금융소비자 여부(단체보험계약자·주권상장법인 제외)"])
def test_explicit_category_denial_must_name_the_condition(quote, value, label):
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


@pytest.mark.parametrize("label, message, value, expected", [
    ("보험증권 수령일부터 철회 판단일까지 경과일", "보험증권을 받은 지 10일", 10, 10),
    ("보험증권 수령일부터 철회 판단일까지 경과일", "증권 받은 지 10일, 청약한 지 12일", 10, 10),
    ("청약일부터 철회 판단일까지 경과일", "증권 받은 지 10일, 청약한 지 12일", 12, 12),
    ("청약일부터 철회 판단일까지 경과일", "증권 받은 지 10일", 10, None),
    ("보험증권 수령일부터 철회 판단일까지 경과일", "청약한 지 12일", 12, None),
    ("청약일부터 철회 판단일까지 경과일", "남편은 청약한 지 12일", 12, None),
    ("청약일부터 철회 판단일까지 경과일", "청약한 지 12일인가요?", 12, None),
    ("청약일부터 철회 판단일까지 경과일", "만약 청약한 지 12일이라면", 12, None),
    ("청약일부터 철회 판단일까지 경과일", "청약한 지 12시간", 12, None),
])
def test_published_elapsed_day_conditions(label, message, value, expected):
    condition = Condition("days", label, ({"subject": "days", "datatype": "integer", "operator": "LTE", "value": 15},))
    assert _checked_value({"value": value, "quote": message}, condition, message, ())[0] == expected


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


def test_actual_published_period_rule_name():
    harness, service = period_service("기본 기간 내 청약철회 허용", rows=[
        evidence_row("policy", "v1", "block-18", 18, PERIOD)])
    names = [
        "증권 수령 기준 기간 초과 시 철회 불가", "고령 계약자 전화 가입 연장 기간 적용",
        "전화 이외 가입 계약의 30일 초과 시 청약철회 불가", "전문금융소비자 계약의 철회 제한",
        "만65세 미만 전화 가입 계약의 30일 초과 시 청약철회 불가", "모든 계약의 청약일 기준 45일 초과 시 청약철회 불가",
    ]
    listed = harness.connectors.responses["ruleset_list"][0]
    first = listed["rulesets"][0]
    first["package_version"] = 9
    harness.connectors.responses["ruleset_get"][0]["package_version"] = 9
    listed["rulesets"].extend({**first, "ruleset_id": f"rule-{i}", "name": name} for i, name in enumerate(names))
    harness.ask(service, question=GENERAL)
    assert harness.connectors.tools() == ["ruleset_list", "ruleset_get", "search_document_evidence"]
    assert WITHDRAWAL_PERIOD_NOTICE in harness.repository.persisted["result"].answer


def test_period_guidance_preserves_the_published_phone_age_exception():
    article = (
        "제17조 [청약의 철회]\n"
        "① 계약자는 보험증권을 받은 날부터 15일 이내에 그 청약을 철회(撤回)할 수 있습니다. "
        "다만, 전문금융소비자(단체보\n험계약자, 주권상장법인 제외)가 체결한 계약은 청약을 철회할 수 없습니다.\n"
        "용어 해설\n<일반금융소비자> 전문금융소비자가 아닌 계약자를 말합니다.\n"
        "② 제1항에도 불구하고 청약한 날부터 30일(단, 전화를 통해 가입하는 계약 중 계약자의 나이가 만65세 이상인 계약은 \n45일)이 초과된 계약은 청약을 철회할 수 없습니다.\n"
        "③ 청약철회는 전화로 신청할 수 있습니다."
    )
    harness, service = period_service("기본 기간 내 청약철회 허용", rows=[
        evidence_row("policy", "v1", "block-18", 18, article)])
    harness.transport.answer_text = "보험증권 수령일부터 15일, 전화 가입 65세 이상은 45일입니다. 어떤 경우든 청약일부터 30일이 초과되면 철회할 수 없습니다."
    harness.ask(service, question=GENERAL)
    answer = harness.repository.persisted["result"].answer
    assert "어떤 경우든" not in answer
    assert "보험증권을 받은 날부터 15일" in answer
    assert "청약한 날부터 30일" in answer
    assert "만 65세 이상" in answer and "45일" in answer
    assert "두 기간 중 먼저 도래하는 날" in answer
    assert "전문금융소비자(단체보험계약자, 주권상장법인 제외)" in answer
    assert WITHDRAWAL_PERIOD_NOTICE in answer
    assert harness.repository.persisted["provider_called"] is False
    assert [item.page for item in harness.repository.persisted["external_citations"]] == [18]


def test_six_page_published_list_is_not_read_twice_when_guidance_has_no_source():
    harness, service = period_service("기본 기간 내 청약철회 허용", rows=[])
    listed = harness.connectors.responses["ruleset_list"][0]
    first = listed["rulesets"][0]
    unrelated = [{**first, "ruleset_id": f"unrelated-{i}", "name": f"다른 업무 규칙 {i}"} for i in range(117)]
    rules = [first, *unrelated]
    harness.connectors.responses["ruleset_list"] = [
        {**listed, "rulesets": rules[start:start + 20], "next_cursor": str(start + 20) if start + 20 < len(rules) else None}
        for start in range(0, len(rules), 20)
    ]
    harness.ask(service, question=GENERAL)
    assert harness.connectors.tools().count("ruleset_list") == 6
    assert harness.audits[-1].get("reason") != "withdrawal_period_guidance"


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
    assert harness.connectors.tools().count("ruleset_list") == 1


def test_stale_rule_source_falls_back_to_the_usual_check(monkeypatch):
    harness = same_as_without_guidance(monkeypatch, lambda: period_service("건강보험 청약철회 기간", rows=[
        evidence_row("policy", "stale", "block-18", 18, PERIOD)]))
    assert harness.connectors.tools().count("ruleset_list") == 1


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
