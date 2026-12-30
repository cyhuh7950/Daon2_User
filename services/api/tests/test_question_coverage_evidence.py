"""승인 범위를 근거 수집에 적용한다: 제외 쪽·형식 오류·게시된 지식·0건·여러 문서·재처리."""
import unittest
from types import SimpleNamespace

from daon2_user_api.knowledge_connector_service import ConnectorError
from daon2_user_api.question_external_evidence import NotebookKnowledgeEvidence
from test_document_coverage import raw
from test_question_external_evidence import CTX, _Scopes, selected


def cov(doc="doc-1", run="run-1", excluded=((3, 4, "table_unverified"),), **over):
    return raw(excluded, document_id=doc, version_id=f"ver-{doc}", run_id=run, **over)


def row(page, doc="doc-1", run="run-1", block=None, coverage="same", similarity=0.8, text=None):
    out = {"document_id": doc, "document_name": f"{doc}.pdf", "version_id": f"ver-{doc}", "run_id": run, "block_id": block or f"{doc}-b{page}",
           "page_no": page, "text": text or f"{doc} {page}쪽 내용", "similarity": similarity}
    if coverage is not None:
        out["coverage"] = cov(doc, run) if coverage == "same" else coverage
    return out


def listed(*rows):
    return {"documents": [{"document_id": c["document_id"] if c else d, "document_name": f"{d}.pdf", "version_id": f"ver-{d}", "run_id": r,
                           **({"coverage": c} if c else {})} for d, r, c in rows], "next_cursor": None}


class _Allowing(_Scopes):
    listing = True

    def __init__(self, daon2=False):
        super().__init__([selected()])
        self.daon2 = daon2
        if daon2:
            self.approved = {key: {"tenant_id": "t1"} for key in self.approved}

    def daon2_allows(self, _context, _connector_id, tool):
        return self.listing if tool == "list_approved_documents" else False

    def daon2_target(self, _context, **_options):
        return (SimpleNamespace(tenant_id="tenant-a"), "kc-daon2") if self.daon2 else None


class _Tools:
    def __init__(self, **answers):
        self.answers, self.calls = answers, []

    def call(self, _context, _connector_id, tool, arguments):
        self.calls.append(tool)
        answer = self.answers[tool]
        if isinstance(answer, Exception):
            raise answer
        return SimpleNamespace(structured=answer, is_error=False)


def gather(tools, scopes=None, requests=(("P1", "질문"),)):
    planner = NotebookKnowledgeEvidence(scopes or _Allowing(), tools)
    target = planner.with_documents(planner.prepare(CTX))
    return planner.run(target, requests), target.documents


