"""규칙이 사실 부족으로 멈춰 문서로 쓴 답이 버려지면, 되묻기 전에 문서만 볼 때처럼 한 번 더 답한다(2027-01-02, M02)."""
import json

import pytest

from daon2_user_api.question_answerability import DOCUMENT_AGAIN_RULE, DOCUMENT_REASON, MISSING_ANSWER_RULE, MISSING_PREFIX, document_notice, strip_closing_evidence_list
from test_question_procedure import LOCAL, missing, service_with

QUESTION = "배우자형 피보험자가 자격을 잃으면 계약은 어떻게 되나요?"
NAME = "배우자 자격상실 여부"
GOOD = "자격을 잃은 때부터 효력이 없습니다. 다만 신청하면 유지됩니다."


def in_payload(rule):
    return json.dumps(rule, ensure_ascii=False)[1:-1]


def answering(*replies, names=(NAME,)):
    """답 호출마다 차례로 다른 답을 준다. 보낸 글도 남긴다."""
    harness, service, calls = service_with([missing(*names)])
    sent, send = [], harness.transport.post_json

    def post_json(**options):
        text = json.dumps(options["payload"], ensure_ascii=False)
        if in_payload(MISSING_ANSWER_RULE) in text or in_payload(DOCUMENT_AGAIN_RULE) in text:
            reply = replies[min(len(sent), len(replies) - 1)]
            sent.append(text)
            if isinstance(reply, Exception):
                raise reply
            harness.transport.answer_text, harness.transport.insufficient = reply.get("answer", GOOD), reply.get("insufficient", False)
            harness.transport.cited = reply.get("cited", [LOCAL])
        return send(**options)

    harness.transport.post_json = post_json
    return harness, service, sent


@pytest.mark.parametrize(("first", "kind"), [
    ({"insufficient": True, "answer": "근거에 없습니다.", "cited": []}, "insufficient"),
    ({"answer": "아니요."}, "empty"),
    ({"answer": "\"rule_id\": 해당하므로 지급합니다."}, "internal_value"),
])
def test_a_discarded_document_answer_is_tried_once_more_before_asking(first, kind):
    harness, service, sent = answering(first, {})
    harness.ask(service, question=QUESTION)
    saved = harness.repository.persisted["result"]
    assert saved.answer == f"{GOOD}\n\n{document_notice((NAME,))}" and not saved.insufficient
    assert [item.chunk.chunk_id for item in harness.repository.persisted["external_citations"]] == [LOCAL]
    assert len(sent) == 2
    assert in_payload(MISSING_ANSWER_RULE) in sent[0] and in_payload(MISSING_ANSWER_RULE) not in sent[1]
    assert sent[1] == sent[0].replace(in_payload(MISSING_ANSWER_RULE), in_payload(DOCUMENT_AGAIN_RULE))  # 근거와 나머지 지시는 그대로다
    assert harness.guard_audits == [{"kind": kind, "run_id": "run-a", "replaced_with": "second_answer", "again": "answered"}]


def test_it_asks_when_the_second_answer_is_discarded_too():
    harness, service, sent = answering({"insufficient": True, "answer": "근거에 없습니다.", "cited": []})
    harness.ask(service, question=QUESTION)
    saved = harness.repository.persisted["result"]
    assert saved.answer.startswith(MISSING_PREFIX) and saved.insufficient and len(sent) == 2
    assert harness.guard_audits == [{"kind": "insufficient", "run_id": "run-a", "replaced_with": "rule_notice", "again": "insufficient"}]


def test_a_good_first_answer_is_not_asked_again():
    harness, service, sent = answering({})
    harness.ask(service, question=QUESTION)
    assert len(sent) == 1 and harness.guard_audits == []


def test_a_failed_second_call_keeps_the_first_result():
    """두 번째 호출이 실패해도 질문은 오류가 되지 않는다."""
    harness, service, sent = answering({"insufficient": True, "answer": "근거에 없습니다.", "cited": []}, RuntimeError("secret detail"))
    harness.ask(service, question=QUESTION)
    assert harness.repository.persisted["result"].answer.startswith(MISSING_PREFIX) and len(sent) == 2
    [record] = harness.guard_audits
    assert record["again"] == "error" and "secret" not in json.dumps(record)


