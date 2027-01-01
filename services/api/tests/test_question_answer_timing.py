"""답이 늦거나 실패할 때 검색·첫 답변·재작성 가운데 어디서 시간이 걸렸고 처음에 무엇이 실패했는지 남긴다."""
import json
import unittest
from unittest import mock

from daon2_user_api.question_answering_service import QuestionAnsweringError, QuestionAnsweringService, QuestionContext
from test_question_answer_timeout import ASK, EVIDENCE, OnceOwnedEgress, Transport, unavailable
from test_question_answering_service import FakeCredential, FakeIndex, FakeRepository, PersonalCredentialFallbackResolver
from test_question_broken_words import BROKEN, CLEAN
from test_question_external_evidence import AnswerRetryTests

CLOCK = "daon2_user_api.question_answering_service._answer_clock"


class AnswerTimingTests(unittest.TestCase):
    CONTEXT = QuestionContext("tenant-cp3", "workspace-cp3", "actor-cp3", "trace-cp3", "policy-v1", "notebook-cp3")

    def run_question(self, *, error=None, search=0, answer=0, search_error=None, prepare=True, approve_first=False, audit=None):
        clock, records = [1000.0], []
        transport, index = Transport(error), FakeIndex(EVIDENCE)
        post, find = transport.post_json, index.search

        def slow_post(**kwargs):
            clock[0] += answer
            return post(**kwargs)

        def slow_find(*args, **kwargs):
            clock[0] += search
            if search_error is not None:
                raise search_error
            return find(*args, **kwargs)

        transport.post_json, index.search = slow_post, slow_find
        service = QuestionAnsweringService(PersonalCredentialFallbackResolver(), FakeRepository(), index, FakeCredential(),
                                           transport, OnceOwnedEgress(), concurrent_wait_seconds=0)
        service.set_timing_audit(audit or (lambda context, record: records.append(record)))
        self.error = None
        with mock.patch(CLOCK, lambda: clock[0]):
            try:
                if approve_first:
                    service.prepare_authorization(self.CONTEXT, **ASK)
                if prepare:
                    service.prepare_authorization(self.CONTEXT, **ASK)
                self.answer = service.ask(self.CONTEXT, **ASK)
            except Exception as caught:  # noqa: BLE001
                self.error = caught
        return records

    def test_a_good_answer_records_search_and_first_answer(self):
        (record,) = self.run_question(search=5, answer=70)
        self.assertIsNone(self.error)
        self.assertEqual(record, {
            "run_id": "run-timeout", "result": "completed", "total_seconds": 80.0, "first_error": None,
            "search": {"seconds": 10.0, "error": None}, "first_answer": {"seconds": 70.0, "calls": 1, "error": None}, "rewrite": None,
            "model_calls": {"first_answer": {"calls": 1, "failed": 0, "unmeasured": 1, "seconds": 70.0, "input_count": None, "output_count": None}}})

    def test_search_done_for_the_approval_is_kept_apart(self):
        (record,) = self.run_question(search=5, answer=1, approve_first=True)
        self.assertEqual((record["search"]["seconds"], record["approval_search_seconds"]), (10.0, 5.0))

    def test_a_timeout_in_the_first_answer_is_named(self):
        (record,) = self.run_question(answer=120, error=unavailable(timed_out=True))
        first = {"stage": "first_answer", "code": "UNDERSTANDING_PROVIDER_UNAVAILABLE", "timed_out": True}
        self.assertEqual((record["result"], record["first_error"], record["first_answer"]["seconds"]), ("TEXT_GENERATION_TIMEOUT", first, 120.0))
        self.assertIsNone(record["rewrite"])

    def test_the_first_error_survives_the_second_try(self):
        (record,) = self.run_question(error=unavailable())
        self.assertEqual(record["result"], "TEXT_PROVIDER_UNAVAILABLE")
        self.assertEqual(record["first_error"]["code"], "UNDERSTANDING_PROVIDER_UNAVAILABLE")
        self.assertFalse(record["first_error"]["timed_out"])

    def test_a_search_that_fails_is_recorded_before_any_answer(self):
        for prepare in (True, False):
            with self.subTest(prepare=prepare):
                (record,) = self.run_question(search=30, prepare=prepare, search_error=RuntimeError("비공개 내용"))
                self.assertIsNotNone(self.error)
                self.assertEqual(record["first_error"]["stage"], "search")
                self.assertEqual((record["search"]["seconds"], record["first_answer"]), (30.0, None))
                self.assertNotIn("비공개", json.dumps(record, ensure_ascii=False))

    def test_a_failed_request_leaves_the_other_request_alone(self):
        """같은 실행 번호의 요청이 겹칠 때, 먼저 온 요청이 실패해도 나중 요청의 시작 시각과 기록은 그대로다."""
        records, index = [], FakeIndex(EVIDENCE)
        service = QuestionAnsweringService(PersonalCredentialFallbackResolver(), FakeRepository(), index, FakeCredential(),
                                           Transport(), OnceOwnedEgress(), concurrent_wait_seconds=0)
        service.set_timing_audit(lambda context, record: records.append(record))
        later = []

        def fails_after_the_other_starts(*args, **kwargs):
            later.append(service._note_request_start(self.CONTEXT, ASK["run_id"]))
            raise RuntimeError("search down")

        index.search = fails_after_the_other_starts
        with self.assertRaises(RuntimeError):
            service.prepare_authorization(self.CONTEXT, **ASK)
        self.assertEqual(records[0]["first_error"]["stage"], "search")
        self.assertIs(service._take_request_start(self.CONTEXT, ASK["run_id"]), later[0])

    def test_a_failed_record_does_not_lose_the_answer(self):
        def broken(context, record):
            raise RuntimeError("audit down")

        with self.assertLogs("daon2_user_api.question_answering_service", "WARNING"):
            self.run_question(audit=broken)
        self.assertIsNone(self.error)

    def test_the_record_passes_the_audit_rules(self):
        from daon2_user_api.audit import _validate_projection
        (record,) = self.run_question(error=unavailable(timed_out=True))
        self.assertIsNotNone(_validate_projection(record, "metadata"))


