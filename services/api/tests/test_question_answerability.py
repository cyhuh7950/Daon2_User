"""WO-N13 질문 답변 가능 여부 확인(answerability_check) 흐름·권한·예외 시험."""
from __future__ import annotations

import json
import logging
import unittest
from dataclasses import replace
from types import SimpleNamespace

from daon2_user_api.knowledge_connector_service import KIND_TOOLS, OPT_IN_TOOLS, SLOW_TOOL_TIMEOUTS, ConnectorError, default_tools, narrowed_default_tools
from daon2_user_api.mcp_client import McpError
from daon2_user_api.question_answerability import (
    DOCUMENT_SOURCE_RULE, FAILED_NOTICE, JUDGED_ANSWER_RULE, MISSING_PREFIX, NO_BASIS_ANSWER_RULE, NO_BASIS_NOTICE, NOT_JUDGED_NOTICE, Extraction, combine, parse_extraction, pending_questions, reply_rows, standalone_question,
)
import daon2_user_api.question_answerability as answerability_module
from daon2_user_api.question_answering_service import QuestionAnsweringService
from daon2_user_api.question_external_evidence import ExternalEvidenceError, NotebookKnowledgeEvidence
from test_question_answering_service import FakeCredential, FakeIndex, FakeProviderSettings, FakeTransport
from test_question_external_evidence import CTX, external, _Costs, _PlanEgress, _Repository, _Scopes, daon2_target, local, selected

APPROVED = "EXPERT_APPROVED"
QUESTION = "계약자가 2명이면 계약자 의무를 함께 지나요?"
R1, R2 = "11111111-1111-1111-1111-111111111111", "22222222-2222-2222-2222-222222222222"
NAMES = {R1: "계약자 2명 이상 시 의무 연대 부담", R2: "계약자 변경 절차"}
FACT = {"status": "said", "value": 2, "quote": "계약자가 2명"}
NOT_SAID = {"status": "not_said"}
PICK_NONE = {"sure": True, "rules": []}
UNSURE = {"sure": False, "rules": []}
PICK_R1 = {"sure": True, "rules": ["R1"]}
YES = {"kind": "rule", "terms": ["계약자"], "follow_up": False}
NO = {"kind": "other", "terms": [], "follow_up": False}
PLAN_JUDGMENT = {"requests": [{"knowledge": "judgment", "package": "P1", "query": "계약자"}]}


def rules(*ids, version=6, revision=1, result="satisfied"):
    return [{"ruleset_id": i, "revision": revision, "name": NAMES[i], "package_id": "pk", "package_version": version, "result": result,
             "actual_action_ids": [], "applied_exception_ids": [], "resolution_trace": [], "evidence_refs": [], "published": True} for i in ids]


def checked(state, *ids, missing=(), **over):
    over.setdefault("result", "needs_review" if state == "missing_facts" else "satisfied")
    return {"state": state, "basis": "ruleset" if ids else "none", "resolved_terms": [{"term": "계약자", "node_id": "c1", "label": "계약자"}],
            "unresolved_terms": [], "missing_facts": [{"key": f"k{n}", "name": name, "required_by": []} for n, name in enumerate(missing)],
            "rulesets": rules(*ids, **over), "criteria": [], "provenance": APPROVED}


def formal(datatype="integer", value=2, operator="EQUALS", subject="p-count"):
    return {"if": [{"subject": subject, "datatype": datatype, "operator": operator, "value": value}], "then": [], "unless": []}


def rule_body(**over):
    return [{"ruleset_id": R1, "revision": 1, "name": NAMES[R1], "purpose": "함께 진다", "formal": formal(), "package_id": "pk", "package_version": 6, "published": True, "provenance": APPROVED, **over}]


def rule_list(*ids, version=6):
    return {"rulesets": [{"ruleset_id": i, "revision": 1, "name": NAMES[i], "purpose": "", "package_id": "pk", "package_version": version, "published": True} for i in ids],
            "next_cursor": None, "provenance": APPROVED}


def named(label="계약자 수", key="p-count"):
    return {"concept_id": key, "label": label, "node_type": "PROPERTY", "provenance": APPROVED}


class Connectors:
    """도구별 응답 목록을 차례로 돌려준다(마지막 응답은 되풀이)."""

    def __init__(self, checks, **over):
        self.calls = []
        self.responses = {
            "ruleset_list": [rule_list(R1, R2)],
            "ruleset_get": rule_body(),
            "ontology_get_concept": [named()],
            "search_document_evidence": [{"result": []}],
            "answerability_check": list(checks), **over}

    def call(self, context, connector_id, tool, arguments):
        self.calls.append((tool, dict(arguments)))
        queue = self.responses[tool]
        item = queue.pop(0) if len(queue) > 1 else queue[0]
        if isinstance(item, Exception):
            raise item
        return SimpleNamespace(structured=item, is_error=bool(item.get("__error__")))

    def tools(self):
        return [tool for tool, _ in self.calls]

    def checks(self):
        return [arguments for tool, arguments in self.calls if tool == "answerability_check"]


class Llm:
    def __init__(self, fact=FACT, pick=PICK_R1, related=None):
        self.fact, self.pick, self.related, self.prompts = fact, pick, related, []

    def __call__(self, system, user):
        self.prompts.append((system, user))
        item = self.pick if "rule selector" in system else self.related if "criterion selector" in system else self.fact
        return item if item is None or isinstance(item, str) else json.dumps(item, ensure_ascii=False)

    def asked(self, marker):
        return [user for system, user in self.prompts if marker in system]


def run(connectors, llm, question=QUESTION, terms=("계약자",), target=None):
    finder = NotebookKnowledgeEvidence(_Scopes([]), connectors)
    return finder.answerability(target or daon2_target("약관"), Extraction(True, tuple(terms), False), question, llm)


class PermissionTests(unittest.TestCase):
    def test_tool_is_allowed_only_when_an_admin_adds_it(self):
        self.assertIn("answerability_check", KIND_TOOLS["daon2"])
        self.assertGreaterEqual(SLOW_TOOL_TIMEOUTS["answerability_check"], 130)
        self.assertEqual(OPT_IN_TOOLS["daon2"], frozenset({"answerability_check"}))
        self.assertNotIn("answerability_check", default_tools("daon2"))
        self.assertIn("ruleset_evaluate", default_tools("daon2"))

    def test_old_default_connection_is_still_narrowed_like_before(self):
        kept = narrowed_default_tools("daon2", default_tools("daon2"), {"ontology_search_concepts", "ruleset_list", "answerability_check"})
        self.assertEqual(set(kept), {"ontology_search_concepts", "ruleset_list"})

    def test_prepare_reads_whether_the_connection_allows_the_tool(self):
        class Scopes(_Scopes):
            allowed = True

            def daon2_target(self, context):
                return "ctx", "kc-daon2"

            def daon2_allows(self, context, connector_id, tool):
                return self.allowed and (connector_id, tool) == ("kc-daon2", "answerability_check")

        scopes = Scopes([selected("w1")])
        self.assertTrue(NotebookKnowledgeEvidence(scopes, None).prepare(CTX).answerability)
        scopes.allowed = False
        self.assertFalse(NotebookKnowledgeEvidence(scopes, None).prepare(CTX).answerability)

    def test_scope_service_reads_the_connection_list(self):
        from daon2_user_api.knowledge_scope_service import KnowledgeScopeContext, KnowledgeScopeService
        connectors = SimpleNamespace(list=lambda context: [{"connector_id": "kc", "allowed_tools": ["answerability_check"]}, {"connector_id": "old", "allowed_tools": ["ruleset_get"]}])
        service = KnowledgeScopeService(None, connectors, None)
        context = KnowledgeScopeContext("t", "w", "a", "trace", "policy")
        self.assertEqual([service.daon2_allows(context, i, "answerability_check") for i in ("kc", "old", "none")], [True, False, False])


class ParsingTests(unittest.TestCase):
    def test_only_terms_written_in_the_question_are_used(self):
        found = parse_extraction('{"kind":"rule","terms":["계약자","보험계약자 연대책임","의 무"],"follow_up":false}', QUESTION)
        self.assertEqual(found.terms, ("계약자", "의 무"))

    def test_terms_are_limited_and_unreadable_is_none(self):
        self.assertEqual(len(parse_extraction('{"kind":"rule","terms":["계약자","의무","함께","2명"]}', QUESTION).terms), 3)
        self.assertIsNone(parse_extraction("문장", QUESTION))
        self.assertIsNone(parse_extraction('{"terms":["계약자"]}', QUESTION))

    def test_pending_questions_only_after_our_own_request_for_facts(self):
        notice = MISSING_PREFIX + "\n- 계약자 수"
        self.assertEqual(pending_questions((("Q0", "답"), ("Q1", notice), ("Q2", notice))), ("Q1", "Q2"))
        self.assertEqual(pending_questions((("Q1", notice), ("Q2", "다른 답"))), ())