class CoverageEvidenceTests(unittest.TestCase):
    def test_excluded_page_is_dropped_even_if_the_server_returns_it(self):
        found, scope = gather(_Tools(list_approved_documents=listed(("doc-1", "run-1", cov())), search_document_evidence={"result": [row(2), row(3)]}))
        self.assertEqual([item.page for item in found], [2])
        self.assertTrue(scope.partial)

    def test_each_document_keeps_its_own_scope(self):
        found, scope = gather(_Tools(list_approved_documents=listed(("doc-1", "run-1", cov()), ("doc-2", "run-1", cov("doc-2", excluded=()))),
                                     search_document_evidence={"result": [row(3), row(2), row(3, "doc-2", coverage=cov("doc-2", excluded=()))]}))
        self.assertEqual({(item.document_id, item.page) for item in found}, {("doc-1", 2), ("doc-2", 3)})
        self.assertFalse(scope.coverage("doc-2").partial)

    def test_unreadable_scope_drops_only_that_document(self):
        broken = cov(approval="full")
        found, scope = gather(_Tools(list_approved_documents=listed(("doc-1", "run-1", broken), ("doc-2", "run-1", cov("doc-2", excluded=()))),
                                     search_document_evidence={"result": [row(1, coverage=broken), row(1, "doc-2", coverage=cov("doc-2", excluded=()))]}))
        self.assertEqual([item.document_id for item in found], ["doc-2"])
        self.assertEqual(list(scope.unreadable), ["doc-1"])

    def test_no_results_still_knows_the_scope(self):
        found, scope = gather(_Tools(list_approved_documents=listed(("doc-1", "run-1", cov())), search_document_evidence={"result": []}))
        self.assertEqual(found, ())
        self.assertTrue(scope.limited)

    def test_search_scope_is_used_when_the_list_cannot_be_read(self):
        scopes = _Allowing()
        scopes.listing = False
        tools = _Tools(search_document_evidence={"result": [], "search_scope": {"schema": "daon.search_scope.v1", "document_id": None, "approved_documents": 1, "partial_documents": 1,
                                                                             "partial": [{"document_name": "doc-1.pdf", "coverage": cov()}], "partial_truncated": False}})
        _found, scope = gather(tools, scopes)
        self.assertEqual(tools.calls, ["search_document_evidence"])
        self.assertTrue(scope.partial)

    def test_server_without_coverage_works_as_before(self):
        found, scope = gather(_Tools(list_approved_documents=listed(("doc-1", "run-1", None)), search_document_evidence={"result": [row(3, coverage=None)]}))
        self.assertEqual([item.page for item in found], [3])
        self.assertFalse(scope.supported)
        self.assertFalse(scope.limited)

    def test_list_failure_does_not_stop_a_normal_answer(self):
        found, _scope = gather(_Tools(list_approved_documents=ConnectorError("LIMIT_EXCEEDED", 429), search_document_evidence={"result": [row(2)]}))
        self.assertEqual([item.page for item in found], [2])

    def test_reprocessed_document_uses_the_new_scope(self):
        """목록을 읽은 뒤 새 처리분이 승인되면 결과에 붙어 온 새 범위로 거른다."""
        new = cov(run="run-2", excluded=((1, 1, "unreadable"),))
        found, scope = gather(_Tools(list_approved_documents=listed(("doc-1", "run-1", cov())), search_document_evidence={"result": [row(1, run="run-2", coverage=new), row(3, run="run-2", coverage=new)]}))
        self.assertEqual([item.page for item in found], [3])
        self.assertEqual(scope.coverage("doc-1").run_id, "run-2")

    def test_result_without_scope_for_a_known_document_is_checked_against_the_list(self):
        found, _scope = gather(_Tools(list_approved_documents=listed(("doc-1", "run-1", cov())),
                                      search_document_evidence={"result": [row(2, coverage=None), row(3, coverage=None), row(5, run="run-9", coverage=None), row(1, "doc-9", coverage=None)]}))
        self.assertEqual([(item.document_id, item.page) for item in found], [("doc-1", 2)])


class PublishedKnowledgeTests(unittest.TestCase):
    def rules(self, page, doc="doc-1", documents=(("doc-1", "run-1", cov()),)):
        rule = {"provenance": "EXPERT_APPROVED", "published": True, "name": "기간 규칙", "purpose": "", "formal": {}, "revision": 1,
                "evidence": [{"document_id": doc, "document_version": "v1", "page_no": page, "block_id": "b"}]}
        tools = _Tools(list_approved_documents=listed(*documents), ruleset_get=rule,
                       ruleset_list={"provenance": "EXPERT_APPROVED", "rulesets": [{"ruleset_id": "r1", "published": True}]})
        return gather(tools, _Allowing(True), (("P1", "기간", "ruleset"),))[0]

    def test_rule_from_an_excluded_page_is_not_used(self):
        self.assertEqual(len(self.rules(2)), 1)
        self.assertEqual(self.rules(3), ())

    def test_rule_from_a_document_no_longer_approved_is_not_used(self):
        self.assertEqual(self.rules(2, "doc-gone"), ())

    def test_graphrag_without_pages_is_not_used_only_while_a_partial_document_exists(self):
        graph = {"provenance": "EXPERT_APPROVED", "answer": "답", "snapshot_id": "s", "evidence": [{"evidence_id": "e", "excerpt": "글"}]}
        for coverage, count in ((cov(), 0), (cov(excluded=()), 1)):
            tools = _Tools(list_approved_documents=listed(("doc-1", "run-1", coverage)), graphrag_query=graph)
            self.assertEqual(len(gather(tools, _Allowing(True), (("P1", "기간", "graphrag"),))[0]), count)


if __name__ == "__main__":
    unittest.main()
