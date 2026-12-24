"""승인 규칙이 사실 부족으로 판정하지 못해도, 승인 문서가 질문의 상황에 바로 답하면 되묻지 않는다(2026-12-24, A05·A08·A10)."""
import json

import pytest

from daon2_user_api.question_answerability import DOCUMENT_REASON, MISSING_ANSWER_RULE, MISSING_PREFIX, document_notice
from daon2_user_api.document_understanding_adapter import DocumentUnderstandingError
import test_question_answerability as helpers
from test_question_procedure import missing, service_with

# 세 질문이 실제로 되물은 까닭: 묻지 않은 옆 규칙의 조건(A05), 이름에 결론이 든 조건(A08), 말했는데 읽지 못한 조건(A10)
CASES = [
    ("분류번호 C44는 기타 피부암 분류 원칙이 적용되나요?", ("전암상태 해당 여부", "별표2 분류표 해당 여부"), "이 분류번호에는 기타 피부암 분류 원칙이 적용됩니다."),
    ("1종 계약을 납입기간 중 해지하면 해약환급금이 있나요?", ("1종(무해약환급금형) 중도 해지 시 해약환급금 미지급 구간 해당 여부",), "납입기간 중 해지하면 해약환급금을 지급하지 않습니다."),
    ("간병인을 쓰지 않은 날도 급여금이 나오나요?", ("간병인 실제 사용 여부",), "간병인을 사용하지 않은 날에는 급여금을 지급하지 않습니다."),
]


@pytest.mark.parametrize(("question", "names", "text"), CASES)
def test_documents_answer_what_the_rule_could_not_settle(question, names, text):
    harness, service, calls = service_with([missing(*names)])
    harness.transport.answer_text = text
    harness.ask(service, question=question)
    saved = harness.repository.persisted["result"]
    assert saved.answer == f"{text}\n\n{document_notice(names)}" and not saved.insufficient
    assert MISSING_PREFIX not in saved.answer and all(name in saved.answer for name in names)
    assert len(calls) == 1 and not any("judgment" in item for item in calls[0][0])  # 규칙 기록은 문서 근거가 아니다
    assert json.dumps(MISSING_ANSWER_RULE, ensure_ascii=False)[1:-1] in harness.transport.answer_payload
    [audit] = harness.audits
    assert (audit["state"], audit["reason"], audit["judged_state"], audit["missing_names"]) == ("no_approved_basis", DOCUMENT_REASON, "missing_facts", list(names))


@pytest.mark.parametrize("change", [{"insufficient": True}, {"cited": ["ext-unknown"]}, {"answer_text": "아니요."}, {"answer_text": "\"rule_id\": 1 이므로 지급합니다."}])
def test_asks_when_the_documents_do_not_settle_it(change):
    """문서로도 정해지지 않거나, 근거가 맞지 않거나, 예/아니오만 말하거나, 내부 값이 섞이면 원래대로 사실을 묻는다."""
    harness, service, _ = service_with([missing("간병인 실제 사용 여부")])
    for name, value in change.items():
        setattr(harness.transport, name, value)
    harness.ask(service, question=CASES[2][0])
    saved = harness.repository.persisted["result"]
    assert saved.answer.startswith(MISSING_PREFIX) and "- 간병인 실제 사용 여부" in saved.answer and saved.insufficient


@pytest.mark.parametrize("error", [DocumentUnderstandingError("UNDERSTANDING_PROVIDER_UNAVAILABLE"), DocumentUnderstandingError("UNDERSTANDING_PROVIDER_FAILED", timed_out=True)])
def test_asks_when_the_answering_call_fails(error):
    """물을 사실은 이미 안다. 문서로 답하는 호출이 실패했다고 질문을 오류로 끝내지 않는다."""
    harness, service, _ = service_with([missing("간병인 실제 사용 여부")])

    def broken(*_args, **_options):
        raise error

    service._generate_answer = broken  # noqa: SLF001
    harness.ask(service, question=CASES[2][0])
    assert harness.repository.persisted["result"].answer.startswith(MISSING_PREFIX)