class FlowTests(unittest.TestCase):
    def test_first_call_has_facts_and_no_ruleset_ids(self):
        c = Connectors([checked("answerable", R1)])
        verdict = run(c, Llm())
        self.assertEqual((verdict.state, len(c.checks()), verdict.unjudged), ("answerable", 1, 0))
        self.assertEqual(c.checks()[0], {"scope": c.checks()[0]["scope"], "terms": ["계약자", "계약자 수"], "facts": [{"key": "p-count", "value": 2}]})

    def test_chosen_rule_decides_what_happens_next(self):
        done, wide, alone, other = checked("answerable", R1), checked("missing_facts", R1, R2, missing=["가"]), checked("missing_facts", R1, missing=["가"]), checked("missing_facts", R2, missing=["나"])
        for checks, state, calls, unjudged in (
                ([checked("answerable", R1, R2)], "answerable", 1, 0),
                ([checked("answerable", R2), done], "answerable", 2, 1),
                ([wide, done], "answerable", 2, 1),
                ([alone], "missing_facts", 1, 0),
                ([other, done], "answerable", 2, 1),
                ([wide, alone], "missing_facts", 2, 1),
                ([checked("no_approved_basis")], "failed", 2, 0)):  # M09: 고른 규칙이 있으면 그 규칙으로 한 번 더 묻는다
            c = Connectors(checks)
            verdict = run(c, Llm())
            self.assertEqual((verdict.state, len(c.checks()), verdict.unjudged), (state, calls, unjudged), checks)
            if calls == 2:
                first, second = c.checks()
                self.assertEqual(second, {**first, "ruleset_ids": [R1]})

    def test_no_matching_rule_never_becomes_an_answer_from_rules(self):
        for response in (checked("answerable", R1), checked("missing_facts", R1, missing=["가"]), checked("no_approved_basis")):
            c, llm = Connectors([response]), Llm(pick=PICK_NONE)
            verdict = run(c, llm)
            self.assertEqual((verdict.state, verdict.missing, verdict.evidence, len(c.checks())), ("no_approved_basis", (), (), 1))
            self.assertEqual((len(llm.prompts), c.checks()[0]["facts"]), (1, []))
            self.assertNotIn("ruleset_get", c.tools())

    def test_unsure_choice_never_becomes_an_answer_from_rules(self):
        for response, state in ((checked("answerable", R1), "failed"), (checked("missing_facts", R1, missing=["가"]), "missing_facts"), (checked("no_approved_basis"), "no_approved_basis")):
            c, llm = Connectors([response]), Llm(pick=UNSURE)
            verdict = run(c, llm)
            self.assertEqual((verdict.state, len(c.checks()), len(llm.prompts)), (state, 1, 1))
        self.assertIn("하나씩", run(Connectors([checked("answerable", R1)]), Llm(pick=UNSURE)).notice())

    def test_llm_failure_is_a_failure(self):
        for llm in (Llm(pick=None), Llm(pick="모름"), Llm(fact=None), Llm(fact="모름")):
            c = Connectors([checked("answerable", R1)])
            self.assertEqual((run(c, llm).state, c.checks()), ("failed", []))

    def test_choice_sees_only_the_question_and_rule_texts(self):
        llm = Llm()
        run(Connectors([checked("answerable", R1)]), llm)
        prompt = llm.asked("rule selector")[0]
        self.assertIn(QUESTION, prompt)
        self.assertIn(NAMES[R2], prompt)
        for hidden in (R1, "p-count", "계약자 수"):
            self.assertNotIn(hidden, prompt)

    def test_terms_fall_back_to_the_condition_names(self):
        c = Connectors([checked("answerable", R1)])
        self.assertEqual(run(c, Llm(fact=NOT_SAID), terms=()).state, "answerable")
        self.assertEqual(c.checks()[0]["terms"], ["계약자 수"])

    def test_no_terms_and_no_rule_is_a_failure(self):
        for pick in (PICK_NONE, UNSURE):
            c = Connectors([checked("answerable", R1)])
            verdict = run(c, Llm(pick=pick), terms=())
            self.assertEqual((verdict.state, verdict.reason, c.checks()), ("failed", "no_terms", []))

    def test_second_result_is_used_as_is(self):
        c = Connectors([checked("missing_facts", R1, R2, missing=["가", "나"]), checked("missing_facts", R1, missing=["가"])])
        verdict = run(c, Llm())
        self.assertEqual((verdict.missing, len(c.checks())), (("가",), 2))
        self.assertIn("- 가", verdict.notice())
        self.assertIn("다른 규칙 1개", verdict.notice())

    def test_changed_version_restarts_from_the_choice_within_the_same_limit(self):
        # 판본이 바뀌어 처음부터 다시 해도 판정 도구 한도(질문 전체 2회)는 새로 시작하지 않는다.
        wide = checked("missing_facts", R1, R2, missing=["가"])
        c, llm = Connectors([wide, McpError("NOT_FOUND"), wide, checked("answerable", R1)]), Llm()
        verdict = run(c, llm)
        self.assertEqual((verdict.state, verdict.reason), ("failed", "check_limit"))
        self.assertEqual(([("ruleset_ids" in a) for a in c.checks()], len(llm.asked("rule selector"))), ([False, True], 2))
        c = Connectors([wide, checked("answerable", R1, version=7), wide, checked("answerable", R1, version=7)])
        self.assertEqual((run(c, Llm()).state, len(c.checks())), ("failed", 2))

    def test_first_result_of_another_version_is_not_used(self):
        c = Connectors([checked("answerable", R1, version=7)])
        self.assertEqual((run(c, Llm()).state, len(c.checks())), ("failed", 2))

    def test_a_stale_first_result_may_restart_once_when_one_call_is_left(self):
        c = Connectors([checked("answerable", R1, version=7), checked("answerable", R1)])
        verdict = run(c, Llm())
        self.assertEqual((verdict.state, len(c.checks()), [("ruleset_ids" in a) for a in c.checks()]), ("answerable", 2, [False, False]))

    def test_answer_check_is_called_at_most_twice_for_the_whole_question(self):
        wide, alone = checked("missing_facts", R1, R2, missing=["가"]), checked("answerable", R1)
        # 업무 패키지가 바뀌어도 한도를 새로 시작하지 않는다. 앞 패키지가 2회를 쓰면 뒤 패키지는 부르지 않고 실패로 본다.
        c = Connectors([wide, alone, alone])
        verdict = run(c, Llm(), target=daon2_target("A", "B"))
        self.assertEqual((verdict.state, verdict.reason, len(c.checks())), ("failed", "check_limit", 2))
        c = Connectors([alone])
        verdict = run(c, Llm(), target=daon2_target("A", "B", "C"))
        self.assertEqual((verdict.state, verdict.reason, len(c.checks())), ("failed", "check_limit", 2))
        # 질문을 바꿔도 풀리지 않는 원인(패키지 수·판본 변경)이므로 원인에 맞게 안내한다.
        self.assertIn("업무 패키지를 줄이거나 잠시 뒤 다시 질문해 주세요", verdict.notice())
        # 한 패키지가 답할 수 있어도, 고른 규칙이 있는 다른 패키지가 다시 물어야 하면 한도를 넘어 실패로 본다(답을 더 조심스럽게).
        c = Connectors([alone, checked("no_approved_basis"), alone])
        verdict = run(c, Llm(), target=daon2_target("A", "B"))
        self.assertEqual((verdict.state, verdict.reason, len(c.checks())), ("failed", "check_limit", 2))
        # 첫 호출에는 ruleset_ids를 넣지 않는다.
        self.assertNotIn("ruleset_ids", c.checks()[0])

    def test_model_calls_and_check_calls_are_recorded_apart(self):
        c = Connectors([checked("missing_facts", R1, R2, missing=["가"]), checked("answerable", R1)])
        trace = run(c, Llm()).trace
        self.assertEqual((trace["llm_calls"], trace["checks"]), (2, 2))

    def test_chosen_rule_without_basis_is_asked_once_by_that_rule(self):
        # M09: 고른 규칙이 있는데 첫 확인이 「승인 근거 없음」이면 문서 검색으로 넘기지 않고, 고른 규칙으로 한 번만 다시 묻는다.
        none = checked("no_approved_basis")
        for second, state, missing in ((checked("missing_facts", R1, missing=["가"]), "missing_facts", ("가",)),
                                       (checked("answerable", R1), "answerable", ())):
            c = Connectors([none, second])
            verdict = run(c, Llm())
            self.assertEqual((verdict.state, verdict.missing, len(c.checks())), (state, missing, 2))
            first, again = c.checks()
            self.assertEqual(again, {**first, "ruleset_ids": [R1]})
        for second in (none, McpError("NOT_FOUND"), checked("answerable", R2), checked("answerable", R1, version=7)):
            c = Connectors([none, second])
            verdict = run(c, Llm())
            self.assertEqual((verdict.state, verdict.reason, len(c.checks()), verdict.evidence), ("failed", "not_judged", 2, ()), second)
            self.assertTrue(verdict.blocking)
            self.assertIn("판정을 확인할 수 없습니다. 담당자에게 확인해 주세요.", verdict.notice())

    def test_rule_changed_after_the_list_restarts(self):
        c = Connectors([checked("answerable", R1)], ruleset_get=[rule_body(revision=2)[0], *rule_body()])
        self.assertEqual((run(c, Llm()).state, c.tools().count("ruleset_list")), ("answerable", 2))

    def test_second_call_for_other_rules_is_not_accepted(self):
        wide = checked("missing_facts", R1, R2, missing=["가"])
        self.assertEqual(run(Connectors([wide, checked("answerable", R2), wide, checked("answerable", R2)]), Llm()).state, "failed")

    def test_failures_never_become_answerable(self):
        for bad in (McpError("MCP_UNAVAILABLE"), McpError("LIMIT_EXCEEDED"), McpError("MCP_FORBIDDEN"), McpError("MCP_TOOL_UNKNOWN"), McpError("MCP_RESPONSE_INVALID"),
                    McpError("MCP_TOOL_NOT_ALLOWED"), ConnectorError("CONNECTOR_EGRESS_DENIED", 403),
                    {"__error__": True}, {"state": "answerable"}, {**checked("answerable", R1), "provenance": "DRAFT"},
                    {**checked("answerable", R1), "state": "maybe"}, checked("answerable"), checked("answerable", R1, result="needs_review"),
                    checked("missing_facts")):
            verdict = run(Connectors([bad]), Llm())
            self.assertEqual((verdict.state, verdict.evidence), ("failed", ()), bad)
            self.assertTrue(verdict.notice().startswith(FAILED_NOTICE))

    def test_unreadable_rules_fail_before_any_check(self):
        for over in ({"ruleset_list": [McpError("MCP_UNAVAILABLE")]}, {"ruleset_list": [{"rulesets": None, "provenance": APPROVED}]}, {"ruleset_get": rule_body(published=False)},
                     {"ruleset_get": rule_body(formal=None)}, {"ontology_get_concept": [McpError("MCP_UNAVAILABLE")]}):
            c = Connectors([checked("answerable", R1)], **over)
            self.assertEqual((run(c, Llm()).state, c.checks()), ("failed", []), over)

    def test_unpublished_package_has_no_approved_basis(self):
        for code in ("NOT_READY", "SCOPE_FORBIDDEN"):
            self.assertEqual(run(Connectors([], ruleset_list=[McpError(code)]), Llm()).state, "no_approved_basis")
            # 목록을 읽은 뒤의 실패는 「승인 근거 없음」이 아니다.
            for over in ({"answerability_check": [McpError(code)]}, {"ruleset_get": [McpError(code)]}, {"ontology_get_concept": [McpError(code)]}):
                self.assertEqual(run(Connectors([checked("answerable", R1)], **over), Llm()).state, "failed", over)

    def test_rejected_token_asks_to_check_the_connection(self):
        for c in (Connectors([McpError("MCP_UNAUTHENTICATED")]), Connectors([], ruleset_list=[McpError("MCP_UNAUTHENTICATED")]), Connectors([], ontology_get_concept=[McpError("MCP_UNAUTHENTICATED")])):
            with self.assertRaises(ExternalEvidenceError) as caught:
                run(c, Llm())
            self.assertEqual(caught.exception.code, "KNOWLEDGE_CONNECTOR_NOT_CONFIGURED")

    def test_unnamed_missing_fact_never_shows_its_key(self):
        response = checked("missing_facts", R1, missing=["가"])
        response["missing_facts"] = [{"key": R2, "name": None, "required_by": []}]
        notice = run(Connectors([response]), Llm()).notice()
        self.assertNotIn(R2, notice)
        self.assertTrue(notice.startswith(MISSING_PREFIX))

    def test_evidence_shows_names_and_values_but_no_keys(self):
        verdict = run(Connectors([checked("answerable", R1)]), Llm())
        self.assertEqual([e.document_name for e in verdict.evidence], [f"규칙 판정 · {NAMES[R1]}"])
        text = verdict.evidence[0].text
        self.assertIn("계약자 수는 2", text)
        self.assertIn("함께 진다", text)
        self.assertNotIn("p-count", text)

    def test_result_line_says_what_the_result_means(self):
        # A03: 「결과: 충족」만 있으면 모델이 「한도가 적용되지 않고」처럼 판정과 어긋난 문장을 썼다. 뜻을 함께 적는다.
        for result, meaning in (("satisfied", "결과: 충족(질문 상황이 이 규칙의 조건에 해당하고 예외에 해당하지 않아 규칙이 적용됨)"),
                                ("not_satisfied", "결과: 미충족(질문 상황이 이 규칙의 조건에 해당하지 않아 규칙이 적용되지 않음)")):
            verdict = run(Connectors([checked("answerable", R1, result=result)]), Llm())
            self.assertIn(meaning, verdict.evidence[0].text, result)

    def test_result_line_names_an_exception_when_one_applied(self):
        # Daon2는 예외가 적용되면 조건이 맞아도 not_satisfied로 판정한다. 「조건에 해당하지 않아」라고 적으면 이유가 반대가 된다.
        response = checked("answerable", R1, result="not_satisfied")
        response["rulesets"][0]["applied_exception_ids"] = ["x1"]
        verdict = run(Connectors([response]), Llm())
        self.assertIn("결과: 미충족(질문 상황이 이 규칙의 예외에 해당해 규칙이 적용되지 않음)", verdict.evidence[0].text)
        self.assertNotIn("x1", verdict.evidence[0].text)

    PERIOD = "보장받을 수 있는 기간(재해일·진단확정일부터 년)"

    def with_then(self, *actions, concept=None):
        """규칙 본문에 결과(then) 동작을 넣고, 대상 개념 이름 조회 응답을 준비한다."""
        body = rule_body(formal={**formal(), "then": list(actions)})
        found = concept if concept is not None else {"concept_id": "p-period", "label": self.PERIOD, "node_type": "PROPERTY", "provenance": APPROVED}
        return {"ruleset_get": body, "ontology_get_concept": [named(), found]}

    def test_satisfied_judgment_carries_what_the_rule_decides(self):
        # A07: 근거에 규칙 목적(「종료일 기준을 다르게 결정」)만 있고 결과(2년 이내)가 없어 답이 「추가 자료 필요」로 끝났다.
        action = {"action_id": "a1", "action_type": "SET_VALUE", "target": "p-period", "parameters": {"value": 2}}
        verdict = run(Connectors([checked("answerable", R1)], **self.with_then(action)), Llm())
        text = verdict.evidence[0].text
        # A07 표현: 이름 괄호 안 빈칸 단위(「…부터 년」)에 값을 채워 적는다. 이름을 그대로 옮기면 답이 「(…부터 년)」은 「2년」처럼 어색했다.
        self.assertIn("규칙이 정한 결과: 「보장받을 수 있는 기간」은(는) 「재해일·진단확정일부터 2년」이다", text)
        self.assertNotIn("부터 년", text)
        self.assertNotIn("p-period", text)
        self.assertNotIn("SET_VALUE", text)
        self.assertLess(text.index("규칙이 정한 결과"), text.index("판정 읽는 법"))

    def test_common_result_kinds_are_written_in_words(self):
        for kind, parameters, sentence in (("EXCLUDE", {}, "을(를) 지급·적용하지 않는다"), ("ASSERT", {}, "이(가) 성립한다"),
                                           ("REQUIRE", {}, "이(가) 요구된다"), ("SET_VALUE", {"value": True}, "은(는) 「예」이다")):
            action = {"action_id": "a1", "action_type": kind, "target": "p-period", "parameters": parameters}
            text = run(Connectors([checked("answerable", R1)], **self.with_then(action)), Llm()).evidence[0].text
            self.assertIn(f"규칙이 정한 결과: 「{self.PERIOD}」{sentence}", text, kind)

    def test_rule_result_is_left_out_when_it_does_not_hold_or_cannot_be_named(self):
        action = {"action_id": "a1", "action_type": "SET_VALUE", "target": "p-period", "parameters": {"value": 2}}
        excepted = checked("answerable", R1, result="not_satisfied")
        excepted["rulesets"][0]["applied_exception_ids"] = ["x1"]
        cases = (
            ("미충족", checked("answerable", R1, result="not_satisfied"), self.with_then(action)),
            ("예외 적용", excepted, self.with_then(action)),
            ("드문 동작", checked("answerable", R1), self.with_then({**action, "action_type": "THEN_DEFERS"})),
            ("이름 없음", checked("answerable", R1), self.with_then(action, concept={"concept_id": "p-period", "label": "", "provenance": APPROVED})),
            ("승인 아님", checked("answerable", R1), self.with_then(action, concept={"concept_id": "p-period", "label": self.PERIOD, "provenance": "DRAFT"})),
            ("다른 개념", checked("answerable", R1), self.with_then(action, concept={"concept_id": "other", "label": self.PERIOD, "provenance": APPROVED})),
            ("조회 실패", checked("answerable", R1), self.with_then(action, concept=McpError("NOT_FOUND"))),
        )
        for name, response, over in cases:
            verdict = run(Connectors([response], **over), Llm())
            self.assertEqual(verdict.state, "answerable", name)
            self.assertNotIn("규칙이 정한 결과", verdict.evidence[0].text, name)
            self.assertNotIn("THEN_DEFERS", verdict.evidence[0].text, name)

    def test_answer_with_the_unit_passes_the_number_check(self):
        # 검토: 「2」만 적으면 답의 「2년」(quantity:2:year)이 근거의 number:2와 달라 답 글 검사에서 막힌다. 이름에 있는 단위를 값에 붙인다.
        from daon2_user_api.document_understanding_adapter import _evidence_anchors
        action = {"action_id": "a1", "action_type": "SET_VALUE", "target": "p-period", "parameters": {"value": 2}}
        text = run(Connectors([checked("answerable", R1)], **self.with_then(action)), Llm()).evidence[0].text
        self.assertLessEqual(_evidence_anchors("재해일부터 2년 이내입니다."), _evidence_anchors(text))
        for label, value, shown in (("1회 입원당 사용일수", 180, "「180일」"), ("지급률(%)", 50, "「50%」"), ("한도 금액", 7, "「7」"), ("보장 기간(년)", 2.0, "「2년」"), ("유예 기간(납입기일 다음 날부터 일)", 30, None), ("금액(단위: 만원)", 500, "「500만원」"),
                                    ("보험수익자", "법정상속인", "「법정상속인」")):
            concept = {"concept_id": "p-period", "label": label, "provenance": APPROVED}
            text = run(Connectors([checked("answerable", R1)], **self.with_then({**action, "parameters": {"value": value}}, concept=concept)), Llm()).evidence[0].text
            if shown is None:  # 괄호 안 설명과 단위: 값을 채운다
                self.assertIn("「유예 기간」은(는) 「납입기일 다음 날부터 30일」이다", text, label)
            else:
                self.assertIn(f"「{label}」은(는) {shown}이다", text, label)

    def test_partial_or_unreadable_results_are_left_out(self):
        # 검토: 동작 일부만 적으면 규칙 결과 전부처럼 읽힌다. 값이 코드·목록이면 그대로 보인다. 그럴 때는 줄을 넣지 않는다.
        good = {"action_id": "a1", "action_type": "SET_VALUE", "target": "p-period", "parameters": {"value": 2}}
        for name, actions in (("드문 동작과 함께", [good, {**good, "action_id": "a2", "action_type": "THEN_DEFERS"}]),
                              ("값 없는 동작과 함께", [good, {**good, "action_id": "a2", "parameters": {}}]),
                              ("목록 값", [{**good, "parameters": {"value": [1, 2]}}]),
                              ("코드 값", [{**good, "parameters": {"value": "COVERED_BENEFIT"}}]),
                              ("개념 ID 값", [{**good, "parameters": {"value": R2}}])):
            text = run(Connectors([checked("answerable", R1)], **self.with_then(*actions)), Llm()).evidence[0].text
            self.assertNotIn("규칙이 정한 결과", text, name)
            self.assertNotIn("COVERED_BENEFIT", text, name)

    def test_same_target_is_named_once(self):
        action = {"action_id": "a1", "action_type": "REQUIRE", "target": "p-period", "parameters": {}}
        c = Connectors([checked("answerable", R1)], **self.with_then(action, {**action, "action_id": "a2", "action_type": "ASSERT"}))
        text = run(c, Llm()).evidence[0].text
        self.assertIn(f"「{self.PERIOD}」이(가) 요구된다 그리고 「{self.PERIOD}」이(가) 성립한다", text)
        self.assertEqual([a["concept_id"] for t, a in c.calls if t == "ontology_get_concept"], ["p-count", "p-period"])

    def test_rejected_token_while_naming_the_result_asks_to_check_the_connection(self):
        action = {"action_id": "a1", "action_type": "SET_VALUE", "target": "p-period", "parameters": {"value": 2}}
        with self.assertRaises(ExternalEvidenceError) as caught:
            run(Connectors([checked("answerable", R1)], **self.with_then(action, concept=McpError("MCP_UNAUTHENTICATED"))), Llm())
        self.assertEqual(caught.exception.code, "KNOWLEDGE_CONNECTOR_NOT_CONFIGURED")

    def test_rule_result_value_is_an_anchor_for_the_answer_check(self):
        from daon2_user_api.document_understanding_adapter import _evidence_anchors
        action = {"action_id": "a1", "action_type": "SET_VALUE", "target": "p-period", "parameters": {"value": 7}}  # 질문의 「2명」과 겹치지 않는 값
        text = run(Connectors([checked("answerable", R1)], **self.with_then(action)), Llm()).evidence[0].text
        without = run(Connectors([checked("answerable", R1)]), Llm()).evidence[0].text
        self.assertGreater(_evidence_anchors(text), _evidence_anchors(without))

    def test_result_line_for_unknown_or_unreported_values(self):
        from daon2_user_api.question_external_evidence import judgment_line
        self.assertEqual(judgment_line("not_satisfied", None), "결과: 미충족(질문 상황이 이 규칙의 조건에 해당하지 않거나 예외에 해당해 규칙이 적용되지 않음)")
        for unknown in (None, "odd"):
            self.assertEqual(judgment_line(unknown, []), "결과: 확인 필요(사실이 모자라 규칙이 적용되는지 정하지 못함)")
        self.assertEqual(judgment_line("needs_review", []), "결과: 확인 필요(사실이 모자라 규칙이 적용되는지 정하지 못함)")

    def test_evidence_keeps_the_users_own_words_for_a_quantity(self):
        # A03: 근거 글에 「= 200」만 있으면 답의 「200일」이 답 글 검사에서 막혔다. 질문에서 확인한 인용을 함께 둔다.
        from daon2_user_api.document_understanding_adapter import _evidence_anchors
        question = "1회 입원에 간병인을 200일 썼으면 한도가 적용되나요?"
        llm = Llm(fact={"status": "said", "value": 200, "quote": "200일"})
        days = formal(value=180, operator="GREATER_THAN")
        purpose = "간병인 1회 입원당 사용일수 180일 최고 한도"
        listed = rule_list(R1)
        listed["rulesets"][0]["purpose"] = purpose
        c = Connectors([checked("answerable", R1)], ruleset_list=[listed], ontology_get_concept=[named("1회 입원당 사용일수")],
                       ruleset_get=rule_body(purpose=purpose, formal=days))
        verdict = run(c, llm, question=question, terms=("간병인",))
        self.assertEqual(verdict.state, "answerable")
        text = verdict.evidence[0].text
        self.assertIn("질문에서 확인한 내용: 1회 입원당 사용일수는 200 (질문의 말: 「200일」)", text)
        # 41절: 「이름 = 값」 꼴과 「사용한 사실」 말을 근거에 두지 않는다. 답 글이 그대로 옮겨 적었다.
        self.assertNotIn(" = ", text)
        self.assertNotIn("사용한 사실", text)
        self.assertLessEqual(_evidence_anchors("간병인을 200일 쓰셨다면 한도가 적용됩니다."), _evidence_anchors(text))
        self.assertNotIn("p-count", text)
        self.assertNotIn("200일", json.dumps(verdict.trace, ensure_ascii=False))  # 감사 기록에는 말 그대로를 넣지 않는다.

    def test_fact_name_takes_the_topic_particle_that_fits_its_last_sound(self):
        # 41절: 「계약자 수 = 1」 대신 「계약자 수는 1」로 적는다. 받침이 있으면 「은」, 없으면 「는」.
        from daon2_user_api.question_answerability import _with_topic
        self.assertEqual(_with_topic("계약자 수"), "계약자 수는")
        self.assertEqual(_with_topic("보험금"), "보험금은")
        self.assertEqual(_with_topic("지정 여부"), "지정 여부는")
        self.assertEqual(_with_topic("Plan B"), "Plan B은(는)")  # 한글로 끝나지 않으면 둘 다 적는다
        self.assertEqual(_with_topic("계약자 수 "), "계약자 수는")  # 검토: 끝 공백 때문에 「수 은(는)」이 되지 않게
        self.assertEqual(_with_topic(""), "이름 없는 조건은")  # 검토: 이름 없는 조건이 「은(는) 1」로 보이지 않게

    def test_yes_no_fact_reads_as_whether_the_named_thing_holds(self):
        # 50절: 「보험수익자 지정은 아니오」처럼 「여부」로 끝나지 않는 이름의 예/아니오가 어색했다. 「… 여부는 아니오」로 적는다.
        from daon2_user_api.question_answerability import _fact_phrase
        self.assertEqual(_fact_phrase("보험수익자 지정", False), "보험수익자 지정 여부는 아니오")
        self.assertEqual(_fact_phrase("제안서 제출", True), "제안서 제출 여부는 예")
        self.assertEqual(_fact_phrase("보험수익자 지정 여부", False), "보험수익자 지정 여부는 아니오")  # 이미 「여부」면 덧붙이지 않는다
        self.assertEqual(_fact_phrase("계약자 수", 1), "계약자 수는 1")  # 예/아니오가 아니면 그대로
        self.assertEqual(_fact_phrase("", True), "이름 없는 조건은 예")
        # 검토: 실제 조건 이름처럼 「여부」 뒤에 괄호가 붙거나 「유무」면 「여부」를 또 붙이지 않는다.
        self.assertEqual(_fact_phrase("관절 미사용으로 발생한 일시적 기능장해 여부(장해 미평가 대상)", True),
                         "관절 미사용으로 발생한 일시적 기능장해 여부(장해 미평가 대상)은(는) 예")
        self.assertEqual(_fact_phrase("간병인 사용 유무", True), "간병인 사용 유무는 예")
        self.assertEqual(_fact_phrase("보험수익자 지정 여부 ", False), "보험수익자 지정 여부는 아니오")
        # 52절: 「있음」·「없음」으로 끝나는 이름은 이미 예/아니오로 읽혀 「있음 여부」처럼 덧붙이지 않는다.
        self.assertEqual(_fact_phrase("간병인 있음", True), "간병인 있음은 예")
        self.assertEqual(_fact_phrase("부작용 없음 ", False), "부작용 없음은 아니오")
        self.assertEqual(_fact_phrase("수술있음", True), "수술있음은 예")

    def test_evidence_writes_a_yes_no_fact_with_whether(self):
        verdict = run(Connectors([checked("answerable", R1)], ontology_get_concept=[named("보험수익자 지정")],
                                 ruleset_get=rule_body(formal=formal("boolean", False))),
                      Llm(fact={"status": "said", "value": False, "quote": "보험수익자 지정을 하지 않았"}),
                      question="보험수익자 지정을 하지 않았으면 누가 받나요?", terms=("보험수익자",))
        self.assertEqual(verdict.state, "answerable")
        self.assertIn("질문에서 확인한 내용: 보험수익자 지정 여부는 아니오", verdict.evidence[0].text)

    def test_criteria_only_evidence_uses_the_same_plain_line(self):
        from daon2_user_api.question_answerability import _evidence
        made = []
        def make(*args):
            made.append(args)
            return args
        _evidence(lambda *_: {}, make, {"rulesets": [], "criteria": [{"criterion_id": "c1", "title": "통지 기준", "revision": 1}]}, "계약자 수는 1")
        self.assertEqual(made[0][3], "승인 판단 기준: 통지 기준\n질문에서 확인한 내용: 계약자 수는 1")

    def test_evidence_does_not_carry_a_number_the_user_only_asked_about(self):
        from daon2_user_api.document_understanding_adapter import _evidence_anchors
        question = "1회 입원에 간병인을 200일 썼으면 365일 한도가 적용되나요?"
        purpose = "간병인 1회 입원당 사용일수 180일 최고 한도"
        listed = rule_list(R1)
        listed["rulesets"][0]["purpose"] = purpose
        c = Connectors([checked("answerable", R1)], ruleset_list=[listed], ontology_get_concept=[named("1회 입원당 사용일수")],
                       ruleset_get=rule_body(purpose=purpose, formal=formal(value=180, operator="GREATER_THAN")))
        verdict = run(c, Llm(fact={"status": "said", "value": 200, "quote": question}), question=question, terms=("간병인",))
        anchors = _evidence_anchors(verdict.evidence[0].text)
        self.assertIn("quantity:200:day", anchors)
        self.assertNotIn("quantity:365:day", anchors)

    def test_evidence_has_no_quote_for_a_fact_the_message_did_not_carry(self):
        verdict = run(Connectors([checked("answerable", R1)]), Llm(fact=NOT_SAID))
        self.assertEqual(verdict.state, "answerable")
        self.assertIn("질문에서 확인한 내용: 없음", verdict.evidence[0].text)
        self.assertNotIn("「", verdict.evidence[0].text)

    def test_value_another_judged_rule_cannot_use_leads_to_a_check_of_the_chosen_rule_only(self):
        other = rule_body(ruleset_id=R2, name=NAMES[R2], formal=formal("boolean", True))[0]
        c = Connectors([checked("answerable", R1, R2, result="not_satisfied"), checked("answerable", R1)], ruleset_get=[*rule_body(), other])
        verdict = run(c, Llm())
        self.assertEqual((verdict.state, verdict.unjudged, [a.get("ruleset_ids") for a in c.checks()]), ("answerable", 1, [None, [R1]]))

    def test_allowed_text_values_are_shown_but_numbers_are_not(self):
        llm = Llm(fact={"status": "said", "value": "1종", "quote": "1종 계약"})
        c = Connectors([checked("answerable", R1)], ruleset_get=rule_body(formal=formal("string", ["1종", "2종"], "IN")), ontology_get_concept=[named("계약 종류")])
        self.assertEqual(run(c, llm, question="1종 계약이면 되나요?", terms=("계약",)).state, "answerable")
        self.assertIn("계약 종류 (글자: 1종, 2종)", llm.asked("You read one fact")[0])

    def criteria_only(self, *titles):
        return {**checked("answerable"), "basis": "criteria_only", "criteria": [{"criterion_id": f"c{n}", "revision": 1, "title": title} for n, title in enumerate(titles)]}

    def test_unrelated_criteria_alone_are_not_an_answer(self):
        for pick in (PICK_R1, PICK_NONE, UNSURE):
            for related in ({"related": []}, {"related": ["C9"]}, "모름", None):
                verdict = run(Connectors([self.criteria_only("회사 설립", "회사 폐업")]), Llm(pick=pick, related=related))
                self.assertEqual((verdict.state, verdict.evidence, verdict.trace["criteria_related"]), ("no_approved_basis", (), 0), related)

    def test_related_criteria_alone_are_an_answer_and_only_they_are_used(self):
        for pick in (PICK_R1, PICK_NONE, UNSURE):
            c = Connectors([self.criteria_only("회사 설립", "계약자 의무 기준")])
            verdict = run(c, Llm(pick=pick, related={"related": ["C2"]}))
            self.assertEqual((verdict.state, [e.document_name for e in verdict.evidence], len(c.checks())), ("answerable", ["규칙 판정 · 계약자 의무 기준"], 1))

    def test_judged_rules_leave_unjudged_criteria_out_of_the_evidence(self):
        # A04: 판정된 규칙 옆에 제목만 있는 판단 기준이 「규칙 판정 · …」으로 붙어, 모델이 서로 다른 판정 두 개로 읽고 결론을 내지 못했다.
        response = {**checked("answerable", R1), "criteria": [{"criterion_id": "c0", "revision": 1, "title": "피보험자를 보험수익자로 간주"}]}
        verdict = run(Connectors([response]), Llm())
        self.assertEqual((verdict.state, [e.document_name for e in verdict.evidence]), ("answerable", [f"규칙 판정 · {NAMES[R1]}"]))
        self.assertNotIn("피보험자를 보험수익자로 간주", " ".join(e.text for e in verdict.evidence))

    def test_narrowed_judgment_leaves_unjudged_criteria_out_of_the_evidence(self):
        # A04 회귀: 고른 규칙으로 다시 판정해도 판정되지 않은 판단 기준은 근거 카드에 「규칙 판정」으로 나오지 않는다.
        criterion = [{"criterion_id": "c0", "revision": 1, "title": "피보험자를 보험수익자로 간주"}]
        c = Connectors([{**checked("missing_facts", R1, R2, missing=["가"]), "criteria": criterion}, {**checked("answerable", R1, result="not_satisfied"), "criteria": criterion}])
        verdict = run(c, Llm())
        self.assertEqual((verdict.state, [e.document_name for e in verdict.evidence]), ("answerable", [f"규칙 판정 · {NAMES[R1]}"]))
        self.assertIn("미충족", verdict.evidence[0].text)
        self.assertNotIn("피보험자를 보험수익자로 간주", " ".join(e.text for e in verdict.evidence))

    def test_rule_judgment_evidence_says_to_lead_with_the_result(self):
        # W03: 미충족 판정인데 일반 지시문을 따라 「추가 자료가 필요」로 끝났다. 결과를 결론으로 쓰고 규칙에 없는 것을 더하지 않게 적는다.
        for result in ("satisfied", "not_satisfied"):
            text = run(Connectors([checked("answerable", R1, result=result)]), Llm()).evidence[0].text
            # W03 화면: 「이 규칙에 따른」 없이 「통지 의무가 발생하지 않습니다」로 넓혔다. 결론에 추가 자료가 필요 없다는 것과, 다른 의무가 없다는 뜻이 아님을 함께 적는다.
            self.assertIn("판정 읽는 법: 위 결과가 이 질문에 대한 이 규칙의 결론이며, 이 결론에는 추가 자료가 필요하지 않다.", text, result)
            self.assertIn("미충족은 이번에 판정한 이 규칙이 질문 상황에 적용되지 않는다는 뜻일 뿐, 다른 의무·권리·예외가 없다는 뜻은 아니다.", text, result)
            # 인용 본문으로 사용자에게 보이므로 모델에게 내리는 명령 꼴을 쓰지 않는다.
            self.assertNotIn("답 쓰는 법", text, result)

    def test_judgment_guide_adds_no_value_the_answer_check_would_need(self):
        from daon2_user_api.document_understanding_adapter import _evidence_anchors
        from daon2_user_api.question_answerability import JUDGMENT_GUIDE
        self.assertEqual(_evidence_anchors(JUDGMENT_GUIDE), set())

    def test_criteria_only_evidence_has_no_rule_judgment_guide(self):
        verdict = run(Connectors([self.criteria_only("회사 설립", "계약자 의무 기준")]), Llm(pick=PICK_R1, related={"related": ["C2"]}))
        self.assertNotIn("판정 읽는 법", verdict.evidence[0].text)

    def test_audit_keeps_results_without_values(self):
        verdict = run(Connectors([checked("answerable", R1)]), Llm(fact={**FACT, "quote": "셋"}))
        trace = verdict.trace
        self.assertEqual((trace["pick"], trace["chosen"], trace["condition_results"]), ("chosen", [NAMES[R1]], ["계약자 수: quote_not_in_message"]))
        self.assertEqual((trace["llm_calls"], trace["truncated"], trace["fact_names"]), (2, 0, []))
        cut = run(Connectors([checked("answerable", R1)]), Llm(fact='{"status":"said","va')).trace
        self.assertEqual((cut["state"], cut["llm_calls"], cut["truncated"]), ("failed", 3, 2))

    def test_never_calls_ruleset_evaluate(self):
        c = Connectors([checked("answerable", R1)])
        run(c, Llm())
        self.assertNotIn("ruleset_evaluate", c.tools())

    def test_several_packages_use_the_most_cautious_result(self):
        c = Connectors([checked("answerable", R1), checked("missing_facts", R1, missing=["가"])])
        self.assertEqual(run(c, Llm(), target=daon2_target("A", "B")).state, "missing_facts")
        # B 패키지에는 고를 규칙이 없다(고른 규칙이 있으면 M09에 따라 다시 물어야 해서 한도를 넘는다).
        c = Connectors([checked("answerable", R1), checked("no_approved_basis")], ruleset_list=[rule_list(R1, R2), rule_list()])
        self.assertEqual(run(c, Llm(), target=daon2_target("A", "B")).state, "answerable")
        c = Connectors([checked("answerable", R1)])
        self.assertEqual((run(c, Llm(), target=daon2_target("A", "B", "C", "D")).state, c.calls), ("failed", []))

    def test_a_package_without_the_rule_does_not_hide_the_other(self):
        c = Connectors([checked("answerable", R1)], ruleset_list=[rule_list(R1), rule_list()])
        self.assertEqual(run(c, Llm(), target=daon2_target("A", "B")).state, "answerable")

    def test_combine_of_nothing_is_a_failure(self):
        self.assertEqual(combine(()).state, "failed")


