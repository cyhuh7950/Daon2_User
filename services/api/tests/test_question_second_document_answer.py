"""규칙이 사실 부족으로 멈춰 문서로 쓴 답이 버려지면, 되묻기 전에 문서만 볼 때처럼 한 번 더 답한다(2027-01-02, M02)."""
import json

import pytest

from daon2_user_api.document_understanding_adapter import DocumentUnderstandingError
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
    assert record["again"] == "RuntimeError" and "secret" not in json.dumps(record)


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
    assert record["kind"].startswith("TEXT_GENERATION_") and (record["replaced_with"], record["again"]) == ("rule_notice", "TEXT_GENERATION_GROUNDING_INVALID")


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


def test_the_record_keeps_the_first_cause_when_the_retry_fails_for_another_reason():
    harness, service, sent = answering({"cited": ["ext-unknown"]}, DocumentUnderstandingError("UNDERSTANDING_PROVIDER_UNAVAILABLE"))
    harness.ask(service, question=QUESTION)
    assert len(sent) == 2 and harness.repository.persisted["result"].answer.startswith(MISSING_PREFIX)
    assert harness.guard_audits == [{"kind": "TEXT_GENERATION_GROUNDING_INVALID", "run_id": "run-a", "replaced_with": "rule_notice", "again": "UNDERSTANDING_PROVIDER_UNAVAILABLE"}]


def test_the_audit_record_never_carries_the_answer():
    harness, service, _ = answering({"answer": "\"rule_id\": 해당하므로 지급합니다."})
    harness.ask(service, question=QUESTION)
    assert harness.guard_audits and "지급" not in json.dumps(harness.guard_audits, ensure_ascii=False)
    assert harness.audits[0]["reason"] == DOCUMENT_REASON


KEPT = """- 사망 이외의 원인으로 주계약의 보험금 지급사유가 발생한 경우에는 특약 효력 유지
- 사망 외 원인으로 주계약이 소멸: 특약 유지 (601쪽)
- 약관 제3조: 3개월 안에 신청하면 효력 유지
- 심신박약자가 의사능력이 있는 때
1. 제2-13조 제2항 단서, 만 15세 미만은 제외
- 주계약 소멸 사유가 사망이 아님
- 자살: 2년 경과 후 지급 (약관 제5조)
- 약관 제5조: 계약일부터 2년이 지난 뒤 자살은 지급
- 약관 제7조: 음주운전 면책
- 약관 제7조: 90일 대기기간 적용
- 약관 제9조: 1년 내 진단 시 절반 감액
- 약관 601쪽: 이혼 시 특약 소멸, 신청 시 존속
- 약관 제5조: 고의 사고는 면책
- 약관 제5조: 가입 2년 후 자살은 보장
- 제17조: 청약일부터 30일 내 철회
- 제3조: 90일 지난 뒤 암 진단부터 보장
- 약관 제3조: 계약 전 알릴 의무 위반 시 해지
- 약관 12쪽: 음주운전 사고는 보장 안 됨
- 제4조: 단 상해로 인한 것은 보장
- 제4조: 한도는 연간 5천만원
- 주계약 사망 시 특약 소멸, 601쪽
- 주계약 사망 시 특약 소멸 약관 601쪽
- 약관 제3조(다만 신청하면 유지)
- 약관 제3조: 지급합니다 (12쪽).
- 약관 제7조: 피보험자의 고의 사고 제외 기준
- 약관 제4조: 입원 첫날도 보장
- 주계약이 해지되더라도 특약은 살아 있음: 약관 22쪽
- 주계약 해지와 무관하게 특약 효력 보유: 약관 22쪽
- 배우자 특약은 이혼과 동시에 종료, 특약 약관 22쪽
- 고의 사고, 음주운전, 무면허운전: 보통약관 12쪽
- 부활 기한 3년 - 보통약관 27쪽
- 자기부담금 20퍼센트: 실손의료보험 표준약관 17쪽
- 음주운전은 보험금 지급 거절 사유 (제5조)
- 사망보험금 수익자는 법정상속인: 약관 제11조
- 계약 해지(단, 특약은 유지) 특약 약관 22쪽
- 주계약 해지(특약은 유지) 특약 약관 22쪽
- 고의 사고(지급 제외) 보험약관 22쪽
- 제5조(2년 이내 자살은 면책)
- 제12조(주계약 해지 시 특약도 해지됨)
- 보험약관 22쪽(특약만 따로 살아 있음)
- 보험약관 22쪽 (음주운전 배제)
- 배우자 자격상실, 약관 12쪽
- 주택화재: 약관 12쪽
- 3조 원 한도
- 제8조(신청하면 특약 존속)
- 제5조(심신상실 자살 예외)
- 제5조(자살 2년 후 지급)
- 제5조(고의 사고 지급 거절)
- 제9조(1년 안 진단 50% 감액)
- 제11조(예외: 응급 후송)
- 보통약관 제19조(배우자 사망 후 자녀 보장 지속)
- 제8조(존속), 제9조(소멸)
- 제3조(90일 대기기간)
- 신청하면 특약 존속 (rule_id: R-1)
- 특약 유지 조항 약관 14쪽
- 음주운전 면책 조항, 약관 제5조"""
DROPPED = """- 상해보험 약관 12쪽
- 표준약관 제3조
67쪽, 85쪽
- 2024년 상해보험 보통약관 601쪽
1. 별표 2 장해분류표
- 제2-10조 피보험자 범위 관련 약관 (효력 상실 규정)
- 제5조(보험금을 지급하지 않는 사유)
- 보통약관 제5조(보험금을 지급하지 않는 사유) 12쪽
- 제4조(보상하지 않는 손해)
- 제26조(보험료 납입이 연체되는 경우 납입최고와 계약의 해지)
- 제3조(특약이 소멸되는 때)
- 제8조(만 15세 미만자의 계약)
- 제2-13조 제2항 단서
- 무배당 100세보장 암보험 약관 33쪽
- 80세만기 상해보험 보통약관 제3조
- 상품설명서
- 상품설명서 67페이지
- 상품설명서 p.67
- 사업방법서
- 장해분류표
- 가나생명 e정기보험 상품요약서
- 보험업감독규정
- 상해보험 12p
- 무배당 상해보험(만15세 이하) 약관 3쪽
- 효력 상실 규정 (rule_id)
- "rule_id": "R-1"
- **약관 제3조**
- 약관, 제3조 제1항, 12-13쪽
- 약관 제3조(보험금의 지급사유), 제4조
- : 효력 상실 규정
- 약관 제5조와 제6조
- 약관 제5조, 제6조 및 제7조
- 약관 41, 43쪽
- 약관 12쪽 상단
- 약관 12쪽의 표
- 약관 12쪽 제3조 본문
- 가나생명 약관.pdf 12쪽
- 상법 제731조
- 무배당 후유장해특약 약관 3쪽
- 상해보험 (무) 약관 3쪽
- 약관 제3조(특약의 소멸)
- 제7조(계약 전 알릴 의무)
- 제20조(보험료의 납입 등)
- 제6조(보험금 지급에 관한 세부기준)"""


