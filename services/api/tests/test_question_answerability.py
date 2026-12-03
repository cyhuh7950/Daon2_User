"""WO-N13 질문 답변 가능 여부 확인(answerability_check) 흐름·권한·예외 시험."""
from __future__ import annotations

import json
import unittest
from dataclasses import replace
from types import SimpleNamespace

from daon2_user_api.knowledge_connector_service import KIND_TOOLS, OPT_IN_TOOLS, SLOW_TOOL_TIMEOUTS, ConnectorError, default_tools, narrowed_default_tools
from daon2_user_api.mcp_client import McpError
from daon2_user_api.question_answerability import (
    FAILED_NOTICE, MISSING_PREFIX, NO_BASIS_NOTICE, NOT_JUDGED_NOTICE, Extraction, combine, message_words, parse_choice, parse_extraction, parse_quoted_facts, pending_questions, standalone_question,
)
from daon2_user_api.question_answering_service import QuestionAnsweringService
from daon2_user_api.question_external_evidence import ExternalEvidenceError, NotebookKnowledgeEvidence
from test_question_answering_service import FakeCredential, FakeIndex, FakeProviderSettings, FakeTransport
from test_question_external_evidence import CTX, external, _Costs, _PlanEgress, _Repository, _Scopes, daon2_target, local, selected

APPROVED = "EXPERT_APPROVED"
QUESTION = "계약자가 2명이면 계약자 의무를 함께 지나요?"
R1, R2 = "11111111-1111-1111-1111-111111111111", "22222222-2222-2222-2222-222222222222"
NAMES = {R1: "계약자 2명 이상 시 의무 연대 부담", R2: "계약자 변경 절차"}
FACT = {"id": "F1", "value": 2, "quote": "계약자가 2명"}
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
    return [{"ruleset_id": R1, "revision": 1, "name": NAMES[R1], "purpose": "함께 진다", "formal": formal(), "published": True, "provenance": APPROVED, **over}]