PICK_BOTH = {"sure": True, "rules": ["R1", "R2"]}
LABELS = {"p-count": "계약자 수", "p-other": "변경 신청 여부", "t-main": "의무 부담 방식", "t-other": "변경 처리 방식"}


def body(rule_id, subject, datatype, value, then):
    return {"ruleset_id": rule_id, "revision": 1, "name": NAMES[rule_id], "purpose": "", "package_id": "pk", "package_version": 6, "published": True, "provenance": APPROVED,
            "formal": {"if": [{"subject": subject, "datatype": datatype, "operator": "EQUALS", "value": value}], "then": then, "unless": []}}


def act(target, kind="SET_VALUE", value="연대"):
    return {"action_type": kind, "target": target, "parameters": {"value": value} if kind == "SET_VALUE" else {}}


class Keyed(Connectors):
    """규칙·개념마다 다른 본문을 돌려준다."""

    def __init__(self, checks, bodies):
        super().__init__(checks)
        self.bodies = bodies

    def call(self, context, connector_id, tool, arguments):
        if tool == "ruleset_get":
            self.calls.append((tool, dict(arguments)))
            return SimpleNamespace(structured=self.bodies[arguments["ruleset_id"]], is_error=False)
        if tool == "ontology_get_concept":
            self.calls.append((tool, dict(arguments)))
            key = arguments["concept_id"]
            return SimpleNamespace(structured={"concept_id": key, "label": LABELS[key], "node_type": "PROPERTY", "provenance": APPROVED}, is_error=False)
        return super().call(context, connector_id, tool, arguments)


