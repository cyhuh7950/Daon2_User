"""WO-K6: Daon 승인 지식의 온톨로지·GraphRAG·RuleSet·승인 자산을 모두 쓴다(신산님 지시 2026-11-12)."""
from __future__ import annotations

import sys
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "mcp-virtual"))

from daon2_user_api.knowledge_connector_service import KIND_TOOLS, SLOW_TOOL_TIMEOUTS, ConnectorContext, KnowledgeConnectorService  # noqa: E402
from daon2_user_api.mcp_client import HttpJsonRpcTransport  # noqa: E402


class ToolDefaultsTests(unittest.TestCase):
    def test_daon2_and_rag_defaults_include_every_tool_the_servers_offer(self):
        # ysna tools/list(2026-11-12): Daon2에는 있는데 Daon2-User 기본 허용에 빠져 있던 도구들.
        self.assertTrue({"graphrag_query", "ontology_traverse", "approved_knowledge_read"} <= KIND_TOOLS["daon2"])
        self.assertTrue({"get_document_text", "list_approved_documents"} <= KIND_TOOLS["daon2_rag"])


class SlowToolTimeoutTests(unittest.TestCase):
    def test_graphrag_waits_long_enough_for_the_server(self):
        # Daon2 안내: graphrag_query는 최대 약 2분, 클라이언트 대기 130초 이상 권장. 기본 25초(최대 60초)로는 끊겼다.
        self.assertGreaterEqual(SLOW_TOOL_TIMEOUTS["graphrag_query"], 130)

    def test_service_passes_the_longer_timeout_only_for_slow_tools(self):
        calls = []
        client = SimpleNamespace(_connection=object(), call_tool=lambda name, arguments, **kw: calls.append((name, kw)) or "ok")
        view = {"kind": "daon2", "endpoint_url": "https://example.test/mcp", "status": "verified", "allowed_scopes": [], "virtual": True, "limits": {}}
        service = KnowledgeConnectorService.__new__(KnowledgeConnectorService)
        service._egress_gate, service._allow_private, service._private_approved_endpoint = None, False, None
        with patch.object(KnowledgeConnectorService, "_client", return_value=(client, view)):
            ctx = ConnectorContext("t", "a")
            service.call(ctx, "kc", "graphrag_query", {"scope": {}, "mode": "local", "query": "q"})
            service.call(ctx, "kc", "ruleset_list", {"scope": {}, "limit": 1})
        self.assertEqual(calls, [("graphrag_query", {"timeout_seconds": SLOW_TOOL_TIMEOUTS["graphrag_query"]}), ("ruleset_list", {})])

    def test_transport_uses_the_per_request_timeout(self):
        seen = []

        class Opener:
            def open(self, request, timeout):  # noqa: A003
                seen.append(timeout)
                raise OSError("stop")

        transport = HttpJsonRpcTransport("https://example.test/mcp", token="t", timeout_seconds=25)
        transport._opener = Opener()
        for timeout in (None, 130):
            try:
                transport.request("tools/call", {"name": "x"}, timeout_seconds=timeout)
            except Exception:  # noqa: BLE001  연결 실패 자체는 이 시험의 관심사가 아니다.
                pass
        self.assertEqual(seen, [25, 130])


import json  # noqa: E402

from daon2_user_api.mcp_client import McpError  # noqa: E402
from daon2_user_api.question_external_evidence import DAON2_TEXT_LIMIT, NotebookKnowledgeEvidence, build_plan_prompt, parse_plan  # noqa: E402
from test_question_external_evidence import CONCEPT, _Scopes, _ToolConnectors, daon2_target  # noqa: E402

APPROVED = "EXPERT_APPROVED"
SEARCH = {"concepts": [{"concept_id": "c1", "snapshot_id": "s1", "score": 0.8, "provenance": APPROVED}]}
TRAVERSE = {"nodes": [{"concept_id": "c1", "label": "보험금 지급"}, {"concept_id": "c2", "label": "지급기준표"}],
            "edges": [{"source": "c1", "target": "c2", "relation_type": "근거"}], "truncated": False, "snapshot_id": "s1", "provenance": APPROVED}
RULE_WITH_CONDITION = {"ruleset_id": "r1", "revision": 6, "name": "입찰무효_규칙", "purpose": "제안서가 없으면 무효", "published": True, "provenance": APPROVED,
                       "formal": {"if": [{"condition_id": "k1", "subject": "s-doc", "operator": "EXISTS", "value": None, "datatype": "boolean"}], "then": []}}


class KnowledgeKindsTests(unittest.TestCase):
    def test_plan_offers_every_daon2_kind(self):
        prompt = build_plan_prompt("질문", (), daon2_target("A"))
        for kind in ("rag", "ontology", "ruleset", "graphrag", "approved", "judgment"):
            self.assertIn(f"- {kind}:", prompt)

    def test_plan_keeps_new_kinds(self):
        raw = json.dumps({"requests": [{"knowledge": "graphrag", "package": "P1", "query": "제출 조건"},
                                       {"knowledge": "judgment", "package": "P1", "query": "제안서 미제출"}]}, ensure_ascii=False)
        self.assertEqual(parse_plan(raw, daon2_target("A")), (("P1", "제출 조건", "graphrag"), ("P1", "제안서 미제출", "judgment")))


