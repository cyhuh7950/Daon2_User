from __future__ import annotations

import time
import unittest

from daon2_user_api.question_answering_service import QuestionAnsweringService
from daon2_user_api.question_authoring_guide import PROPOSAL_GUIDE, is_proposal_request
from test_question_answering_service import (
    CapturingGatewayTransport, FakeCredential, FakeEgress, FakeIndex, FakeRepository, QuestionContext, StaticWorkspaceModelResolver,
)

ASKS = (
    "제안요청서 묶음에 있는 \"제안요청서(가나 플랫폼 구축 용역)\"를 자세히 파악해서 제안서 초안을 작성해주는데 관련 템플릿은 "
    "제안템플릿 묶음에 있는 것을 활용해주고 참고로 제안서 묶음에 있는 2개의 제안서를 미리 참고해줘",
    "제안서 작성해줘", "제안서를 작성해 주세요.", "이 제안요청서로 제안서 만들어줘", "제안서 초안 좀 써줘",
    "제안서를 템플릿에 맞춰 작성해줘", "기존 제안서를 참고해서 새 제안서를 만들어 주세요", "제안서 PPT 만들어줘",
    "제안서 초안 작성 부탁드립니다", "제안서를 써줄 수 있어?", "템플릿으로 제안서 초안 작성", "제안서를 PPT로 만들어줘",
    "제안서를 만들어주실 수 있나요?", "제안서 한 부 만들어줘", "전기 제안서 작성 좀 해줘", "제안서 작성을 도와줘", "제안서 초안을 만들어 보자",
    "제안서를 30쪽으로 작성해줘", "제안서를 한국어로 작성해줘", "제안서를 이 자료로 작성해줘", "제안서를 이 자료를 바탕으로 작성해줘",
    "제안서를 요구사항을 반영해서 작성해줘", "제안서를 템플릿 양식에 맞춰서 작성해줘", "제안서를 제안요청서 목차대로 작성해줘",
    "제안서를 작성하세요", "제안서를 작성해라", "제안서를 작성할 수 있어?", "제안서 초안 부탁드립니다", "제안서 초안 잡아줘", "제안서 준비해줘",
    "제안서(초안)를 작성해줘", "제안서 장표 만들어줘", "제안서 작성해주시면 감사하겠습니다", "제안서를 작성해줘요",
)
QUESTIONS = (
    "제안서 작성 방법 알려줘", "제안서 작성 시 유의사항이 뭐야?", "제안서를 작성할 때 필요한 서류를 정리해줘",
    "제안서 작성 지침을 요약해줘", "제안서를 참고해서 일정표를 만들어줘", "제안서 요약을 작성해줘", "제안서를 요약해줘",
    "제안서 작성 일정을 표로 만들어줘", "제안요청서를 작성해줘", "제안요청서의 요구사항 표를 만들어줘", "제안서를 작성해준 업체는 어디야?",
    "제안서는 누가 작성해줘야 하나요?", "두 제안서의 차이를 비교해줘", "제안서 목차를 작성해줘", "제안서에 넣을 문장을 써줘",
    "제안서 작성해줬던 담당자가 누구야", "제안서 작성 체크리스트 만들어줘", "제안서 파일 목록을 만들어줘", "제안서 형식으로 정리해줘", "제안서 작성해주면 안 되는 이유는?",
    "제안서 작성을 부탁하는 이메일을 써줘", "제안서 작성 부탁 공문 초안 만들어줘", "제안서 작성 부탁받은 사람은 누구야?", "제안서 작성 부탁 시 필요한 자료는?",
    "발주처가 제안서를 작성해 주시기 바랍니다라고 했는데 기한은 언제야?", "제안서 작성해주세요라는 문구가 어디에 있어?", "제안서를 써주라는 요청은 어느 문서에 있어?",
    "\"제안서를 작성해 주세요\"라고 적힌 쪽은?", "제안서 작성하자마자 제출해야 하나요?", "제안서 작성하자는 의견이 있었어?", "제안서 작성하고 싶어하는 업체는?",
    "제안서를 작성해주는데 얼마나 걸려?", "제안서 만들어주고 받는 비용은?", "제안서를 작성해 주면 좋은 점은?", "제안서를 만들어줘도 되나요?",
    "제안서를 1장으로 만들어줘", "제안서 요구사항을 만들어줘", "제안서 요약 양식에 맞춰 작성해줘", "제안서를 작성할 수 있는 기간은?", "", None,
)


def _ask(service, question, *, source=True):
    ids = {"source_id": "source-cp3", "source_version_id": "source-version-cp3"} if source else {"source_id": None, "source_version_id": None}
    return service.ask(QuestionContext("tenant-cp3", "workspace-cp3", "actor-cp3", "trace-cp3", "policy-v1"), question=question, run_id="run-guide", **ids)


class _NoIndex(FakeIndex):
    def search(self, *args, **kwargs):
        raise AssertionError("안내만 하므로 자료를 찾지 않는다")


class ProposalGuideTests(unittest.TestCase):
    def _service(self, index=None):
        repository, transport = FakeRepository(), CapturingGatewayTransport()
        service = QuestionAnsweringService(
            StaticWorkspaceModelResolver(), repository, index or _NoIndex(()), FakeCredential(), transport, FakeEgress())
        return service, repository, transport

    def test_only_requests_to_write_a_proposal_match(self) -> None:
        for text in ASKS:
            with self.subTest(ask=text):
                self.assertTrue(is_proposal_request(text))
        for text in QUESTIONS:
            with self.subTest(question=text):
                self.assertFalse(is_proposal_request(text))

    def test_long_text_is_checked_quickly(self) -> None:
        began = time.perf_counter()
        for text in ("제안서" + " " * 8000, "제안서 초안" * 2000, "제안서 " + "가" * 8000, "제안서 " + "가에 맞춰 " * 1500):
            self.assertFalse(is_proposal_request(text))
        self.assertLess(time.perf_counter() - began, 2)

    def test_request_is_guided_to_document_writing_without_search_or_model_call(self) -> None:
        for source in (True, False):
            with self.subTest(source=source):
                service, repository, transport = self._service()
                service.set_external_evidence(lambda context, question: self.fail("승인 지식도 찾지 않는다"))
                answer = _ask(service, ASKS[0], source=source)
                self.assertEqual(answer.answer, PROPOSAL_GUIDE)
                self.assertFalse(answer.insufficient)
                self.assertEqual((answer.citations, transport.calls), ((), []))
                self.assertFalse(repository.persisted["provider_called"])

    def test_guide_does_not_depend_on_access_to_the_selected_sources(self) -> None:
        service, repository, _transport = self._service()
        repository.revalidate_open_law_sources = lambda _context, versions: self.assertEqual(versions, ())
        self.assertEqual(_ask(service, "제안서 작성해줘").answer, PROPOSAL_GUIDE)
        self.assertNotIn("access_source_version_ids", repository.persisted)

    def test_approval_check_sends_nothing_for_the_request(self) -> None:
        service, _repository, transport = self._service()
        prepared = service.prepare_authorization(
            QuestionContext("tenant-cp3", "workspace-cp3", "actor-cp3", "trace-cp3", "policy-v1"),
            source_id="source-cp3", source_version_id="source-version-cp3", question="제안서 작성해줘")
        self.assertEqual((prepared.provider_payload, prepared.evidence_count, transport.calls), (b"", 0, []))


if __name__ == "__main__":
    unittest.main()