@pytest.mark.parametrize(("text", "kept"), [
    ("네, 이 분류번호에는 분류 원칙이 적용됩니다.", "이 분류번호에는 분류 원칙이 적용됩니다."),
    ("**아니요**, 쓰지 않은 날에는 지급하지 않습니다.", "쓰지 않은 날에는 지급하지 않습니다."),
    ("예. 약관에 따라 적용됩니다.", "약관에 따라 적용됩니다."),
    ("네 가지 조건이 있습니다.", "네 가지 조건이 있습니다."),
])
def test_a_yes_or_no_opener_is_dropped_and_the_grounded_sentence_kept(text, kept):
    """규칙이 정하지 않은 「네」는 보이지 않되, 근거로 말한 문장까지 버리고 되묻지 않는다."""
    harness, service, _ = service_with([missing("전암상태 해당 여부")])
    harness.transport.answer_text = text
    harness.ask(service, question=CASES[0][0])
    assert harness.repository.persisted["result"].answer.startswith(kept)


def test_asks_without_an_answering_call_when_no_document_is_found():
    harness, service, _ = service_with([missing("간병인 실제 사용 여부")], found=False)
    harness.ask(service, question=CASES[2][0])
    assert harness.repository.persisted["result"].answer.startswith(MISSING_PREFIX)
    assert harness.audits[0]["state"] == "missing_facts"


def test_a_question_that_leans_on_the_conversation_is_still_asked_back():
    """앞에서 말한 사정을 이 질문만으로는 알 수 없다."""
    harness, service, calls = service_with([missing()])
    harness.ask(service, question="그럼 그 경우에도 나오나요?")
    assert harness.repository.persisted["result"].answer.startswith(MISSING_PREFIX) and calls == []


def test_a_rule_that_can_answer_is_used_as_before():
    harness, service, calls = service_with([helpers.checked("answerable", helpers.R1)])
    harness.transport.cited = None
    harness.ask(service, question=CASES[0][0])
    assert calls == [] and "규칙 판정" in harness.transport.answer_payload


def test_a_failed_check_is_not_answered_from_documents():
    """확인 실패는 「사실 부족」이 아니다. 문서로 바꿔 답하지 않는다."""
    from daon2_user_api.mcp_client import McpError
    harness, service, calls = service_with([McpError("MCP_UNAVAILABLE")])
    harness.ask(service, question=CASES[0][0])
    assert calls == [] and harness.repository.persisted["result"].answer.startswith(helpers.FAILED_NOTICE)


def test_the_approved_payload_is_the_sent_payload():
    _harness, service, _ = service_with([missing()])
    prepared = service.prepare_authorization(helpers.CTX, source_id=None, source_version_id=None, question=CASES[2][0], context_mode="general_ungrounded")
    rule = json.dumps(MISSING_ANSWER_RULE, ensure_ascii=False)[1:-1].encode()
    assert any(rule in value for value in (getattr(prepared, name) for name in prepared.__slots__) if isinstance(value, bytes))


@pytest.mark.parametrize("plan", [
    helpers.PLAN_JUDGMENT,  # 규칙 찾기만 고른 계획
    {"needs": "평가 기준", "requests": [{"knowledge": "rag", "package": "all", "query": "금속 고정물 제거"}, {"knowledge": "ruleset", "package": "all", "query": "고정물"}]},
])
def test_documents_are_searched_with_the_question_itself(plan):
    """M09: 모델이 줄인 검색어에서 부위 이름이 빠져 다른 부위의 조항만 찾았다. 원래 질문으로도 함께 찾는다."""
    harness, service, calls = service_with([missing("내고정물이 원인인지 여부")])
    harness.transport.plan = plan
    question = "손가락에 금속 고정물이 있으면 제거한 뒤 장해를 평가하나요?"
    harness.ask(service, question=question)
    searched = [item[1] for item in calls[0][0] if len(item) == 2]
    assert searched[0] == question and len(searched) == len(set(searched))
    assert ("금속 고정물 제거" in searched) == (plan is not helpers.PLAN_JUDGMENT)
    assert not any(len(item) > 2 and item[2] in {"judgment", "ruleset"} for item in calls[0][0])


@pytest.mark.parametrize(("text", "kept"), [
    ("입원일수를 더합니다(증거 ext-a1).", "입원일수를 더합니다."),
    ("새로운 입원으로 봅니다 (근거: ext-a1, ext-b2).", "새로운 입원으로 봅니다."),
    ("증거 (사진 등)를 냅니다(증거 제출).", "증거 (사진 등)를 냅니다(증거 제출)."),
])
def test_a_bracketed_evidence_note_leaves_no_empty_bracket(text, kept):
    """M04: 근거 번호만 지워져 「(증거 )」가 답에 남았다."""
    from daon2_user_api.question_answering import strip_citation_labels
    assert strip_citation_labels(text, {"ext-a1", "ext-b2"}) == kept
