"""고른 규칙을 ruleset_evaluate로 바로 판정하는 흐름(WO-N13·F8-06 답변 속도)."""
from __future__ import annotations

import unittest
from dataclasses import replace
from types import SimpleNamespace
from unittest import mock

from daon2_user_api.mcp_client import McpError
from daon2_user_api.question_answerability import Verdict, combine
from daon2_user_api.question_external_evidence import NotebookKnowledgeEvidence
from test_question_answerability import (
    APPROVED, NAMES, NOT_SAID, PICK_NONE, PICK_R1, R1, R2, UNSURE, Connectors, Llm, checked, formal, named, rule_body, rule_list, run,
)
from test_question_external_evidence import CTX, _Scopes, daon2_target, selected

BOTH = {"sure": True, "rules": ["R1", "R2"]}


def judged(*rows, provenance=APPROVED):
    """rows: (규칙, 결과, 판정 흔적)"""
    return {"results": [{"ruleset_id": i, "revision": 1, "package_version": 6, "result": result, "actual_action_ids": [], "applied_exception_ids": [],
                         "resolution_trace": list(trace), "evidence_refs": [], "published": True} for i, result, trace in rows],
            "criteria_available": 3, "related_criteria": [], "provenance": provenance}


def condition(subject):
    return {"subject": subject, "datatype": "integer", "operator": "EQUALS", "value": 2}


def go(connectors, llm=None):
    return run(connectors, llm or Llm(), target=replace(daon2_target("약관"), direct=True))


