"""부분 승인 문서의 답: 확인 범위·제외 범위·혼합·0건·여러 문서·다시 쓰기·화면 기록."""
import json
import unittest

from daon2_user_api.mcp_client import McpError
from daon2_user_api.answer_process import safe_answer_process
from daon2_user_api.document_coverage import CANNOT_ANSWER, COVERAGE_RULE
from daon2_user_api.knowledge_connector_service import ConnectorError
from daon2_user_api.question_answerability import ANSWERABLE, MISSING, NO_BASIS, Extraction, Verdict
from daon2_user_api.question_answering_service import QuestionAnsweringService
from daon2_user_api.question_external_evidence import NotebookKnowledgeEvidence
from test_question_answering_service import FakeCredential, FakeIndex, FakeProviderSettings
from test_question_coverage_evidence import gather, _Allowing, _Tools, cov, listed, row
from test_question_external_evidence import CTX, _PlanEgress, _Repository, _SequenceTransport

PLAN = json.dumps({"requests": [{"knowledge": "rag", "package": "all", "query": "내용"}]}, ensure_ascii=False)


class _Transport(_SequenceTransport):
    """첫 호출은 자료 계획, 나머지는 답이다."""

    def post_json(self, **kwargs):
        if "retrieval planner" in json.dumps(kwargs["payload"], ensure_ascii=False):
            return {"choices": [{"message": {"content": json.dumps({"answer": PLAN}, ensure_ascii=False)}}]}
        self.calls += 1
        self.payloads.append(kwargs["payload"])
        text, cited, *insufficient = self.answers.pop(0)
        return {"choices": [{"message": {"content": json.dumps({"answer": text, "cited_chunk_ids": cited, "insufficient": bool(insufficient)}, ensure_ascii=False)}}]}



