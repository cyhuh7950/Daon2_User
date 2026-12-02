"""WO-N13: 질문 답변 가능 여부 표준 흐름. 판정은 Daon2가 하고 사용자 앱은 결과를 바꾸지 않는다."""
from __future__ import annotations

import json
import unittest
from types import SimpleNamespace

from daon2_user_api.knowledge_connector_service import KIND_TOOLS, SLOW_TOOL_TIMEOUTS
from daon2_user_api.mcp_client import McpError
from daon2_user_api.question_answerability import AnswerabilityFlow, KnowledgeFound, number_stated, typed_value
from daon2_user_api.question_external_evidence import MAX_PLAN_CALLS, ExternalEvidenceError, NotebookKnowledgeEvidence, run_planned
from test_question_external_evidence import _Scopes, daon2_target

APPROVED = "EXPERT_APPROVED"
TOOL = "answerability_check"
OLD_PATH = {"ruleset_list": {"rulesets": [], "provenance": APPROVED}, "search_document_evidence": {"result": []}}


def answer(state, rules=(1,), missing=(), result="satisfied", criteria=()):
    return {"state": state, "basis": "ruleset" if rules else "criteria_only" if criteria else "none", "provenance": APPROVED, "resolved_terms": [{"term": "계약자"}],
            "missing_facts": [{"key": f"key-{name}", "name": name, "required_by": [{"ruleset_id": f"id-{n}", "revision": 1, "part": "condition"}]} for name, n in missing],
            "rulesets": [{"ruleset_id": f"id-{n}", "revision": 1, "name": f"규칙{n}", "result": result if state == "answerable" else "needs_review"} for n in rules],
            "criteria": list(criteria)}


class Connectors:
    """answerability_check 응답은 순서대로, ruleset_get은 규칙별로 준다."""

    def __init__(self, checks, types=None, others=None):
        self.checks, self.types, self.others, self.calls = list(checks), types or {}, others or {}, []

    def call(self, context, connector_id, tool, arguments):
        self.calls.append((tool, dict(arguments)))
        if tool == TOOL:
            response = self.checks.pop(0)
        elif tool == "ruleset_get":
            conditions = [{"subject": key, "datatype": kind, "operator": "EQUALS", "value": value} for key, (kind, value) in self.types.items()]
            response = {"ruleset_id": arguments["ruleset_id"], "revision": 1, "name": "규칙", "purpose": "목적", "published": True, "provenance": APPROVED,
                        "formal": {"if": conditions, "then": [], "unless": []}}
        else:
            response = self.others[tool]
        if isinstance(response, Exception):
            raise response
        return SimpleNamespace(structured=response, is_error=False)

    def checked(self):
        return [arguments for tool, arguments in self.calls if tool == TOOL]


class Llm:
    """지시문으로 단계를 구분해 정해 둔 답을 준다."""

    def __init__(self, terms=("계약자",), facts=None, picks=(), quote=None):
        self.terms, self.facts, self.picks, self.quote, self.prompts = terms, facts or {}, picks, quote, []

    def __call__(self, text, system):
        self.prompts.append((system, text))
        if "term extractor" in system:
            return None if self.terms is None else json.dumps({"terms": list(self.terms)}, ensure_ascii=False)
        if "rule selector" in system:
            return json.dumps({"rules": list(self.picks)})
        rows = [{"id": line[2:].split(":")[0], "value": value, "quote": self.quote or text.split("\n")[1]} for line in text.split("\n") for name, value in self.facts.items()
                if line.startswith("- F") and f": {name} (" in line]
        return json.dumps({"facts": rows}, ensure_ascii=False)