class Daon2KindEvidenceTests(unittest.TestCase):
    def finder(self, **responses):
        self.connectors = _ToolConnectors(**responses)
        return NotebookKnowledgeEvidence(_Scopes([]), self.connectors)

    def calls(self):
        return [c[2] for c in self.connectors.calls]

    def test_graphrag_answer_and_evidence_become_one_cited_item(self):
        finder = self.finder(graphrag_query={"mode": "local", "answer": "제안서는 기한 내 제출해야 한다.", "evidence": [{"label": "제출 기한", "text": "마감일까지"}],
                                             "evidence_truncated": False, "warnings": [], "snapshot_id": "g1", "provenance": APPROVED})
        found = finder.run(daon2_target("A"), (("P1", "제출 조건", "graphrag"),))
        self.assertEqual(self.calls(), ["graphrag_query"])
        self.assertEqual({k: self.connectors.calls[0][3][k] for k in ("mode", "query")}, {"mode": "local", "query": "제출 조건"})
        self.assertEqual(found[0].document_name, "GraphRAG · 제출 조건")
        self.assertIn("제안서는 기한 내 제출해야 한다.", found[0].text)
        self.assertIn("마감일까지", found[0].text)

    def test_graphrag_evidence_shows_the_source_excerpt_not_raw_data(self):
        # 실서버(2026-12-21) 근거 항목은 원문 발췌를 excerpt로 준다. 읽을 글이 없는 항목은 원시 데이터 대신 빼 둔다.
        ids = {"evidence_id": "e1", "source_id": "s1", "package_id": "P1", "package_version": "3", "projection_run_id": "r1"}
        finder = self.finder(graphrag_query={"answer": "납입최고 뒤 해지된다.", "evidence": [{**ids, "excerpt": "제10조\n  보험료 납입이 연체된 경우"}, {**ids, "evidence_id": "e2"}],
                                             "snapshot_id": "g1", "provenance": APPROVED})
        found = finder.run(daon2_target("A"), (("P1", "연체", "graphrag"),))
        self.assertEqual(found[0].text, "GraphRAG 답: 납입최고 뒤 해지된다.\n- 제10조\n  보험료 납입이 연체된 경우")

    def test_long_graphrag_excerpts_all_stay_within_the_text_limit(self):
        finder = self.finder(graphrag_query={"answer": "답", "evidence": [{"excerpt": f"근거{n} " + "가" * 1900} for n in range(4)] + [{"excerpt": "근거4 끝"}],
                                             "snapshot_id": "g1", "provenance": APPROVED})
        text = finder.run(daon2_target("A"), (("P1", "연체", "graphrag"),))[0].text
        self.assertLessEqual(len(text), DAON2_TEXT_LIMIT)
        self.assertTrue(text.endswith("- 근거4 끝"))
        for n in range(4):
            self.assertIn(f"- 근거{n} 가", text)
        self.assertEqual(text.count("…"), 4)

    def test_unapproved_graphrag_is_not_used(self):
        finder = self.finder(graphrag_query={"answer": "x", "evidence": [], "provenance": "AUTO"})
        self.assertEqual(finder.run(daon2_target("A"), (("P1", "q", "graphrag"),)), ())

    def test_graphrag_failures_skip_only_that_request(self):
        for code in ("NOT_READY", "SCOPE_FORBIDDEN", "UPSTREAM_UNAVAILABLE", "MCP_UNAVAILABLE"):
            with self.subTest(code=code):
                self.assertEqual(self.finder(graphrag_query=McpError(code)).run(daon2_target("A"), (("P1", "q", "graphrag"),)), ())

    def test_scope_forbidden_package_is_skipped_like_not_ready(self):
        # Daon2 배포(2026-11-12) 뒤 없는 (tenant, 패키지) 조합은 NOT_READY 대신 SCOPE_FORBIDDEN이다. 질문 전체를 실패시키지 않는다.
        self.assertEqual(self.finder(ontology_search_concepts=McpError("SCOPE_FORBIDDEN")).run(daon2_target("A"), (("P1", "보험금", "ontology"),)), ())
        self.assertEqual(self.finder(ruleset_list=McpError("SCOPE_FORBIDDEN")).run(daon2_target("A"), (("P1", "규칙", "ruleset"),)), ())

    def test_ontology_adds_related_concepts_from_traverse(self):
        finder = self.finder(ontology_search_concepts=SEARCH, ontology_get_concept=CONCEPT, ontology_traverse=TRAVERSE)
        found = finder.run(daon2_target("A"), (("P1", "보험금", "ontology"),))
        self.assertEqual(self.calls(), ["ontology_search_concepts", "ontology_get_concept", "ontology_traverse"])
        self.assertIn("관련 개념: 지급기준표(근거)", found[0].text)

    def test_ontology_still_works_when_traverse_is_not_available(self):
        finder = self.finder(ontology_search_concepts=SEARCH, ontology_get_concept=CONCEPT, ontology_traverse=McpError("MCP_TOOL_NOT_ALLOWED"))
        self.assertEqual(len(finder.run(daon2_target("A"), (("P1", "보험금", "ontology"),))), 1)

    def test_approved_asset_is_read_and_cited(self):
        finder = self.finder(approved_knowledge_search={"assets": [{"asset_id": "a1", "version_id": "v1", "asset_name": "지급 안내", "provenance": APPROVED}], "provenance": APPROVED},
                             approved_knowledge_read={"asset_id": "a1", "version_id": "v1", "approval_status": "APPROVED", "version": "1", "content": {"body": "지급은 7일 안에 한다."},
                                                      "evidence": [], "expires_at": None, "revoked_at": None, "provenance": APPROVED})
        found = finder.run(daon2_target("A"), (("P1", "지급", "approved"),))
        self.assertEqual(self.calls(), ["approved_knowledge_search", "approved_knowledge_read"])
        self.assertEqual(found[0].document_name, "승인 자산 · 지급 안내")
        self.assertIn("지급은 7일 안에 한다.", found[0].text)

    def test_revoked_asset_is_not_used(self):
        finder = self.finder(approved_knowledge_search={"assets": [{"asset_id": "a1", "version_id": "v1", "title": "t", "provenance": APPROVED}], "provenance": APPROVED},
                             approved_knowledge_read={"asset_id": "a1", "version_id": "v1", "content": {"body": "x"}, "revoked_at": "2026-11-01T00:00:00Z", "provenance": APPROVED})
        self.assertEqual(finder.run(daon2_target("A"), (("P1", "지급", "approved"),)), ())