class CoverageAnswerTests(unittest.TestCase):
    def build(self, rows, answers, documents=(("doc-1", "run-1", cov()),), chunks=()):
        self.repository, self.transport = _Repository(), _Transport(*answers)
        self.tools = _Tools(list_approved_documents=listed(*documents), search_document_evidence={"result": list(rows)})
        service = QuestionAnsweringService(FakeProviderSettings(), self.repository, FakeIndex(chunks), FakeCredential(), self.transport, _PlanEgress())
        planner = NotebookKnowledgeEvidence(_Allowing(), self.tools)
        service.set_external_evidence(planner.search, planner=planner)
        return service

    def ask(self, service, question="보장 내용을 알려 주세요", **options):
        service.ask(CTX, run_id="run-a", question=question, **{"source_id": None, "source_version_id": None, "context_mode": "general_ungrounded", **options})
        return self.repository.persisted["result"].answer

    def chunk(self, page, doc="doc-1"):
        import hashlib
        return "ext-" + hashlib.sha256("|".join(("kc-rag", f"ver-{doc}", f"{doc}-b{page}")).encode()).hexdigest()[:32]

    def coverage(self):
        return safe_answer_process(self.repository.persisted["process"])["coverage"]

    def test_confirmed_page_is_answered_with_the_scope(self):
        answer = self.ask(self.build([row(2)], [("보장 내용입니다", [self.chunk(2)])]))
        self.assertTrue(answer.startswith("보장 내용입니다"))
        self.assertIn("doc-1.pdf: 부분 승인, 확인된 쪽 1–2쪽, 5–6쪽, 제외된 쪽 3–4쪽", answer)
        self.assertNotIn(CANNOT_ANSWER, answer)
        self.assertEqual((self.coverage()[0]["approval"], self.coverage()[0]["used"]), ("partial", True))
        self.assertIn(COVERAGE_RULE.splitlines()[0], json.dumps(self.transport.payloads[0], ensure_ascii=False))

    def test_normal_document_answer_is_unchanged_and_shown_as_full(self):
        full = cov(excluded=())
        answer = self.ask(self.build([row(3, coverage=full)], [("보장 내용입니다", [self.chunk(3)])], (("doc-1", "run-1", full),)))
        self.assertEqual(answer, "보장 내용입니다")
        self.assertEqual(self.coverage()[0]["approval"], "full")
        self.assertNotIn(COVERAGE_RULE.splitlines()[0], json.dumps(self.transport.payloads[0], ensure_ascii=False))

    def test_server_without_scope_is_unchanged_and_claims_nothing(self):
        answer = self.ask(self.build([row(3, coverage=None)], [("보장 내용입니다", [self.chunk(3)])], (("doc-1", "run-1", None),)))
        self.assertEqual(answer, "보장 내용입니다")
        self.assertNotIn("coverage", safe_answer_process(self.repository.persisted["process"]))

    def test_question_the_model_cannot_ground_gets_the_agreed_sentence(self):
        answer = self.ask(self.build([row(2)], [("문서에 그런 내용은 없습니다", [], True)]))
        self.assertTrue(answer.startswith(CANNOT_ANSWER))
        self.assertNotIn("그런 내용은 없습니다", answer)
        self.assertIn("3–4쪽", answer)
        self.assertEqual(self.repository.persisted["external_citations"], ())
        self.assertEqual(self.coverage()[0]["used"], False)

    def test_no_results_is_not_reported_as_absent(self):
        answer = self.ask(self.build([], []))
        self.assertTrue(answer.startswith(CANNOT_ANSWER))
        self.assertEqual(self.transport.calls, 0)
        self.assertEqual(self.coverage()[0]["used"], False)

    def test_only_excluded_pages_came_back(self):
        self.assertTrue(self.ask(self.build([row(3)], [])).startswith(CANNOT_ANSWER))
        self.assertEqual(self.transport.calls, 0)

    def test_named_excluded_page_is_refused_without_a_model(self):
        answer = self.ask(self.build([row(2)], []), "3쪽에 무엇이 있나요?")
        self.assertTrue(answer.startswith(CANNOT_ANSWER))
        self.assertEqual(self.transport.calls, 0)

    def test_model_saying_the_document_has_nothing_is_replaced(self):
        answer = self.ask(self.build([row(2)], [("보장 내용입니다. 표의 금액은 제공된 자료에 포함되어 있지 않습니다.", [self.chunk(2)])]))
        self.assertIn(f"보장 내용입니다. {CANNOT_ANSWER}.", answer)
        answer = self.ask(self.build([row(2)], [("표의 금액은 제공된 자료에서 확인할 수 없습니다.", [self.chunk(2)])]))
        self.assertTrue(answer.startswith(CANNOT_ANSWER))
        self.assertEqual(self.repository.persisted["external_citations"], ())
        self.assertTrue(self.repository.persisted["result"].insufficient)

    def test_pointing_back_at_a_refused_page_is_refused(self):
        service = self.build([row(2)], [("보장 내용입니다.", [self.chunk(2)])], documents=(("doc-1", "run-1", cov()),))
        service._all_history = lambda _context: (("doc-1 3쪽 내용 알려줘", CANNOT_ANSWER),)
        self.assertTrue(self.ask(service, "그 내용을 표로 정리해줘").startswith(CANNOT_ANSWER))
        self.assertEqual(self.transport.payloads, [])

    def test_mixed_question_keeps_the_confirmed_part_and_names_what_is_missing(self):
        answer = self.ask(self.build([row(2)], [(f"보장 내용입니다. 표의 금액: {CANNOT_ANSWER}.", [self.chunk(2)])]))
        self.assertIn("보장 내용입니다", answer)
        self.assertIn(CANNOT_ANSWER, answer)
        self.assertIn("제외된 쪽 3–4쪽", answer)
        self.assertEqual(len(self.repository.persisted["external_citations"]), 1)

    def test_several_documents_keep_their_own_scope_and_source(self):
        full = cov("doc-2", excluded=())
        service = self.build([row(2), row(3, "doc-2", coverage=full)], [("두 문서의 내용입니다", [self.chunk(2), self.chunk(3, "doc-2")])],
                             (("doc-1", "run-1", cov()), ("doc-2", "run-1", full)))
        answer = self.ask(service)
        self.assertNotIn("doc-2.pdf: 부분", answer)
        self.assertEqual({item["title"]: item["approval"] for item in self.coverage()}, {"doc-1.pdf": "partial", "doc-2.pdf": "full"})
        self.assertEqual({(item.document_id, item.page) for item in self.repository.persisted["external_citations"]}, {("doc-1", 2), ("doc-2", 3)})

    def test_value_only_on_an_excluded_page_is_rejected_and_the_rewrite_gets_the_same_evidence(self):
        service = self.build([row(2), row(3, text="한도는 777만원입니다")], [("한도는 777만원입니다", [self.chunk(2)]), ("보장 내용입니다", [self.chunk(2)])])
        answer = self.ask(service)
        self.assertNotIn("777", answer)
        self.assertEqual(self.transport.calls, 2)
        for payload in self.transport.payloads:
            self.assertNotIn("한도는 777", json.dumps(payload["messages"][1], ensure_ascii=False))
            self.assertIn(COVERAGE_RULE.splitlines()[0], json.dumps(payload, ensure_ascii=False))

    def test_authorization_and_answer_send_the_same_text(self):
        service = self.build([row(2)], [("보장 내용입니다", [self.chunk(2)])])
        prepared = service.prepare_authorization(CTX, source_id=None, source_version_id=None, question="보장 내용을 알려 주세요", run_id="run-a")
        self.ask(service)
        self.assertEqual(json.loads(prepared.provider_payload), self.transport.payloads[0])
        for question in ("3쪽에 무엇이 있나요?",):
            self.assertEqual(self.build([row(2)], []).prepare_authorization(CTX, source_id=None, source_version_id=None, question=question, run_id="run-b").provider_payload, b"")


