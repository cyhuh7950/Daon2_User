"""노트북에서 선택한 MCP를 질문 근거로 쓴다(WO-N14)."""
from __future__ import annotations

import json
import unittest
from types import SimpleNamespace

from daon2_user_api.mcp_client import McpToolResult
from daon2_user_api.mcp_connections import McpConnectionError
from daon2_user_api.question_answering_postgres import external_origin
from daon2_user_api.question_answering_service import QuestionAnsweringService
from daon2_user_api.question_external_evidence import APPROVED_MARK, MCP_MARK, MCP_ORIGIN, PRIORITY_RULE, merge_evidence
from daon2_user_api.question_mcp import MAX_CALLS, MAX_FAILURES, MAX_TOOLS_SHOWN, QuestionMcp, build_prompt, fallback_calls, parse_calls, pick_passages
from daon2_user_api.question_tools import QuestionToolState
from test_question_answering_service import FakeCredential, FakeIndex, FakeProviderSettings
from test_question_external_evidence import CTX, _PlanEgress, _Repository, external, local

A, B = "mcp-" + "a" * 32, "mcp-" + "b" * 32
QUERY = {"type": "object", "properties": {"query": {"type": "string", "description": "찾을 말"}}, "required": ["query"]}
SEARCH = {"connection_id": A, "connection_name": "사내 위키", "name": "search_docs", "description": "위키 문서를 찾는다", "input_schema": QUERY}
READ = {"connection_id": A, "connection_name": "사내 위키", "name": "get_doc", "description": "문서를 읽는다",
        "input_schema": {"type": "object", "properties": {"id": {"type": "string"}}, "required": ["id"]}}
OTHER = {**SEARCH, "connection_id": B, "connection_name": "법령"}


def plan(*calls):
    return json.dumps({"calls": [{"tool": tool, "arguments": arguments} for tool, arguments in calls]}, ensure_ascii=False)


class Connections:
    def __init__(self, tools=(SEARCH, READ), results=None):
        self.tools, self.results, self.calls, self.asked = list(tools), results or {}, [], []

    def usable_tools(self, ctx, ids):
        self.asked.append((ctx.tenant_id, ctx.actor_id, tuple(sorted(ids))))
        return [t for t in self.tools if t["connection_id"] in set(ids)]

    def call(self, ctx, connection_id, tool, arguments):
        self.calls.append((connection_id, tool, dict(arguments)))
        result = self.results.get(tool, "휴가 신청은 3일 전에 합니다.")
        if isinstance(result, Exception):
            raise result
        return McpToolResult({}, False, "2025-11-25", result)


class PlanTests(unittest.TestCase):
    def test_a_plan_missing_its_last_bracket_is_still_used(self):
        whole = plan(("T1", {"query": "휴가 {연차}"}))
        for raw in (whole[:-1], whole[:-2], whole[:-1] + "\n"):
            self.assertEqual(parse_calls(raw, [SEARCH, READ], 3), ((SEARCH, {"query": "휴가 {연차}"}),), raw)
        self.assertIsNone(parse_calls('{"calls":[{"tool":"T1","arguments":{"query":"휴', [SEARCH, READ], 3))

    def test_a_tool_may_be_called_by_its_own_name(self):
        self.assertEqual(parse_calls(plan(("get_doc", {"id": "7"})), [SEARCH, READ], 3), ((READ, {"id": "7"}),))
        self.assertEqual(parse_calls(plan(("search_docs", {"query": "x"})), [SEARCH, OTHER], 3), ())

    def test_prompt_shows_names_not_ids(self):
        text = build_prompt("휴가는?", [("앞 질문", "앞 답")], [SEARCH, READ], [])
        for part in ("T1", "사내 위키", "search_docs", "위키 문서를 찾는다", "query", "앞 질문", "휴가는?"):
            self.assertIn(part, text)
        self.assertNotIn(A, text)

    def test_only_listed_tools_with_required_inputs_are_called(self):
        raw = plan(("T1", {"query": "휴가"}), ("T9", {"query": "x"}), ("T2", {}), ("T1", "bad"), ("T1", {"query": "휴가"}))
        self.assertEqual(parse_calls(raw, [SEARCH, READ], 3), ((SEARCH, {"query": "휴가"}),))
        self.assertEqual(parse_calls('{"calls":[]}', [SEARCH], 3), ())
        self.assertIsNone(parse_calls("모르겠습니다", [SEARCH], 3))
        self.assertIsNone(parse_calls(None, [SEARCH], 3))

    def test_fallback_searches_once_per_connection(self):
        self.assertEqual(fallback_calls([READ, SEARCH, OTHER], "휴가 규정"), ((SEARCH, {"query": "휴가 규정"}), (OTHER, {"query": "휴가 규정"})))

    def test_long_results_keep_the_parts_about_the_question(self):
        text = "\n\n".join([f"{n}번 문단 " + "가나다라 " * 250 for n in range(20)] + ["연차 휴가는 15일입니다."])
        parts = pick_passages(text, "연차 휴가는 며칠인가요?")
        self.assertLessEqual(len(parts), 3)
        self.assertTrue(any("연차 휴가는 15일" in part for part in parts))
        self.assertEqual(pick_passages("짧은 글", "질문"), ("짧은 글",))
        self.assertEqual(pick_passages("  ", "질문"), ())