class JudgmentTests(unittest.TestCase):
    def finder(self, **responses):
        self.connectors = _ToolConnectors(ruleset_list={"rulesets": [{"ruleset_id": "r1", "published": True}], "provenance": APPROVED}, ruleset_get=RULE_WITH_CONDITION,
                                          ontology_traverse={"nodes": [{"concept_id": "s-doc", "label": "제안서 제출"}], "edges": [], "provenance": APPROVED}, **responses)
        return NotebookKnowledgeEvidence(_Scopes([]), self.connectors)

    def test_facts_are_extracted_by_label_and_evaluated_by_subject_id(self):
        seen = []

        def extract(query, conditions):
            seen.append((query, conditions))
            return {conditions[0]["id"]: False}

        finder = self.finder(ruleset_evaluate={"results": [{"ruleset_id": "r1", "revision": 6, "result": "satisfied", "actual_action_ids": [], "applied_exception_ids": [],
                                                            "resolution_trace": [], "evidence_refs": [], "published": True}], "provenance": APPROVED})
        found = finder.run(daon2_target("A"), (("P1", "제안서 미제출", "judgment"),), extract_facts=extract)
        self.assertEqual(seen[0][1][0]["label"], "제안서 제출")
        evaluate = next(c for c in self.connectors.calls if c[2] == "ruleset_evaluate")[3]
        self.assertEqual((evaluate["ruleset_ids"], evaluate["facts"]), (["r1"], [{"key": "s-doc", "value": False}]))
        self.assertEqual(found[0].document_name, "규칙 판정 · 입찰무효_규칙")
        for part in ("결과: 충족(질문 상황이 이 규칙의 조건에 해당하고 예외에 해당하지 않아 규칙이 적용됨)", "제안서 제출 = 아니오", "참고 판정"):
            self.assertIn(part, found[0].text)

    def test_missing_facts_are_reported_as_needs_review(self):
        finder = self.finder(ruleset_evaluate={"results": [{"ruleset_id": "r1", "revision": 6, "result": "needs_review", "actual_action_ids": [], "applied_exception_ids": [],
                                                            "resolution_trace": ["missing_fact:s-doc"], "evidence_refs": [], "published": True}], "provenance": APPROVED})
        found = finder.run(daon2_target("A"), (("P1", "제안서", "judgment"),), extract_facts=lambda query, conditions: {})
        self.assertIn("결과: 확인 필요(사실이 모자라 규칙이 적용되는지 정하지 못함)", found[0].text)
        self.assertIn("부족한 사실: 제안서 제출", found[0].text)

    def test_without_a_fact_extractor_rules_are_returned_as_text(self):
        found = self.finder().run(daon2_target("A"), (("P1", "제안서", "judgment"),))
        self.assertNotIn("ruleset_evaluate", [c[2] for c in self.connectors.calls])
        self.assertEqual(found[0].document_name, "규칙 · 입찰무효_규칙")


if __name__ == "__main__":
    unittest.main()


class FactParsingTests(unittest.TestCase):
    CONDITIONS = [{"id": "F1", "label": "제안서 제출", "datatype": "boolean", "operator": "eq", "value": True}]

    def test_prompt_lists_conditions_by_label_without_concept_ids(self):
        from daon2_user_api.question_external_evidence import build_facts_prompt
        text = build_facts_prompt("제출 안 했는데 괜찮나요?", self.CONDITIONS)
        for part in ("제출 안 했는데 괜찮나요?", "F1", "제안서 제출", "boolean"):
            self.assertIn(part, text)

    def test_only_known_conditions_are_kept(self):
        from daon2_user_api.question_external_evidence import parse_facts
        raw = '{"facts":[{"id":"F1","value":false},{"id":"F9","value":true},{"id":"F1"}]}'
        self.assertEqual(parse_facts(raw, self.CONDITIONS), {"F1": False})

    def test_unreadable_answer_gives_no_facts(self):
        from daon2_user_api.question_external_evidence import parse_facts
        self.assertEqual(parse_facts("모르겠습니다", self.CONDITIONS), {})


class FactServiceTests(unittest.TestCase):
    """규칙 판정을 고른 질문이면 서비스가 사실 추출 함수를 넘긴다. 그 호출도 전송 승인을 따로 받는다."""

    def setUp(self):
        import json as _json
        from test_question_external_evidence import CTX, FakeCredential, FakeIndex, FakeProviderSettings, _PlanEgress, _PlanTransport, _Repository, daon2_target as d2, external
        from daon2_user_api.question_answering_service import QuestionAnsweringService
        plan = _json.dumps({"requests": [{"knowledge": "judgment", "package": "P1", "query": "제안서 미제출"}]}, ensure_ascii=False)

        class Transport(_PlanTransport):
            def post_json(self, **kwargs):
                if "fact extractor" in _json.dumps(kwargs["payload"], ensure_ascii=False):
                    self.calls += 1
                    self.payloads.append(kwargs["payload"])
                    return {"choices": [{"message": {"content": _json.dumps({"answer": '{"facts":[{"id":"F1","value":false}]}'})}}]}
                return super().post_json(**kwargs)

        test = self

        class Planner:
            def prepare(self, context):
                return d2("제안서 작업")

            def run(self, tgt, requests, extract_facts=None):
                test.extract = extract_facts
                test.facts = extract_facts("제안서 미제출", FactParsingTests.CONDITIONS) if extract_facts else None
                return (external(),)

        self.egress, self.transport = _PlanEgress(), Transport(plan, ["ext-b1"])
        self.make = lambda costs=None: QuestionAnsweringService(FakeProviderSettings(), _Repository(), FakeIndex(()), FakeCredential(), self.transport, self.egress, run_cost_sessions=costs)
        self.Planner, self.ctx = Planner, CTX

    def evidence(self, costs=None):
        service = self.make(costs)
        planner = self.Planner()
        service.set_external_evidence(planner.run, planner=planner)
        return service._external_evidence(self.ctx, "제안서를 안 냈는데 입찰이 무효인가요?")  # noqa: SLF001

    def test_llm_reads_facts_for_the_rule_conditions(self):
        self.evidence()
        self.assertEqual(self.facts, {"F1": False})
        self.assertEqual(len(self.egress.plan_checks), 2)
        self.assertIn("제안서 제출", str(self.transport.payloads[-1]))

    def test_charged_runs_skip_fact_reading(self):
        from test_question_external_evidence import _Costs
        self.evidence(_Costs())
        self.assertEqual(self.facts, {})
        self.assertFalse(any("fact extractor" in str(p) for p in self.transport.payloads))


