"""답을 쓰는 시간이 길 때: 충분히 기다리고, 넘으면 원래 이유를 그대로 알린다."""
import json
import socket
import threading
import unittest
from unittest import mock

from daon2_user_api.document_understanding_adapter import DocumentUnderstandingError, UrlLibDocumentUnderstandingTransport
from daon2_user_api.question_answering import IndexedEvidenceChunk
from daon2_user_api.question_answering_service import QuestionAdapterRegistry, QuestionAnsweringError, QuestionAnsweringService, QuestionContext
from daon2_user_api.workspace_model_defaults import ResolvedModel
from test_question_answering_service import (
    FakeCredential, FakeIndex, FakeRepository, FakeTransport, PersonalCredentialFallbackResolver,
)
from test_question_external_evidence import AnswerRetryTests
from test_question_broken_words import BROKEN, CLEAN

EVIDENCE = (IndexedEvidenceChunk("chunk-page-2", "source-cp3", "source-version-cp3", 2, "ORANGE-COMPASS-42", "span-page-2", 1.0),)
ASK = dict(source_id="source-cp3", source_version_id="source-version-cp3", question="What code?", run_id="run-timeout")


def unavailable(**kwargs):
    return DocumentUnderstandingError("UNDERSTANDING_PROVIDER_UNAVAILABLE", status=503, retryable=True, **kwargs)


class OnceOwnedEgress:
    """실서버처럼 한 실행의 전송 권한은 처음 한 번만 준다."""

    def __init__(self):
        self.calls = 0

    def authorize(self, context, **kwargs):
        self.calls += 1
        return {"egress_decision_id": "egress-test", "routing_decision_id": "routing-test", "provider_owner": self.calls == 1}


class Transport(FakeTransport):
    def __init__(self, error=None):
        super().__init__()
        self.error, self.timeouts = error, []

    def post_json(self, **kwargs):
        self.timeouts.append(kwargs["timeout_seconds"])
        if self.error is not None:
            self.calls += 1
            raise self.error
        return super().post_json(**kwargs)


class AnswerTimeoutTests(unittest.TestCase):
    CONTEXT = QuestionContext("tenant-cp3", "workspace-cp3", "actor-cp3", "trace-cp3", "policy-v1")

    def ask(self, error=None):
        self.transport, self.egress, self.resolver = Transport(error), OnceOwnedEgress(), PersonalCredentialFallbackResolver()
        service = QuestionAnsweringService(self.resolver, FakeRepository(), FakeIndex(EVIDENCE), FakeCredential(),
                                           self.transport, self.egress, concurrent_wait_seconds=0)
        return service.ask(self.CONTEXT, **ASK)

    def failure(self, error):
        with self.assertRaises(QuestionAnsweringError) as caught:
            self.ask(error)
        return caught.exception.code, caught.exception.status, caught.exception.retryable

    def test_a_grounded_answer_may_take_longer_than_the_gateway_limit(self):
        self.ask()
        self.assertEqual(self.transport.timeouts, [120.0])

    def test_a_timeout_is_reported_as_a_timeout_and_not_sent_again(self):
        self.assertEqual(self.failure(unavailable(timed_out=True)), ("TEXT_GENERATION_TIMEOUT", 504, True))
        self.assertEqual((self.transport.calls, self.resolver.sources), (1, ["system"]))

    def test_second_try_without_sending_right_keeps_the_first_reason(self):
        self.assertEqual(self.failure(unavailable()), ("TEXT_PROVIDER_UNAVAILABLE", 503, True))
        self.assertEqual(self.transport.calls, 1)


    def test_omniroute_answers_get_the_same_time(self):
        selection = ResolvedModel(
            connection_id="route", provider_code="OMNIROUTE", model_id="auto", capability="text_generation",
            base_url="https://omniroute.example/v1", credential_version=1, default_version=1, catalog_version=1,
            provider_kind="external_api", routing_owner="gateway", daon_fallback_allowed=False, _credential=bytearray(b"test"))
        prepared = QuestionAdapterRegistry().prepare(selection, EVIDENCE, "What code?", "trace", FakeTransport())
        self.assertEqual(prepared.adapter._timeout_seconds, 120.0)

    def answer_time_after_preparing_for(self, seconds, *, run_id="run-timeout"):
        """승인 확인에서 자료를 찾는 데 걸린 시간만큼 답을 쓸 시간이 줄어든다."""
        clock = [1000.0]
        with mock.patch("daon2_user_api.question_answering_service._answer_clock", lambda: clock[0]):
            self.transport = Transport()
            service = QuestionAnsweringService(PersonalCredentialFallbackResolver(), FakeRepository(), FakeIndex(EVIDENCE),
                                               FakeCredential(), self.transport, OnceOwnedEgress(), concurrent_wait_seconds=0)
            service.prepare_authorization(self.CONTEXT, **{**ASK, "run_id": run_id})
            clock[0] += seconds
            service.ask(self.CONTEXT, **ASK)
        self.assertEqual(service._request_started, {} if run_id == ASK["run_id"] else mock.ANY)
        return self.transport.timeouts

    def test_time_spent_finding_evidence_is_taken_from_the_whole_request(self):
        self.assertEqual(self.answer_time_after_preparing_for(20), [120.0])
        self.assertEqual(self.answer_time_after_preparing_for(170), [60.0])

    def test_another_question_does_not_use_up_the_time(self):
        self.assertEqual(self.answer_time_after_preparing_for(170, run_id="run-other"), [120.0])


