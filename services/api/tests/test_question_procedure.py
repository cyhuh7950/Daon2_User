"""절차를 묻는 일반 질문은 사실을 되묻지 않고 승인 문서로 답한다(2026-12-21)."""
import json

import pytest

from daon2_user_api.mcp_client import McpError
from daon2_user_api.question_answerability import (
    MISSING_PREFIX, PROCEDURE_ANSWER_RULE, PROCEDURE_NOTICE, Verdict, combine, is_procedure_question,
)
from daon2_user_api.question_external_evidence import ExternalEvidenceError
import test_question_answerability as helpers

PROCEDURE = "보험료 납입이 연체되면 계약은 어떤 절차로 해지되나요?"
LOCAL = helpers.external().chunk.chunk_id


@pytest.mark.parametrize("question", [
    PROCEDURE,
    "보험료를 안 내면 해지까지 어떤 과정을 거치나요?",
    "계약을 부활하려면 어떤 절차를 거치나요?",
    "납입최고는 어떤 방법으로 하나요?",
    "보험금 청구는 어떤 순서로 하나요?",
    "청약철회 절차는 어떻게 되나요?",
    "해지 절차를 알려 주세요.",
    "해지 절차와 부활 절차를 자세히 설명해 줘",
    "계약 부활 절차에 대해 알려 주세요",
    "보험금 청구 절차가 궁금합니다.",
    "해지되는 과정은 무엇인가요?",
    "어떤 절차로 해지되는지 알려 주세요.",
    "해지 절차는?",
    "어떤 절차에 따라 해지되나요?",
    "해지된 계약은 어떤 절차로 부활하나요?",
    "보험수익자를 바꾸는 방법을 알려 주세요.",
    "보험금을 청구하려면 어떤 절차를 거치나요?",
    "납입최고 절차를 알려 주세요.",
    "보험금 청구 방법을 알려 주세요.",
    "보험금 지급 절차를 알려 주세요.",
    "수술비 청구 절차를 알려 주세요.",
    "보험금 청구 절차에 대하여 쉽게 알려 주세요",
    "1종 계약의 부활 절차를 알려 주세요.",
    "보험금은 어떤 절차로 지급되나요?",
])
def test_procedure_questions(question):
    assert is_procedure_question(question)


@pytest.mark.parametrize("question", [
    "계약자가 2명이면 계약자 의무를 함께 지나요?",
    "청약을 철회할 수 있나요?",
    "수술 과정에서 다치면 보험금은 어떻게 되나요?",
    "수술 방법이 바뀌면 보장은 어떻게 되나요?",
    "해지 절차가 적용되나요?",
    "어떤 방법으로 치료해도 보장되나요?",
    "제가 보험금을 받을 수 있는지와 청구 절차를 알려 주세요.",
    "보험금을 받을 수 있나요? 청구 절차도 알려 주세요.",
    "청구 절차를 알려 주시고 제가 받을 수 있는지도 알려 주세요.",
    "배우자형 피보험자가 자격을 잃으면 계약은 어떻게 되나요?",
    "한 장해에서 파생장해가 생기면 어떻게 평가하나요?",
    "",
    # 독립 검토에서 문서 답으로 새던 판단 질문
    "납입최고 절차를 알려 주지 않았으면 해지가 무효인가요?",
    "해지 절차를 알려주지 않았는데 계약이 유효한가요?",
    "청약 절차를 설명받지 못했는데 계약을 취소할 수 있나요?",
    "어떤 방법으로 수술하면 보험금이 나오나요?",
    "어떤 과정으로 다쳐야 상해로 인정되나요?",
    "어떤 절차를 어기면 보험금을 못 받나요?",
    "어떤 방법으로든 해지할 수 있나요?",
    "어떤 방법으로 수술이 보장되나요?",
    "수술 과정이 어떻게 되든 보장되나요?",
    "해지 절차를 알려 주시고 보험금을 받을 수 있나요?",
    "청구 절차를 알려주세요, 그리고 보험금이 나오나요?",
    "해지 절차를 알려 주고 환급금을 받을 수 있는지 알려 주세요",
    "보험금이 지급되는 수술 방법은 무엇인가요?",
    "보장되는 치료 방법을 알려 주세요",
    "보장에서 제외되는 치료 방법은 무엇인가요?",
    "보험금이 안 나오는 수술 방법을 알려 주세요",
    "상해로 인정되는 사고 과정은 무엇인가요?",
    "보험금을 받을 수 있는 방법이 뭔가요?",
    "어떤 방법으로 수술비가 지급되나요?",
    "어떤 과정으로 상해가 성립되나요?",
    "어떤 방법으로 계약이 유지되나요?",
    "보험료를 연체했고 계약은 어떤 절차로 해지되나요?",
    "어제 교통사고로 다쳐 입원했고 보험금 청구 절차가 궁금합니다",
    "고지의무를 위반했고 해지 통보를 받았으니 부활 절차를 알려 주세요",
    "고혈압을 숨기고 가입했으면 계약은 어떤 절차로 해지되나요?",
    "보험료를 못 내서 어떤 절차로 해지되나요?",
    "보험료가 연체됐거든요 해지 절차를 알려 주세요",
    "사고로 다친 사람인데요 청구 절차를 알려 주세요",
    "교통사고로 입원 중입니다만 청구 절차를 알려 주세요",
    "음주운전 사고로 입원한 경우 보험금 청구 절차를 알려 주세요",
    "암 진단을 받고 보험금을 받는 방법을 알려 주세요",
    "작년에 가입한 암보험의 청구 절차를 알려 주세요",
    "보험료를 석 달 연체하면 어떤 절차로 해지되나요?",
    "삼 개월 연체한 계약은 어떤 절차로 해지되나요?",
    "집사람이 입원해 청구 절차를 알려 주세요",
    "전 배우자의 보험금 청구 절차를 알려 주세요",
    "음주운전 사고 보험금은 어떤 절차로 지급되나요?",
    "보험금이 삭감되는 수술 방법은 무엇인가요?",
    "보험금이 깎이는 치료 방법을 알려 주세요",
    "어떤 방법으로 수술이 포함되나요?",
    "보험 처리되는 수술 방법을 알려 주세요",
    "보험사가 돈을 주는 수술 방법은 무엇인가요?",
    # 사정을 말한 질문
    "저는 보험료를 연체했는데 제 계약은 어떤 절차로 해지되나요?",
    "제가 암 진단을 받았는데 보험금 받는 방법을 알려 주세요.",
    "남편이 자살했는데 보험금 청구 절차를 알려 주세요.",
    "음주운전 사고인데 어떤 절차로 보험금이 지급되나요?",
    "보험료를 못 냈어요. 어떤 절차로 해지되나요?",
    "계약자가 2명이면 계약은 어떤 절차로 해지되나요?",
    "제 계약의 해지 절차를 알려 주세요.",
])
def test_decisions_and_mixed_questions_are_not_procedure_questions(question):
    assert not is_procedure_question(question)