class FlowCase(unittest.TestCase):
    def ask(self, checks, llm=None, types=None, others=None, question="계약자가 2명이면 의무를 함께 지나요?", packages=("A",), history=(), repeat=1):
        self.llm = llm or Llm()
        self.connectors = Connectors(checks, types, others)
        self.flow = AnswerabilityFlow(question, history, self.llm)
        finder = NotebookKnowledgeEvidence(_Scopes([]), self.connectors)
        requests = tuple((f"P{i + 1}", f"계획 검색어{n}", "judgment") for i in range(len(packages)) for n in range(repeat))
        return run_planned(finder, daon2_target(*packages), requests, (("P1", question),), extract_facts=lambda q, c: {}, answerability=self.flow)


class ReviewFocusTests(FlowCase):
    def test_broad_term_narrows_to_question_rule_without_extra_facts(self):
        first = answer("missing_facts", (1, 2, 3, 4), (("계약자 수", 1), ("무관한 사실", 2)))
        second = answer("missing_facts", (1, 2, 3, 4), (("무관한 사실", 2),))
        found = self.ask([first, second, answer("answerable")], Llm(facts={"계약자 수": 2}, picks=["R1"]), {"key-계약자 수": ("integer", 2)})
        self.assertEqual(self.connectors.checked()[2]["ruleset_ids"], ["id-1"])
        self.assertEqual(self.connectors.checked()[2]["facts"], [{"key": "key-계약자 수", "value": 2}])
        self.assertIsNone(self.flow.notice)
        self.assertIn("결과: 충족", found[0].text)
        self.assertNotIn("무관한 사실", found[0].text)

    def test_single_candidate_or_answerable_does_not_recall(self):
        self.ask([answer("answerable", (1, 2))], Llm(picks=["R1"]))
        self.assertEqual(len(self.connectors.checked()), 1)
        self.ask([answer("missing_facts", (1,), (("계약자 수", 1),))], Llm(picks=["R1"]))
        self.assertEqual(len(self.connectors.checked()), 1)

    def test_ambiguous_question_keeps_first_missing_facts(self):
        found = self.ask([answer("missing_facts", (1, 2), (("계약자 수", 1), ("계약일", 2)))], Llm(picks=[]))
        self.assertEqual(len(self.connectors.checked()), 1)
        self.assertIn("계약자 수, 계약일", self.flow.notice)
        self.assertEqual(tuple(found), ())

    def test_no_basis_never_asks_facts(self):
        found = self.ask([answer("no_approved_basis", ())])
        self.assertEqual(len(self.connectors.calls), 1)  # 문서 대체 검색도 하지 않는다.
        self.assertIn("승인된 근거가 없어", self.flow.notice)
        self.assertNotIn("사실", self.flow.notice)
        self.assertEqual(tuple(found), ())

    def test_first_call_has_no_ruleset_ids_and_at_most_one_narrowing(self):
        miss = answer("missing_facts", (1, 2), (("계약자 수", 1), ("계약일", 2)))
        self.ask([miss, miss, answer("missing_facts", (1,), (("계약자 수", 1),))], Llm(facts={"계약자 수": 2}, picks=["R1"]), {"key-계약자 수": ("integer", 2)})
        checked = self.connectors.checked()
        self.assertEqual((checked[0]["terms"], checked[0]["facts"]), (["계약자"], []))
        self.assertEqual(["ruleset_ids" in item for item in checked], [False, False, True])

    def test_narrowed_answer_mentions_unjudged_rules(self):
        miss = answer("missing_facts", (1, 2, 3), (("계약일", 2),))
        self.ask([miss, answer("answerable")], Llm(picks=["R1"]))
        self.assertIn("규칙 1개로 판정했고", self.flow.disclosure)
        self.assertIn("다른 규칙 2개는 판정하지 않았습니다", self.flow.disclosure)
        self.ask([miss, answer("missing_facts", (1,), (("계약자 수", 1),))], Llm(picks=["R1"]))
        self.assertIn("다른 규칙 2개는 판정하지 않았습니다", self.flow.notice)