def test_nothing_is_sent_again_without_approval():
    harness, service, sent = answering({"insufficient": True, "answer": "근거에 없습니다.", "cited": []}, {})
    allow = harness.egress.authorize_plan
    harness.egress.authorize_plan = lambda context, selection, payload: in_payload(DOCUMENT_AGAIN_RULE).encode() not in payload and allow(context, selection, payload)
    harness.ask(service, question=QUESTION)
    assert harness.repository.persisted["result"].answer.startswith(MISSING_PREFIX) and len(sent) == 1
    assert harness.guard_audits[0]["again"] == "not_allowed"


def test_an_answer_that_failed_the_evidence_check_twice_is_not_tried_a_third_time():
    harness, service, sent = answering({"cited": ["ext-unknown"]})
    harness.ask(service, question=QUESTION)
    assert harness.repository.persisted["result"].answer.startswith(MISSING_PREFIX) and len(sent) == 2
    [record] = harness.guard_audits
    assert record["kind"].startswith("TEXT_GENERATION_") and (record["replaced_with"], record["again"]) == ("rule_notice", "already_retried")


@pytest.mark.parametrize("first", [{"insufficient": True, "answer": "", "cited": []}, {"cited": ["ext-unknown"]}])
def test_an_empty_or_miscited_answer_is_retried_as_a_document_question(first):
    """이미 있던 1회 다시 만들기를 쓰므로 호출은 늘지 않는다."""
    harness, service, sent = answering(first, {})
    harness.ask(service, question=QUESTION)
    assert harness.repository.persisted["result"].answer.startswith(GOOD) and len(sent) == 2
    assert in_payload(DOCUMENT_AGAIN_RULE) in sent[1] and in_payload(MISSING_ANSWER_RULE) not in sent[1]


def test_an_answer_with_wrong_values_is_retried_under_the_same_rule():
    harness, service, sent = answering({"answer": "9999일 뒤에 효력이 없습니다."}, {})
    harness.ask(service, question=QUESTION)
    assert harness.repository.persisted["result"].answer.startswith(GOOD) and len(sent) == 2
    assert in_payload(MISSING_ANSWER_RULE) in sent[1]


def test_the_audit_record_never_carries_the_answer():
    harness, service, _ = answering({"answer": "\"rule_id\": 해당하므로 지급합니다."})
    harness.ask(service, question=QUESTION)
    assert harness.guard_audits and "지급" not in json.dumps(harness.guard_audits, ensure_ascii=False)
    assert harness.audits[0]["reason"] == DOCUMENT_REASON


@pytest.mark.parametrize("items", [
    "- 사망 이외의 원인으로 주계약의 보험금 지급사유가 발생한 경우에는 특약 효력 유지",
    "- 사망 외 원인으로 주계약이 소멸: 특약 유지 (601쪽)",
    "- 약관 제3조: 3개월 안에 신청하면 효력 유지",
    "- 약관 제3조\n- 심신박약자가 의사능력이 있는 때",
    "1. 제2-13조 제2항 단서, 만 15세 미만은 제외",
    "- 주계약 소멸 사유가 사망이 아님",
])
def test_a_list_that_carries_a_condition_or_exception_is_kept(items):
    """M06: 근거 제목 아래 적은 예외까지 지워져 「다만 예외가 있습니다.」로 끝날 수 있었다."""
    answer = f"특약도 효력이 없습니다. 다만 예외가 있습니다.\n\n**근거:**\n{items}"
    assert strip_closing_evidence_list("특약도 없어지나요?", answer) == answer


@pytest.mark.parametrize("items", ["- 상해보험 약관 12쪽\n- 표준약관 제3조", "67쪽, 85쪽", "- 2024년 상해보험 보통약관 601쪽", "1. 별표 2 장해분류표"])
def test_a_plain_list_of_places_is_still_dropped(items):
    assert strip_closing_evidence_list("특약도 없어지나요?", f"효력이 없습니다.\n\n**근거:**\n{items}") == "효력이 없습니다."


def test_the_comparison_record_keeps_why_an_answer_was_discarded():
    from daon2_user_api.answer_comparison import ONTOLOGY, ArmRun
    from daon2_user_api.answer_comparison_store import arm_record
    record = {"kind": "insufficient", "replaced_with": "rule_notice", "again": "insufficient"}
    assert arm_record(ArmRun(ONTOLOGY, discarded=(record,)))["discarded"] == [record]
    assert arm_record(ArmRun(ONTOLOGY))["discarded"] == []