class KnowledgeStatusTests(unittest.TestCase):
    """선택한 업무 패키지마다 문서·온톨로지·규칙·승인 자산이 준비됐는지 가볍게 확인한다."""

    def service(self, daon2=True, **responses):
        from daon2_user_api.mcp_client import McpError  # noqa: F401
        from test_knowledge_scope_service import CTX, _Store, scope
        rag_page = {"scopes": [scope("p1", "w1", 7), scope("p1", "w2", 2)], "next_cursor": None}
        calls = self.calls = []

        class Connectors:
            def list(self, _context):  # noqa: A003
                items = [{"connector_id": "kc-rag", "kind": "daon2_rag", "status": "verified"}]
                return items + ([{"connector_id": "kc-d2", "kind": "daon2", "status": "verified"}] if daon2 else [])

            def call(self, context, connector_id, tool, arguments):
                calls.append((connector_id, tool, dict(arguments)))
                if tool == "list_knowledge_scopes":
                    return SimpleNamespace(structured=rag_page, is_error=False)
                value = responses[tool]
                value = value(arguments) if callable(value) else value
                if isinstance(value, Exception):
                    raise value
                return SimpleNamespace(structured=value, is_error=False)

        from daon2_user_api.knowledge_scope_service import KnowledgeScopeService
        self.ctx = CTX
        return KnowledgeScopeService(_Store(rows=[("p1", "프로젝트", "w1", "제안서 작업"), ("p1", "프로젝트", "w2", "보험")]), Connectors())

    def ready(self):
        from daon2_user_api.mcp_client import McpError
        def by_package(ok):
            return lambda arguments: ok if arguments["scope"]["work_package_id"] == "w1" else McpError("SCOPE_FORBIDDEN")
        return dict(
            ontology_search_concepts=by_package({"concepts": [], "result_state": "EMPTY_RESULT", "provenance": "EXPERT_APPROVED"}),
            ruleset_list=by_package({"rulesets": [{"ruleset_id": "r1"}], "provenance": "EXPERT_APPROVED"}),
            approved_knowledge_search=by_package({"assets": [], "provenance": "EXPERT_APPROVED"}))

    def test_each_selected_package_reports_its_knowledge(self):
        result = self.service(**self.ready()).knowledge_status(self.ctx, "nb-1")
        first, second = result["items"]
        self.assertEqual((first["work_package_id"], first["document_count"]), ("w1", 7))
        self.assertEqual(first["kinds"], {"rag": "ready", "ontology": "ready", "ruleset": "ready", "approved": "empty", "graphrag": "unknown"})
        self.assertEqual(second["kinds"], {"rag": "ready", "ontology": "not_ready", "ruleset": "not_ready", "approved": "not_ready", "graphrag": "not_ready"})
        scope_sent = next(c[2]["scope"] for c in self.calls if c[1] == "ruleset_list")
        self.assertEqual(scope_sent, {"tenant_id": "src-tenant", "project_id": "p1", "work_package_id": "w1"})

    def test_graphrag_is_never_called_for_status(self):
        self.service(**self.ready()).knowledge_status(self.ctx, "nb-1")
        self.assertNotIn("graphrag_query", [c[1] for c in self.calls])

    def test_without_daon2_connection_only_documents_are_shown(self):
        result = self.service(daon2=False).knowledge_status(self.ctx, "nb-1")
        self.assertEqual(result["items"][0]["kinds"], {"rag": "ready", "ontology": "none", "ruleset": "none", "approved": "none", "graphrag": "none"})

    def test_server_failure_is_unknown_not_an_error(self):
        from daon2_user_api.mcp_client import McpError
        broken = {name: McpError("UPSTREAM_UNAVAILABLE") for name in ("ontology_search_concepts", "ruleset_list", "approved_knowledge_search")}
        kinds = self.service(**broken).knowledge_status(self.ctx, "nb-1")["items"][0]["kinds"]
        self.assertEqual(kinds["ontology"], "unknown")
        self.assertEqual(kinds["ruleset"], "unknown")


class ReviewFixTests(unittest.TestCase):
    """2026-11-12 브랜치 검토에서 나온 결함."""

    def finder(self, **responses):
        self.connectors = _ToolConnectors(**responses)
        return NotebookKnowledgeEvidence(_Scopes([]), self.connectors)

    def test_any_graphrag_failure_skips_only_that_request(self):
        for code in ("MCP_HTTP_ERROR", "MCP_RATE_LIMITED", "MCP_RESPONSE_TOO_LARGE", "MCP_RESPONSE_INVALID", "MCP_TOOL_NOT_ALLOWED"):
            with self.subTest(code=code):
                self.assertEqual(self.finder(graphrag_query=McpError(code)).run(daon2_target("A"), (("P1", "q", "graphrag"),)), ())

    def test_graphrag_error_result_is_skipped(self):
        finder = self.finder()
        finder._connectors.call = lambda *a, **k: SimpleNamespace(structured=None, is_error=True)  # noqa: SLF001
        self.assertEqual(finder.run(daon2_target("A"), (("P1", "q", "graphrag"),)), ())

    def test_tool_not_allowed_on_an_older_connection_is_skipped(self):
        # 이 기능 이전에 등록된 연결은 허용 도구에 새 도구가 없다. 질문 전체를 실패시키지 않는다.
        self.assertEqual(self.finder(approved_knowledge_search=McpError("MCP_TOOL_NOT_ALLOWED")).run(daon2_target("A"), (("P1", "q", "approved"),)), ())

    def test_expired_withdrawn_or_unapproved_assets_are_not_used(self):
        content = {"asset_id": "a1", "version_id": "v1", "approval_status": "APPROVED", "content": {"body": "본문"}, "expires_at": None, "revoked_at": None, "provenance": APPROVED}
        cases = {
            "search_revoked": ({"revoked_at": "2026-01-01T00:00:00Z"}, {}),
            "search_expired": ({"expires_at": "2000-01-01T00:00:00Z"}, {}),
            "search_unapproved": ({"approval_status": "DRAFT"}, {}),
            "read_expired": ({}, {"expires_at": "2000-01-01T00:00:00Z"}),
        }
        for name, (row_over, read_over) in cases.items():
            with self.subTest(name):
                row = {"asset_id": "a1", "version_id": "v1", "asset_name": "안내", "approval_status": "APPROVED", "expires_at": None, "revoked_at": None, **row_over}
                finder = self.finder(approved_knowledge_search={"assets": [row], "provenance": APPROVED}, approved_knowledge_read={**content, **read_over})
                self.assertEqual(finder.run(daon2_target("A"), (("P1", "q", "approved"),)), ())

    def test_unexpected_rule_shape_does_not_fail_the_question(self):
        rule = {"revision": 1, "name": "규칙", "purpose": "", "formal": "깨진 형식", "published": True, "provenance": APPROVED}
        finder = self.finder(ruleset_list={"rulesets": [{"ruleset_id": "r1", "published": True}], "provenance": APPROVED}, ruleset_get=rule,
                             ruleset_evaluate={"results": [{"ruleset_id": "r1", "revision": 1, "result": "needs_review", "resolution_trace": []}], "provenance": APPROVED})
        found = finder.run(daon2_target("A"), (("P1", "q", "judgment"),), extract_facts=lambda q, c: {})
        self.assertEqual([item.document_name for item in found], ["규칙 판정 · 규칙"])