@pytest.mark.parametrize("item", KEPT.split("\n"))
def test_a_list_that_carries_a_condition_or_exception_is_kept(item):
    """M06: 근거 제목 아래 적은 예외까지 지워져 「다만 예외가 있습니다.」로 끝날 수 있었다."""
    for items in (item, f"- 상해보험 약관 12쪽\n{item}"):
        answer = f"특약도 효력이 없습니다. 다만 예외가 있습니다.\n\n**근거:**\n{items}"
        assert strip_closing_evidence_list("특약도 없어지나요?", answer) == answer


@pytest.mark.parametrize("item", DROPPED.split("\n"))
def test_a_plain_list_of_places_is_still_dropped(item):
    assert strip_closing_evidence_list("특약도 없어지나요?", f"효력이 없습니다.\n\n**근거:**\n{item}") == "효력이 없습니다."


@pytest.mark.parametrize(("first", "kind"), [({"cited": ["ext-unknown"]}, "TEXT_GENERATION_GROUNDING_INVALID"), ({"answer": "9999일 뒤에 효력이 없습니다."}, "TEXT_GENERATION_GROUNDING_INVALID")])
@pytest.mark.parametrize(("second", "again", "shown"), [({"insufficient": True, "answer": "근거에 없습니다.", "cited": []}, "insufficient", "rule_notice"), ({}, "answered", "second_answer")])
def test_an_answer_that_failed_the_evidence_check_is_recorded_with_what_the_retry_gave(first, kind, second, again, shown):
    harness, service, sent = answering(first, second)
    harness.ask(service, question=QUESTION)
    assert len(sent) == 2 and harness.guard_audits == [{"kind": kind, "run_id": "run-a", "replaced_with": shown, "again": again}]


def test_a_broken_word_in_a_discarded_answer_does_not_use_up_the_second_try(monkeypatch):
    from daon2_user_api import question_answering_service as module
    monkeypatch.setattr(module, "has_broken_word", lambda text, _known: "깨진" in text)
    harness, service, sent = answering({"insufficient": True, "answer": "깨진 말입니다.", "cited": []}, {})
    harness.ask(service, question=QUESTION)
    assert harness.repository.persisted["result"].answer.startswith(GOOD) and len(sent) == 2
    assert in_payload(DOCUMENT_AGAIN_RULE) in sent[1]


def test_the_second_instruction_keeps_the_safeguards_of_the_first():
    """M03·M04·N06: 옆 항목의 단서, 다른 보장의 기준, 말만 비슷한 다른 대상으로 답하지 않게 한 문장은 두 번째에도 있다."""
    for sentence in ("a proviso of a neighbouring numbered item is not an exception to this one", "A criterion that belongs to one particular coverage or rider is not a general rule"):
        assert sentence in MISSING_ANSWER_RULE and sentence in DOCUMENT_AGAIN_RULE
    assert "only shares words with the question does not answer it" in DOCUMENT_AGAIN_RULE


def test_the_comparison_record_keeps_why_an_answer_was_discarded():
    from daon2_user_api.answer_comparison import ONTOLOGY, ArmRun
    from daon2_user_api.answer_comparison_store import arm_record
    record = {"kind": "insufficient", "replaced_with": "rule_notice", "again": "insufficient"}
    assert arm_record(ArmRun(ONTOLOGY, discarded=(record,)))["discarded"] == [record]
    assert arm_record(ArmRun(ONTOLOGY))["discarded"] == []