class JudgedAnswerTests(unittest.TestCase):
    """규칙 판정: 게시 규칙의 근거가 제외 쪽이면 그 판정으로 답하지 않는다."""

    def verdict(self, page):
        from unittest.mock import patch
        tools = _Tools(list_approved_documents=listed(("doc-1", "run-1", cov())), ruleset_get={"evidence": [{"document_id": "doc-1", "page_no": page}]})
        planner = NotebookKnowledgeEvidence(_Allowing(True), tools)
        target = planner.with_documents(planner.prepare(CTX))

        def check(call, make, *_rest):
            return Verdict(ANSWERABLE, judged=1, evidence=(make("규칙 판정 · 기간", "r1", "answerability-rev-1", "결과: 충족", 0.9),))

        with patch("daon2_user_api.question_answerability.check_package", check):
            return planner.answerability(target, Extraction(True, ("기간",), False), "기간이 되나요?", lambda *_: None)

    def test_judgment_follows_the_page_of_the_rule(self):
        self.assertEqual(self.verdict(2).state, ANSWERABLE)
        out = self.verdict(3)
        self.assertEqual((out.state, out.evidence), (NO_BASIS, ()))

    def test_knowledge_from_a_processing_that_lost_approval_is_not_used(self):
        """새 처리분이 전체 승인된 문서라도, 승인이 취소된 옛 처리분에서 만든 GraphRAG 답·규칙 판정은 쓰지 않는다."""
        from unittest.mock import patch
        fresh = {"document_id": "doc-1", "document_version": "v1", "page_no": 1}
        stale = {"document_id": "doc-1", "document_version": "v1", "resolved": False, "source_approved": False}
        renewed = {"list_approved_documents": listed(("doc-1", "run-2", cov(run="run-2", excluded=())))}
        for listing, evidence, used in ((renewed, [fresh], True), (renewed, [fresh, stale], False), ({}, [fresh, stale], False)):  # {}: 목록을 받지 못함
            graph = {"provenance": "EXPERT_APPROVED", "answer": "답", "snapshot_id": "s", "evidence": evidence}
            self.assertEqual(len(gather(_Tools(**listing, graphrag_query=graph), _Allowing(True), (("P1", "기간", "graphrag"),))[0]), int(used))
            planner = NotebookKnowledgeEvidence(_Allowing(True), _Tools(**listing, ruleset_get={"evidence": evidence}))
            target = planner.with_documents(planner.prepare(CTX))

            def check(call, make, *_rest):
                call("ruleset_get", {"ruleset_id": "r1"})
                return Verdict(ANSWERABLE, judged=1, evidence=(make("규칙 판정 · 기간", "r1", "answerability-rev-1", "결과: 충족", 0.9),))

            with patch("daon2_user_api.question_answerability.check_package", check):
                state = planner.answerability(target, Extraction(True, ("기간",), False), "기간이 되나요?", lambda *_: None).state
            self.assertEqual(state, ANSWERABLE if used else NO_BASIS)

    def test_missing_facts_of_a_rule_on_an_excluded_page_are_not_asked(self):
        from unittest.mock import patch
        for page, state in ((2, MISSING), (3, NO_BASIS)):
            tools = _Tools(list_approved_documents=listed(("doc-1", "run-1", cov())), ruleset_get={"evidence": [{"document_id": "doc-1", "page_no": page}]},
                           answerability_check={"rulesets": [{"ruleset_id": "r1"}]})
            planner = NotebookKnowledgeEvidence(_Allowing(True), tools)
            target = planner.with_documents(planner.prepare(CTX))

            def check(call, *_rest):
                call("answerability_check", {})
                return Verdict(MISSING, missing=("표의 조건",), judged=1)

            with patch("daon2_user_api.question_answerability.check_package", check):
                self.assertEqual(planner.answerability(target, Extraction(True, ("기간",), False), "기간이 되나요?", lambda *_: None).state, state)

    def test_a_failed_rule_reread_does_not_block_fully_approved_documents(self):
        from unittest.mock import patch
        for coverage, state in ((cov(excluded=()), MISSING), (cov(), "failed")):
            tools = _Tools(list_approved_documents=listed(("doc-1", "run-1", coverage)), ruleset_get=ConnectorError("UPSTREAM_UNAVAILABLE", status=502),
                           answerability_check={"rulesets": [{"ruleset_id": "r1"}]})
            planner = NotebookKnowledgeEvidence(_Allowing(True), tools)
            target = planner.with_documents(planner.prepare(CTX))

            def check(call, *_rest):
                call("answerability_check", {})
                return Verdict(MISSING, missing=("표의 조건",), judged=1)

            with patch("daon2_user_api.question_answerability.check_package", check):
                self.assertEqual(planner.answerability(target, Extraction(True, ("기간",), False), "기간이 되나요?", lambda *_: None).state, state)

    def missing_state(self, listing, count, details, editions=None, asked=("r1",), via="answerability_check"):
        """규칙을 읽지 않고 「사실 부족」으로 끝난 판정(규칙을 하나로 못 정함). 상태와 읽은 규칙 수를 돌려준다."""
        from unittest.mock import patch
        ids = [f"r{i}" for i in range(1, count + 1)]
        tools = _Tools(**listing, **{via: {"rulesets": [
            {"ruleset_id": one, "package_id": "k", "package_version": (editions or {}).get(one, 1)} for one in ids]}})
        reads, plain = [], tools.call

        def read(context, connector, tool, arguments):
            if tool != "ruleset_get":
                return plain(context, connector, tool, arguments)
            reads.append(arguments["ruleset_id"])
            tools.answers[tool] = details.get(arguments["ruleset_id"], details["*"]) if isinstance(details, dict) and "*" in details else details
            return plain(context, connector, tool, arguments)

        tools.call = read
        planner = NotebookKnowledgeEvidence(_Allowing(True), tools)
        target = planner.with_documents(planner.prepare(CTX))

        def check(call, *_rest):
            call(via, {})
            return Verdict(MISSING, missing=("경과 일수",), asked=asked, judged=count)

        with patch("daon2_user_api.question_answerability.check_package", check):
            state = planner.answerability(target, Extraction(True, ("기간",), False), "기간이 되나요?", lambda *_: None).state
        return state, len(reads)

    def test_conditions_of_a_rule_that_lost_approval_are_not_asked_back(self):
        """규칙을 읽지 않고 끝난 되묻기도 확인한다. 승인 문서 목록이 없거나(유일한 문서가 취소됨) 걸린 규칙이 많아도 같다."""
        from unittest.mock import patch
        stale = {"evidence": [{"document_id": "doc-1", "resolved": False, "source_approved": False}]}
        fresh = {"evidence": [{"document_id": "doc-1", "resolved": True, "page_no": 1}]}
        full = {"list_approved_documents": listed(("doc-1", "run-2", cov(run="run-2", excluded=())))}
        empty = {"list_approved_documents": listed()}
        for listing in ({}, empty, full):
            for count, reads in ((1, 1), (9, 1)):  # 걸린 규칙이 많으면 지식 판본마다 하나만 읽는다
                with self.subTest(listing=str(listing)[:30], count=count):
                    self.assertEqual(self.missing_state(listing, count, stale), (NO_BASIS, reads))
                    self.assertEqual(self.missing_state(listing, count, fresh), (MISSING, reads))
            unknown = {"evidence": [{"evidence_id": "e1", "resolved": False}]}
            # 되묻는 조건과 무관한 판본의 취소는 되묻기를 막지 않는다. 위치를 모르는 규칙이면 같은 판본의 다음 규칙을 읽는다
            self.assertEqual(self.missing_state(listing, 9, {"*": fresh, "r9": stale}, {"r9": 2}), (MISSING, 1))
            self.assertEqual(self.missing_state(listing, 9, {"*": fresh, "r9": stale}, {"r9": 2}, asked=("r1", "r9")), (NO_BASIS, 2))
            self.assertEqual(self.missing_state(listing, 9, {"*": stale, "r1": unknown}), (NO_BASIS, 2))
            self.assertEqual(self.missing_state(listing, 9, unknown), (MISSING, 3))
            self.assertEqual(self.missing_state(listing, 9, stale, asked=()), (MISSING, 0))
            # 고른 규칙만 바로 판정하면 같은 판본의 다른 규칙은 규칙 목록으로 안다
            self.assertEqual(self.missing_state(listing, 3, {"*": stale, "r1": unknown}, via="ruleset_list"), (NO_BASIS, 2))
            self.assertEqual(self.missing_state(listing, 3, {"*": stale, "r1": unknown}, {"r1": 2}, via="ruleset_list"), (MISSING, 1))
            with patch("daon2_user_api.question_external_evidence.time.sleep") as pause:  # 한도가 차 있어도 통틀어 한 번만 기다린다
                self.assertEqual(self.missing_state(listing, 9, McpError("LIMIT_EXCEEDED", status=429))[0], MISSING)
            self.assertEqual(pause.call_count, 1)
            self.assertEqual(self.missing_state(listing, 1, ConnectorError("UPSTREAM_UNAVAILABLE", status=502))[0], MISSING)
        partial = {"list_approved_documents": listed(("doc-1", "run-1", cov()))}
        excluded = {"evidence": [{"document_id": "doc-1", "resolved": True, "page_no": 3}]}
        self.assertEqual(self.missing_state(partial, 9, excluded)[0], MISSING)  # 걸린 규칙이 많으면 승인 취소만 본다
        self.assertEqual(self.missing_state(partial, 9, ConnectorError("UPSTREAM_UNAVAILABLE", status=502))[0], MISSING)

    def test_names_of_concepts_that_lost_approval_are_not_used(self):
        """규칙은 승인분이어도 조건·결과가 가리키는 개념의 근거가 취소분이면 그 이름을 쓰지 않는다."""
        from unittest.mock import patch
        from daon2_user_api.question_answerability import _Unnamed, _target_label
        from daon2_user_api.question_rule_first import _label
        concept = {"provenance": "EXPERT_APPROVED", "concept_id": "c1", "node_type": "PROPERTY", "label": "계약자 수"}
        for evidence, name in (({"resolved": True}, "계약자 수"), ({"resolved": False, "source_approved": False}, None)):
            planner = NotebookKnowledgeEvidence(_Allowing(True), _Tools(ontology_get_concept={**concept, "evidence": [{"document_id": "doc-1", **evidence}]}))
            seen = []

            def check(call, *_rest):
                seen.append(_label(call, "c1"))
                try:
                    seen.append(_target_label(call, "c1", {}))
                except _Unnamed:
                    seen.append(None)
                return Verdict(NO_BASIS)

            with patch("daon2_user_api.question_answerability.check_package", check):
                planner.answerability(planner.with_documents(planner.prepare(CTX)), Extraction(True, ("기간",), False), "기간이 되나요?", lambda *_: None)
            self.assertEqual(seen, [name, name])


if __name__ == "__main__":
    unittest.main()