class SingleTokenTests(unittest.TestCase):
    """WO-K6 C: Daon2 범용 토큰(단일 주소)의 HTTP 오류와 패키지 목록의 services."""

    def finder(self, **responses):
        self.connectors = _ToolConnectors(**responses)
        return NotebookKnowledgeEvidence(_Scopes([]), self.connectors)

    def test_out_of_scope_and_rate_limit_skip_that_kind(self):
        # 범용 토큰은 범위 밖을 HTTP 403(MCP_FORBIDDEN), 한도 초과를 429(MCP_RATE_LIMITED)로 답한다.
        for code in ("MCP_FORBIDDEN", "MCP_RATE_LIMITED"):
            for kind, tool in (("ontology", "ontology_search_concepts"), ("ruleset", "ruleset_list"), ("approved", "approved_knowledge_search")):
                with self.subTest(code=code, kind=kind):
                    self.assertEqual(self.finder(**{tool: McpError(code)}).run(daon2_target("A"), (("P1", "q", kind),)), ())

    def test_rejected_token_asks_to_check_the_connection(self):
        from daon2_user_api.question_external_evidence import ExternalEvidenceError
        with self.assertRaises(ExternalEvidenceError) as caught:
            self.finder(ontology_search_concepts=McpError("MCP_UNAUTHENTICATED")).run(daon2_target("A"), (("P1", "q", "ontology"),))
        self.assertEqual(caught.exception.code, "KNOWLEDGE_CONNECTOR_NOT_CONFIGURED")


class StatusFromServicesTests(KnowledgeStatusTests):
    """패키지 목록에 services가 오면 온톨로지·규칙·GraphRAG는 조회 없이 그 값을 쓴다."""

    def service(self, daon2=True, services=None, **responses):
        svc = super().service(daon2=daon2, **responses)
        original = svc._connectors.call  # noqa: SLF001

        def call(context, connector_id, tool, arguments):
            result = original(context, connector_id, tool, arguments)
            if tool == "list_knowledge_scopes" and services is not None:
                rows = [{**row, "services": services.get(row["work_package_id"])} for row in result.structured["scopes"]]
                return SimpleNamespace(structured={**result.structured, "scopes": rows}, is_error=False)
            return result
        svc._connectors.call = call  # noqa: SLF001
        return svc

    def test_services_replace_probes_for_ontology_ruleset_and_graphrag(self):
        from daon2_user_api.mcp_client import McpError as Err
        services = {"w1": {"ontology": True, "graphrag": True, "ruleset": False, "rag_evidence": True},
                    "w2": {"ontology": False, "graphrag": False, "ruleset": False, "rag_evidence": True}}
        result = self.service(services=services, approved_knowledge_search={"assets": [{"asset_id": "a"}], "provenance": "EXPERT_APPROVED"},
                              ontology_search_concepts=Err("X"), ruleset_list=Err("X")).knowledge_status(self.ctx, "nb-1")
        first, second = result["items"]
        self.assertEqual(first["kinds"], {"rag": "ready", "ontology": "ready", "ruleset": "not_ready", "approved": "ready", "graphrag": "ready"})
        self.assertEqual(second["kinds"]["graphrag"], "not_ready")
        self.assertEqual(sorted({c[1] for c in self.calls}), ["approved_knowledge_search", "list_knowledge_scopes"])

    def test_forbidden_probe_means_not_ready(self):
        from daon2_user_api.mcp_client import McpError as Err
        kinds = self.service(ontology_search_concepts=Err("MCP_FORBIDDEN"), ruleset_list=Err("MCP_FORBIDDEN"), approved_knowledge_search=Err("MCP_FORBIDDEN")).knowledge_status(self.ctx, "nb-1")["items"][0]["kinds"]
        self.assertEqual((kinds["ontology"], kinds["ruleset"], kinds["approved"]), ("not_ready", "not_ready", "not_ready"))