class BackgroundRecordTests(unittest.TestCase):
    def test_a_slow_store_does_not_hold_the_answer(self):
        import threading
        from daon2_user_api.question_timing import BackgroundRecorder
        release, saved = threading.Event(), []

        def slow(record):
            release.wait(10)
            saved.append(record)

        recorder = BackgroundRecorder(slow)
        recorder("one")
        recorder("two")
        self.assertEqual(saved, [])  # 저장을 기다리지 않고 바로 돌아왔다
        release.set()
        recorder.close()
        self.assertEqual(saved, ["one", "two"])

    def test_a_failing_store_is_logged_and_the_next_record_is_kept(self):
        from daon2_user_api.question_timing import BackgroundRecorder
        saved = []

        def store(record):
            if record == "bad":
                raise RuntimeError("비공개 내용")
            saved.append(record)

        recorder = BackgroundRecorder(store)
        with self.assertLogs("daon2_user_api.question_timing", "WARNING") as logs:
            recorder("bad")
            recorder("good")
            recorder.close()
        self.assertEqual(saved, ["good"])
        self.assertNotIn("비공개", "".join(logs.output))

    def test_records_are_dropped_when_the_store_stays_stuck(self):
        import threading
        from daon2_user_api.question_timing import BackgroundRecorder
        release, saved = threading.Event(), []
        recorder = BackgroundRecorder(lambda record: (release.wait(10), saved.append(record)), limit=2)
        with self.assertLogs("daon2_user_api.question_timing", "WARNING"):
            for number in range(5):
                recorder(number)
        release.set()
        recorder.close()
        self.assertEqual(saved, [0, 1])


class RewriteTimingTests(unittest.TestCase):
    service, ask = AnswerRetryTests.service, AnswerRetryTests.ask

    def record(self, *answers, seconds=20, fail_second=None):
        service = self.service(*answers)
        clock, records, post, calls = [1000.0], [], self.transport.post_json, []

        def slow(**kwargs):
            calls.append(1)
            clock[0] += seconds
            if fail_second is not None and len(calls) == 2:
                raise fail_second
            return post(**kwargs)

        self.transport.post_json = slow
        service.set_timing_audit(lambda context, record: records.append(record))
        with mock.patch(CLOCK, lambda: clock[0]):
            self.ask(service)
        return records[-1]

    def test_rewriting_a_broken_word_is_timed_apart(self):
        record = self.record(BROKEN, CLEAN)
        self.assertEqual(record["first_answer"], {"seconds": 20.0, "calls": 1, "error": None})
        self.assertEqual(record["rewrite"], {"seconds": 20.0, "calls": 1, "error": None})

    def test_asking_again_keeps_the_first_reason(self):
        record = self.record(("근거 없는 답", ["unknown"]), CLEAN)
        self.assertEqual((record["result"], record["first_error"]["stage"]), ("completed", "first_answer"))
        self.assertTrue(record["first_error"]["code"].startswith("TEXT_GENERATION_"))
        self.assertEqual(record["rewrite"]["seconds"], 20.0)

    def test_a_failed_rewrite_is_recorded_though_the_first_answer_is_used(self):
        record = self.record(BROKEN, CLEAN, fail_second=unavailable(timed_out=True))
        self.assertEqual(record["result"], "completed")
        self.assertEqual(record["first_error"], {"stage": "rewrite", "code": "UNDERSTANDING_PROVIDER_UNAVAILABLE", "timed_out": True})


class SwallowedSearchErrorTests(unittest.TestCase):
    def test_a_model_call_that_fails_while_searching_is_kept(self):
        """검색 중 모델 호출이 실패하면 다른 방법으로 이어 가지만, 처음 실패한 이유는 남긴다."""
        from daon2_user_api.question_timing import AnswerTiming
        service = QuestionAnsweringService(PersonalCredentialFallbackResolver(), FakeRepository(), FakeIndex(EVIDENCE), FakeCredential(),
                                           Transport(unavailable(timed_out=True)), mock.Mock(authorize_plan=lambda *a: True))
        timing = AnswerTiming(lambda: 1.0)
        found = service._searching(timing, lambda: service._ask_pre_call(AnswerTimingTests.CONTEXT, "질문", "지시", "글"))
        self.assertIsNone(found)
        self.assertEqual(timing.first_error, {"stage": "search", "code": "UNDERSTANDING_PROVIDER_UNAVAILABLE", "timed_out": True})


if __name__ == "__main__":
    unittest.main()