class Connectors:
    """도구별 응답 목록을 차례로 돌려준다(마지막 응답은 되풀이)."""

    def __init__(self, checks, **over):
        self.calls = []
        self.responses = {
            "ontology_search_concepts": [{"concepts": [
                {"concept_id": "p-count", "label": "계약자 수", "node_type": "PROPERTY", "snapshot_id": "s", "provenance": APPROVED},
                {"concept_id": "c1", "label": "계약자", "node_type": "CLASS", "snapshot_id": "s", "provenance": APPROVED}], "provenance": APPROVED}],
            "ontology_traverse": [{"nodes": [{"concept_id": "p-change", "label": "계약자 변경 여부", "node_type": "PROPERTY"}], "edges": [], "provenance": APPROVED}],
            "ruleset_get": [{"ruleset_id": R1, "revision": 1, "name": NAMES[R1], "purpose": "함께 진다", "formal": formal(), "published": True, "provenance": APPROVED}],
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
    def __init__(self, facts=(FACT,), choice=None):
        self.facts, self.choice, self.prompts = list(facts), choice, []

    def __call__(self, system, user):
        self.prompts.append((system, user))
        if "fact extractor" in system:
            return json.dumps({"facts": self.facts}, ensure_ascii=False)
        return self.choice if self.choice is None or isinstance(self.choice, str) else json.dumps(self.choice)


class Rereading(Llm):
    """처음에는 사실을 못 읽고, 규칙 조건을 보고 다시 물으면 읽는다."""

    def __init__(self, second, choice=None):
        super().__init__(facts=[], choice=choice)
        self.second, self.reads = list(second), 0

    def __call__(self, system, user):
        if "fact extractor" in system:
            self.reads += 1
            self.facts = [] if self.reads % 2 else self.second
        return super().__call__(system, user)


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

    def test_search_words_must_be_in_the_question(self):
        found = parse_extraction('{"kind":"rule","terms":["계약자"],"search":["의무","보험료","함께"]}', QUESTION)
        self.assertEqual((found.terms, found.search), (("계약자",), ("의무", "함께")))
        self.assertEqual(parse_extraction('{"kind":"rule","terms":["계약자"],"search":7}', QUESTION).search, ())

    def test_fact_needs_a_verbatim_quote(self):
        props = [("p", "계약자 수")]
        self.assertEqual(parse_quoted_facts(json.dumps({"facts": [FACT]}), props, QUESTION), {"p": 2})
        self.assertEqual(parse_quoted_facts(json.dumps({"facts": [{**FACT, "quote": "계약자가 두 명"}]}), props, QUESTION), {})
        self.assertEqual(parse_quoted_facts(json.dumps({"facts": [{"id": "F1", "value": 2}]}), props, QUESTION), {})

    def test_number_must_be_inside_the_quote(self):
        for value in (3, 22, 0.2):
            self.assertEqual(parse_quoted_facts(json.dumps({"facts": [{**FACT, "value": value}]}), [("p", "계약자 수")], QUESTION), {})

    def test_number_must_be_in_the_same_unit(self):
        def read(label, value, text):
            return parse_quoted_facts(json.dumps({"facts": [{"id": "F1", "value": value, "quote": text}]}, ensure_ascii=False), [("k", label)], text)
        self.assertEqual(read("경과일수", 3, "3개월 지났어요"), {})
        self.assertEqual(read("경과일수", 90, "3개월 지났어요"), {})
        self.assertEqual(read("사용일수", 200, "200일을 썼어요"), {"k": 200})
        self.assertEqual(read("계약자 수", 2, "두 명이에요"), {"k": 2})

    def test_the_asked_part_and_outcomes_are_not_facts(self):
        def read(label, quote, text):
            return parse_quoted_facts(json.dumps({"facts": [{"id": "F1", "value": True, "quote": quote}]}, ensure_ascii=False), [("k", label)], text)
        asked = "회의실을 어기고 쓰면 어떤 불이익이 있나요?"
        self.assertEqual(read("회의실 위반 여부", asked, asked), {})
        self.assertEqual(read("회의실 위반 여부", "어떤 불이익이 있나요", asked), {})
        self.assertEqual(read("회의실 이용 제한 가능성", "회의실을 어기고 쓰면", asked), {})
        self.assertEqual(read("회의실 위반 여부", "회의실을 어기고 쓰면", asked), {"k": True})
        self.assertEqual(read("예약 완료 여부", "예약했어요", "예약했어요. 바꿀 수 있나요?"), {"k": True})

    def test_false_needs_a_negation_about_that_condition(self):
        def read(label, quote):
            text = quote + " 되나요?"
            return parse_quoted_facts(json.dumps({"facts": [{"id": "F1", "value": False, "quote": quote}]}, ensure_ascii=False), [("k", label)], text)
        self.assertEqual(read("도서 연체 여부", "책 세 권을 빌렸는데"), {})
        self.assertEqual(read("도서 연체 여부", "신고는 안 했으면"), {})
        self.assertEqual(read("분실 신고 여부", "신고는 안 했으면"), {"k": False})
        self.assertEqual(read("예약자 존재 여부", "예약한 사람이 없으면"), {"k": False})

    def test_text_value_must_be_inside_the_quote(self):
        question, props = "1종 계약을 해지하면 환급금이 있나요?", [("p", "계약 종류")]
        self.assertEqual(parse_quoted_facts(json.dumps({"facts": [{"id": "F1", "value": "1종", "quote": "1종 계약"}]}), props, question), {"p": "1종"})
        self.assertEqual(parse_quoted_facts(json.dumps({"facts": [{"id": "F1", "value": "2종", "quote": "1종 계약"}]}), props, question), {})

    def test_text_for_a_yes_no_condition_is_read_only_when_the_quote_names_it(self):
        def read(label, value, quote, text=None):
            return parse_quoted_facts(json.dumps({"facts": [{"id": "F1", "value": value, "quote": quote}]}, ensure_ascii=False), [("k", label)], text or quote + " 쉴 수 있나요?")
        label = "출근율 합산 80% 이상 여부"
        for value in ("true", "예", "80% 이상", 80):
            self.assertEqual(read(label, value, "출근율 합계가 80% 이상이면"), {"k": True}, value)
        self.assertEqual(read(label, "true", "출근율 합계가 70% 이상이면"), {})
        self.assertNotEqual(read(label, 80, "출근율 합계가 80% 미만이면"), {"k": True})
        self.assertEqual(read(label, "true", "출근율 합계가 80% 이상이 아니면"), {})
        self.assertEqual(read(label, "true", "어제 늦었는데"), {})
        self.assertEqual(read("분실 신고 여부", "false", "분실 신고는 안 했으면"), {"k": False})
        self.assertEqual(read("분실 신고 여부", "아니오", "책을 빌렸는데"), {})
        self.assertEqual(read("신고 방법", "true", "신고하면"), {})

    def test_contradicting_facts_are_dropped(self):
        both = [FACT, {"id": "F1", "value": True, "quote": "계약자가 2명"}]
        self.assertEqual(parse_quoted_facts(json.dumps({"facts": both}), [("p", "계약자 수")], QUESTION), {})

    def test_choice_must_be_sure_and_known(self):
        self.assertEqual(parse_choice('{"sure":true,"rules":["R1"]}', 2), (0,))
        for raw in ('{"sure":false,"rules":["R1"]}', '{"rules":["R1"]}', '{"sure":true,"rules":[]}', '{"sure":true,"rules":["R9"]}',
                    '{"sure":true,"rules":["R1","R2"]}', "모름", None):
            self.assertIsNone(parse_choice(raw, 2), raw)

    def test_pending_questions_only_after_our_own_request_for_facts(self):
        notice = MISSING_PREFIX + "\n- 계약자 수"
        self.assertEqual(pending_questions((("Q0", "답"), ("Q1", notice), ("Q2", notice))), ("Q1", "Q2"))
        self.assertEqual(pending_questions((("Q1", notice), ("Q2", "다른 답"))), ())


    def test_whole_question_quote_keeps_only_the_stated_condition(self):
        def read(label, text, value=True, dropped=None):
            return parse_quoted_facts(json.dumps({"facts": [{"id": "F1", "value": value, "quote": text}]}, ensure_ascii=False), [("k", label)], text, dropped)
        self.assertEqual(read("근속기간 3년 이상 여부", "근속기간이 3년 이상이면 휴가는 어떻게 정하나요?"), {"k": True})
        self.assertEqual(read("휴가 승인 여부", "휴가를 승인받지 않았으면 쉴 수 있나요?", False), {"k": False})
        self.assertEqual(read("휴가 결정 여부", "근속기간이 3년 이상이면 휴가는 어떻게 결정하나요?"), {})
        self.assertEqual(read("휴가 승인 여부", "휴가를 승인받지 않았으면 쉴 수 있나요?", True), {})
        self.assertEqual(read("서면 동의 여부", "서면 동의가 필요한가요?"), {})
        self.assertEqual(read("화면 크기 여부", "화면 크기가 중요한가요?"), {})

    def test_dropped_facts_leave_a_reason_without_values(self):
        dropped = []
        rows = [{"id": "F1", "value": 9, "quote": "계약자가 2명"}, {"id": "F1", "value": 2, "quote": "없는 말"}, {"id": "F2", "value": True, "quote": QUESTION}]
        parse_quoted_facts(json.dumps({"facts": rows}, ensure_ascii=False), [("k", "계약자 수"), ("m", "연대 부담 여부")], QUESTION, dropped)
        self.assertEqual(dropped, ["계약자 수: value_not_in_quote", "계약자 수: quote_not_in_message", "연대 부담 여부: asked_or_outcome"])

    def test_words_of_the_message_are_split_without_particles(self):
        self.assertEqual(message_words("부서를 옮겼으면 총무팀에 알려야 하나요?"), ("부서", "총무팀"))
        self.assertEqual(message_words("출입번호 B7은 창고 이용 원칙이 적용되나요?"), ("출입번호", "B7", "창고", "이용", "원칙"))
        self.assertEqual(message_words("합의와 동의는 회의에서 정하나요? 수도 회의"), ("합의", "동의", "회의", "수도"))


class FlowTests(unittest.TestCase):
    def test_first_call_has_facts_and_no_ruleset_ids(self):
        c = Connectors([checked("answerable", R1)])
        verdict = run(c, Llm())
        self.assertEqual(verdict.state, "answerable")
        self.assertEqual(len(c.checks()), 1)
        self.assertNotIn("ruleset_ids", c.checks()[0])
        self.assertEqual((c.checks()[0]["terms"], c.checks()[0]["facts"]), (["계약자", "계약자 수"], [{"key": "p-count", "value": 2}]))

    def test_broad_term_narrows_once_with_same_terms_and_facts(self):
        c = Connectors([checked("missing_facts", R1, R2, missing=["새 계약자 동의 여부"]), checked("answerable", R1)])
        verdict = run(c, Llm(choice=PICK_R1))
        first, second = c.checks()
        self.assertEqual(second["ruleset_ids"], [R1])
        self.assertEqual((first["terms"], first["facts"]), (second["terms"], second["facts"]))
        self.assertEqual((verdict.state, verdict.missing, verdict.unjudged), ("answerable", (), 1))

    def test_answerable_or_single_candidate_does_not_recall(self):
        for response in (checked("answerable", R1, R2), checked("missing_facts", R1, missing=["계약자 수"])):
            c, llm = Connectors([response]), Llm(choice=PICK_R1)
            run(c, llm)
            self.assertEqual((len(c.checks()), len(llm.prompts)), (1, 1))

    def test_unsure_choice_keeps_the_first_missing_facts(self):
        for choice in ({"sure": False, "rules": []}, None, "모름"):
            c = Connectors([checked("missing_facts", R1, R2, missing=["계약자 수", "동의 여부"])])
            verdict = run(c, Llm(choice=choice))
            self.assertEqual((verdict.state, verdict.missing, len(c.checks())), ("missing_facts", ("계약자 수", "동의 여부"), 1))

    def test_no_candidate_about_the_question_lowers_to_no_basis(self):
        wide = {**checked("missing_facts", R1, R2, missing=["가"]), "unresolved_terms": [{"term": "주차 요금"}]}

        class Related(Llm):
            def __init__(self, related, facts=()):
                super().__init__(facts=facts, choice={"sure": False, "rules": []})
                self.related = related

            def __call__(self, system, user):
                return self.related if "criterion selector" in system else super().__call__(system, user)

        for none in ('{"related":[]}', "[]"):
            c = Connectors([wide])
            verdict = run(c, Related(none))
            self.assertEqual((verdict.state, verdict.trace["candidates_unrelated"], len(c.checks())), ("no_approved_basis", True, 1))
        # 사실을 말했거나, 모든 말을 찾았거나, 관련 규칙이 있거나, 답을 읽을 수 없으면 낮추지 않는다.
        self.assertEqual(run(Connectors([wide]), Related("[]", [FACT])).state, "missing_facts")
        self.assertEqual(run(Connectors([checked("missing_facts", R1, R2, missing=["가"])]), Related("[]")).state, "missing_facts")
        for other in ('{"related":["C1"]}', "모름", "{}", None):
            self.assertEqual(run(Connectors([wide]), Related(other)).state, "missing_facts")

    def test_choice_never_sees_state_or_missing_facts(self):
        llm = Llm(choice=PICK_R1)
        run(Connectors([checked("missing_facts", R1, R2, missing=["비밀 사실 이름"]), checked("answerable", R1)]), llm)
        prompt = "".join(llm.prompts[-1])
        self.assertIn(NAMES[R2], prompt)
        for hidden in ("비밀 사실 이름", "missing_facts", "needs_review", R1):
            self.assertNotIn(hidden, prompt)

    def test_no_basis_asks_nothing_and_does_not_recall(self):
        c = Connectors([checked("no_approved_basis")])
        verdict = run(c, Llm(choice=PICK_R1))
        self.assertEqual((verdict.state, verdict.missing, len(c.checks())), ("no_approved_basis", (), 1))
        self.assertEqual(verdict.notice(), NO_BASIS_NOTICE)

    def test_second_result_is_used_as_is(self):
        c = Connectors([checked("missing_facts", R1, R2, missing=["가", "나"]), checked("missing_facts", R1, missing=["가"])])
        verdict = run(c, Llm(choice=PICK_R1))
        self.assertEqual((verdict.state, verdict.missing, len(c.checks())), ("missing_facts", ("가",), 2))
        self.assertIn("- 가", verdict.notice())
        self.assertIn("다른 규칙 1개", verdict.notice())

    def test_changed_version_restarts_once_from_the_first_call(self):
        wide = checked("missing_facts", R1, R2, missing=["가"])
        c = Connectors([wide, McpError("NOT_FOUND"), wide, checked("answerable", R1)])
        self.assertEqual(run(c, Llm(choice=PICK_R1)).state, "answerable")
        self.assertEqual([("ruleset_ids" in a) for a in c.checks()], [False, True, False, True])
        c = Connectors([wide, checked("answerable", R1, version=7), wide, checked("answerable", R1, version=7)])
        self.assertEqual((run(c, Llm(choice=PICK_R1)).state, len(c.checks())), ("failed", 4))

    def test_second_call_for_other_rules_is_not_accepted(self):
        wide = checked("missing_facts", R1, R2, missing=["가"])
        c = Connectors([wide, checked("answerable", R2), wide, checked("answerable", R2)])
        self.assertEqual(run(c, Llm(choice=PICK_R1)).state, "failed")

    def test_failures_never_become_answerable(self):
        for bad in (McpError("MCP_UNAVAILABLE"), McpError("LIMIT_EXCEEDED"), McpError("MCP_FORBIDDEN"), McpError("MCP_TOOL_UNKNOWN"), McpError("MCP_RESPONSE_INVALID"),
                    McpError("MCP_TOOL_NOT_ALLOWED"), ConnectorError("CONNECTOR_EGRESS_DENIED", 403),
                    {"__error__": True}, {"state": "answerable"}, {**checked("answerable", R1), "provenance": "DRAFT"},
                    {**checked("answerable", R1), "state": "maybe"}, checked("answerable"), checked("answerable", R1, result="needs_review"),
                    checked("missing_facts")):
            verdict = run(Connectors([bad]), Llm())
            self.assertEqual((verdict.state, verdict.evidence), ("failed", ()), bad)
            self.assertTrue(verdict.notice().startswith(FAILED_NOTICE))

    def test_unpublished_package_has_no_approved_basis(self):
        for code in ("NOT_READY", "SCOPE_FORBIDDEN"):
            self.assertEqual(run(Connectors([McpError(code)]), Llm()).state, "no_approved_basis")

    def test_rejected_token_asks_to_check_the_connection(self):
        with self.assertRaises(ExternalEvidenceError) as caught:
            run(Connectors([McpError("MCP_UNAUTHENTICATED")]), Llm())
        self.assertEqual(caught.exception.code, "KNOWLEDGE_CONNECTOR_NOT_CONFIGURED")

    def test_lookup_failure_is_a_failure(self):
        c = Connectors([checked("answerable", R1)], ontology_search_concepts=[McpError("MCP_UNAVAILABLE")])
        self.assertEqual((run(c, Llm()).state, c.checks()), ("failed", []))

    def test_no_terms_is_a_failure_without_any_call(self):
        c = Connectors([checked("answerable", R1)])
        self.assertEqual((run(c, Llm(), terms=()).state, c.calls), ("failed", []))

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
        self.assertIn("계약자 수 = 2", text)
        self.assertIn("함께 진다", text)
        self.assertNotIn("p-count", text)

    def test_rule_text_failure_does_not_change_the_verdict(self):
        c = Connectors([checked("answerable", R1)], ruleset_get=[McpError("NOT_FOUND")])
        verdict = run(c, Llm(facts=[]))
        self.assertEqual((verdict.state, len(verdict.evidence)), ("answerable", 1))

    def test_wrong_kind_of_value_is_dropped_and_checked_again(self):
        for body in (formal("boolean", True), formal("integer", "2"), formal("integer", 2, "CONTAINS")):
            c = Connectors([checked("answerable", R1, result="not_satisfied"), checked("missing_facts", R1, missing=["계약자 수"])], ruleset_get=rule_body(formal=body))
            verdict = run(c, Llm())
            self.assertEqual((verdict.state, verdict.missing), ("missing_facts", ("계약자 수",)), body)
            self.assertEqual([a["facts"] for a in c.checks()], [[{"key": "p-count", "value": 2}], []])
            self.assertEqual(verdict.trace["fact_names"], [])

    def test_text_not_written_in_the_rule_is_dropped(self):
        quote = {"id": "F1", "value": "2명", "quote": "계약자가 2명"}
        c = Connectors([checked("answerable", R1, result="not_satisfied"), checked("missing_facts", R1, missing=["계약자 수"])], ruleset_get=rule_body(formal=formal("string", "두 명")))
        self.assertEqual(run(c, Llm(facts=[quote])).state, "missing_facts")
        c = Connectors([checked("answerable", R1)], ruleset_get=rule_body(formal=formal("string", "2명")))
        self.assertEqual((run(c, Llm(facts=[quote])).state, len(c.checks())), ("answerable", 1))

    def test_value_kinds_that_cannot_be_read_never_become_an_answer(self):
        for body in ([McpError("NOT_FOUND")], rule_body(revision=2), rule_body(published=False), rule_body(formal=None)):
            c = Connectors([checked("answerable", R1)], ruleset_get=body)
            self.assertEqual((run(c, Llm()).state, len(c.checks())), ("failed", 1), body)

    def test_number_given_as_text_is_used_when_the_rule_wants_a_number(self):
        for value in ("2", "2명"):
            c = Connectors([checked("answerable", R1, result="not_satisfied"), checked("answerable", R1)])
            verdict = run(c, Llm(facts=[{"id": "F1", "value": value, "quote": "계약자가 2명"}]))
            self.assertEqual((verdict.state, c.checks()[-1]["facts"]), ("answerable", [{"key": "p-count", "value": 2}]), value)

    def test_text_number_with_another_unit_is_never_used(self):
        props = [{"concept_id": "p-days", "label": "경과일수", "node_type": "PROPERTY", "provenance": APPROVED}]
        for value in ("3", "3개월"):
            c = Connectors([checked("answerable", R1, result="not_satisfied"), checked("missing_facts", R1, missing=["경과일수"])],
                           ontology_search_concepts=[{"concepts": props}], ruleset_get=rule_body(formal=formal(subject="p-days")))
            run(c, Llm(facts=[{"id": "F1", "value": value, "quote": "3개월 지났"}]), question="3개월 지났으면 되나요?", terms=("지났",))
            self.assertNotIn(3, [f["value"] for a in c.checks() for f in a["facts"]])

    def missed(self, *keys, ids=(R1,)):
        response = checked("missing_facts", *ids)
        response["missing_facts"] = [{"key": key, "name": name, "required_by": []} for key, name in keys]
        return response

    def test_missed_fact_is_read_again_from_the_rule_and_checked_once_more(self):
        c = Connectors([self.missed(("p-count", "계약자 수")), checked("answerable", R1)])
        llm = Rereading(second=[FACT])
        self.assertEqual(run(c, llm).state, "answerable")
        first, second = c.checks()
        self.assertEqual((first["facts"], second["facts"]), ([], [{"key": "p-count", "value": 2}]))
        self.assertNotIn("ruleset_ids", second)
        self.assertEqual(first["terms"], second["terms"])
        self.assertIn("계약자 수 (숫자)", llm.prompts[-1][1])

    def test_rereading_and_narrowing_share_the_second_call(self):
        c = Connectors([self.missed(("p-count", "계약자 수"), ids=(R1, R2)), checked("answerable", R1)])
        verdict = run(c, Rereading(second=[FACT], choice=PICK_R1))
        self.assertEqual((verdict.state, verdict.unjudged, len(c.checks())), ("answerable", 1, 2))
        self.assertEqual((c.checks()[1]["ruleset_ids"], c.checks()[1]["facts"]), ([R1], [{"key": "p-count", "value": 2}]))

    def test_rereading_never_calls_more_than_twice_and_needs_a_quote(self):
        wide = self.missed(("p-count", "계약자 수"))
        c = Connectors([wide])
        self.assertEqual((run(c, Rereading(second=[{**FACT, "quote": "셋"}])).state, len(c.checks())), ("missing_facts", 1))
        c = Connectors([wide])
        self.assertEqual((run(c, Rereading(second=[FACT])).state, len(c.checks())), ("missing_facts", 2))

    def test_rereading_rejects_a_value_the_rule_cannot_use(self):
        c = Connectors([self.missed(("p-count", "계약자 수"))], ruleset_get=rule_body(formal=formal("boolean", True)))
        self.assertEqual((run(c, Rereading(second=[FACT])).state, len(c.checks())), ("missing_facts", 1))

    def test_rereading_is_skipped_when_the_rule_cannot_be_read(self):
        c = Connectors([self.missed(("p-count", "계약자 수"))], ruleset_get=[McpError("NOT_FOUND")])
        self.assertEqual((run(c, Rereading(second=[FACT])).state, len(c.checks())), ("missing_facts", 1))

    def test_rereading_restarts_when_the_version_changed(self):
        wide = self.missed(("p-count", "계약자 수"))
        c = Connectors([wide, checked("answerable", R1, version=7), wide, checked("answerable", R1, version=7)])
        self.assertNotEqual(run(c, Rereading(second=[FACT])).state, "answerable")
        self.assertEqual([a["facts"] for a in c.checks()][:2], [[], [{"key": "p-count", "value": 2}]])
        self.assertEqual(len(c.checks()), 3)

    def test_allowed_text_values_are_shown_but_numbers_are_not(self):
        text = formal("string", ["1종", "2종"], "IN")
        c = Connectors([self.missed(("p-count", "계약 종류")), checked("answerable", R1)], ruleset_get=rule_body(formal=text))
        llm = Rereading(second=[{"id": "F1", "value": "1종", "quote": "1종 계약"}])
        self.assertEqual(run(c, llm, question="1종 계약이면 되나요?", terms=("계약",)).state, "answerable")
        self.assertIn("계약 종류 (글자: 1종, 2종)", llm.prompts[-1][1])

    def test_name_of_a_stated_fact_is_added_to_the_terms(self):
        c = Connectors([checked("answerable", R1)])
        run(c, Llm())
        self.assertEqual(c.checks()[0]["terms"], ["계약자", "계약자 수"])

    def test_search_words_find_properties_but_are_not_terms(self):
        c = Connectors([checked("answerable", R1)])
        finder = NotebookKnowledgeEvidence(_Scopes([]), c)
        finder.answerability(daon2_target("약관"), Extraction(True, ("계약자",), False, ("의무", "계약자")), QUESTION, Llm(facts=[]))
        self.assertEqual([a["query"] for t, a in c.calls if t == "ontology_search_concepts"], ["계약자", "의무", "함께"])
        self.assertEqual(c.checks()[0]["terms"], ["계약자"])

    def test_words_the_model_missed_are_looked_up_but_are_not_terms(self):
        c = Connectors([checked("answerable", R1)])
        verdict = run(c, Llm(facts=[]), terms=("의무",))
        self.assertEqual([a["query"] for t, a in c.calls if t == "ontology_search_concepts"], ["의무", "계약자", "함께"])
        self.assertEqual(c.checks()[0]["terms"], ["의무"])
        self.assertEqual(verdict.trace["terms"], ["의무"])

    def test_condition_name_stays_in_the_terms_when_its_value_is_dropped(self):
        fact = {"id": "F1", "value": "2명", "quote": "계약자가 2명"}
        c = Connectors([checked("answerable", R1, result="not_satisfied"), self.missed(("p-count", "계약자 수")), checked("answerable", R1)],
                       ruleset_get=rule_body(formal=formal("boolean", True)))
        run(c, Llm(facts=[fact]), terms=("의무",))
        self.assertEqual([a["terms"] for a in c.checks()][:2], [["의무", "계약자 수"]] * 2)
        self.assertEqual(c.checks()[1]["facts"], [])

    def test_lookups_stay_within_the_limit(self):
        c = Connectors([checked("answerable", R1)])
        run(c, Llm(facts=[]), question=" ".join(f"낱말{n}" for n in range(30)) + " 계약자?")
        self.assertEqual(len([t for t in c.tools() if t == "ontology_search_concepts"]), 10)

    def criteria_only(self, *titles):
        return {**checked("answerable"), "basis": "criteria_only", "criteria": [{"criterion_id": f"c{n}", "revision": 1, "title": title} for n, title in enumerate(titles)]}

    def test_unrelated_criteria_alone_are_not_an_answer(self):
        for choice in ({"related": []}, {"related": ["C9"]}, "모름", None):
            verdict = run(Connectors([self.criteria_only("회사 설립", "회사 폐업")]), Llm(choice=choice))
            self.assertEqual((verdict.state, verdict.evidence, verdict.trace["criteria_related"]), ("no_approved_basis", (), 0), choice)

    def test_related_criteria_alone_are_an_answer_and_only_they_are_used(self):
        llm = Llm(choice={"related": ["C2"]})
        c = Connectors([self.criteria_only("회사 설립", "계약자 의무 기준")])
        verdict = run(c, llm)
        self.assertEqual((verdict.state, [e.document_name for e in verdict.evidence], len(c.checks())), ("answerable", ["규칙 판정 · 계약자 의무 기준"], 1))
        self.assertIn("criterion selector", llm.prompts[-1][0])

    def test_audit_keeps_reasons_for_dropped_facts(self):
        verdict = run(Connectors([checked("answerable", R1)]), Llm(facts=[{**FACT, "quote": "셋"}]))
        self.assertEqual(verdict.trace["dropped_facts"], ["계약자 수: quote_not_in_message"])

    def test_never_calls_ruleset_evaluate(self):
        c = Connectors([checked("answerable", R1)])
        run(c, Llm())
        self.assertNotIn("ruleset_evaluate", c.tools())

    def test_several_packages_use_the_most_cautious_result(self):
        c = Connectors([checked("answerable", R1), checked("missing_facts", R2, missing=["가"])])
        self.assertEqual(run(c, Llm(), target=daon2_target("A", "B")).state, "missing_facts")
        c = Connectors([checked("answerable", R1), checked("no_approved_basis")])
        self.assertEqual(run(c, Llm(), target=daon2_target("A", "B")).state, "answerable")
        c = Connectors([checked("answerable", R1)])
        self.assertEqual((run(c, Llm(), target=daon2_target("A", "B", "C", "D")).state, c.calls), ("failed", []))

    def test_combine_of_nothing_is_a_failure(self):
        self.assertEqual(combine(()).state, "failed")


class Transport(FakeTransport):
    """시스템 지시문으로 호출을 구분해 답한다."""

    def __init__(self, extraction, plan, choice):
        super().__init__()
        self.extraction, self.plan, self.choice, self.facts = extraction, plan, choice, {"facts": [FACT]}
        self.seen, self.finder, self.answer_payload = [], None, ""

    def post_json(self, **kwargs):
        self.calls += 1
        text = json.dumps(kwargs["payload"], ensure_ascii=False)
        for name, marker, value in (("extract", "term extractor", self.extraction), ("facts", "fact extractor", self.facts),
                                    ("choose", "rule selector", self.choice), ("plan", "retrieval planner", self.plan)):
            if marker in text:
                self.seen.append(name)
                body = value if isinstance(value, str) else json.dumps(value, ensure_ascii=False)
                return {"choices": [{"message": {"content": json.dumps({"answer": body}, ensure_ascii=False)}}]}
        self.seen.append("answer")
        self.answer_payload = text
        cited = getattr(self, "cited", None) or ([text[text.index("ext-"):][:36]] if "ext-" in text else [])
        return {"choices": [{"message": {"content": json.dumps({"answer": "함께 집니다.", "cited_chunk_ids": cited, "insufficient": False}, ensure_ascii=False)}}]}


class ServiceTests(unittest.TestCase):
    def service(self, checks=(), extraction=YES, *, allowed=True, answerability=True, history=None, costs=None, chunks=(), plan=None, choice=None):
        self.connectors = Connectors(list(checks) or [checked("answerable", R1)], search_document_evidence=[{"result": []}])
        finder = NotebookKnowledgeEvidence(_Scopes([]), self.connectors)
        finder.prepare = lambda context: replace(daon2_target("약관"), answerability=answerability)
        self.repository, self.egress, self.audits = _Repository(), _PlanEgress(allowed), []
        self.transport = Transport(extraction, plan or {"requests": [{"knowledge": "rag", "package": "P1", "query": "계약자"}]}, choice)
        service = QuestionAnsweringService(FakeProviderSettings(), self.repository, FakeIndex(chunks), FakeCredential(), self.transport, self.egress, run_cost_sessions=costs)
        service.set_external_evidence(finder.run, planner=finder, history=history, answerability_audit=lambda context, trace: self.audits.append(trace))
        return service

    def ask(self, service, question=QUESTION, source=None, version=None):
        return service.ask(CTX, source_id=source, source_version_id=version, question=question, run_id="run-a",
                           context_mode="raw_only" if source else "general_ungrounded")

    def test_answerable_question_is_answered_from_the_judgment(self):
        self.ask(self.service())
        self.assertEqual(self.transport.seen, ["extract", "facts", "answer"])
        self.assertIn("규칙 판정", self.transport.answer_payload)
        self.assertEqual(self.repository.persisted["result"].answer, "함께 집니다.")
        self.assertEqual(len(self.repository.persisted["external_citations"]), 1)

    def test_narrowed_answer_mentions_unjudged_rules(self):
        self.ask(self.service([checked("missing_facts", R1, R2, missing=["가"]), checked("answerable", R1)], choice=PICK_R1))
        self.assertEqual(self.transport.seen, ["extract", "facts", "choose", "answer"])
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
        service = self.service([checked("no_approved_basis")], plan=PLAN_JUDGMENT)
        calls = self.found_documents(service)
        self.transport.cited = [external().chunk.chunk_id]
        self.ask(service)
        self.assertEqual(self.transport.seen, ["extract", "facts", "plan", "answer"])
        self.assertTrue(self.repository.persisted["result"].answer.endswith(NOT_JUDGED_NOTICE))
        self.assertFalse(any("judgment" in item for item in calls[0][0]))
        self.assertNotIn("extract_facts", calls[0][1])
        self.assertEqual((self.audits[0]["state"], self.audits[0]["searched"]), ("no_approved_basis", 1))

    def test_no_rule_and_nothing_found_ends_without_the_answer_model(self):
        self.ask(self.service([checked("no_approved_basis")], chunks=(local(1),)), source="source-cp3", version="source-version-cp3")
        self.assertEqual(self.repository.persisted["result"].answer, NO_BASIS_NOTICE)
        self.assertNotIn("answer", self.transport.seen)
        self.assertNotIn("ruleset_evaluate", self.connectors.tools())

    def test_missing_facts_never_search_documents(self):
        service = self.service([checked("missing_facts", R1, missing=["가"])])
        calls = self.found_documents(service)
        self.ask(service)
        self.assertEqual(calls, [])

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
        self.ask(self.service([checked("no_approved_basis")], extraction={**NO, "terms": ["계약자"]}, plan=PLAN_JUDGMENT))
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
        self.transport.facts = {"facts": [{"id": "F1", "value": 2, "quote": "2명이에요"}]}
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
        self.assertEqual(len(self.egress.plan_checks), 2)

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
            self.assertEqual(len(posted), 2 + answered)
            self.assertEqual(len({s.attempt_key for s in posted}), 2 + answered)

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