class DefaultToolNarrowingTests(unittest.TestCase):
    """도구를 고르지 않고 등록한 연결은 연결 확인 때 서버에 있는 기본 도구만 남긴다(2026-11-12 잘못 등록된 사례)."""

    def test_untouched_defaults_keep_only_tools_the_server_offers(self):
        from daon2_user_api.knowledge_connector_service import narrowed_default_tools
        offered = {"search_document_evidence", "get_document_evidence", "get_document_text", "list_approved_documents", "list_knowledge_scopes", "ruleset_list"}
        kept = narrowed_default_tools("daon2_rag", sorted(KIND_TOOLS["daon2_rag"]), offered)
        self.assertEqual(set(kept), {"search_document_evidence", "get_document_evidence", "get_document_text", "list_approved_documents", "list_knowledge_scopes"})

    def test_chosen_tools_are_never_changed(self):
        from daon2_user_api.knowledge_connector_service import narrowed_default_tools
        self.assertIsNone(narrowed_default_tools("daon2_rag", ["search_document_evidence", "list_documents"], {"search_document_evidence"}))

    def test_server_without_the_core_tools_still_fails(self):
        from daon2_user_api.knowledge_connector_service import narrowed_default_tools
        self.assertIsNone(narrowed_default_tools("daon2_rag", sorted(KIND_TOOLS["daon2_rag"]), {"get_document_text"}))
        self.assertIsNone(narrowed_default_tools("daon2", sorted(KIND_TOOLS["daon2"]), {"search_document_evidence"}))

    def test_nothing_to_narrow_when_everything_exists(self):
        from daon2_user_api.knowledge_connector_service import narrowed_default_tools
        self.assertIsNone(narrowed_default_tools("daon2", sorted(KIND_TOOLS["daon2"]), set(KIND_TOOLS["daon2"])))


class StudioJudgmentTests(unittest.TestCase):
    """C 2단계: 스튜디오가 규칙 판정을 고르면 스튜디오 LLM으로 사실을 읽어 판정한다."""
    CONDITIONS = [{"id": "F1", "label": "제안서 제출", "datatype": "boolean", "operator": "eq", "value": True}]

    def make(self, kind="judgment", facts_error=None):
        from daon2_user_api.question_external_evidence import EvidenceTarget
        from daon2_user_api.studio_knowledge import StudioKnowledge
        test = self
        self.prompts, self.seen = [], []

        class Finder:
            def prepare(self, context):
                return EvidenceTarget(SimpleNamespace(tenant_id="t"), "kc-rag", ({"alias": "P1", "project_id": "p1", "project_name": "프로젝트", "work_package_id": "w1",
                                                                                 "work_package_name": "제안서 작업", "tenant_id": "t-1"},), "ctx-d2", "kc-d2")

            def run(self, target, requests, limit=5, **options):
                test.seen.append((tuple(requests), options))
                extract = options.get("extract_facts")
                test.facts = extract("제안서 미제출", StudioJudgmentTests.CONDITIONS) if extract else None
                return ()

        class LLM:
            def generate(self, context, prompt, cancel_check=None):
                test.prompts.append(prompt)
                if prompt.schema_name == "authoring_unit_plan":
                    return SimpleNamespace(data={"requests": [{"knowledge": kind, "package": "P1", "query": "제안서 미제출"}]})
                if facts_error:
                    raise facts_error
                return SimpleNamespace(data={"facts": [{"id": "F1", "value": False}, {"id": "F9", "value": True}]})

        return StudioKnowledge(LLM(), Finder())

    def test_judgment_request_reads_facts_with_the_studio_llm(self):
        from daon2_user_api.studio_text_generation import StudioPrompt  # noqa: F401
        self.make().find_requested(CTX_STUDIO, "제안서를 안 내면 입찰이 무효인가")
        self.assertEqual(self.facts, {"F1": False})
        facts_prompt = self.prompts[-1]
        self.assertEqual(facts_prompt.schema_name, "studio_rule_facts")
        self.assertIn("제안서 제출", facts_prompt.user)
        self.assertIn("제안서를 안 내면 입찰이 무효인가", facts_prompt.user)

    def test_other_kinds_do_not_pass_a_fact_reader(self):
        self.make(kind="ontology").find_requested(CTX_STUDIO, "용어")
        self.assertEqual(self.seen[0][1], {})

    def test_fact_reading_failure_judges_without_facts(self):
        from daon2_user_api.studio_workspace import StudioError
        self.make(facts_error=StudioError("PROVIDER_UNAVAILABLE", 503)).find_requested(CTX_STUDIO, "질문")
        self.assertEqual(self.facts, {})


from daon2_user_api.studio_workspace import StudioContext as _StudioContext  # noqa: E402
CTX_STUDIO = _StudioContext("tenant-1", "workspace-1", "actor-1", "trace-1", "policy-1", "notebook-1")


class AuthoringJudgmentTests(StudioJudgmentTests):
    """문서 작성의 소목차 자료 수집도 규칙 판정을 고르면 사실을 읽는다."""

    def gather(self, kind="judgment"):
        from daon2_user_api.authoring.pipeline import AuthoringPipeline
        from daon2_user_api.studio_v2_generation import GenerationContext
        knowledge = self.make(kind=kind)
        pipeline = AuthoringPipeline(None, None, knowledge._llm, None, lambda *a: None, evidence=knowledge._finder)  # noqa: SLF001
        ctx = GenerationContext(CTX_STUDIO, "out-1", "report", None, {}, (), "", "ko", "create", lambda p, n: None, lambda: None)
        unit = {"section_title": "입찰", "title": "제안서 제출 의무", "purpose": "제출하지 않으면 어떻게 되는지", "target_chars": 800}
        return pipeline._gather_unit(ctx, unit, [])  # noqa: SLF001

    def test_unit_with_judgment_reads_facts(self):
        self.gather()
        self.assertEqual(self.facts, {"F1": False})
        self.assertIn("제안서 제출 의무", self.prompts[-1].user)

    def test_unit_without_judgment_passes_no_reader(self):
        self.gather(kind="ontology")
        self.assertEqual(self.seen[0][1], {})