class DirectJudgmentTests(unittest.TestCase):
    def test_the_chosen_rule_is_judged_without_the_slow_check(self):
        connectors = Connectors([], ruleset_evaluate=[judged((R1, "satisfied", ["condition:c1:matched"]))])
        verdict = go(connectors)
        self.assertEqual((verdict.state, verdict.judged), ("answerable", 1))
        self.assertNotIn("answerability_check", connectors.tools())
        sent = [arguments for tool, arguments in connectors.calls if tool == "ruleset_evaluate"]
        self.assertEqual([(item["ruleset_ids"], item["facts"]) for item in sent], [([R1], [{"key": "p-count", "value": 2}])])
        self.assertIn(f"승인 규칙 판정: {NAMES[R1]}", verdict.evidence[0].text)
        self.assertIn("충족", verdict.evidence[0].text)
        self.assertTrue(verdict.trace["direct"])

    def test_the_answer_says_only_the_related_rules_were_judged(self):
        verdict = go(Connectors([], ruleset_evaluate=[judged((R1, "satisfied", ["condition:c1:matched"]))]))
        self.assertIn("규칙 1개로 판정했습니다. 다른 규칙은 판정하지 않았으며", verdict.disclosure())
        self.assertIn("다른 규칙은 판정하지 않았으며", combine([verdict, Verdict("no_approved_basis")]).disclosure())

    def test_missing_facts_are_named_the_way_the_check_names_them(self):
        body = rule_body(formal={"if": [condition("p-count"), condition("p-other")], "then": [], "unless": [{"exception_id": "e", "conditions": [condition("p-late")]}]})
        connectors = Connectors([], ruleset_get=body, ontology_get_concept=[named(), named("다른 조건", "p-other"), named("예외 조건", "p-late")],
                                ruleset_evaluate=[judged((R1, "needs_review", ["condition:c1:matched", "missing_fact:p-other"]))])
        verdict = go(connectors)
        self.assertEqual((verdict.state, verdict.missing), ("missing_facts", ("다른 조건",)))

    def test_a_missing_exception_fact_is_asked_only_when_it_can_change_the_result(self):
        def exception(name, *subjects):
            return {"exception_id": name, "conditions": [condition(subject) for subject in subjects]}
        body = rule_body(formal={"if": [condition("p-count")], "then": [], "unless": [exception("e1", "p-a", "p-b"), exception("e2", "p-c")]})
        connectors = Connectors([], ruleset_get=body, ontology_get_concept=[named(), named("가", "p-a"), named("나", "p-b"), named("다", "p-c")],
                                ruleset_evaluate=[judged((R1, "needs_review", ["condition:c1:matched", "condition:a:not_matched", "missing_fact:p-b", "missing_fact:p-c"]))])
        self.assertEqual(go(connectors).missing, ("다",))

    def test_a_reference_fact_gets_its_name_too(self):
        body = rule_body(formal={"if": [{**condition("p-count"), "reference": "p-ref"}], "then": [], "unless": []})
        connectors = Connectors([], ruleset_get=body, ontology_get_concept=[named(), named("기준 값", "p-ref")],
                                ruleset_evaluate=[judged((R1, "needs_review", ["missing_fact:p-ref"]))])
        self.assertEqual(go(connectors).missing, ("기준 값",))

    def test_no_rule_for_the_question_goes_to_the_documents_without_the_slow_check(self):
        connectors = Connectors([])
        verdict = go(connectors, Llm(pick=PICK_NONE))
        self.assertEqual(verdict.state, "no_approved_basis")
        self.assertEqual({"answerability_check", "ruleset_evaluate"} & set(connectors.tools()), set())

    def test_an_unsure_pick_still_uses_the_check(self):
        connectors = Connectors([checked("missing_facts", R1, missing=("계약자 수",))])
        self.assertEqual(go(connectors, Llm(pick=UNSURE)).state, "missing_facts")
        self.assertEqual(len(connectors.checks()), 1)

    def test_a_changed_version_starts_over_and_then_gives_up(self):
        stale = judged((R1, "satisfied", ["condition:c1:matched"]))
        stale["results"][0]["revision"] = 2
        connectors = Connectors([], ruleset_evaluate=[stale])
        verdict = go(connectors)
        self.assertEqual((verdict.state, verdict.reason), ("failed", "stale"))
        self.assertEqual(connectors.tools().count("ruleset_evaluate"), 2)
        connectors = Connectors([], ruleset_evaluate=[McpError("NOT_FOUND"), judged((R1, "satisfied", ["condition:c1:matched"]))])
        self.assertEqual(go(connectors).state, "answerable")

    def test_results_that_do_not_match_the_request_are_never_an_answer(self):
        ok = (R1, "satisfied", ["condition:c1:matched"])
        for response in (judged(), judged((R2, "satisfied", [])), judged(ok, ok), judged(ok, provenance="DRAFT"), judged((R1, "unknown", [])),
                         {**judged(ok), "results": None}):
            with self.subTest(response=response):
                self.assertEqual(go(Connectors([], ruleset_evaluate=[response])).state, "failed")

    def test_a_connection_error_is_a_failure_not_an_answer(self):
        verdict = go(Connectors([], ruleset_evaluate=[McpError("MCP_HTTP_ERROR")]))
        self.assertEqual((verdict.state, verdict.reason), ("failed", "MCP_HTTP_ERROR"))

    def test_a_busy_connection_is_waited_for_instead_of_failing(self):
        busy, done = McpError("LIMIT_EXCEEDED", retryable=True), judged((R1, "satisfied", ["condition:c1:matched"]))
        with mock.patch("daon2_user_api.question_external_evidence.time.sleep") as sleep:
            verdict = go(Connectors([], ruleset_list=[busy, busy, rule_list(R1, R2)], ruleset_evaluate=[busy, done]))
        self.assertEqual((verdict.state, verdict.judged), ("answerable", 1))
        self.assertEqual(sleep.call_count, 3)

    def test_waiting_for_a_busy_connection_ends_and_other_errors_do_not_wait(self):
        with mock.patch("daon2_user_api.question_external_evidence.time.sleep") as sleep:
            verdict = go(Connectors([], ruleset_list=[McpError("LIMIT_EXCEEDED", retryable=True)]))
            self.assertEqual((verdict.state, verdict.reason), ("failed", "LIMIT_EXCEEDED"))
            self.assertLessEqual(sum(call.args[0] for call in sleep.call_args_list), 60)
            self.assertGreater(sleep.call_count, 0)
            sleep.reset_mock()
            go(Connectors([], ruleset_list=[McpError("MCP_HTTP_ERROR")]))
            sleep.assert_not_called()

    def test_two_chosen_rules_are_judged_together(self):
        body = rule_body()
        second = {**body[0], "ruleset_id": R2, "name": NAMES[R2]}
        connectors = Connectors([], ruleset_get=[body[0], second], ruleset_evaluate=[judged((R1, "satisfied", ["condition:c1:matched"]), (R2, "not_satisfied", ["condition:c1:not_matched"]))])
        verdict = go(connectors, Llm(pick=BOTH))
        self.assertEqual((verdict.state, verdict.judged), ("answerable", 2))

    def test_the_connection_must_allow_the_judging_tool(self):
        class Scopes(_Scopes):
            allowed = {"answerability_check", "ruleset_evaluate"}

            def daon2_target(self, context):
                return "ctx", "kc-daon2"

            def daon2_allows(self, context, connector_id, tool):
                return tool in self.allowed

        scopes = Scopes([selected("w1")])
        self.assertTrue(NotebookKnowledgeEvidence(scopes, None).prepare(CTX).direct)
        scopes.allowed = {"answerability_check"}
        self.assertFalse(NotebookKnowledgeEvidence(scopes, None).prepare(CTX).direct)


if __name__ == "__main__":
    unittest.main()