def service_with(checks, *, fact=helpers.NOT_SAID, choice=helpers.PICK_R1, found=True):
    harness = helpers.ServiceTests()
    service = harness.service(checks, choice=choice, plan=helpers.PLAN_JUDGMENT, extraction={**helpers.YES, "terms": ["계약"]})
    harness.transport.facts = fact
    calls = harness.found_documents(service) if found else harness.found_items(service, ())
    harness.transport.cited = [LOCAL]
    harness.transport.answer_text = "납입을 알린 뒤 기간이 지나면 해지됩니다."
    return harness, service, calls


def missing(*names):
    return helpers.checked("missing_facts", helpers.R1, missing=names or ["부활 승낙 여부"])


def test_procedure_question_is_answered_from_documents_instead_of_asking_for_facts():
    harness, service, calls = service_with([missing()])
    harness.ask(service, question=PROCEDURE)
    answer = harness.repository.persisted["result"].answer
    assert answer.startswith("납입을 알린 뒤") and answer.endswith(PROCEDURE_NOTICE)
    assert MISSING_PREFIX not in answer
    assert len(calls) == 1 and not any("judgment" in item for item in calls[0][0])
    assert json.dumps(PROCEDURE_ANSWER_RULE, ensure_ascii=False)[1:-1] in harness.transport.answer_payload
    audit = harness.audits[0]
    assert len(harness.audits) == 1
    assert (audit["state"], audit["reason"], audit["judged_state"], audit["searched"]) == ("no_approved_basis", "procedure_guidance", "missing_facts", 1)


@pytest.mark.parametrize("question, fact", [
    (helpers.QUESTION, helpers.NOT_SAID),  # 판단 질문
    ("계약자가 2명이면 계약은 어떤 절차로 해지되나요?", helpers.FACT),  # 사실을 말한 질문
    # 인용이 맞지 않아 사실로 쓰지 못했어도 「아무 말도 안 했다」로 보지 않는다
    (PROCEDURE, {"status": "said", "value": 2, "quote": "계약자가 2명"}),
])
def test_other_questions_are_not_answered_as_procedures(question, fact):
    """절차 안내 대신 판단 질문용 지시로 문서를 보고(test_question_missing_documents), 문서로 정해지지 않으면 사실을 묻는다."""
    harness, service, _ = service_with([missing()], fact=fact)
    harness.transport.insufficient = True
    harness.ask(service, question=question)
    assert harness.repository.persisted["result"].answer.startswith(MISSING_PREFIX)
    assert harness.audits[0]["reason"] == "document_guidance"
    assert json.dumps(PROCEDURE_ANSWER_RULE, ensure_ascii=False)[1:-1] not in harness.transport.answer_payload


def test_asks_for_facts_as_before_when_no_document_is_found():
    harness, service, calls = service_with([missing()], found=False)
    harness.ask(service, question=PROCEDURE)
    answer = harness.repository.persisted["result"].answer
    assert answer.startswith(MISSING_PREFIX) and "- 부활 승낙 여부" in answer
    assert len(calls) == 1 and harness.audits[0]["state"] == "missing_facts" and harness.audits[0]["searched"] == 0