class GatherTests(unittest.TestCase):
    def gather(self, connections, answers, question="휴가는 며칠 전에 신청하나요?", ids=(A,)):
        self.prompts, replies = [], iter(answers)
        self.audits = []

        def ask(system, text):
            self.prompts.append(text)
            return next(replies, '{"calls":[]}')

        return QuestionMcp(connections, audit=lambda ctx, record: self.audits.append(record)).gather(CTX, question, ids, (), ask)

    def test_result_of_one_call_can_lead_to_the_next(self):
        connections = Connections(results={"search_docs": '[{"id":"D-7","title":"휴가 규정"}]', "get_doc": "휴가는 3일 전에 신청한다."})
        found, failed = self.gather(connections, [plan(("T1", {"query": "휴가"})), plan(("T2", {"id": "D-7"}))])
        self.assertEqual([c[1] for c in connections.calls], ["search_docs", "get_doc"])
        self.assertIn("D-7", self.prompts[1])
        self.assertEqual(failed, ())
        item = found[0]  # 나중에 읽은 본문이 목록보다 앞이다
        self.assertEqual((item.origin, item.project_name, item.document_name, item.text), (MCP_ORIGIN, "사내 위키", "사내 위키 · get_doc", "휴가는 3일 전에 신청한다."))
        self.assertTrue(item.chunk.chunk_id.startswith("ext-"))
        self.assertEqual(external_origin(item.work_package_id), MCP_ORIGIN)
        self.assertEqual(len({i.chunk.chunk_id for i in found}), len(found))

    def test_never_more_than_three_calls(self):
        connections = Connections()
        self.gather(connections, [plan(*[("T1", {"query": f"말{n}"}) for n in range(9)])] * 5)
        self.assertEqual(len(connections.calls), MAX_CALLS)

    def test_a_failed_mcp_is_named_and_others_still_answer(self):
        broken = {**SEARCH, "connection_id": B, "connection_name": "고장난 곳", "name": "broken"}
        connections = Connections([SEARCH, broken], {"broken": McpConnectionError("MCP_UNREACHABLE", 502)})
        found, failed = self.gather(connections, [plan(("T2", {"query": "휴가"}), ("T1", {"query": "휴가"}))], ids=(A, B))
        self.assertEqual(([i.project_name for i in found], failed), (["사내 위키"], ("고장난 곳",)))
        self.assertEqual([(r["tool"], r["reason_code"]) for r in self.audits], [("broken", "MCP_UNREACHABLE"), ("search_docs", None)])
        self.assertNotIn("휴가", json.dumps(self.audits, ensure_ascii=False))

    def test_an_mcp_that_answered_after_a_failed_try_is_not_named(self):
        connections = Connections(results={"get_doc": McpConnectionError("MCP_TOOL_FAILED", 502)})
        found, failed = self.gather(connections, [plan(("T2", {"id": ""}), ("T1", {"query": "휴가"}))])
        self.assertEqual((len(found), failed), (1, ()))

    def test_long_text_keeps_the_part_that_is_about_the_question(self):
        """묻는 말(언제까지)이나 조사에 끌려가지 않고, 물은 낱말이 되풀이되는 조문을 고른다."""
        common = "개인정보처리자는 개인정보를 이 법에서 정한 대로 다룬다. " * 30
        parts = [f"제{n}조(일반) {common}" for n in range(1, 12)]
        for n in (2, 3, 4):
            parts[n] = f"제{n + 1}조(기한) 이 법에서 언제까지 해야 하는지는 따로 정한다. 유출 통지에 대비한다. " + common
        parts[8] = "제34조(개인정보 유출 등의 통지) " + "개인정보처리자는 유출을 알면 통지하고, 통지할 때 유출된 개인정보를 적는다. " * 25
        picked = pick_passages("\n\n".join(parts), "개인정보 보호법에서 개인정보 유출 통지는 언제까지 해야 해?")
        self.assertTrue(any("제34조(" in text for text in picked))

    def test_a_failed_try_does_not_use_up_a_call(self):
        """검색 결과를 받기 전에 빈 값으로 본문을 읽으려 한 호출 때문에 정작 읽을 차례가 없어지지 않는다."""
        class Reads(Connections):
            def call(self, ctx, connection_id, tool, arguments):
                result = super().call(ctx, connection_id, tool, arguments)
                if arguments.get("id") == "":
                    raise McpConnectionError("MCP_TOOL_FAILED", 502)
                return result
        connections = Reads()
        self.gather(connections, [plan(("T1", {"query": "휴가"}), ("T2", {"id": ""})), plan(("T2", {"id": "1"})), plan(("T2", {"id": "2"})), plan(("T2", {"id": "3"}))])
        self.assertEqual([a.get("id") for _c, _t, a in connections.calls], [None, "", "1", "2"])

    def test_an_mcp_that_always_fails_is_not_called_forever(self):
        connections = Connections(results={"search_docs": McpConnectionError("MCP_UNREACHABLE", 502)})
        self.gather(connections, [plan(("T1", {"query": f"말{n}"})) for n in range(20)])
        self.assertEqual(len(connections.calls), MAX_FAILURES)

    def test_unreadable_plan_searches_with_the_question(self):
        connections = Connections()
        self.gather(connections, ["모름"])
        self.assertEqual(connections.calls, [(A, "search_docs", {"query": "휴가는 며칠 전에 신청하나요?"})])

    def test_broken_characters_do_not_stop_the_question(self):
        found, failed = self.gather(Connections(results={"search_docs": "휴가 \ud83d 는 3일 전\x00에 신청"}), [plan(("T1", {"query": "휴가"}))])
        self.assertEqual((len(found), failed), (1, ()))
        found[0].text.encode("utf-8")
        self.assertNotIn("\x00", found[0].text)

    def test_every_chosen_mcp_is_offered_even_when_one_has_many_tools(self):
        many = [{**SEARCH, "name": f"tool_{n}"} for n in range(60)]
        self.gather(Connections([*many, OTHER]), ['{"calls":[]}'], ids=(A, B))
        self.assertIn("법령 / search_docs", self.prompts[0])
        self.assertEqual(self.prompts[0].count("\n- T"), MAX_TOOLS_SHOWN)

    def test_every_mcp_that_answered_keeps_evidence(self):
        third = {**SEARCH, "connection_id": "mcp-" + "c" * 32, "connection_name": "셋째", "name": "third"}
        second = {**OTHER, "name": "second"}
        long = {name: "\n\n".join(f"{name} {n} 휴가 " + "가나다라 " * 300 for n in range(3)) for name in ("search_docs", "second", "third")}
        found, _failed = self.gather(Connections([SEARCH, second, third], long), [plan(*[(f"T{n}", {"query": "휴가"}) for n in (1, 2, 3)])], ids=(A, B, third["connection_id"]))
        self.assertEqual(len({i.project_name for i in found}), 3)
        merged = merge_evidence((), (external(), *found))
        for name in ("search_docs", "second", "third"):
            self.assertTrue(any(f"{name} " in chunk.text for chunk in merged), name)