class GuardTests(FlowCase):
    def test_wrong_type_or_unknown_type_fact_is_not_sent(self):
        # 값의 종류가 다르면 Daon2가 「불충족」으로 확정하므로 넣지 않고 빠진 사실로 남긴다.
        for types in ({"key-계약자 수": ("boolean", True)}, {}):
            self.ask([answer("missing_facts", (1,), (("계약자 수", 1),))], Llm(facts={"계약자 수": "두 명"}), types)
            self.assertEqual(len(self.connectors.checked()), 1)
            self.assertIn("계약자 수", self.flow.notice)

    def test_typed_values(self):
        self.assertEqual([typed_value(v, "boolean") for v in (True, "false", "아마", 1)], [True, False, None, None])
        self.assertEqual([typed_value(v, "integer") for v in (2, "2", 2.0, 2.5, True, "두 명")], [2, 2, 2, None, None, None])
        self.assertEqual([typed_value(v, "decimal") for v in (2.5, "2.5", True, "nan")], [2.5, 2.5, None, None])
        self.assertEqual([typed_value(v, "string") for v in (" C44 ", "", True, 3)], ["C44", None, None, None])
        self.assertIsNone(typed_value("2", None))

    def test_daon2_result_is_never_overridden(self):
        found = self.ask([answer("answerable", result="not_satisfied")])
        self.assertIn("결과: 미충족", found[0].text)
        self.assertEqual(self.flow.trace[0]["state"], "answerable")

    def test_no_internal_keys_in_notice_prompts_or_trace(self):
        miss = answer("missing_facts", (1, 2), (("계약자 수", 1), (None, 2)))
        self.ask([miss, miss], Llm(facts={"계약자 수": 2}), {"key-계약자 수": ("integer", 2)})
        shown = self.flow.notice + json.dumps([self.llm.prompts, self.flow.trace], ensure_ascii=False)
        for key in ("id-1", "key-", "None"):
            self.assertNotIn(key, shown)

    def test_only_nameless_missing_facts_give_a_general_notice(self):
        self.ask([answer("missing_facts", (1,), ((None, 1),))])
        self.assertIn("더 알려", self.flow.notice)
        self.assertNotIn("None", self.flow.notice)

    def test_refused_or_failed_tool_falls_back_to_the_old_judgment(self):
        for code in ("MCP_TOOL_NOT_ALLOWED", "MCP_FORBIDDEN", "MCP_TIMEOUT", "LIMIT_EXCEEDED"):
            self.ask([McpError(code)], others=OLD_PATH)
            self.assertIn("ruleset_list", [tool for tool, _ in self.connectors.calls])
            self.assertIsNone(self.flow.notice)

    def test_rejected_token_is_not_hidden(self):
        with self.assertRaises(ExternalEvidenceError):
            self.ask([McpError("MCP_UNAUTHENTICATED")])

    def test_without_terms_the_old_judgment_is_used(self):
        self.ask([], Llm(terms=None), others=OLD_PATH)
        self.assertEqual(self.connectors.checked(), [])
        self.assertIsNone(self.flow.notice)

    def test_failed_second_call_keeps_the_first_result(self):
        self.ask([answer("missing_facts", (1, 2), (("계약자 수", 1),)), McpError("NOT_READY")], Llm(picks=["R1"]))
        self.assertIn("계약자 수", self.flow.notice)

    def test_unapproved_response_is_not_used(self):
        self.ask([{**answer("answerable"), "provenance": "DRAFT"}], others=OLD_PATH)
        self.assertEqual(self.flow.trace, [])

    def test_call_budget_is_kept_with_many_rules(self):
        miss = answer("missing_facts", tuple(range(1, 10)), tuple((f"사실{n}", n) for n in range(1, 10)))
        self.ask([miss, answer("answerable", (9,))], Llm(facts={"사실9": True}, picks=["R9"]), {"key-사실9": ("boolean", True)})
        self.assertLessEqual(len(self.connectors.calls), MAX_PLAN_CALLS)
        read = [arguments["ruleset_id"] for tool, arguments in self.connectors.calls if tool == "ruleset_get"]
        self.assertEqual(read, ["id-9"])  # 후보가 많으면 질문이 가리키는 규칙만 읽고, 전체에는 값을 넣지 않는다.
        self.assertEqual((self.connectors.checked()[-1]["ruleset_ids"], self.connectors.checked()[-1]["facts"]), (["id-9"], [{"key": "key-사실9", "value": True}]))
        self.assertIsNone(self.flow.notice)

    def test_same_package_is_judged_once(self):
        self.ask([answer("answerable")], repeat=2)
        self.assertEqual(len(self.connectors.checked()), 1)

    def test_missing_in_any_package_is_asked_and_no_basis_needs_every_package(self):
        self.ask([answer("no_approved_basis", ()), answer("missing_facts", (1,), (("계약일", 1),))], packages=("A", "B"))
        self.assertIn("계약일", self.flow.notice)
        self.ask([answer("no_approved_basis", ()), answer("answerable")], packages=("A", "B"))
        self.assertIsNone(self.flow.notice)
        self.ask([answer("no_approved_basis", ()), McpError("NOT_READY")], packages=("A", "B"), others={**OLD_PATH, "ruleset_list": McpError("NOT_READY")})
        self.assertIsNone(self.flow.notice)  # 판정하지 못한 패키지가 있으면 근거 없음이라고 단정하지 않는다.

    def test_packages_past_the_call_budget_are_not_called_no_basis(self):
        self.ask([answer("no_approved_basis", ())] * MAX_PLAN_CALLS, packages=tuple("ABCDEFGHI"))
        self.assertIsNone(self.flow.notice)

    def test_follow_up_answer_uses_only_the_question_being_asked(self):
        self.ask([answer("missing_facts", (1,), (("계약자 수", 1),)), answer("answerable")], Llm(facts={"계약자 수": 2}, quote="2명이에요"),
                 {"key-계약자 수": ("integer", 2)}, question="2명이에요", history=(("다른 사건은 5명이었어요", "답변"), ("계약자 의무를 함께 지나요?", "승인된 지식으로 확인하려면 다음 사실이 더 필요합니다: 계약자 수. 알려 주시면 다시 확인하겠습니다.")))
        self.assertIn("계약자 의무를 함께 지나요?", self.llm.prompts[0][1])
        self.assertIn("[앞에서 물어본 항목]\n- 계약자 수", self.llm.prompts[-1][1])
        self.assertNotIn("다른 사건", self.llm.prompts[-1][1])
        self.assertIsNone(self.flow.notice)

    def test_criteria_only_answer_gives_titles(self):
        found = self.ask([answer("answerable", (), criteria=({"criterion_id": "c", "revision": 1, "title": "지급 기준"},))])
        self.assertIn("지급 기준", found[0].text)

    def test_trace_has_no_fact_values(self):
        self.ask([answer("missing_facts", (1,), (("주소", 1),)), answer("answerable")], Llm(terms=["계약자", "홍길동"], facts={"주소": "비밀로 1"}), {"key-주소": ("string", "비밀로 1")})
        self.assertNotIn("비밀로", json.dumps(self.flow.trace, ensure_ascii=False))
        self.assertNotIn("홍길동", json.dumps(self.flow.trace, ensure_ascii=False))
        self.assertEqual((self.flow.trace[0]["fact_names"], self.flow.trace[0]["other_terms"]), (["주소"], 1))


