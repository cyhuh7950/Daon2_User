"""모델이 한글 낱말에 엉뚱한 영문을 붙여 쓴 답을 한 번만 다시 쓰게 한다(2026-12-22)."""
from __future__ import annotations

import json
import unittest
from dataclasses import replace

from daon2_user_api.operations_telemetry import reported_cost_from_usage
from daon2_user_api.question_answering import GroundedTextResult
from daon2_user_api.question_answerability import NO_BASIS, Verdict
from daon2_user_api.question_broken_words import BROKEN_WORD_RULE, has_broken_word
from test_question_external_evidence import AnswerRetryTests, _PlanEgress, _SequenceTransport, local

CLEAN = ("보장 내용입니다", ["ext-b1"])
BROKEN = ("보장_signer 내용입니다", ["ext-b1"])


class BrokenWordTests(unittest.TestCase):
    def test_words_seen_in_real_answers_are_broken(self):
        for answer in ("회사는 이러한 계약_signer 명의변경 신청을 승낙합니다.", "가동상태를monitoring한 뒤", "최소 지분율silver는 10% 이상",
                       "보장 내용은 signer_계약 입니다", "승낙한 계약_signer.다음"):
            with self.subTest(answer):
                self.assertTrue(has_broken_word(answer, ""))

    def test_ordinary_writing_is_not_broken(self):
        for answer in ("API를 호출합니다", "보험료(premium)를 냅니다", "면적 10㎡, 무게 3kg입니다", "Daon2-User는 앱입니다",
                       "보고서_final.pdf 파일", "주소는https://example.com 입니다", "계약자 A와 B", "항목_이름", "제1조·제2조", "약관PDF를 봅니다", "길이는 약5cm입니다", ""):
            with self.subTest(answer):
                self.assertFalse(has_broken_word(answer, ""))

    def test_words_the_question_or_evidence_uses_are_kept(self):
        self.assertFalse(has_broken_word("컬럼은 계약_signer 입니다", "계약_signer 컬럼"))
        self.assertFalse(has_broken_word("상태를monitoring한", "Monitoring 절차"))
        self.assertTrue(has_broken_word("상태를monitoring한", "monitoringtool 절차"))


    def test_english_word_nobody_used_is_broken(self):
        for answer in ("무해약환급금 Goldstone형은 지급되지 않습니다", "상품과 consumer 유형에 따라 다릅니다", "해당 상품의 Detail에 따라 다릅니다", "약관 Detail"):
            with self.subTest(answer):
                self.assertTrue(has_broken_word(answer, "보험 약관의 상품 유형"))

    def test_english_the_question_evidence_or_rules_use_is_kept(self):
        for word in ("Goldstone", "consumer", "Detail"):
            with self.subTest(word):
                self.assertFalse(has_broken_word(f"상품의 {word}에 따라", f"상품 {word.upper()} 안내"))

    def test_intended_english_is_kept(self):
        for answer in ("보험료(premium)를 냅니다", "계약자(the policyholder)입니다", "PDF와 API, USB를 씁니다", "일상생활 기본동작(ADLs) 장해, ADLs 제한", "The policy covers surgery.", "약관은 www.example.com 과 report.docx 에 있습니다",
                       "문의는 help@example.com 입니다", "Python, Java, Kotlin, Swift를 비교합니다", "kg 단위", "혈압 140 mmHg, 열량 2,000 kcal", "보험료（premium）와 보험료[premium]", "OracleDB를 Oracle 기반으로", "`select` 문을 씁니다"):
            with self.subTest(answer):
                self.assertFalse(has_broken_word(answer, "비교해 주세요 OracleDB"))

    def test_question_about_english_is_kept(self):
        self.assertFalse(has_broken_word("영어로는 Thank you 입니다", "감사합니다를 영어로 알려 주세요"))

    def test_missing_space_after_a_sentence_is_not_a_file_name(self):
        self.assertTrue(has_broken_word("지급하지 않습니다.Goldstone형은 다릅니다", "보험"))

    def test_long_answer_without_spaces_is_checked_quickly(self):
        import time
        started = time.perf_counter()
        for unit in ("가", "-", "a_", "(", "`", "a.", "a@"):
            has_broken_word(unit * (8000 // len(unit)), "")
        self.assertLess(time.perf_counter() - started, 2)


class BrokenWordRetryTests(unittest.TestCase):
    service, ask = AnswerRetryTests.service, AnswerRetryTests.ask

    @property
    def answer(self):
        return self.repository.persisted["result"].answer

    def test_broken_answer_is_written_once_more(self):
        self.ask(self.service(BROKEN, CLEAN))
        self.assertEqual((self.transport.calls, self.answer), (2, CLEAN[0]))
        first, second = (json.dumps(item, ensure_ascii=False) for item in self.transport.payloads)
        self.assertNotIn(BROKEN_WORD_RULE, first)
        self.assertIn(BROKEN_WORD_RULE, second)

    def test_unknown_english_word_is_written_once_more(self):
        self.ask(self.service(("보장 Goldstone 내용", ["ext-b1"]), CLEAN))
        self.assertEqual((self.transport.calls, self.answer), (2, CLEAN[0]))

    def test_words_of_the_instructions_are_known(self):
        self.ask(self.service(("보장 내용은 evidence 기준입니다", ["ext-b1"]), CLEAN))
        self.assertEqual(self.transport.calls, 1)

    def test_clean_answer_is_not_requested_again(self):
        self.ask(self.service(CLEAN, CLEAN))
        self.assertEqual(self.transport.calls, 1)

    def test_first_answer_stays_when_the_second_is_not_better(self):
        for name, second in {"broken": ("다시_signer 내용", ["ext-b1"]), "rejected": ("보장 금액은 999만원입니다", ["ext-b1"])}.items():
            with self.subTest(name):
                self.ask(self.service(BROKEN, second, CLEAN))
                self.assertEqual((self.transport.calls, self.answer), (2, BROKEN[0]))

    def test_first_answer_stays_when_the_provider_fails(self):
        self.ask(self.service(BROKEN))  # 두 번째 호출은 줄 답이 없어 실패한다
        self.assertEqual((self.transport.calls, self.answer), (2, BROKEN[0]))

    def test_first_answer_stays_without_egress_permission(self):
        self.ask(self.service(BROKEN, CLEAN, egress=_PlanEgress(False)))
        self.assertEqual((self.transport.calls, self.answer), (1, BROKEN[0]))

    def test_answer_retried_for_grounding_is_not_retried_again(self):
        self.ask(self.service(("보장 금액은 999만원입니다", ["ext-b1"]), BROKEN, CLEAN))
        self.assertEqual((self.transport.calls, self.answer), (2, BROKEN[0]))

    def test_source_only_answer_is_also_written_again(self):
        service = self.service(("보험 금액_signer 정보는 약관에 있습니다", ["chunk-1"]), ("보험 금액 정보는 약관에 있습니다", ["chunk-1"]), found=(), chunks=(local(1),))
        service.ask(self_ctx(), source_id="source-cp3", source_version_id="source-version-cp3", question="보장 범위는 어떻게 되나요?", run_id="run-a")
        self.assertEqual((self.transport.calls, self.answer), (2, "보험 금액 정보는 약관에 있습니다"))


def self_ctx():
    from test_question_external_evidence import CTX
    return CTX


class CostAndUsageTests(unittest.TestCase):
    """비용 장부 실행은 호출 하나에 장부 하나이므로 다시 부르지 않는다. 다시 쓴 답에는 두 호출의 토큰을 합쳐 남긴다."""

    def run_generate(self, session, results, verdict=None, recheck=None):
        from daon2_user_api.question_answering_service import QuestionAnsweringService
        service, calls = object.__new__(QuestionAnsweringService), []

        def generate(prepared, *, general, session):
            calls.append(prepared)
            if isinstance(results[len(calls) - 1], Exception):
                raise results[len(calls) - 1]
            return results[len(calls) - 1]

        service._generate_with_run_cost, service._egress = generate, _PlanEgress()
        trace: dict[str, object] = {}
        return service._generate_answer(self_ctx(), _prepared(), session, True, trace, verdict, recheck), len(calls), trace

    def test_cost_ledger_run_keeps_the_first_answer(self):
        first = GroundedTextResult(BROKEN[0], ("ext-b1",), False, {"total_tokens": 10})
        self.assertEqual(self.run_generate(object(), [first])[:2], (first, 1))

    def test_usage_of_both_calls_is_added(self):
        first = GroundedTextResult(BROKEN[0], ("ext-b1",), False, {"total_tokens": 10, "prompt_tokens": 7})
        result, calls, trace = self.run_generate(None, [first, replace(first, answer=CLEAN[0], usage={"total_tokens": 5})])
        self.assertEqual((result.answer, dict(result.usage), calls, trace), (CLEAN[0], {"total_tokens": 15, "prompt_tokens": 7}, 2, {"retried": True}))

    def test_unused_second_answer_still_counts(self):
        first = GroundedTextResult(BROKEN[0], ("ext-b1",), False, {"total_tokens": 10})
        result = self.run_generate(None, [first, replace(first, usage={"total_tokens": 5})])[0]
        self.assertEqual((result.answer, dict(result.usage)), (BROKEN[0], {"total_tokens": 15}))

    def test_reported_cost_is_added_or_left_unknown(self):
        def paid(cost, currency="USD"):
            return GroundedTextResult(BROKEN[0], ("ext-b1",), False, {}, reported_cost_from_usage({"cost": cost, "currency": currency}))
        for second, expected in ((paid("0.02"), "0.03"), (paid("0.02", "KRW"), None), (replace(paid("0.02"), reported_cost=None), None)):
            with self.subTest(expected=expected):
                cost = self.run_generate(None, [paid("0.01"), replace(second, answer=CLEAN[0])])[0].reported_cost
                self.assertEqual(cost and str(cost.amount), expected)

    def test_cost_is_unknown_when_the_second_call_fails(self):
        first = GroundedTextResult(BROKEN[0], ("ext-b1",), False, {}, reported_cost_from_usage({"cost": "0.01", "currency": "USD"}))
        result, calls, _ = self.run_generate(None, [first, ValueError("TEXT_GENERATION_GROUNDING_INVALID")])
        self.assertEqual((result.answer, result.reported_cost, calls), (BROKEN[0], None, 2))

    def test_second_answer_the_guard_would_drop_is_not_used(self):
        first = GroundedTextResult("계약_signer 신청은 서면으로 합니다.", ("ext-b1",), False, {})
        for searched, text in ((True, "네, 신청은 서면으로 합니다. 확인하세요."), (False, "신청은 서면으로 합니다. cited_chunk_ids: ext-b1")):
            with self.subTest(text):
                self.assertEqual(self.run_generate(None, [first, replace(first, answer=text)], Verdict(NO_BASIS, searched=searched))[0].answer, first.answer)

    def test_much_shorter_second_answer_is_not_used(self):
        first = GroundedTextResult("계약_signer 신청은 서면으로 합니다. 신청서는 회사에 냅니다.", ("ext-b1",), False, {})
        self.assertEqual(self.run_generate(None, [first, replace(first, answer="서면")])[0].answer, first.answer)

    def test_evidence_is_not_sent_again_after_access_is_withdrawn(self):
        def recheck():
            raise RuntimeError("revoked")
        first = GroundedTextResult(BROKEN[0], ("ext-b1",), False, {})
        self.assertEqual(self.run_generate(None, [first], None, recheck)[:2], (first, 1))

    def test_grounded_answer_is_not_replaced_by_an_insufficient_one(self):
        first = GroundedTextResult(BROKEN[0], ("ext-b1",), False, {})
        self.assertEqual(self.run_generate(None, [first, replace(first, answer="근거 부족", cited_chunk_ids=(), insufficient=True)])[0].answer, BROKEN[0])
        self.assertEqual(self.run_generate(None, [first, replace(first, answer=CLEAN[0], repaired=True)])[0].answer, BROKEN[0])


def _prepared():
    from daon2_user_api.question_answering import GroundedQuestionRequest
    from daon2_user_api.question_answering_service import QuestionAdapterRegistry
    request = GroundedQuestionRequest("보장 범위는 어떻게 되나요?", (local(1),), "trace-a")
    return QuestionAdapterRegistry.Prepared(selection=None, adapter=None, request=request,
                                            provider_payload={"messages": [{"role": "system", "content": "s"}, {"role": "user", "content": "u"}]})


if __name__ == "__main__":
    unittest.main()