def test_asks_for_facts_as_before_when_the_documents_do_not_answer():
    harness, service, _ = service_with([missing()])
    harness.transport.insufficient = True
    harness.ask(service, question=PROCEDURE)
    saved = harness.repository.persisted["result"]
    assert saved.answer.startswith(MISSING_PREFIX) and "- 부활 승낙 여부" in saved.answer
    assert saved.insufficient


@pytest.mark.parametrize("checks, choice", [
    ([helpers.checked("answerable", helpers.R1)], helpers.UNSURE),  # 규칙을 하나로 정하지 못함
    ([helpers.checked("no_approved_basis")], helpers.PICK_R1),  # 고른 규칙의 판정이 없음
])
def test_procedure_question_is_not_ended_by_an_unsettled_rule_choice(checks, choice):
    harness, service, calls = service_with(checks, choice=choice)
    harness.ask(service, question=PROCEDURE)
    assert harness.repository.persisted["result"].answer.endswith(PROCEDURE_NOTICE)
    assert len(calls) == 1


def test_a_condition_without_a_name_is_not_taken_as_unstated():
    harness, service, _ = service_with([missing()])
    harness.connectors.responses["ontology_get_concept"] = [{**helpers.named(), "label": ""}]
    harness.ask(service, question=PROCEDURE)
    assert harness.audits[0]["reason"] == "document_guidance" and PROCEDURE_NOTICE not in harness.repository.persisted["result"].answer


def test_question_pointing_back_to_the_conversation_keeps_the_rule_result():
    harness, service, calls = service_with([missing()])
    harness.ask(service, question="그럼 어떤 절차로 해지되나요?")
    assert harness.repository.persisted["result"].answer.startswith(MISSING_PREFIX) and calls == []


def test_document_search_failure_ends_with_the_original_notice_and_an_audit():
    harness, service, _ = service_with([missing()])

    def broken(*_args, **_options):
        raise ExternalEvidenceError("KNOWLEDGE_EVIDENCE_UNAVAILABLE", 503, True)

    service._external_planner.run = broken  # noqa: SLF001
    harness.ask(service, question=PROCEDURE)
    assert harness.repository.persisted["result"].answer.startswith(MISSING_PREFIX)
    assert harness.audits[0]["state"] == "missing_facts"


def test_ungrounded_answer_ends_with_the_original_notice():
    harness, service, _ = service_with([missing()])
    harness.transport.cited = ["ext-unknown"]
    harness.ask(service, question=PROCEDURE)
    saved = harness.repository.persisted["result"]
    assert saved.answer.startswith(MISSING_PREFIX) and saved.insufficient


def test_blocked_answer_ends_with_the_original_notice():
    harness, service, _ = service_with([missing()])
    harness.transport.answer_text = "네, 해지됩니다."
    harness.ask(service, question=PROCEDURE)
    assert harness.repository.persisted["result"].answer.startswith(MISSING_PREFIX)
    assert harness.guard_audits[0]["replaced_with"] == "rule_notice"


def test_approved_payload_has_the_document_answer_rule_too():
    _harness, service, _ = service_with([missing()])
    prepared = service.prepare_authorization(helpers.CTX, source_id=None, source_version_id=None, question=PROCEDURE, context_mode="general_ungrounded")
    rule = json.dumps(PROCEDURE_ANSWER_RULE, ensure_ascii=False)[1:-1].encode()
    assert any(rule in value for value in (getattr(prepared, name) for name in prepared.__slots__) if isinstance(value, bytes))


def test_connection_failure_is_still_a_failure():
    harness, service, calls = service_with([McpError("MCP_UNAVAILABLE")])
    harness.ask(service, question=PROCEDURE)
    assert harness.repository.persisted["result"].answer.startswith(helpers.FAILED_NOTICE)
    assert calls == []


def test_answerable_rule_is_still_used():
    harness, service, calls = service_with([helpers.checked("answerable", helpers.R1)])
    harness.transport.cited = None  # 규칙 판정 근거를 인용한다
    harness.ask(service, question=PROCEDURE)
    assert calls == [] and "규칙 판정" in harness.transport.answer_payload


def test_packages_are_unstated_only_when_every_stopped_package_is():
    stopped, said, broken = Verdict("missing_facts", unstated=True), Verdict("missing_facts"), Verdict("failed", reason="invalid")
    none, soft = Verdict("no_approved_basis"), Verdict("failed", reason="ambiguous", unstated=True)
    assert combine([stopped, none]).unstated and combine([stopped, soft]).unstated
    assert not combine([stopped, said]).unstated
    assert not combine([Verdict("answerable"), stopped]).unstated
    assert not combine([Verdict("no_approved_basis", stated=True), stopped]).unstated
    assert not combine([broken, stopped]).unstated and not combine([soft, broken]).unstated