class SafeFactTests(FlowCase):
    """확인되지 않은 값은 Daon2에 넣지 않는다."""

    def sent(self, types, value, question="계약자가 2명이면 의무를 함께 지나요?", quote=None, name="계약자 수"):
        self.ask([answer("missing_facts", (1,), ((name, 1),)), answer("answerable")], Llm(facts={name: value}, quote=quote), {f"key-{name}": types}, question=question)
        return len(self.connectors.checked()) == 2

    def test_dates_must_be_in_the_standard_form(self):
        self.assertFalse(self.sent(("date", "2026-10-01"), "2026-2-1"))
        self.assertFalse(self.sent(("date", "2026-10-01"), "작년"))
        self.assertTrue(self.sent(("date", "2026-10-01"), "2026-02-01"))

    def test_datetimes_must_use_the_rules_time_zone(self):
        rule = ("datetime", "2026-10-01T09:00:00+09:00")
        self.assertFalse(self.sent(rule, "2026-02-01T09:00:00"))
        self.assertFalse(self.sent(rule, "2026-02-01T09:00:00+00:00"))
        self.assertTrue(self.sent(rule, "2026-02-01T09:00:00+09:00"))

    def test_text_must_match_the_rule_wording(self):
        self.assertFalse(self.sent(("string", "C44"), "기타피부암"))
        self.assertTrue(self.sent(("string", "C44"), "C44"))

    def test_rule_value_of_another_type_is_not_trusted(self):
        self.assertFalse(self.sent(("integer", "2"), 2))

    def test_quote_must_be_the_users_words(self):
        self.assertFalse(self.sent(("boolean", True), True, quote="하지 않은 말"))

    def test_numbers_must_be_said_in_the_same_unit(self):
        self.assertFalse(self.sent(("integer", 2), 3))
        self.assertTrue(number_stated(2, "두 명이에요", "계약자 수"))
        self.assertTrue(number_stated(200, "200일을 썼어요", "사용일수"))
        self.assertFalse(number_stated(3, "3개월 지났어요", "경과일수"))
        self.assertFalse(number_stated(90, "3개월 지났어요", "경과일수"))

    def test_unread_rule_means_no_recheck_with_facts(self):
        miss = answer("missing_facts", tuple(range(1, 7)), tuple(("계약자 수", n) for n in range(1, 7)))
        self.ask([miss], Llm(facts={"계약자 수": 2}), {"key-계약자 수": ("integer", 2)})
        self.assertEqual(len(self.connectors.checked()), 1)

    def test_changed_version_is_not_used(self):
        changed = answer("answerable")
        changed["rulesets"][0]["revision"] = 2
        self.ask([answer("missing_facts", (1,), (("계약자 수", 1),)), changed], Llm(facts={"계약자 수": 2}), {"key-계약자 수": ("integer", 2)})
        self.assertIn("계약자 수", self.flow.notice)

    def test_second_package_keeps_its_share_of_calls(self):
        miss = answer("missing_facts", (1, 2, 3, 4), (("계약자 수", 1),))
        self.ask([miss, miss, miss, miss, answer("answerable"), answer("answerable")], Llm(facts={"계약자 수": 2}, picks=["R1"]), {"key-계약자 수": ("integer", 2)}, packages=("A", "B"))
        self.assertGreaterEqual(len([1 for tool, a in self.connectors.calls if a["scope"]["work_package_id"] == "w2"]), 3)

    def test_unjudged_packages_are_disclosed(self):
        self.ask([answer("answerable")] * MAX_PLAN_CALLS, packages=tuple("ABCDEFGHI"))
        self.assertIn("판정하지 못했습니다", self.flow.disclosure)