class SetAsideTests(unittest.TestCase):
    """A05: 고른 규칙 2개 중 하나가 충족이고 다른 규칙의 조건 사실만 빠졌을 때 좁히기(설계안 WO-N13-A05-narrowing-design.md)."""

    def facts(self, other=NOT_SAID):
        def answer(system, user):
            if "rule selector" in system:
                return json.dumps(PICK_BOTH)
            return json.dumps(FACT if "계약자 수" in user else other, ensure_ascii=False)
        return answer

    def response(self, *, main="satisfied", other="needs_review", part="condition", by=(R2,), exceptions=()):
        rows = rules(R1, R2)
        rows[0].update(result=main, applied_exception_ids=list(exceptions))
        rows[1].update(result=other)
        missing = [{"key": "p-other", "name": "변경 신청 여부", "required_by": [{"ruleset_id": rule, "revision": 1, "part": part} for rule in by]}] if "needs_review" in (main, other) else []
        return {"state": "missing_facts" if missing else "answerable", "basis": "ruleset", "resolved_terms": [{"term": "계약자", "node_id": "c1", "label": "계약자"}],
                "unresolved_terms": [], "missing_facts": missing, "rulesets": rows, "criteria": [], "provenance": APPROVED}

    def run_case(self, response=None, other_then=None, main_then=None, other=NOT_SAID, recheck=None):
        bodies = {R1: body(R1, "p-count", "integer", 2, [act("t-main")] if main_then is None else main_then),
                  R2: body(R2, "p-other", "boolean", True, [act("t-other", value="재처리 안 함")] if other_then is None else other_then)}
        c = Keyed([response or self.response(), *([recheck] if recheck else [])], bodies)
        return run(c, self.facts(other)), c

    def test_other_rules_missing_condition_fact_is_set_aside(self):
        verdict, c = self.run_case()
        self.assertEqual((verdict.state, verdict.unjudged, len(c.checks())), ("answerable", 1, 1))  # Daon2를 다시 부르지 않는다
        self.assertEqual(verdict.trace["set_aside"], [f"{NAMES[R2]}: other_rule_missing_only"])
        self.assertTrue(verdict.trace["narrowed"])
        text = "\n".join(item.chunk.text for item in verdict.evidence)
        self.assertIn(NAMES[R1], text)
        self.assertNotIn(NAMES[R2], text)
        self.assertIn("다른 규칙 1개", verdict.disclosure())

    def test_set_aside_after_recheck_like_a05_on_screen(self):
        """화면의 A05: 첫 판정에 고르지 않은 규칙이 섞여 고른 2개로 다시 판정하고, 그 결과에서 좁힌다(판정 확인 2회 그대로)."""
        first = self.response()
        extra = {**first["rulesets"][0], "ruleset_id": "33333333-3333-3333-3333-333333333333", "name": "고르지 않은 규칙", "result": "not_satisfied"}
        first = {**first, "rulesets": [*first["rulesets"], extra]}
        verdict, c = self.run_case(response=first, recheck=self.response())
        checks = c.checks()
        self.assertEqual((verdict.state, len(checks), verdict.unjudged), ("answerable", 2, 2))
        self.assertEqual(sorted(checks[1]["ruleset_ids"]), sorted([R1, R2]))
        self.assertEqual(verdict.trace["set_aside"], [f"{NAMES[R2]}: other_rule_missing_only"])
        text = "\n".join(item.chunk.text for item in verdict.evidence)
        self.assertNotIn("고르지 않은 규칙", text)
        self.assertNotIn(NAMES[R2], text)

    def test_why_not_set_aside_is_traced(self):
        for kwargs, reason in (({"response": self.response(part="exception")}, "fact_source"), ({"other": {"status": "asked_only"}}, "fact_not_unsaid"),
                               ({"other_then": [act("t-main", value="재처리 안 함")]}, "targets_overlap"), ({"other_then": [act("t-other", kind="EXCLUDE")]}, "action_kind"),
                               ({"other_then": []}, "targets_unread"), ({"response": self.response(main="needs_review")}, "rows")):
            verdict, _ = self.run_case(**kwargs)
            self.assertEqual(verdict.trace.get("set_aside_skip"), reason, reason)

    def test_unsafe_shapes_stay_missing_facts(self):
        for label, kwargs in (
                ("빠진 사실이 예외 쪽", {"response": self.response(part="exception")}),
                ("빠진 사실이 주 규칙에도 걸림", {"response": self.response(by=(R1, R2))}),
                ("질문이 그 사실을 물음", {"other": {"status": "asked_only"}}),
                ("결과 대상이 겹침", {"other_then": [act("t-main", value="재처리 안 함")]}),
                ("다른 규칙이 제외 동작", {"other_then": [act("t-other", kind="EXCLUDE")]}),
                ("다른 규칙이 모르는 동작", {"other_then": [act("t-other", kind="OVERRIDE")]}),
                ("빠진 사실의 출처가 비어 있음", {"response": self.response(by=())}),
                ("다른 규칙 결과를 읽지 못함", {"other_then": []}),
                ("주 규칙 결과를 읽지 못함", {"main_then": [{"action_type": "SET_VALUE"}]}),
                ("둘 다 확인 필요", {"response": self.response(main="needs_review")}),
                ("주 규칙에 예외 적용", {"response": self.response(exceptions=("x1",))})):
            verdict, c = self.run_case(**kwargs)
            self.assertEqual((verdict.state, len(c.checks())), ("missing_facts", 1), label)
            self.assertNotIn("set_aside", verdict.trace, label)
            self.assertIn("변경 신청 여부: " + ("asked_only" if "other" in kwargs else "not_said"), verdict.trace["condition_results"], label)


