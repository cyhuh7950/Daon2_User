"""답을 쓰는 시간이 길 때: 충분히 기다리고, 넘으면 원래 이유를 그대로 알린다."""
import json
import socket
import threading
import unittest
from unittest import mock

from daon2_user_api.document_understanding_adapter import DocumentUnderstandingError, UrlLibDocumentUnderstandingTransport
from daon2_user_api.question_answering import IndexedEvidenceChunk
from daon2_user_api.question_answering_service import QuestionAnsweringError, QuestionAnsweringService, QuestionContext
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
        for status, expected in ((b"504 Gateway Timeout", True), (b"503 Service Unavailable", False)):
            with self.subTest(status):
                reply = b"HTTP/1.1 " + status + b"\r\nContent-Length: 0\r\nConnection: close\r\n\r\n"
                self.assertEqual(self.post(lambda peer: peer.sendall(reply), timeout=3), ("UNDERSTANDING_PROVIDER_UNAVAILABLE", expected))


if __name__ == "__main__":
    unittest.main()