class _Transport:
    """도구 계획은 plans에서 차례로, 마지막 답은 근거 첫 조각을 인용해 돌려준다."""

    def __init__(self, plans, cited):
        self.plans, self.cited, self.payloads = list(plans), cited, []

    def post_json(self, **kwargs):
        text = json.dumps(kwargs["payload"], ensure_ascii=False)
        self.payloads.append(text)
        if "[사용할 수 있는 MCP 도구]" in text:
            answer = {"answer": self.plans.pop(0) if self.plans else '{"calls":[]}'}
        else:
            cited = self.cited(text) if callable(self.cited) else self.cited
            answer = {"answer": "3일 전에 신청합니다.", "cited_chunk_ids": cited, "insufficient": False}
        if "ext-" not in text and "cited_chunk_ids" in answer:
            answer = {"answer": "안녕하세요."}
        return {"choices": [{"message": {"content": json.dumps(answer, ensure_ascii=False)}}]}


def first_external(text):
    import re
    return re.findall(r"ext-[0-9a-f]{32}", text)[:1]


class ServiceTests(unittest.TestCase):
    QUESTION = "휴가는 며칠 전에 신청하나요?"

    def service(self, connections=None, *, plans=(), cited=first_external, approved=None, knowledge_on=True, ids=frozenset({A}), chunks=(), allowed=True):
        self.repository, self.transport = _Repository(), _Transport(plans or [plan(("T1", {"query": "휴가"}))], cited)
        self.connections = connections or Connections()
        service = QuestionAnsweringService(FakeProviderSettings(), self.repository, FakeIndex(chunks), FakeCredential(), self.transport, _PlanEgress(allowed))
        if approved is not None:
            service.set_external_evidence(lambda context, question: approved)
        service.set_mcp(QuestionMcp(self.connections))
        service.set_question_tools_reader(lambda *_args: QuestionToolState(knowledge_on, frozenset(), ("사내 위키",), ids))
        return service

    def ask(self, service, question=QUESTION, **source):
        return service.ask(CTX, source_id=source.get("source_id"), source_version_id=source.get("source_version_id"), question=question, run_id="run-a",
                           context_mode="raw_only" if source else "general_ungrounded")

    def test_mcp_answers_without_source_or_approved_knowledge(self):
        self.ask(self.service(knowledge_on=False))
        saved = self.repository.persisted
        self.assertEqual([(i.origin, i.project_name) for i in saved["external_citations"]], [(MCP_ORIGIN, "사내 위키")])
        self.assertEqual(saved["process"]["scope"], {"source_count": 0, "knowledge_packages": [], "tools": ["사내 위키"]})
        self.assertEqual([(i["origin"], i["title"], i["page"]) for i in saved["process"]["evidence"]["selected"]], [(MCP_ORIGIN, "사내 위키 · search_docs", None)])
        self.assertNotIn(PRIORITY_RULE, self.transport.payloads[-1])
        self.assertEqual(self.connections.asked[0], ("tenant-a", "actor-a", (A,)))

    def test_unselected_mcp_is_never_called(self):
        self.ask(self.service(ids=frozenset()))
        self.assertEqual((self.connections.calls, self.connections.asked, self.transport.payloads), ([], [], []))

    def test_greeting_and_proposal_request_do_not_call_mcp(self):
        service = self.service()
        self.ask(service, "안녕하세요")
        self.ask(service, "제안서 작성해줘")
        self.assertEqual(self.connections.calls, [])

    def test_authorization_and_answer_use_the_same_result(self):
        service = self.service()
        prepared = service.prepare_authorization(CTX, source_id=None, source_version_id=None, question=self.QUESTION, context_mode="general_ungrounded")
        self.assertIn("휴가 신청은 3일 전에".encode(), prepared.provider_payload)
        self.ask(service)
        self.assertEqual(len(self.connections.calls), 1)

    def test_approved_knowledge_stays_first_and_marked(self):
        self.ask(self.service(approved=(external(),)))
        answer = self.transport.payloads[-1]
        self.assertIn("외부 b1", answer)
        self.assertIn("휴가 신청은 3일 전에", answer)
        self.assertLess(answer.index("외부 b1"), answer.index("휴가 신청은 3일 전에"))

    def test_failed_mcp_is_told_in_the_answer(self):
        self.ask(self.service(Connections(results={"search_docs": McpConnectionError("MCP_UNREACHABLE", 502)})))
        answer = self.repository.persisted["result"].answer
        self.assertIn("사내 위키", answer)
        self.assertIn("MCP 연결", answer)

    def test_nothing_found_in_mcp_is_told_plainly(self):
        self.ask(self.service(Connections(results={"search_docs": " "})))
        self.assertIn("선택한 MCP", self.repository.persisted["result"].answer)