class Transport(FakeTransport):
    """시스템 지시문으로 호출을 구분해 답한다."""

    def __init__(self, extraction, plan, choice):
        super().__init__()
        self.extraction, self.plan, self.choice, self.facts = extraction, plan, choice, FACT
        self.seen, self.finder, self.answer_payload = [], None, ""

    def post_json(self, **kwargs):
        self.calls += 1
        text = json.dumps(kwargs["payload"], ensure_ascii=False)
        for name, marker, value in (("extract", "term extractor", self.extraction), ("facts", "You read one fact", self.facts),
                                    ("choose", "rule selector", self.choice), ("plan", "retrieval planner", self.plan)):
            if marker in text:
                self.seen.append(name)
                body = value if isinstance(value, str) else json.dumps(value, ensure_ascii=False)
                return {"choices": [{"message": {"content": json.dumps({"answer": body}, ensure_ascii=False)}}]}
        self.seen.append("answer")
        self.answer_payload = text
        cited = getattr(self, "cited", None) or ([text[text.index("ext-"):][:36]] if "ext-" in text else [])
        return {"choices": [{"message": {"content": json.dumps({"answer": getattr(self, "answer_text", "함께 집니다."), "cited_chunk_ids": cited, "insufficient": getattr(self, "insufficient", False)}, ensure_ascii=False)}}]}