class VerifyNarrowingTests(unittest.TestCase):
    """검토 반영: 도구를 줄였으면 연결됨이어도 그 사실을 남기고, 줄이다 충돌하면 확인 실패로 기록한다."""

    def service(self, narrow_error=None):
        from contextlib import contextmanager
        svc = KnowledgeConnectorService.__new__(KnowledgeConnectorService)
        svc._allow_private, svc._private_approved_endpoint = False, None
        self.updates = []
        test = self
        client = SimpleNamespace(connect=lambda: SimpleNamespace(protocol_version="2026-07-28"),
                                 list_tools=lambda: [{"name": n} for n in ("search_document_evidence", "list_knowledge_scopes", "get_document_text")])
        view = {"kind": "daon2_rag", "endpoint_url": "https://example.test/mcp", "allowed_tools": sorted(KIND_TOOLS["daon2_rag"]), "version": 1}
        svc._client = lambda context, cid: (client, view)

        def set_tools(context, cid, tools, version):
            if narrow_error:
                raise narrow_error
            return {**view, "allowed_tools": tools, "version": 2}
        svc.set_allowed_tools = set_tools

        class Conn:
            def execute(self, sql, params):
                test.updates.append(params)
                return SimpleNamespace(fetchone=lambda: params)

        @contextmanager
        def tx(scope):
            yield Conn()
        svc._store = SimpleNamespace(_transaction=tx)
        svc._scope = lambda context, cap: None
        return svc

    def verify(self, **kw):
        with patch("daon2_user_api.knowledge_connector_service._view", lambda row: {"status": row[0], "error_code": row[1]}):
            return self.service(**kw).verify(ConnectorContext("t", "a"), "kc-1")

    def test_reduced_tools_are_recorded_on_a_verified_connection(self):
        self.assertEqual(self.verify(), {"status": "verified", "error_code": "CONNECTOR_TOOLS_REDUCED"})

    def test_conflict_while_narrowing_is_recorded_not_raised(self):
        from daon2_user_api.knowledge_connector_service import ConnectorError
        self.assertEqual(self.verify(narrow_error=ConnectorError("CONNECTOR_VERSION_CONFLICT", 409)), {"status": "failed", "error_code": "CONNECTOR_VERSION_CONFLICT"})


class ToolLimitTests(unittest.TestCase):
    def test_reads_limit_maximum_from_the_tool_list(self):
        svc = KnowledgeConnectorService.__new__(KnowledgeConnectorService)
        client = SimpleNamespace(_connection=object(), _tools={"list_knowledge_scopes": {"name": "list_knowledge_scopes", "inputSchema": {"properties": {"limit": {"maximum": 50}}}}},
                                 list_tools=lambda: [])
        svc._client = lambda context, cid: (client, {"status": "verified"})
        checked = []
        svc._authorize_egress = lambda context, view, arguments: checked.append(arguments)
        self.assertEqual(svc.tool_limit(ConnectorContext("t", "a"), "kc", "list_knowledge_scopes"), 50)
        self.assertEqual(len(checked), 1)  # 서버에 묻기 전에 외부 전송 확인을 거친다
        self.assertIsNone(svc.tool_limit(ConnectorContext("t", "a"), "kc", "missing_tool"))


class SharedCallBudgetTests(unittest.TestCase):
    """계획 검색이 상한(8회)을 다 쓰고 아무것도 못 찾으면, 문서 대체 검색이 상한을 새로 받지 않는다."""

    def test_fallback_does_not_get_a_fresh_budget(self):
        from daon2_user_api.question_external_evidence import MAX_PLAN_CALLS, run_planned
        rows = [{"concept_id": f"c{i}", "snapshot_id": "s1", "score": 0.5, "provenance": APPROVED} for i in range(3)]
        connectors = _ToolConnectors(ontology_search_concepts={"concepts": rows}, ontology_get_concept={**CONCEPT, "provenance": "DRAFT"},
                                     search_document_evidence={"result": []})
        finder = NotebookKnowledgeEvidence(_Scopes([]), connectors)
        target = daon2_target("A", "B", "C")
        requests = tuple((f"P{i}", "q", "ontology") for i in (1, 2, 3))
        fallback = tuple((f"P{i}", "q") for i in (1, 2, 3))
        run_planned(finder, target, requests, fallback)
        self.assertLessEqual(len(connectors.calls), MAX_PLAN_CALLS)

    def test_unused_budget_still_reaches_the_fallback(self):
        from daon2_user_api.question_external_evidence import run_planned
        connectors = _ToolConnectors(graphrag_query={"answer": "", "provenance": APPROVED}, search_document_evidence={"result": []})
        finder = NotebookKnowledgeEvidence(_Scopes([]), connectors)
        run_planned(finder, daon2_target("A"), (("P1", "q", "graphrag"),), (("P1", "q"),))
        self.assertEqual([c[2] for c in connectors.calls], ["graphrag_query", "search_document_evidence"])


