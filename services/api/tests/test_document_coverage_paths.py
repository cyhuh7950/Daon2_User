"""부분 승인 문서가 질문 밖의 길(소스 추가·작성 근거·산출물 근거·문서 고르기)로 가도 범위를 잃지 않는다."""
import unittest
from types import SimpleNamespace

from daon2_user_api.authoring.agent import knowledge_row
from daon2_user_api.authoring.pipeline import evidence_for
from daon2_user_api.document_coverage import CANNOT_ANSWER
from daon2_user_api.question_answering_service import QuestionAnsweringService
from daon2_user_api.question_external_evidence import NotebookKnowledgeEvidence, run_planned
from daon2_user_api.studio_context_builder import ContextPack
from daon2_user_api.studio_knowledge import _passage
from test_authoring_text_outline import BODY, Connector, CollectorTests, blocks
from test_document_coverage import raw
from test_question_answering_service import FakeCredential, FakeIndex, FakeProviderSettings
from test_question_coverage_answers import _Transport
from test_question_coverage_evidence import _Allowing, _Tools, cov, listed, row
from test_question_external_evidence import CTX, _PlanEgress, _Repository, local
from test_source_discovery import CTX as DISCOVERY, NB, FakeTextSources, make_service, package

REF = {"kind": "document", "project_id": "p-bid", "work_package_id": "제안서", "document_id": "doc-a", "document_version": "v-doc-a"}


def doc_a(excluded=((2, 2, "table_unverified"),), **over):
    return raw(excluded, total=2, human=0, document_id="doc-a", version_id="v-doc-a", run_id="r-doc-a", **over)


class SourceCopyTests(unittest.TestCase):
    def add(self, coverage):
        texts = FakeTextSources()
        service, connectors, _ = make_service(text_sources=texts)
        for page in connectors.text_pages["doc-a"]:
            page["coverage"] = coverage
        service.add(DISCOVERY, NB, REF, idempotency_key="discovery-key-0001")
        return texts.registered[0]

    def test_copied_source_keeps_the_scope_and_drops_excluded_pages(self):
        found = self.add(doc_a())
        self.assertEqual(found["title"], "평가 기준서 (부분 승인)")
        self.assertIn("확인된 쪽 1쪽, 제외된 쪽 2쪽", found["text"].splitlines()[0])
        self.assertNotIn("가격 30점", found["text"])
        self.assertIn("기술 70점", found["text"])

    def test_fully_approved_document_is_copied_as_before(self):
        found = self.add(doc_a(()))
        self.assertEqual((found["title"], found["text"]), ("평가 기준서", "1장 평가 기준\n\n기술 70점\n\n가격 30점"))

    def test_broken_scope_is_not_copied(self):
        from daon2_user_api.source_discovery import DiscoveryError
        with self.assertRaises(DiscoveryError):
            self.add(doc_a(approval="full"))

    def test_candidates_show_the_scope_and_skip_excluded_pages(self):
        service, connectors, _ = make_service(selected=[package("p-bid", "제안서")])
        rows = connectors.evidence[("p-bid", "제안서")]
        for item in rows:
            if item["document_id"] == "doc-a":
                item["coverage"] = raw(((9, 9, "unreadable"),), total=9, human=0, document_id="doc-a", version_id=item["version_id"], run_id=item["run_id"])
        rows.append({**rows[0], "block_id": "b9", "page_no": 9, "similarity": 0.99, "text": "제외 쪽 글"})
        found = service.search(DISCOVERY, NB, "제안서", ["documents"])
        self.assertNotIn("제외 쪽 글", str(found))
        self.assertIn("(부분 승인)", str(found))


class AuthoringTests(unittest.TestCase):
    collect = CollectorTests.collect

    def test_excluded_pages_are_not_used_and_the_source_name_says_partial(self):
        terms = blocks(f"제1조 [보험금의 지급]\n{BODY}", f"제2조 [계약의 해지]\n{BODY}")
        first, second = terms[0]["page_no"], terms[-1]["page_no"]
        self.assertNotEqual(first, second)
        coverage = raw(((second, second, "unreadable"),), total=second, human=0, document_id="doc-1", version_id="v1", run_id="r1")
        passages, _warnings = self.collect(Connector([{"blocks": terms, "next_cursor": None, "coverage": coverage}]))
        self.assertEqual({p["page"] for p in passages}, {first})
        name = evidence_for(["K1"], ContextPack((), False, 0), passages)[0]["external_ref"]["name"]
        self.assertTrue(name.endswith("(부분 승인)"))

    def test_found_evidence_keeps_the_mark(self):
        planner = NotebookKnowledgeEvidence(_Allowing(), _Tools(search_document_evidence={"result": [row(2), row(1, "doc-2", coverage=cov("doc-2", excluded=()))]}))
        found = {item.document_id: item for item in planner.run(planner.prepare(CTX), (("P1", "질문"),))}
        self.assertEqual(knowledge_row(found["doc-1"], "K1")["heading"], "doc-1.pdf (부분 승인)")
        self.assertEqual(knowledge_row(found["doc-2"], "K2")["heading"], "doc-2.pdf")
        passage = _passage(found["doc-1"], "S1")
        self.assertEqual((passage.filename, passage.external_ref["name"]), ("doc-1.pdf (부분 승인)",) * 2)

    def test_studio_and_authoring_also_drop_rules_from_excluded_pages(self):
        rule = {"provenance": "EXPERT_APPROVED", "published": True, "name": "기간 규칙", "purpose": "", "formal": {}, "revision": 1, "evidence": [{"document_id": "doc-1", "page_no": 3}]}
        tools = _Tools(list_approved_documents=listed(("doc-1", "run-1", cov())), ruleset_get=rule, search_document_evidence={"result": []},
                       ruleset_list={"provenance": "EXPERT_APPROVED", "rulesets": [{"ruleset_id": "r1", "published": True}]})
        planner = NotebookKnowledgeEvidence(_Allowing(True), tools)
        target = planner.prepare(CTX)
        self.assertEqual(run_planned(planner, target, (("P1", "기간", "ruleset"),), ()), ())
        run_planned(planner, target, (("P1", "기간", "ruleset"),), ())
        self.assertEqual(tools.calls.count("list_approved_documents"), 1)  # 절마다 찾는 작성에서 목록을 되풀이해 읽지 않는다


class CopiedSourceQuestionTests(unittest.TestCase):
    def ask(self, filename, chunks, answers):
        repository, transport = _Repository(), _Transport(*answers)
        repository.load_ready_source = lambda *_args: SimpleNamespace(source_id="source-a", source_version_id="version-a", filename=filename, aggregation_only=False)
        service = QuestionAnsweringService(FakeProviderSettings(), repository, FakeIndex(chunks), FakeCredential(), transport, _PlanEgress())
        service.ask(CTX, run_id="run-a", question="표의 금액은 얼마인가요?", source_id="source-a", source_version_id="version-a")
        return repository.persisted["result"].answer

    def test_copied_partial_source_is_not_read_as_absent(self):
        for chunks, answers in (((), []), ((local("근거 글"),), [("문서에 없습니다", [], True)])):
            answer = self.ask("평가 기준서 (부분 승인).txt", chunks, list(answers))
            self.assertTrue(answer.startswith(CANNOT_ANSWER), answer)
            self.assertIn("평가 기준서", answer)

    def test_other_sources_are_unchanged(self):
        self.assertNotIn(CANNOT_ANSWER, self.ask("평가 기준서.txt", (), []))


if __name__ == "__main__":
    unittest.main()