class ServiceTests(unittest.TestCase):
    def service(self, checks=(), extraction=YES, *, allowed=True, answerability=True, history=None, costs=None, chunks=(), plan=None, choice=PICK_R1):
        self.connectors = Connectors(list(checks) or [checked("answerable", R1)])
        finder = NotebookKnowledgeEvidence(_Scopes([]), self.connectors)
        finder.prepare = lambda context: replace(daon2_target("약관"), answerability=answerability)
        self.repository, self.egress, self.audits, self.guard_audits = _Repository(), _PlanEgress(allowed), [], []
        self.transport = Transport(extraction, plan or {"requests": [{"knowledge": "rag", "package": "P1", "query": "계약자"}]}, choice)
        service = QuestionAnsweringService(FakeProviderSettings(), self.repository, FakeIndex(chunks), FakeCredential(), self.transport, self.egress, run_cost_sessions=costs)
        service.set_external_evidence(finder.run, planner=finder, history=history, answerability_audit=lambda context, trace: self.audits.append(trace),
                                     answer_guard_audit=lambda context, record: self.guard_audits.append(record))
        return service

    def ask(self, service, question=QUESTION, source=None, version=None, run_id="run-a"):
        if run_id != "run-a":
            self.repository.completed = None  # 시험 저장소는 실행 번호와 무관하게 마지막 답을 돌려준다. 새 질문으로 묻는다.
        return service.ask(CTX, source_id=source, source_version_id=version, question=question, run_id=run_id,
                           context_mode="raw_only" if source else "general_ungrounded")

    def test_answerable_question_is_answered_from_the_judgment(self):
        self.ask(self.service())
        self.assertEqual(self.transport.seen, ["extract", "choose", "facts", "answer"])
        self.assertIn("규칙 판정", self.transport.answer_payload)
        self.assertEqual(self.repository.persisted["result"].answer, "함께 집니다.")
        self.assertEqual(len(self.repository.persisted["external_citations"]), 1)

    def test_narrowed_answer_mentions_unjudged_rules(self):
        self.ask(self.service([checked("missing_facts", R1, R2, missing=["가"]), checked("answerable", R1)], choice=PICK_R1))
        self.assertEqual(self.transport.seen, ["extract", "choose", "facts", "answer"])
        self.assertIn("다른 규칙 1개", self.repository.persisted["result"].answer)

    def test_missing_facts_are_asked_without_the_answer_model(self):
        self.ask(self.service([checked("missing_facts", R1, missing=["계약자 수"])]))
        saved = self.repository.persisted
        self.assertNotIn("answer", self.transport.seen)
        self.assertFalse(saved["provider_called"])
        self.assertIn("- 계약자 수", saved["result"].answer)
        self.assertTrue(saved["result"].insufficient)

    def test_failure_ends_without_documents(self):
        self.ask(self.service([McpError("MCP_UNAVAILABLE")], chunks=(local(1),)), source="source-cp3", version="source-version-cp3")
        self.assertTrue(self.repository.persisted["result"].answer.startswith(FAILED_NOTICE))
        self.assertNotIn("answer", self.transport.seen)
        self.assertNotIn("search_document_evidence", self.connectors.tools())

    def found_documents(self, service):
        finder, calls = service._external_planner, []  # noqa: SLF001

        def run(target, requests, **options):
            calls.append((tuple(requests), options))
            return (external(),)

        finder.run = run
        return calls

    def test_no_rule_answers_from_approved_knowledge_and_says_it_is_not_a_judgment(self):
        service = self.service([checked("no_approved_basis")], plan=PLAN_JUDGMENT, choice=PICK_NONE)
        calls = self.found_documents(service)
        self.transport.cited = [external().chunk.chunk_id]
        self.ask(service)
        self.assertEqual(self.transport.seen, ["extract", "choose", "plan", "answer"])  # 고른 규칙이 없으면 읽을 조건도 없다
        self.assertTrue(self.repository.persisted["result"].answer.endswith(NOT_JUDGED_NOTICE))
        self.assertFalse(any("judgment" in item for item in calls[0][0]))
        self.assertNotIn("extract_facts", calls[0][1])
        self.assertEqual((self.audits[0]["state"], self.audits[0]["searched"]), ("no_approved_basis", 1))
        self.assertIn(json.dumps(NO_BASIS_ANSWER_RULE, ensure_ascii=False)[1:-1], self.transport.answer_payload)

    def test_no_rule_answer_rule_is_in_the_approved_payload_too(self):
        # 승인용 payload와 실제 전송 payload가 같아야 외부 모델 승인이 맞는다.
        service = self.service([checked("no_approved_basis")], plan=PLAN_JUDGMENT, choice=PICK_NONE)
        self.found_documents(service)
        prepared = service.prepare_authorization(CTX, source_id=None, source_version_id=None, question=QUESTION, context_mode="general_ungrounded")
        rule = json.dumps(NO_BASIS_ANSWER_RULE, ensure_ascii=False)[1:-1].encode()
        self.assertTrue(any(rule in value for value in (getattr(prepared, name) for name in prepared.__slots__) if isinstance(value, bytes)))

    def test_no_rule_answer_the_model_called_insufficient_is_no_basis_even_with_citations(self):
        # N06: 근거 부족이라며 인용을 붙인 답을 보정(N1-B08)이 답으로 바꿔도 승인 근거 없음으로 둔다.
        service = self.service([checked("no_approved_basis")], plan=PLAN_JUDGMENT, choice=PICK_NONE)
        self.found_documents(service)
        self.transport.cited, self.transport.insufficient = [external().chunk.chunk_id], True
        self.ask(service)
        self.assertEqual(self.repository.persisted["result"].answer, NO_BASIS_NOTICE)

    def found_items(self, service, items):
        finder, calls = service._external_planner, []  # noqa: SLF001

        def run(target, requests, **options):
            calls.append((tuple(requests), options))
            return tuple(items)

        finder.run = run
        return calls

    @staticmethod
    def rule_record(title="규칙 · 계약 무효 - 피보험자 서면 동의 흠결", version="rev-6"):
        # 기존 규칙 근거 경로가 만드는 모양: 판본 칸이 rev-N(규칙 판정은 judgment-rev-N)이고 본문이 formal JSON.
        body = '규칙: 계약 무효\n조건과 결과: {"if": [{"condition_id": "2ac18c6e-7ba9-5958-a133-11c16de8c1b4", "value": true}]}'
        return replace(external("rule"), document_name=title, document_version_id=version, text=body, chunk=replace(external("rule").chunk, text=body))

    def test_no_rule_answer_keeps_a_real_document_named_like_a_rule(self):
        # 올린 파일 이름이 「규칙 · 」로 시작해도 문서 판본이면 근거로 남긴다(규칙 기록만 뺀다).
        service = self.service([checked("no_approved_basis")], plan=PLAN_JUDGMENT, choice=PICK_NONE)
        doc = replace(external(), document_name="규칙 · 사내 지침.pdf")
        self.found_items(service, [doc])
        self.transport.cited = [doc.chunk.chunk_id]
        self.ask(service)
        self.assertIn("외부 b1", self.transport.answer_payload)
        self.assertEqual(self.audits[0]["searched"], 1)

    def test_no_rule_answer_does_not_plan_rule_records(self):
        # N08: 규칙 쪽이 「해당 규칙 없음」으로 판정한 뒤에는 규칙 기록을 문서 근거로 찾지 않는다.
        plan = {"requests": [{"knowledge": "ruleset", "package": "P1", "query": "전세"}, {"knowledge": "rag", "package": "P1", "query": "전세"}]}
        service = self.service([checked("no_approved_basis")], plan=plan, choice=PICK_NONE)
        calls = self.found_items(service, [external()])
        self.transport.cited = [external().chunk.chunk_id]
        self.ask(service)
        self.assertFalse(any(len(item) > 2 and item[2] in {"ruleset", "judgment"} for item in calls[0][0]))

    def test_no_rule_answer_drops_rule_record_evidence(self):
        # N08: 규칙 기록(내부 ID가 든 JSON)은 답 모델에 넘기지 않는다. 약관 근거만 남긴다.
        service = self.service([checked("no_approved_basis")], plan=PLAN_JUDGMENT, choice=PICK_NONE)
        self.found_items(service, [self.rule_record(), self.rule_record("규칙 판정 · 계약 무효", "judgment-rev-6"), external()])
        self.transport.cited = [external().chunk.chunk_id]
        self.ask(service)
        self.assertNotIn("condition_id", self.transport.answer_payload)
        self.assertNotIn("계약 무효", self.transport.answer_payload)
        self.assertIn("외부 b1", self.transport.answer_payload)
        self.assertEqual(self.audits[0]["searched"], 1)

    def test_no_rule_answer_with_only_rule_records_is_no_basis(self):
        # N08: 규칙 기록만 찾았으면 문서 근거가 없는 것이므로 답 모델을 부르지 않고 「승인 근거 없음」.
        service = self.service([checked("no_approved_basis")], plan=PLAN_JUDGMENT, choice=PICK_NONE)
        self.found_items(service, [self.rule_record()])
        self.ask(service)
        self.assertNotIn("answer", self.transport.seen)
        self.assertEqual(self.repository.persisted["result"].answer, NO_BASIS_NOTICE)
        self.assertEqual(self.audits[0]["searched"], 0)

    # 답 글 안전장치(WO-N13-answer-guard-design.md, A안): 걸리면 답 전체를 표준 문장으로 바꾼다.
    LEAK = "1ff2b729-6bdb-5471-b5dd-d4dfe3151d73"

    def no_rule_answer(self, text, doc_text=None):
        service = self.service([checked("no_approved_basis")], plan=PLAN_JUDGMENT, choice=PICK_NONE)
        doc = external()
        if doc_text is not None:
            doc = replace(doc, text=doc_text, chunk=replace(doc.chunk, text=doc_text))
        self.found_items(service, [doc])
        self.transport.cited, self.transport.answer_text = [doc.chunk.chunk_id], text
        with self.assertLogs("daon2_user_api.question_answering_service", level="WARNING") as logs:
            self.ask(service)
            logging.getLogger("daon2_user_api.question_answering_service").warning("marker")
        return self.repository.persisted, logs.output

    def test_no_rule_answer_opening_with_yes_or_no_is_no_basis(self):
        for text in ("네, 됩니다. 약관에 있습니다.", "아니요. 보장하지 않습니다.", "예. 지급합니다.", "아니오, 안 됩니다.", "**네**, 됩니다.", "안 됩니다. 제외됩니다.",
                     "- 네, 보장합니다.", "“네”, 됩니다.", "아니요 보장하지 않습니다.", "네"):
            saved, logs = self.no_rule_answer(text)
            self.assertEqual(saved["result"].answer, NO_BASIS_NOTICE, text)
            self.assertEqual(saved.get("external_citations"), (), text)
            self.assertTrue(saved["result"].insufficient, text)  # 저장 버튼·근거 부족 표시가 바뀐 답과 맞게
            self.assertTrue(saved["process"]["verification"]["insufficient"], text)
            self.assertTrue(any("answer_guard kind=yes_no_opener" in line for line in logs), text)
            self.assertFalse(any(text in line for line in logs), text)  # 답 글은 남기지 않는다

    def test_no_rule_answer_starting_with_a_word_that_begins_like_yes_is_kept(self):
        for text in ("네트워크 손해는 약관에 없습니다.", "예를 들어 입원은 보장합니다.", "예외 조항이 있습니다.", "약관에 따르면 보장합니다.",
                     "네 가지 조건이 있습니다.", "네 번째 조항에 따르면 보장합니다.", "예: 입원비는 보장합니다.", "예) 입원비", "(예: 입원) 보장 범위입니다.",
                     "보장 범위는 다음과 같습니다.\n```\n입원비\n```", "약관의 ``입원`` 항목을 보세요.", "user_id 항목은 없습니다."):
            saved, logs = self.no_rule_answer(text)
            self.assertTrue(saved["result"].answer.startswith(text), text)
            self.assertTrue(saved["result"].answer.endswith(NOT_JUDGED_NOTICE), text)
            self.assertFalse(any("answer_guard" in line for line in logs), text)

    def test_no_rule_answer_with_internal_values_is_no_basis(self):
        doc_text = f'조건 {self.LEAK} 값 "TRUE"'
        for text in (f"보장 조건은 {self.LEAK} 입니다.", '"condition_id": 값이 있습니다.', "조건 condition_id는 확인됩니다.",
                     '조건이 "TRUE"로 되어 있습니다.', '값은 “TRUE”입니다.', '"rule_id": 값입니다.'):
            saved, logs = self.no_rule_answer(text, doc_text)
            self.assertEqual(saved["result"].answer, NO_BASIS_NOTICE, text)
            self.assertEqual(saved.get("external_citations"), (), text)
            self.assertTrue(any("run_id=run-a" in line for line in logs), text)  # 화면의 질문과 이어 볼 수 있게
            self.assertTrue(any("answer_guard kind=internal_value" in line for line in logs), text)

    def test_judged_answer_with_internal_values_is_not_shown(self):
        service = self.service([checked("missing_facts", R1, R2, missing=["가"]), checked("answerable", R1)], choice=PICK_R1)
        self.transport.answer_text = '함께 집니다. "condition_id": "TRUE"'
        self.ask(service)
        answer = self.repository.persisted["result"].answer
        self.assertTrue(answer.startswith(answerability_module.GUARD_FAILED_NOTICE))
        self.assertIn("다른 규칙 1개", answer)  # 판정하지 않은 규칙 안내는 남긴다
        self.assertNotIn("condition_id", answer)
        self.assertEqual(self.repository.persisted.get("external_citations"), ())
        self.assertTrue(self.repository.persisted["result"].insufficient)

    def test_judged_answer_may_start_with_yes(self):
        service = self.service()
        self.transport.answer_text = "네, 함께 집니다."
        self.ask(service)
        self.assertEqual(self.repository.persisted["result"].answer, "네, 함께 집니다.")

    def test_dangling_cited_chunk_ids_key_is_removed_from_document_answer(self):
        # 화면 N05: 인용 번호는 지워지고 「cited_chunk_ids:」 키 이름만 답 끝에 남았다.
        for text in ("약관에 따르면 담보에 따라 다릅니다. cited_chunk_ids: ext-b1", "약관에 따르면 담보에 따라 다릅니다.\ncited_chunk_ids: [ext-b1]",
                     "약관에 따르면 담보에 따라 다릅니다. (cited_chunk_ids: ext-b1)", "약관에 따르면 담보에 따라 다릅니다. cited_chunk_ids: ext-b1.",
                     "약관에 따르면 담보에 따라 다릅니다. ( cited_chunk_ids: ext-b1 )", "약관에 따르면 담보에 따라 다릅니다. **cited_chunk_ids:** ext-b1",
                     "약관에 따르면 담보에 따라 다릅니다. CITED_CHUNK_IDS: ext-b1"):
            saved, logs = self.no_rule_answer(text)
            self.assertEqual(saved["result"].answer, f"약관에 따르면 담보에 따라 다릅니다.\n\n{NOT_JUDGED_NOTICE}", text)
            self.assertFalse(any("answer_guard" in line for line in logs), text)

    def test_cited_chunk_ids_with_other_values_is_an_internal_value(self):
        for text in ("약관에 따르면 보장합니다. cited_chunk_ids: 근거 둘", "약관에 따르면 Cited_Chunk_IDs: ext-b1 그리고 보장합니다."):
            saved, logs = self.no_rule_answer(text, "약관 근거 둘")
            self.assertEqual(saved["result"].answer, NO_BASIS_NOTICE, text)
            self.assertTrue(any("answer_guard kind=internal_value" in line for line in logs), text)

    def test_answer_that_was_only_a_citation_key_is_no_basis(self):
        saved, logs = self.no_rule_answer("cited_chunk_ids: ext-b1")
        self.assertEqual(saved["result"].answer, NO_BASIS_NOTICE)
        self.assertTrue(any("answer_guard kind=empty" in line for line in logs))

    def test_old_path_keeps_a_dangling_citation_key(self):
        service = self.service(answerability=False)
        self.found_documents(service)
        self.transport.cited, self.transport.answer_text = [external().chunk.chunk_id], "함께 집니다. cited_chunk_ids: ext-b1"
        self.ask(service)
        self.assertIn("cited_chunk_ids:", self.repository.persisted["result"].answer)

    def test_dangling_cited_chunk_ids_key_is_removed_from_judged_answer(self):
        service = self.service()
        self.transport.answer_text = "함께 집니다. cited_chunk_ids:"
        self.ask(service)
        self.assertEqual(self.repository.persisted["result"].answer, "함께 집니다.")

    # 안전장치 기록(설계 13절): 걸린 경우에만 감사 기록을 따로 남겨, 「승인 근거 없음」이 AI 판단인지 안전장치인지 구별한다.
    def test_guarded_document_answer_leaves_a_guard_record(self):
        saved, _ = self.no_rule_answer("네, 됩니다. 약관에 있습니다.")
        self.assertEqual(self.guard_audits, [{"kind": "yes_no_opener", "run_id": "run-a", "replaced_with": "no_basis"}])
        self.assertEqual(len(self.audits), 1)  # 판정 흐름 기록은 질문당 하나 그대로

    def test_guard_record_has_no_answer_text_or_values(self):
        self.no_rule_answer(f"보장 조건은 {self.LEAK} 입니다.", f"조건 {self.LEAK}")
        self.assertEqual(self.guard_audits, [{"kind": "internal_value", "run_id": "run-a", "replaced_with": "no_basis"}])
        self.assertNotIn(self.LEAK, json.dumps(self.guard_audits))

    def test_guarded_judged_answer_leaves_a_guard_record(self):
        service = self.service()
        self.transport.answer_text = '함께 집니다. "condition_id": "TRUE"'
        self.ask(service)
        self.assertEqual(self.guard_audits, [{"kind": "internal_value", "run_id": "run-a", "replaced_with": "guard_failed"}])

    def test_answer_emptied_by_key_removal_leaves_a_guard_record(self):
        self.no_rule_answer("cited_chunk_ids: ext-b1")
        self.assertEqual(self.guard_audits, [{"kind": "empty", "run_id": "run-a", "replaced_with": "no_basis"}])

    def test_unguarded_answers_leave_no_guard_record(self):
        self.no_rule_answer("예를 들어 입원은 보장합니다.")
        self.assertEqual(self.guard_audits, [])
        self.ask(self.service())  # 규칙 판정 답
        self.assertEqual(self.guard_audits, [])

    def test_model_insufficient_no_basis_leaves_no_guard_record(self):
        # AI가 근거 부족이라 한 「승인 근거 없음」은 안전장치 기록이 없어 구별된다.
        service = self.service([checked("no_approved_basis")], plan=PLAN_JUDGMENT, choice=PICK_NONE)
        self.found_documents(service)
        self.transport.cited, self.transport.insufficient = [external().chunk.chunk_id], True
        self.ask(service)
        self.assertEqual(self.repository.persisted["result"].answer, NO_BASIS_NOTICE)
        self.assertEqual(self.guard_audits, [])

    def test_guard_without_audit_callback_still_replaces_the_answer(self):
        service = self.service([checked("no_approved_basis")], plan=PLAN_JUDGMENT, choice=PICK_NONE)
        service._answer_guard_audit = None  # noqa: SLF001 — 연결하지 않은 배치(예: 시험 도구)
        self.found_items(service, [external()])
        self.transport.cited, self.transport.answer_text = [external().chunk.chunk_id], "네, 됩니다."
        self.ask(service)
        self.assertEqual(self.repository.persisted["result"].answer, NO_BASIS_NOTICE)

    def test_guard_record_failure_keeps_the_paid_answer(self):
        # 진단 기록 저장이 실패해도 비용을 낸 답은 저장한다(바꾼 답 그대로).
        service = self.service([checked("no_approved_basis")], plan=PLAN_JUDGMENT, choice=PICK_NONE)

        def broken(context, record):
            raise RuntimeError("audit store down")

        service._answer_guard_audit = broken  # noqa: SLF001
        self.found_items(service, [external()])
        self.transport.cited, self.transport.answer_text = [external().chunk.chunk_id], "네, 됩니다."
        with self.assertLogs("daon2_user_api.question_answering_service", level="WARNING") as logs:
            self.ask(service)
        self.assertEqual(self.repository.persisted["result"].answer, NO_BASIS_NOTICE)
        self.assertTrue(any("answer_guard_audit_failed" in line for line in logs.output))

    # 다시 쓴 판정 기록(설계 16절): 같은 질문·같은 최근 대화면 180초 동안 판정을 다시 쓴다. 다른 질문이 다시 쓰면 기록을 남긴다.
    def test_same_question_again_records_the_reused_judgment(self):
        service = self.service()
        self.ask(service)
        self.ask(service, run_id="run-b")
        self.assertEqual(len(self.audits), 2)
        self.assertNotIn("reused", self.audits[0])
        self.assertIs(self.audits[1]["reused"], True)
        self.assertEqual(self.audits[1]["state"], self.audits[0]["state"])
        self.assertEqual(self.transport.seen.count("choose"), 1)  # 판정은 다시 하지 않는다

    def test_authorization_then_answer_keeps_one_flow_record(self):
        service = self.service()
        service.prepare_authorization(CTX, source_id=None, source_version_id=None, question=QUESTION, context_mode="general_ungrounded")
        self.ask(service)
        self.assertEqual(len(self.audits), 1)
        self.assertNotIn("reused", self.audits[0])

    def test_reused_judgment_after_authorization_is_recorded_once_per_extra_answer(self):
        service = self.service()
        service.prepare_authorization(CTX, source_id=None, source_version_id=None, question=QUESTION, context_mode="general_ungrounded")
        self.ask(service)
        self.ask(service, run_id="run-b")
        self.ask(service, run_id="run-c")
        self.assertEqual([item.get("reused") for item in self.audits], [None, True, True])

    def authorize(self, service, run_id):
        return service.prepare_authorization(CTX, source_id=None, source_version_id=None, question=QUESTION,
                                             context_mode="general_ungrounded", run_id=run_id)

    def test_judgment_of_a_question_that_ended_at_authorization_is_recorded_when_reused(self):
        # 검토 Minor B(설계 16.2): 승인 확인만 하고 끝난 질문의 판정을 다른 질문이 다시 쓰면 기록이 없었다.
        service = self.service()
        self.authorize(service, "run-a")  # 이 질문은 여기서 끝난다(승인하지 않음)
        self.authorize(service, "run-b")
        self.ask(service, run_id="run-b")
        self.assertEqual([item.get("reused") for item in self.audits], [None, True])
        self.assertEqual(self.transport.seen.count("choose"), 1)

    def test_authorization_and_answer_of_the_same_run_keep_one_flow_record(self):
        service = self.service()
        self.authorize(service, "run-a")
        self.ask(service, run_id="run-a")
        self.assertEqual(len(self.audits), 1)
        self.assertNotIn("reused", self.audits[0])

    def test_retry_of_the_same_run_is_not_recorded_as_reused(self):
        # 검토 Minor A: 저장 전에 실패한 실행을 같은 실행 번호로 다시 보내면 다른 질문이 아니다.
        service = self.service()
        self.ask(service)
        self.repository.completed = None  # 첫 실행이 저장되지 않은 것처럼
        self.ask(service)
        self.assertEqual(len(self.audits), 1)

    def test_old_path_answer_is_not_guarded(self):
        # 기존 ruleset_evaluate 경로(판정 흐름 꺼짐)는 바꾸지 않는다.
        service = self.service(answerability=False)
        self.found_documents(service)
        self.transport.cited, self.transport.answer_text = [external().chunk.chunk_id], '네, 함께 집니다. "condition_id"'
        self.ask(service)
        self.assertEqual(self.repository.persisted["result"].answer, '네, 함께 집니다. "condition_id"')

    def test_no_rule_answer_rule_forbids_yes_or_no_openers(self):
        self.assertIn("Do not start the answer with yes or no", NO_BASIS_ANSWER_RULE)

    def test_document_answer_is_told_not_to_pair_document_names_and_pages_itself(self):
        # 45절: 문서로 답할 때 본문에 「한화생명 … 82쪽」처럼 문서 이름과 쪽수를 잘못 짝지었다(실제 82쪽은 다른 회사 약관).
        service = self.service([checked("no_approved_basis")], plan=PLAN_JUDGMENT, choice=PICK_NONE)
        self.found_documents(service)
        self.transport.cited = [external().chunk.chunk_id]
        self.ask(service)
        self.assertIn(json.dumps(DOCUMENT_SOURCE_RULE, ensure_ascii=False)[1:-1], self.transport.answer_payload)

    def test_document_source_rule_is_in_the_approved_payload_too(self):
        service = self.service([checked("no_approved_basis")], plan=PLAN_JUDGMENT, choice=PICK_NONE)
        self.found_documents(service)
        prepared = service.prepare_authorization(CTX, source_id=None, source_version_id=None, question=QUESTION, context_mode="general_ungrounded")
        rule = json.dumps(DOCUMENT_SOURCE_RULE, ensure_ascii=False)[1:-1].encode()
        self.assertTrue(any(rule in value for value in (getattr(prepared, name) for name in prepared.__slots__) if isinstance(value, bytes)))

    def test_document_source_rule_is_not_added_to_judged_answers_or_the_old_path(self):
        self.ask(self.service())
        self.assertNotIn(json.dumps(DOCUMENT_SOURCE_RULE, ensure_ascii=False)[1:-1], self.transport.answer_payload)
        old = self.service(answerability=False)
        self.found_documents(old)
        self.transport.cited = [external().chunk.chunk_id]
        self.ask(old)
        self.assertIn("plain hyphen bullets", self.transport.answer_payload)  # 검토: 예전 경로가 모델을 부르지 않으면 빈 payload로 통과하지 않게
        self.assertNotIn(json.dumps(DOCUMENT_SOURCE_RULE, ensure_ascii=False)[1:-1], self.transport.answer_payload)

    def test_document_source_rule_names_pages_and_the_same_evidence(self):
        self.assertIn("page numbers", DOCUMENT_SOURCE_RULE)
        self.assertIn("shown to the reader separately", DOCUMENT_SOURCE_RULE)
        self.assertIn("together in the same piece of evidence", DOCUMENT_SOURCE_RULE)

    def test_document_source_rule_forbids_citation_notes_in_the_text(self):
        # 53절: 문서 답이 본문에 「(인용: ext-…, 첨부)」를 적어 찌꺼기가 남거나 답 글 안전장치에 막혔다.
        self.assertIn("(인용: …)", DOCUMENT_SOURCE_RULE)
        self.assertIn("evidence IDs", DOCUMENT_SOURCE_RULE)
        self.assertIn("only in the citation field", DOCUMENT_SOURCE_RULE)

    def test_judged_answer_keeps_its_instructions(self):
        # N06: 예/아니오 조건은 승인 근거 없음 뒤 문서로 답할 때만 붙는다.
        self.ask(self.service())
        self.assertIn("answer", self.transport.seen)
        self.assertNotIn(json.dumps(NO_BASIS_ANSWER_RULE, ensure_ascii=False)[1:-1], self.transport.answer_payload)

    def test_judged_answer_is_told_not_to_copy_the_used_facts_line(self):
        # 38절: 판정 근거의 「사용한 사실: 이름 = 값」 줄(41절부터 「질문에서 확인한 내용: 이름은 값」)을 답에 그대로 옮겨 적지 않게 한다.
        self.ask(self.service())
        self.assertIn(json.dumps(JUDGED_ANSWER_RULE, ensure_ascii=False)[1:-1], self.transport.answer_payload)

    def test_judged_answer_rule_is_in_the_approved_payload_too(self):
        service = self.service()
        prepared = service.prepare_authorization(CTX, source_id=None, source_version_id=None, question=QUESTION, context_mode="general_ungrounded")
        rule = json.dumps(JUDGED_ANSWER_RULE, ensure_ascii=False)[1:-1].encode()
        self.assertTrue(any(rule in value for value in (getattr(prepared, name) for name in prepared.__slots__) if isinstance(value, bytes)))

    def test_judged_answer_rule_is_not_added_to_document_answers_or_the_old_path(self):
        service = self.service([checked("no_approved_basis")], plan=PLAN_JUDGMENT, choice=PICK_NONE)
        self.found_documents(service)
        self.transport.cited = [external().chunk.chunk_id]
        self.ask(service)
        self.assertNotIn(json.dumps(JUDGED_ANSWER_RULE, ensure_ascii=False)[1:-1], self.transport.answer_payload)
        old = self.service(answerability=False)
        self.found_documents(old)
        self.transport.cited = [external().chunk.chunk_id]
        self.ask(old)
        self.assertNotIn(json.dumps(JUDGED_ANSWER_RULE, ensure_ascii=False)[1:-1], self.transport.answer_payload)

    def test_judged_answer_rule_names_the_line_and_the_notation(self):
        self.assertIn("질문에서 확인한 내용", JUDGED_ANSWER_RULE)
        self.assertNotIn("사용한 사실", JUDGED_ANSWER_RULE)  # 41절: 근거 줄 이름이 바뀌었다
        self.assertIn("name = value", JUDGED_ANSWER_RULE)
        # 검토: 질문 상황을 다시 쓰게 하면 판정에 쓰지 않은 질문의 숫자가 답에 들어가 근거 없는 숫자 검사에 막힌다.
        self.assertIn("only numbers and units that appear in the evidence", JUDGED_ANSWER_RULE)
        self.assertNotIn("rule's conclusion", JUDGED_ANSWER_RULE)  # 판단 기준만 있는 근거에는 판정 결론이 없다

    def test_no_rule_and_nothing_found_ends_without_the_answer_model(self):
        self.ask(self.service([checked("no_approved_basis")], chunks=(local(1),), choice=PICK_NONE), source="source-cp3", version="source-version-cp3")
        self.assertEqual(self.repository.persisted["result"].answer, NO_BASIS_NOTICE)
        self.assertNotIn("answer", self.transport.seen)
        self.assertNotIn("ruleset_evaluate", self.connectors.tools())

    def test_chosen_rule_that_cannot_be_judged_never_answers_from_documents(self):
        # M09: 승인 판정 없이 검색 문서로 「예」를 말하지 않는다.
        service = self.service([checked("no_approved_basis")], plan=PLAN_JUDGMENT)
        calls = self.found_documents(service)
        self.ask(service)
        answer = self.repository.persisted["result"].answer
        self.assertEqual((calls, self.transport.seen), ([], ["extract", "choose", "facts"]))
        self.assertTrue(answer.startswith(FAILED_NOTICE))
        self.assertIn("판정을 확인할 수 없습니다", answer)
        self.assertNotIn(NOT_JUDGED_NOTICE, answer)
        self.assertEqual((self.audits[0]["state"], self.audits[0]["reason"], self.audits[0]["checks"]), ("failed", "not_judged", 2))

    def test_missing_facts_are_asked_when_the_documents_do_not_settle_the_question(self):
        """2026-12-24: 되묻기 전에 문서를 본다(test_question_missing_documents). 문서로 정해지지 않으면 전과 같이 묻는다."""
        service = self.service([checked("missing_facts", R1, missing=["가"])])
        calls = self.found_documents(service)
        self.transport.insufficient = True
        self.ask(service)
        self.assertEqual(len(calls), 1)
        self.assertTrue(self.repository.persisted["result"].answer.startswith(MISSING_PREFIX))

    def test_process_shows_the_real_pre_calls_and_package(self):
        self.ask(self.service([checked("missing_facts", R1, missing=["가"])]))
        process = self.repository.persisted["process"]
        self.assertEqual([item["name"] for item in process["scope"]["knowledge_packages"]], ["약관"])
        self.assertIsNotNone(process["model"])
        self.assertNotEqual(process["egress"]["decision"], "blocked")

    def test_process_marks_the_external_transfer_of_a_pre_call(self):
        selection = SimpleNamespace(provider_kind="external_api")
        shown = QuestionAnsweringService._process_egress(selection, {}, no_external_payload=True, pre_called=True)  # noqa: SLF001
        self.assertEqual((shown["decision"], shown["masked"]), ("allowed", False))
        quiet = QuestionAnsweringService._process_egress(selection, {}, no_external_payload=True)  # noqa: SLF001
        self.assertEqual(quiet["decision"], "not_needed")

    def test_authorization_of_a_blocked_question_sends_no_payload(self):
        service = self.service([checked("missing_facts", R1, missing=["가"])])
        prepared = service.prepare_authorization(CTX, source_id=None, source_version_id=None, question=QUESTION, context_mode="general_ungrounded")
        self.assertIn(b"", (getattr(prepared, name) for name in prepared.__slots__))
        self.assertNotIn("answer", self.transport.seen)
        self.ask(service)
        self.assertEqual(len(self.connectors.checks()), 1)

    def test_other_questions_keep_the_old_plan(self):
        self.ask(self.service(extraction=NO))
        self.assertEqual(self.transport.seen[:2], ["extract", "plan"])
        self.assertEqual(self.connectors.checks(), [])
        self.assertIn("search_document_evidence", self.connectors.tools())

    def test_planner_judgment_is_checked_too(self):
        self.ask(self.service([checked("no_approved_basis")], extraction={**NO, "terms": ["계약자"]}, plan=PLAN_JUDGMENT, choice=PICK_NONE))
        self.assertEqual(len(self.connectors.checks()), 1)
        self.assertNotIn("ruleset_evaluate", self.connectors.tools())
        self.assertEqual(self.repository.persisted["result"].answer, NO_BASIS_NOTICE)

    def test_unreadable_extraction_is_retried_once_then_planner_judgment_fails_closed(self):
        for plan in (PLAN_JUDGMENT, "문장"):
            self.ask(self.service(extraction="문장", plan=plan))
            self.assertEqual(self.transport.seen, ["extract", "extract", "plan"])
            self.assertTrue(self.repository.persisted["result"].answer.startswith(FAILED_NOTICE))
            self.assertEqual(self.connectors.calls, [])

    def test_tool_not_added_keeps_the_old_behaviour(self):
        self.ask(self.service(answerability=False))
        self.assertEqual(self.transport.seen[0], "plan")
        self.assertEqual(self.connectors.checks(), [])

    def test_denied_external_planning_keeps_the_old_behaviour(self):
        self.ask(self.service(allowed=False))
        self.assertEqual(self.connectors.checks(), [])
        self.assertIn("search_document_evidence", self.connectors.tools())

    def test_reply_to_our_request_joins_the_earlier_question(self):
        service = self.service(extraction={"kind": "rule", "terms": ["계약자"], "follow_up": True},
                               history=lambda context: (("계약자 의무를 연대해서 지나요?", MISSING_PREFIX + "\n- 계약자 수"),))
        self.transport.facts = {"status": "said", "value": 2, "quote": "2명이에요"}
        self.ask(service, "2명이에요")
        self.assertEqual(self.connectors.checks()[0]["facts"], [{"key": "p-count", "value": 2}])
        self.assertNotIn("ruleset_ids", self.connectors.checks()[0])

    def test_unrelated_new_question_does_not_reuse_earlier_facts(self):
        service = self.service(history=lambda context: ((QUESTION, MISSING_PREFIX + "\n- 동의 여부"),))
        self.ask(service, "계약자 의무를 연대해서 지나요?")
        self.assertEqual(self.connectors.checks()[0]["facts"], [])

    def test_new_question_is_not_joined_even_if_the_model_calls_it_a_follow_up(self):
        service = self.service(extraction={**YES, "follow_up": True}, history=lambda context: ((QUESTION, MISSING_PREFIX + "\n- 동의 여부"),))
        self.ask(service, "계약자 의무를 연대해서 지나요?")
        self.assertEqual(self.connectors.checks()[0]["facts"], [])

    def test_replies_keep_what_was_asked(self):
        history = (("예전", "답"), ("화분을 들이면 되나요?", MISSING_PREFIX + "\n- 화분 수"), ("12개예요", MISSING_PREFIX + "\n- 허가 여부\n- 장소"))
        pending = pending_questions(history)
        self.assertEqual(reply_rows(history, pending, "네"), ((("화분 수",), "12개예요"), (("허가 여부", "장소"), "네")))
        self.assertEqual(reply_rows(history, (), "새 질문"), ())

    def test_only_the_question_being_answered_is_pending(self):
        asked = MISSING_PREFIX + "\n- 가"
        rows = [("휴가는 며칠인가요?", asked), ("도서 연체료가 있나요?", asked)]
        self.assertEqual(pending_questions(rows), ("도서 연체료가 있나요?",))
        self.assertEqual(pending_questions([*rows, ("3일이에요", asked)]), ("도서 연체료가 있나요?", "3일이에요"))
        self.assertEqual(pending_questions([*rows, ("답", "일반 답")]), ())

    def test_standalone_question(self):
        for text in ("도서 연체료가 있나요?", "연체료는 얼마인가요", "휴가를 쓸 수 있을까요?", "연체료가 있는지 알려 주세요", "도서 연체하면 어떻게 돼?", "휴가는 언제부터야？",
                     "휴가가 1.5일이면 반려되나요?"):
            self.assertTrue(standalone_question(text), text)
        for text in ("2명이에요", "2명이면요?", "2명", "2명?", "네", "동의는 받지 않았어요.", "세 명인데요?", "3일이에요. 그럼 반려되나요?", "연체는 안 했죠?"):
            self.assertFalse(standalone_question(text), text)

    def test_follow_up_claim_without_our_request_is_ignored(self):
        service = self.service(extraction={**YES, "follow_up": True}, history=lambda context: ((QUESTION, "일반 답"),))
        self.ask(service, "계약자 의무를 연대해서 지나요?")
        self.assertEqual(self.connectors.checks()[0]["facts"], [])

    def test_every_pre_call_is_authorized(self):
        self.ask(self.service())
        self.assertEqual(len(self.egress.plan_checks), 3)

    def test_audit_keeps_names_only(self):
        self.ask(self.service([checked("missing_facts", R1, R2, missing=["가"]), checked("answerable", R1)], choice=PICK_R1))
        self.assertEqual(len(self.audits), 1)
        trace = self.audits[0]
        self.assertEqual((trace["state"], trace["checks"], trace["narrowed"], trace["candidates"]), ("answerable", 2, True, 2))
        self.assertEqual((trace["chosen"], trace["fact_names"]), ([NAMES[R1]], ["계약자 수"]))
        text = json.dumps(trace, ensure_ascii=False)
        for hidden in (QUESTION, R1, "p-count", "2명이면"):
            self.assertNotIn(hidden, text)

    def test_charged_run_records_every_pre_call(self):
        for checks, answered in (([checked("answerable", R1)], 1), ([checked("missing_facts", R1, missing=["가"])], 0)):
            costs = _Costs()
            service = self.service(checks, costs=costs)
            costs.transport = self.transport
            self.ask(service)
            posted = [s for s in costs.sessions if s.posted]
            self.assertEqual(len(posted), 3 + answered)
            self.assertEqual(len({s.attempt_key for s in posted}), 3 + answered)

    def test_a_failed_check_is_tried_again_next_time(self):
        service = self.service([McpError("MCP_UNAVAILABLE"), checked("answerable", R1)])
        self.assertEqual(service._external_evidence(CTX, QUESTION).verdict.state, "failed")  # noqa: SLF001
        self.assertEqual(service._external_evidence(CTX, QUESTION).verdict.state, "answerable")  # noqa: SLF001

    def test_new_conversation_does_not_reuse_the_old_check(self):
        turns = []
        service = self.service(history=lambda context: tuple(turns))
        for _ in range(2):
            service._external_evidence(CTX, QUESTION)  # noqa: SLF001
        self.assertEqual(len(self.connectors.checks()), 1)
        turns.append(("앞 질문", "앞 답"))
        service._external_evidence(CTX, QUESTION)  # noqa: SLF001
        self.assertEqual(len(self.connectors.checks()), 2)

    def test_same_question_is_checked_once_for_authorization_and_answer(self):
        service = self.service()
        service._external_evidence(CTX, QUESTION)  # noqa: SLF001
        self.ask(service)
        self.assertEqual(len(self.connectors.checks()), 1)


if __name__ == "__main__":
    unittest.main()