class OntologyWithDocumentsTests(unittest.TestCase):
    """요약 항목(온톨로지)만 찾았으면 문서 원문도 함께 찾는다. 요약만으로 답해 청약철회 기간을 환급 기한으로 잘못 썼다."""

    ROWS = [{"document_id": "d1", "version_id": "v1", "run_id": "r1", "block_id": f"b{i}", "page_no": i + 1, "similarity": 0.9 - i / 100, "text": f"원문 {i}"} for i in range(5)]
    QUESTION = (("P1", "청약철회와 계약취소의 차이"),)

    def run_plan(self, requests, fallback=QUESTION, names=("A",), concepts=1, documents=True, rows=ROWS, **responses):
        from daon2_user_api.question_external_evidence import run_planned
        found = [{"concept_id": f"c{i}", "snapshot_id": "s1", "score": 0.5, "provenance": APPROVED} for i in range(concepts)]
        self.connectors = _ToolConnectors(**{"ontology_search_concepts": {"concepts": found}, "ontology_get_concept": CONCEPT, "ontology_traverse": TRAVERSE,
                                             "search_document_evidence": {"result": rows}, **responses})
        return run_planned(NotebookKnowledgeEvidence(_Scopes([]), self.connectors), daon2_target(*names), requests, fallback, with_documents=documents)

    def searched(self):
        return [c[3]["question"] for c in self.connectors.calls if c[2] == "search_document_evidence"]

    @staticmethod
    def titles(found):
        return [item.document_name for item in found]

    def test_documents_join_a_summary_only_result(self):
        found = self.run_plan((("P1", "청약철회", "ontology"),))
        self.assertEqual(self.searched(), ["청약철회와 계약취소의 차이", "청약철회"])
        self.assertEqual(len(found), 5)
        self.assertEqual(sum(str(name).startswith("온톨로지 · ") for name in self.titles(found)), 1)

    def test_many_summary_queries_still_leave_calls_for_documents(self):
        from daon2_user_api.question_external_evidence import MAX_PLAN_CALLS
        requests = tuple(("P1", query, "ontology") for query in ("청약철회", "계약취소", "계약해지"))
        found = self.run_plan(requests, concepts=2)
        self.assertIn("청약철회와 계약취소의 차이", self.searched())
        self.assertLessEqual(len(self.connectors.calls), MAX_PLAN_CALLS)
        self.assertTrue(any(item.text.startswith("원문") for item in found))

    def test_every_package_gets_a_document_search(self):
        from daon2_user_api.question_external_evidence import MAX_PLAN_CALLS
        fallback = tuple((f"P{i}", "질문") for i in (1, 2, 3))
        self.run_plan(tuple((f"P{i}", "용어", "ontology") for i in (1, 2, 3)), fallback, ("A", "B", "C"), concepts=2)
        self.assertGreaterEqual(self.searched().count("질문"), 3)
        self.assertLessEqual(len(self.connectors.calls), MAX_PLAN_CALLS)

    def test_no_documents_keeps_the_summary(self):
        found = self.run_plan((("P1", "청약철회", "ontology"),), rows=[])
        self.assertEqual(self.titles(found), ["온톨로지 · 보험금 지급"])

    def test_a_plan_with_a_document_search_is_not_searched_again(self):
        self.run_plan((("P1", "청약철회", "ontology"), ("P1", "철회 기간")))
        self.assertEqual(self.searched(), ["철회 기간"])

    def test_other_approved_answers_do_not_need_documents(self):
        self.run_plan((("P1", "흐름", "graphrag"),), graphrag_query={"answer": "답", "provenance": APPROVED})
        self.assertEqual(self.searched(), [])

    def test_summary_left_alone_by_a_failed_graph_is_joined(self):
        found = self.run_plan((("P1", "흐름", "graphrag"), ("P1", "청약철회", "ontology")), graphrag_query=McpError("UPSTREAM_UNAVAILABLE", retryable=True))
        self.assertEqual(len(found), 5)

    def test_a_failed_document_search_keeps_the_summary(self):
        found = self.run_plan((("P1", "청약철회", "ontology"),), search_document_evidence=McpError("UPSTREAM_UNAVAILABLE", retryable=True))
        self.assertEqual(self.titles(found), ["온톨로지 · 보험금 지급"])

    def test_a_rejected_connection_is_still_reported(self):
        from daon2_user_api.question_external_evidence import ExternalEvidenceError
        with self.assertRaises(ExternalEvidenceError) as caught:
            self.run_plan((("P1", "청약철회", "ontology"),), search_document_evidence=McpError("MCP_UNAUTHENTICATED"))
        self.assertEqual(caught.exception.code, "KNOWLEDGE_CONNECTOR_NOT_CONFIGURED")

    def test_summaries_do_not_use_up_the_planned_document_search(self):
        self.run_plan((("P1", "철회", "ontology"), ("P1", "취소", "ontology"), ("P1", "철회 기간")), concepts=2)
        self.assertEqual(self.searched(), ["철회 기간"])

    def test_planned_documents_that_find_nothing_are_searched_with_the_question(self):
        self.run_plan((("P1", "철회", "ontology"), ("P1", "철회 기간")), rows=[])
        self.assertEqual(self.searched(), ["철회 기간", "청약철회와 계약취소의 차이", "철회"])

    def test_follow_up_question_is_also_searched_with_the_planned_terms(self):
        self.run_plan((("P1", "청약철회", "ontology"), ("P1", "계약취소", "ontology")), (("P1", "그건 언제까지?"),), concepts=2)
        self.assertEqual(self.searched(), ["그건 언제까지?", "청약철회", "계약취소"])

    def test_documents_are_not_outnumbered_by_summaries(self):
        found = self.run_plan((("P1", "청약철회", "ontology"),), concepts=3)
        self.assertEqual(sum(item.text.startswith("원문") for item in found), 3)

    def test_reserved_calls_do_not_drop_other_approved_knowledge(self):
        asset = {"asset_id": "a1", "version_id": "v1", "provenance": APPROVED}
        found = self.run_plan((("P1", "철회", "ontology"), ("P1", "안내", "approved")), tuple((f"P{i}", "질문") for i in (1, 2, 3, 4)), ("A", "B", "C", "D"), concepts=2,
                              approved_knowledge_search={"assets": [asset], "provenance": APPROVED},
                              approved_knowledge_read={"content": {"title": "안내", "body": "본문"}, "provenance": APPROVED})
        self.assertIn("승인 자산 · 안내", self.titles(found))

    def test_callers_that_do_not_ask_keep_the_old_search(self):
        self.run_plan((("P1", "청약철회", "ontology"),), documents=False)
        self.assertEqual(self.searched(), [])


class StatusCacheTests(KnowledgeStatusTests):
    """패키지 상태는 질문과 같은 호출 한도를 쓰므로, 같은 선택이면 짧게 다시 쓴다."""

    def test_same_selection_is_reused_for_a_short_while(self):
        service = self.service(**self.ready())
        now = [100.0]
        service._clock = lambda: now[0]  # noqa: SLF001
        first = service.knowledge_status(self.ctx, "nb-1")
        calls = len(self.calls)
        self.assertEqual(service.knowledge_status(self.ctx, "nb-1"), first)
        self.assertEqual(len(self.calls), calls)
        now[0] += 61
        service.knowledge_status(self.ctx, "nb-1")
        self.assertGreater(len(self.calls), calls)

    def test_other_notebook_is_not_reused(self):
        service = self.service(**self.ready())
        service.knowledge_status(self.ctx, "nb-1")
        calls = len(self.calls)
        service.knowledge_status(self.ctx, "nb-2")
        self.assertGreater(len(self.calls), calls)