class ConnectorTests(unittest.TestCase):
    def test_tool_is_offered_and_waits_for_the_server(self):
        self.assertIn(TOOL, KIND_TOOLS["daon2"])
        self.assertGreaterEqual(SLOW_TOOL_TIMEOUTS[TOOL], 130)


class ServiceTests(unittest.TestCase):
    """빠진 사실·근거 없음은 답변 모델 없이 끝나고, 좁혀서 판정했으면 답변에 고지가 남는다."""

    QUESTION = "계약자 의무를 함께 지나요?"

    def make(self, result):
        from test_question_external_evidence import CTX, FakeCredential, FakeIndex, FakeProviderSettings, _PlanEgress, _PlanTransport, _Repository, external
        from daon2_user_api.question_answering_service import QuestionAnsweringService
        self.ctx, self.audits = CTX, []

        class Planner:
            def prepare(self, context):
                return daon2_target("A")

            def run(self, tgt, requests, extract_facts=None, answerability=None):
                setattr(answerability, "_ask", Llm())
                NotebookKnowledgeEvidence(_Scopes([]), Connectors([result])).run(tgt, requests, extract_facts=extract_facts, answerability=answerability)
                return () if getattr(answerability, "notice") else (external(),)

        plan = json.dumps({"requests": [{"knowledge": "judgment", "package": "P1", "query": "계약자"}]}, ensure_ascii=False)
        self.transport, self.repository = _PlanTransport(plan, ["ext-b1"]), _Repository()
        service = QuestionAnsweringService(FakeProviderSettings(), self.repository, FakeIndex(()), FakeCredential(), self.transport, _PlanEgress())
        planner = Planner()
        service.set_external_evidence(planner.run, planner=planner, answerability_audit=lambda context, trace: self.audits.append(trace))
        return service

    def ask(self, service):
        return service.ask(self.ctx, source_id=None, source_version_id=None, question=self.QUESTION, run_id="run-a", context_mode="general_ungrounded")

    def test_notice_ends_without_the_answer_model(self):
        self.ask(self.make(answer("missing_facts", (1,), (("계약자 수", 1),))))
        self.assertEqual(self.transport.calls, 1)  # 자료 계획만
        self.assertEqual(self.audits[0][0]["state"], "missing_facts")
        self.assertIn("계약자 수", self.repository.persisted["result"].answer)

    def test_authorization_has_no_payload_for_a_notice(self):
        service = self.make(answer("no_approved_basis", ()))
        prepared = service.prepare_authorization(self.ctx, source_id=None, source_version_id=None, question=self.QUESTION, context_mode="general_ungrounded")
        self.assertEqual(prepared.provider_payload, b"")
        self.ask(service)
        self.assertEqual(self.transport.calls, 1)

    def test_answerable_goes_to_the_answer_model(self):
        self.ask(self.make(answer("answerable")))
        self.assertEqual(self.transport.calls, 2)

    def test_new_conversation_does_not_reuse_the_old_judgment(self):
        service = self.make(answer("no_approved_basis", ()))
        turns = []
        service._external_history = lambda context: tuple(turns)  # noqa: SLF001
        service._external_evidence(self.ctx, self.QUESTION)  # noqa: SLF001
        service._external_evidence(self.ctx, self.QUESTION)  # noqa: SLF001
        self.assertEqual(len(self.audits), 1)
        turns.append(("앞 질문", "앞 답"))
        self.transport.calls = 0
        service._external_evidence(self.ctx, self.QUESTION)  # noqa: SLF001
        self.assertEqual(len(self.audits), 2)

    def test_broken_audit_does_not_stop_the_question(self):
        service = self.make(answer("missing_facts", (1,), (("계약자 수", 1),)))

        def broken(*_args):
            raise ValueError("x")

        service._external_answerability_audit = broken  # noqa: SLF001
        self.ask(service)

    def test_disclosure_is_added_to_the_model_answer(self):
        service = self.make(answer("answerable"))
        service._external_evidence = lambda *a: KnowledgeFound(self.evidence(), None, "다른 규칙 2개는 판정하지 않았습니다.")  # noqa: SLF001
        self.ask(service)
        self.assertTrue(self.repository.persisted["result"].answer.endswith("다른 규칙 2개는 판정하지 않았습니다."))

    @staticmethod
    def evidence():
        from test_question_external_evidence import external
        return (external(),)


if __name__ == "__main__":
    unittest.main()
