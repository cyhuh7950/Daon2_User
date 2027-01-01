"""질문 하나가 쓴 모델 호출 수·토큰·시간이 성공하든 실패하든 빠짐없이 남는다."""
import unittest
from unittest import mock

from daon2_user_api import question_answering_service as service_module
from daon2_user_api.audit import _validate_projection
from daon2_user_api.question_answering_service import QuestionAnsweringService
from daon2_user_api.question_timing import AnswerTiming, MeteredTransport
from test_question_answer_timeout import EVIDENCE, Transport, unavailable
from test_question_answering_service import FakeCredential, FakeIndex, FakeRepository, PersonalCredentialFallbackResolver
from test_question_broken_words import CLEAN
import test_question_external_evidence as external_base
import test_question_mixed_parts as mixed_base
from test_question_external_evidence import CTX
from test_question_coverage_evidence import row
from test_question_mixed_parts import HOURS, MIXED, OTHER, PHONE


def tokens(asked, wrote):
    return {"prompt_tokens": asked, "completion_tokens": wrote, "total_tokens": asked + wrote}


class ModelCallTests(unittest.TestCase):
    service, ask = external_base.AnswerRetryTests.service, external_base.AnswerRetryTests.ask
    BAD, GOOD = external_base.AnswerRetryTests.BAD, external_base.AnswerRetryTests.GOOD

    def run_with(self, service, usages, ask):
        """답 호출마다 공급자가 알려 준 토큰을 붙인다. 예외를 주면 그 호출이 실패한다."""
        post, records, left = self.transport.post_json, [], list(usages)

        def metered(**kwargs):
            usage = left.pop(0)
            if isinstance(usage, Exception):
                raise usage
            return {**post(**kwargs), **({} if usage is None else {"usage": usage})}

        self.transport.post_json = metered
        service.set_timing_audit(lambda context, record: records.append(record))
        self.error = None
        try:
            ask()
        except Exception as error:  # noqa: BLE001
            self.error = error
        (record,) = records
        self.assertIsNotNone(_validate_projection(record, "metadata"))
        return record["model_calls"]

    def retry(self, answers, usages):
        service = self.service(*answers)
        return self.run_with(service, usages, lambda: self.ask(service))

    def test_both_calls_are_counted_when_the_first_answer_was_rejected(self):
        calls = self.retry((self.BAD, self.GOOD), (tokens(100, 10), tokens(120, 20)))
        self.assertEqual({key: calls["first_answer"][key] for key in ("calls", "failed", "input_count", "output_count", "unmeasured")},
                         {"calls": 1, "failed": 0, "input_count": 100, "output_count": 10, "unmeasured": 0})
        self.assertEqual((calls["rewrite"]["calls"], calls["rewrite"]["input_count"]), (1, 120))
        self.assertEqual(dict(self.repository.persisted["result"].usage), tokens(220, 30))

    def test_a_question_that_ends_in_an_error_still_counts_both_calls(self):
        calls = self.retry((self.BAD, self.BAD), (tokens(100, 10), tokens(120, 20)))
        self.assertIsNotNone(self.error)
        self.assertEqual((calls["first_answer"]["output_count"], calls["rewrite"]["output_count"]), (10, 20))

    def test_unknown_usage_is_not_reported_as_zero(self):
        calls = self.retry((CLEAN,), (None,))
        self.assertEqual((calls["first_answer"]["calls"], calls["first_answer"]["unmeasured"]), (1, 1))
        self.assertIsNone(calls["first_answer"]["input_count"])

    def test_a_call_that_never_answered_is_counted_as_failed(self):
        calls = self.retry((self.BAD, self.GOOD), (tokens(100, 10), unavailable(timed_out=True)))
        self.assertIsNotNone(self.error)
        self.assertEqual({key: calls["rewrite"][key] for key in ("calls", "failed", "unmeasured")}, {"calls": 1, "failed": 1, "unmeasured": 1})

    def test_the_cost_is_unknown_when_one_call_did_not_report_it(self):
        priced = {**tokens(100, 10), "cost": "0.5", "currency": "USD"}
        self.retry((self.BAD, self.GOOD), (tokens(100, 10), priced))
        self.assertIsNone(self.repository.persisted["result"].reported_cost)
        self.retry((self.BAD, self.GOOD), (priced, priced))
        self.assertEqual(str(self.repository.persisted["result"].reported_cost.amount), "1.0")

    def test_calls_made_before_the_answer_are_counted_apart(self):
        service = QuestionAnsweringService(PersonalCredentialFallbackResolver(), FakeRepository(), FakeIndex(EVIDENCE), FakeCredential(),
                                           Transport(unavailable()), mock.Mock(authorize_plan=lambda *a: True))
        timing = AnswerTiming(lambda: 1.0)
        service._searching(timing, lambda: service._ask_pre_call(CTX, "질문", "지시", "글"))
        self.assertEqual({key: timing.record("run", "x")["model_calls"]["search"][key] for key in ("calls", "failed")}, {"calls": 1, "failed": 1})

    def test_calls_made_for_the_approval_are_carried_to_the_answer(self):
        first = AnswerTiming(lambda: 1.0)
        first.run("search", lambda: MeteredTransport(mock.Mock(post_json=lambda **_: {"usage": tokens(5, 1)})).post_json())
        later = AnswerTiming(lambda: 1.0, None, first)
        self.assertEqual(later.record("run", "x")["model_calls"]["search"]["input_count"], 5)

    def test_calls_made_long_before_the_password_check_are_kept(self):
        """비밀번호 확인이 늦어져도 승인 확인 때 부른 호출을 빠뜨리지 않는다."""
        for gap in (10, 240):
            clock, records = [1000.0], []
            planned = external_base.PlannedServiceTests()
            with mock.patch.object(service_module, "_answer_clock", lambda: clock[0]), mock.patch.object(service_module.time, "monotonic", lambda: clock[0]):
                service = planned.service()
                service.set_timing_audit(lambda _context, record: records.append(record))

                def approve():
                    service.prepare_authorization(CTX, source_id=None, source_version_id=None, question=external_base.QUESTION, context_mode="general_ungrounded", run_id="run-a")
                approve()
                clock[0] += gap
                approve()
                planned.transport.calls = 1
                planned.ask(service)
            sent = len(planned.transport.payloads) - 1  # 마지막 하나는 답변이다
            self.assertEqual(records[-1]["model_calls"]["search"]["calls"], sent, gap)

    def test_a_question_left_after_the_approval_check_is_recorded(self):
        """비밀번호 확인을 그만둔 질문이 부른 호출도, 다음 질문이 올 때 한 번만 남긴다."""
        for later in ("run-a", "run-b"):
            clock, records = [1000.0], []
            planned = external_base.PlannedServiceTests()
            with mock.patch.object(service_module, "_answer_clock", lambda: clock[0]), mock.patch.object(service_module.time, "monotonic", lambda: clock[0]):
                service = planned.service()
                service.set_timing_audit(lambda context, record: records.append((context, record)))
                for run_id in ("run-a", later):
                    service.prepare_authorization(CTX, source_id=None, source_version_id=None, question=external_base.QUESTION, context_mode="general_ungrounded", run_id=run_id)
                    clock[0] += 1900
            ((context, record),) = records
            self.assertEqual((context, record["run_id"], record["result"], record["model_calls"]["search"]["calls"]), (CTX, "run-a", "QUESTION_NOT_CONTINUED", 1))
            _validate_projection(record, "metadata")

    def test_calls_survive_a_second_request_that_fails_before_searching(self):
        records, planned = [], external_base.PlannedServiceTests()
        service = planned.service()
        service.set_timing_audit(lambda _context, record: records.append(record))

        def approve():
            service.prepare_authorization(CTX, source_id=None, source_version_id=None, question=external_base.QUESTION, context_mode="general_ungrounded", run_id="run-a")
        approve()
        with mock.patch.object(service, "_question_tools", side_effect=service_module.QuestionAnsweringError("QUESTION_TOOLS_UNAVAILABLE")):
            with self.assertRaises(service_module.QuestionAnsweringError):
                approve()
        self.assertEqual([(record["result"], record["model_calls"]["search"]["calls"]) for record in records], [("QUESTION_TOOLS_UNAVAILABLE", 1)])

    def test_overlapping_approval_checks_share_their_calls(self):
        first = AnswerTiming(lambda: 1.0)
        second = AnswerTiming(lambda: 1.0, None, first)
        transport = MeteredTransport(mock.Mock(post_json=lambda **_: {"usage": tokens(1, 1)}))
        first.run("search", transport.post_json)
        second.run("search", transport.post_json)
        self.assertEqual(second.record("run", "completed")["model_calls"]["search"]["calls"], 2)

    def test_usage_is_saved_under_the_names_the_summary_reads(self):
        for response, saved in (
                ({"prompt_eval_count": 120, "eval_count": 15, "usage": {"cost": "0", "currency": "USD"}}, {"prompt_tokens": 120, "completion_tokens": 15}),
                ({"usage": {"input_tokens": 50, "output_tokens": 9, "total_tokens": 59}}, {"prompt_tokens": 50, "completion_tokens": 9, "total_tokens": 59})):
            timing = AnswerTiming(lambda: 1.0)
            timing.run("first_answer", MeteredTransport(mock.Mock(post_json=lambda **_: response)).post_json)
            usage, cost = timing.answer_usage()
            self.assertEqual({name: usage.get(name) for name in saved}, saved)
            self.assertEqual(cost is not None, "cost" in response["usage"])

    def test_other_providers_names_are_read(self):
        timing = AnswerTiming(lambda: 1.0)
        for reply in ({"usage": {"input_tokens": 7, "output_tokens": 2}}, {"prompt_eval_count": 7, "eval_count": 2}):
            timing.run("first_answer", lambda: MeteredTransport(mock.Mock(post_json_headers=lambda **_: reply)).post_json_headers())
        calls = timing.record("run", "x")["model_calls"]["first_answer"]
        self.assertEqual((calls["calls"], calls["input_count"], calls["output_count"]), (2, 14, 4))

    def test_local_model_tokens_are_saved_under_the_names_used_so_far(self):
        timing = AnswerTiming(lambda: 1.0)
        timing.run("first_answer", lambda: MeteredTransport(mock.Mock(post_json=lambda **_: {"prompt_eval_count": 120, "eval_count": 15})).post_json())
        self.assertEqual(timing.answer_usage()[0], {"prompt_tokens": 120, "completion_tokens": 15})


class QuotedAnswerCallTests(unittest.TestCase):
    build, ask, chunk, mixed = (getattr(mixed_base.MixedAnswerTests, name) for name in ("build", "ask", "chunk", "mixed"))
    run_with = ModelCallTests.run_with

    def test_an_answer_replaced_by_the_evidence_keeps_what_was_spent(self):
        bad, built = [("당직 전화 번호는 4821번이고 모두 9,999원입니다.", [self.chunk(1)])] * 2, self.build

        def build(*args):
            service = built(*args)
            post = self.transport.post_json
            self.transport.post_json = lambda **kwargs: {**post(**kwargs), "usage": tokens(100, 10)}
            return service

        with mock.patch.object(self, "build", build):
            self.mixed(bad, MIXED, [row(1, text=PHONE), row(2, text=HOURS), row(5, text=OTHER)])
        self.assertEqual(dict(self.repository.persisted["result"].usage), tokens(200, 20))


if __name__ == "__main__":
    unittest.main()