class RunCostTimeoutTests(unittest.TestCase):
    def test_cost_ledger_keeps_the_timeout_mark(self):
        from daon2_user_api.operations_run_cost_postgres import CostReservation, RunCostTransportSession
        for timed_out in (True, False):
            with self.subTest(timed_out):
                session = RunCostTransportSession.__new__(RunCostTransportSession)
                session._called, session._scope = False, mock.Mock(base_url="https://api.example/v1")
                session._clock, session._evidence, session._context, session._policy = mock.Mock(), None, None, None
                session._attempt_key, session.finish = "attempt", mock.Mock()
                session._repository = mock.Mock(reserve=mock.Mock(return_value=CostReservation.__new__(CostReservation)))
                session._transport = Transport(unavailable(timed_out=timed_out))
                with mock.patch("daon2_user_api.operations_run_cost_postgres.verified_upstage_input_bound"), \
                        mock.patch("daon2_user_api.operations_run_cost_postgres._utc"), \
                        self.assertRaisesRegex(ValueError, "RUN_COST_CALL_UNCONFIRMED") as caught:
                    session.post_json(url="https://api.example/v1/chat/completions", api_key="test", payload={}, timeout_seconds=60)
                self.assertEqual(caught.exception.timed_out, timed_out)
                session.finish.assert_called_once_with(outcome="failed")


class SecondCallBudgetTests(unittest.TestCase):
    service, ask = AnswerRetryTests.service, AnswerRetryTests.ask

    def timeouts_when_first_call_takes(self, seconds, *answers):
        service = self.service(*answers)
        clock, seen, post = [1000.0], [], self.transport.post_json

        def slow(**kwargs):
            seen.append(kwargs["timeout_seconds"])
            clock[0] += seconds
            return post(**kwargs)

        self.transport.post_json = slow
        with mock.patch("daon2_user_api.question_answering_service._answer_clock", lambda: clock[0]):
            self.ask(service)
        return seen

    def test_rewriting_a_broken_answer_uses_what_is_left_of_the_total_time(self):
        self.assertEqual(self.timeouts_when_first_call_takes(100, BROKEN, CLEAN), [120.0, 80.0])

    def test_asking_again_after_an_invalid_answer_uses_what_is_left(self):
        self.assertEqual(self.timeouts_when_first_call_takes(100, ("근거 없는 답", ["unknown"]), CLEAN), [120.0, 80.0])

    def test_a_quick_first_answer_leaves_the_full_time(self):
        self.assertEqual(self.timeouts_when_first_call_takes(10, BROKEN, CLEAN), [120.0, 120.0])


class TransportTimeoutTests(unittest.TestCase):
    def post(self, handler, timeout=0.3):
        server = socket.create_server(("127.0.0.1", 0))
        self.addCleanup(server.close)
        done = threading.Event()
        self.addCleanup(done.set)

        def serve():
            peer, _ = server.accept()
            with peer:
                peer.recv(65536)
                handler(peer)
                done.wait(5)

        threading.Thread(target=serve, daemon=True).start()
        with self.assertRaises(DocumentUnderstandingError) as caught:
            UrlLibDocumentUnderstandingTransport(disable_environment_proxy=True).post_json(
                url=f"http://127.0.0.1:{server.getsockname()[1]}/v1", api_key="test", payload={"a": 1}, timeout_seconds=timeout)
        return caught.exception.code, caught.exception.timed_out

    def test_no_reply_in_time_is_marked_as_a_timeout(self):
        self.assertEqual(self.post(lambda peer: None), ("UNDERSTANDING_PROVIDER_UNAVAILABLE", True))

    def test_reply_that_stops_midway_is_marked_as_a_timeout(self):
        self.assertEqual(self.post(lambda peer: peer.sendall(b"HTTP/1.1 200 OK\r\nContent-Length: 50\r\n\r\n{")),
                         ("UNDERSTANDING_PROVIDER_UNAVAILABLE", True))

    def test_gateway_timeout_reply_is_marked_and_other_failures_are_not(self):
        for status, expected in ((b"504 Gateway Timeout", True), (b"408 Request Timeout", True), (b"524 A Timeout Occurred", True), (b"503 Service Unavailable", False)):
            with self.subTest(status):
                reply = b"HTTP/1.1 " + status + b"\r\nContent-Length: 0\r\nConnection: close\r\n\r\n"
                self.assertEqual(self.post(lambda peer: peer.sendall(reply), timeout=3), ("UNDERSTANDING_PROVIDER_UNAVAILABLE", expected))


if __name__ == "__main__":
    unittest.main()