class MergeTests(unittest.TestCase):
    def test_marks(self):
        item = QuestionMcp(Connections()).gather(CTX, "휴가", (A,), (), lambda *_: plan(("T1", {"query": "휴가"})))[0][0]
        merged = merge_evidence((local(1),), (external(), item))
        self.assertTrue(merged[0].text.startswith(APPROVED_MARK))
        self.assertTrue(merged[1].text.startswith(MCP_MARK))
        self.assertFalse(merged[2].text.startswith((APPROVED_MARK, MCP_MARK)))
        self.assertEqual(external_origin("wp-1"), "mcp_daon_rag")


class PickByQuestionTests(unittest.TestCase):
    """묻는 말로 시작하는 낱말(정리해고·요약서·왜곡)도 찾을 말이다."""

    def picked(self, clause, question):
        clauses = [f"제{n}조(일반 사항 {n}) 회사는 사원의 근무와 관련한 사항을 정한다. " * 40 for n in range(1, 13)]
        clauses[9] = f"제10조({clause}) {clause}의 기준과 절차를 따로 정한다. " * 40
        return any(clause in passage for passage in pick_passages("\n\n".join(clauses), question))

    def test_words_that_start_like_a_question_still_count(self):
        for clause, question in (("정리해고", "정리해고는 어떻게 하나요?"), ("정리해고", "정리해고 요건은?"), ("요약서", "요약서는 언제 주나요?"), ("왜곡", "왜곡은 어떻게 다루나요?")):
            self.assertTrue(self.picked(clause, question), question)

    def test_numbers_that_only_name_a_document_do_not_pick_a_passage(self):
        clauses = [f"제{n}조(일반 사항) 회사는 근무를 정한다. " * 60 for n in range(1, 13)]
        clauses[9] = "제10조(설명) 고객에게 설명한다. " * 60
        for n in (1, 3, 5, 7):
            clauses[n] += "제26조 제68조 제12조 제31조 " * 40
        connections = SimpleNamespace(usable_tools=lambda *_: [{"connection_id": "c", "connection_name": "법령", "name": "get_law_text", "description": "", "input_schema": {}}],
                                      call=lambda *_: McpToolResult({}, False, "1", "\n\n".join(clauses)))
        answers = iter(['{"calls": [{"tool": "T1", "arguments": {"mst": "266812", "effective_date": "20261231", "page": "1"}}]}', '{"calls": []}'])
        found, _failed = QuestionMcp(connections).gather(CTX, "설명은 어떻게?", ["c"], [], lambda *_: next(answers))
        self.assertTrue(any("고객에게 설명" in item.chunk.text for item in found))


if __name__ == "__main__":
    unittest.main()