"""노트북에서 선택한 MCP를 질문 근거로 쓴다(WO-N14)."""
from __future__ import annotations

import dataclasses
import json
import time
import unittest
import unittest.mock
from types import SimpleNamespace

from daon2_user_api.mcp_client import McpToolResult
from daon2_user_api.mcp_connections import McpConnectionError
from daon2_user_api.question_answering import drop_leaked_fields, name_leaked_ids
from daon2_user_api.question_answerability import GatedEvidence
from daon2_user_api.question_answering_postgres import external_origin
from daon2_user_api.question_answering_service import QuestionAnsweringService
from daon2_user_api.question_external_evidence import APPROVED_MARK, MCP_MARK, MCP_ORIGIN, PRIORITY_RULE, merge_evidence
from daon2_user_api.question_mcp import ASK_AGAIN_NOTE, MAX_ASKS_AGAIN, MAX_CALLS, MAX_FAILURES, MAX_TOOLS_SHOWN, OUTLINE_CHARS, QuestionMcp, build_prompt, fallback_calls, outline, parse_calls, pick_passages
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

    def test_a_plan_with_a_wrong_number_of_brackets_is_still_used(self):
        """닫는 괄호를 하나 더 붙이거나 가운데 것을 빠뜨려도 부르려던 도구는 분명하다."""
        for raw in ('{"calls":[{"tool":"T2","arguments":{"id":"7"}}}]', '{"calls":[{"tool":"T2","arguments":{"id":"7"}}}]}', '{"calls":[{"tool":"T2","arguments":{"id":"7"}}]}}',
                    '{"calls":[{"tool":"T2","arguments":{"id":"7"}]}', '{"calls":[{"tool":"T2","arguments":{"id":"7"}}}'):
            self.assertEqual(parse_calls(raw, [SEARCH, READ], 3), ((READ, {"id": "7"}),), raw)
        two = '{"calls":[{"tool":"T1","arguments":{"query":"휴가 ]}"}}},{"tool":"T2","arguments":{"id":"7"}}]}'
        self.assertEqual(parse_calls(two, [SEARCH, READ], 3), ((SEARCH, {"query": "휴가 ]}"}), (READ, {"id": "7"})))

    def test_args_is_read_as_arguments(self):
        self.assertEqual(parse_calls('{"calls":[{"tool":"T2","args":{"id":"7"}}]}', [SEARCH, READ], 3), ((READ, {"id": "7"}),))

    def test_inputs_written_beside_the_tool_are_read(self):
        self.assertEqual(parse_calls('{"calls":[{"tool":"T2","id":"7","why":"본문"}]}', [SEARCH, READ], 3), ((READ, {"id": "7"}),))
        self.assertEqual(parse_calls('{"calls":[{"tool":"T2","why":"본문"}]}', [SEARCH, READ], 3), ())

    def test_the_tool_name_is_not_an_input(self):
        named = {**READ, "input_schema": {"type": "object", "properties": {"id": {"type": "string"}, "tool": {"type": "string"}}, "required": ["id"]}}
        self.assertEqual(parse_calls('{"calls":[{"tool":"T1","id":"7"}]}', [named], 3), ((named, {"id": "7"}),))
        self.assertEqual(parse_calls('{"calls":[{"tool":"T1","parameters":{"id":"7"}}]}', [named], 3), ((named, {"id": "7"}),))

    def test_marks_around_a_plan_are_ignored(self):
        whole = plan(("T2", {"id": "7"}))
        for raw in (whole + "'", f'"""{whole}"""', "계획입니다: " + whole + " 끝."):
            self.assertEqual(parse_calls(raw, [SEARCH, READ], 3), ((READ, {"id": "7"}),), raw)
        self.assertIsNone(parse_calls("중괄호 {가} 만 있는 말", [SEARCH, READ], 3))

    def test_a_plan_with_escaped_quotes_is_still_used(self):
        self.assertEqual(parse_calls(plan(("T2", {"id": "7"})).replace('"', '\\"'), [SEARCH, READ], 3), ((READ, {"id": "7"}),))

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


class LeakedFieldTests(unittest.TestCase):
    def test_copied_response_fields_are_removed(self):
        for answer, want in (('알려야 합니다. (cited_chunk_ids: [""])\n\n1. 항목', "알려야 합니다.\n\n1. 항목"), ("알려야 합니다. cited_chunk_ids: []", "알려야 합니다."),
                             ('알려야 합니다. [cited_chunk_ids: "", ""]', "알려야 합니다."), ("알려야 합니다. cited_chunk_ids: ext-a1, ext-b2", "알려야 합니다."),
                             ("알려야 합니다.\ncited_chunk_ids:", "알려야 합니다."), ('(근거: 제3조, cited_chunk_ids: ["x"]).', "(근거: 제3조)."),
                             ('알려야 합니다. (근거: cited_chunk_ids: [""]) 다음 문장', "알려야 합니다. 다음 문장"), ('알려야 합니다.\n근거: cited_chunk_ids: [""]', "알려야 합니다."),
                             ('인용한 범위입니다. chunk_ids ["", ""]', "인용한 범위입니다.")):
            self.assertEqual(drop_leaked_fields(answer), want, answer)

    def test_text_about_the_field_is_kept(self):
        for answer in ("API 응답에는 cited_chunk_ids 필드가 있습니다.", "cited_chunk_ids [필수] 항목", "my_cited_chunk_ids_total 변수", "cited_chunk_ids: 근거 번호 목록"):
            self.assertEqual(drop_leaked_fields(answer), answer)

    def test_long_runs_do_not_stall(self):
        started = time.perf_counter()
        for text in ("| 항목" + " " * 3000 + "| 값 |", "(" * 3000 + " " * 3000 + "cited_chunk_ids", 'cited_chunk_ids: ["' + '", "' * 3000, " " * 3000 + 'chunk_ids [""]'):
            drop_leaked_fields(text)
        self.assertLess(time.perf_counter() - started, 2)

    def test_ids_left_in_a_sentence_become_words(self):
        a, b, c = "chunk-" + "a" * 32, "ext-" + "b" * 32, "chunk-" + "c" * 32
        for answer, want in (
            (f"해당 내용은 {a}에 있습니다.", "해당 내용은 근거 자료에 있습니다."),
            (f"이는 {a}와 {c}에 명시된 내용입니다.", "이는 근거 자료에 명시된 내용입니다."),
            (f"증거 ··{b}에 담긴 규칙", "근거 자료에 담긴 규칙"),
            (f"이 내용은 증거 {a}, {b}에서 확인됩니다.", "이 내용은 근거 자료에서 확인됩니다."),
            ("알려야 합니다(증거 , 제34조제1항).", "알려야 합니다(제34조제1항)."),
            ("규정(증거 , , )에는 없습니다.", "규정에는 없습니다."),
            (f"{a}은 사내 규정입니다.", "근거 자료는 사내 규정입니다."),
            (f"{a}을 봅니다. {c}과 같습니다. {b}이 있습니다.", "근거 자료를 봅니다. 근거 자료와 같습니다. 근거 자료가 있습니다."),
            (f"{a}이며 {c}으로 확인됩니다.", "근거 자료이며 근거 자료로 확인됩니다."),
            (f"근거 자료 {a}에 있습니다.", "근거 자료에 있습니다."),
            (f"{a.upper()}에 있습니다.", "근거 자료에 있습니다."),
        ):
            self.assertEqual(name_leaked_ids(answer), want)
        for answer in ("증거 자료에 따르면 14일입니다.", "사과, 배, 감을 냅니다.", "(근거: 제34조)", "신청·승인·보관", "f(a, b)", "(증거, 자료)", "(근거 · 이유)", "(증거 · 증인)에 관한 규정", "[근거 · 판단]", "빌드 파일 chunk-2f3a9b1c에서", "증거, 증인에 관한 규칙"):
            self.assertEqual(name_leaked_ids(answer), answer)

    def test_long_marks_do_not_take_long(self):
        for text in ("증거 " + "· " * 20000, "(" * 20000, "증거" * 20000, ("chunk-" + "a" * 32 + ", ") * 2000 + "x", "(증거 " + "," * 20000 + "x"):
            started = time.perf_counter()
            name_leaked_ids(text)
            self.assertLess(time.perf_counter() - started, 1.0)

class GatherTests(unittest.TestCase):
    def gather(self, connections, answers, question="휴가는 며칠 전에 신청하나요?", ids=(A,), history=()):
        self.prompts, replies = [], iter(answers)
        self.audits = []

        def ask(system, text):
            self.prompts.append(text)
            return next(replies, '{"calls":[]}')

        return QuestionMcp(connections, audit=lambda ctx, record: self.audits.append(record)).gather(CTX, question, ids, history, ask)

    def test_a_pointing_question_picks_the_part_the_earlier_question_asked_about(self):
        """「그건 언제까지야?」에는 찾을 낱말이 없다. 앞 질문의 낱말로 긴 결과에서 맞는 부분을 고른다."""
        body = "이 규정은 물품을 사는 사람에게 적용한다. " * 60
        text = "\n\n".join([f"제{n}조(물품 {n}) {body}" for n in range(1, 30)] + ["제30조(휴가의 신청) 휴가는 3일 전에 신청한다. " + body] + [f"제{n}조(물품 {n}) {body}" for n in range(31, 40)])
        connections = Connections(results={"get_doc": text})
        found, _failed = self.gather(connections, [plan(("T2", {"id": "D-7"}))], question="그건 언제까지야?", history=(("휴가 신청은 어떻게 하나요?", "양식을 냅니다."),))
        self.assertIn("휴가는 3일 전에 신청한다.", " ".join(item.text for item in found))
        self.assertTrue(self.prompts[0].endswith("[이번 질문]\n휴가 신청은 어떻게 하나요?\n그건 언제까지야?"))  # 계획하는 모델도 무엇을 묻는지 안다

    def test_a_pointing_question_searches_with_the_earlier_question_when_no_plan_comes(self):
        connections = Connections()
        self.gather(connections, ["찾아보겠습니다."] * 9, question="그건 언제까지야?", history=(("휴가 신청은 어떻게 하나요?", "양식을 냅니다."),))
        self.assertIn("휴가 신청", connections.calls[0][2]["query"])

    def test_the_fallback_search_keeps_the_question_itself(self):
        connections = Connections()
        self.gather(connections, ["찾아보겠습니다."] * 9, question="그럼 육아휴직 급여는 얼마야?", history=(("휴가 신청 " * 60, "양식을 냅니다."),))
        self.assertIn("육아휴직", connections.calls[0][2]["query"])
        self.assertIn("휴가 신청", connections.calls[0][2]["query"])

    def test_a_broken_plan_after_a_search_is_asked_once_more(self):
        """목록만 찾고 본문을 읽으려던 계획이 깨져 오면 한 번 더 묻는다."""
        connections = Connections(results={"search_docs": '[{"id":"D-7"}]', "get_doc": "휴가는 3일 전에 신청한다."})
        found, _failed = self.gather(connections, [plan(("T1", {"query": "휴가"})), '{"calls":[{"tool":"T2","argum', plan(("T2", {"id": "D-7"}))])
        self.assertEqual([c[1] for c in connections.calls], ["search_docs", "get_doc"])
        self.assertEqual(found[0].text, "휴가는 3일 전에 신청한다.")

    def test_broken_plans_are_not_asked_for_forever(self):
        connections = Connections()
        self.gather(connections, [plan(("T1", {"query": "휴가"}))] + ['{"calls":[{"tool":"T2","argum'] * 9)
        self.assertEqual((len(connections.calls), len(self.prompts)), (1, 2 + MAX_ASKS_AGAIN))

    def test_a_long_result_shows_the_names_of_the_parts_left_out(self):
        """낱말이 겹치지 않아 빠진 부분도 이름을 보고 다시 읽을 수 있다."""
        body = "이 규정은 휴가를 신청하는 사람에게 휴가를 준다. " * 40
        text = "\n\n".join([f"제{n}조(일반 {n}) {body}" for n in range(1, 30)] + ["제30조(퇴직금의 지급) 14일 안에 지급한다."] + [f"제{n}조(일반 {n}) {body}" for n in range(31, 40)])
        connections = Connections(results={"get_doc": text})
        self.gather(connections, [plan(("T2", {"id": "D-7"}))])
        self.assertIn("제30조(퇴직금의 지급)", self.prompts[1])
        self.assertIn("제39조(일반 39)", self.prompts[1])
        self.gather(Connections(), [plan(("T1", {"query": "휴가"}))])
        self.assertNotIn("전체 목록", self.prompts[1])

    def test_calls_that_cannot_be_made_twice_fall_back_to_searching(self):
        """무엇을 부르려 했지만 두 번 다 부를 수 없는 모양이면 질문 글로 찾는다."""
        connections = Connections()
        found, _failed = self.gather(connections, [plan(("T2", {})), plan(("T9", {"id": "1"}))])
        self.assertEqual((len(found), connections.calls), (1, [(A, "search_docs", {"query": "휴가는 며칠 전에 신청하나요?"})]))

    def test_an_answer_taken_from_the_earlier_talk_does_not_end_the_search(self):
        connections = Connections(results={"search_docs": '[{"id":"D-7"}]', "get_doc": "휴가는 3일 전에 신청한다."})
        found, _failed = self.gather(connections, [plan(("T1", {"query": "휴가"})), "앞에서 말씀드린 대로입니다.", plan(("T2", {"id": "D-7"}))], history=(("휴가 규정", "3일 전"),))
        self.assertEqual(found[0].text, "휴가는 3일 전에 신청한다.")

    def test_the_list_of_parts_survives_very_long_texts(self):
        """부분이 아주 많으면 이름을 자르지 않고 건너뛰며 보여 준다."""
        for count in (100, 450, 1200):
            names = outline("\n\n".join(f"제{n}조의2(퇴직금의 지급 절차) 본문 {n}" for n in range(count)))
            self.assertIn("제0조의2(퇴직금의 지급 절차)", names)
            self.assertGreaterEqual(names.count("(퇴직금의 지급 절차)"), min(count, 300))
            self.assertLessEqual(len(names), OUTLINE_CHARS)
        self.assertEqual(outline('{"items":[' + "가" * 9000), "")  # 나눌 곳이 없으면 목록이라고 하지 않는다
        self.assertEqual(outline("\n".join(f"줄 {n}" for n in range(9))).count("줄"), 9)

    def test_short_results_stay_when_long_ones_fill_the_prompt(self):
        text = build_prompt("휴가는?", (), [SEARCH], [("찾기", '[{"id":"D-7"}]'), *[(f"읽기 {n}", "가" * 17000) for n in range(4)]])
        self.assertIn('[{"id":"D-7"}]', text)
        self.assertIn("읽기 0", text)  # 내용은 빠져도 이미 부른 것은 보인다
        self.assertLess(len(text), 32000)

    def test_an_unusable_plan_after_a_search_is_asked_again(self):
        connections = Connections(results={"search_docs": '[{"id":"D-7"}]', "get_doc": "휴가는 3일 전에 신청한다."})
        for bad in (plan(("T9", {"id": "D-7"})), plan(("T2", {"번호": "D-7"})), "{'calls': [{'tool': 'T9', 'arguments': {}}]}"):
            found, _failed = self.gather(connections, [plan(("T1", {"query": "휴가"})), bad, plan(("T2", {"id": "D-7"}))])
            self.assertEqual(found[0].text, "휴가는 3일 전에 신청한다.", bad)

    def test_single_quoted_plans_also_fall_back_to_searching(self):
        connections = Connections()
        self.gather(connections, ["{'calls': [{'tool': 'T9', 'arguments': {}}]}"] * 9)
        self.assertEqual([c[1] for c in connections.calls], ["search_docs"])

    def test_no_reply_is_asked_only_once_more(self):
        self.gather(Connections(), [None] * 9)
        self.assertEqual(len(self.prompts), 3)

    def test_later_long_reads_do_not_push_out_the_part_that_answers(self):
        """읽은 것마다 가장 맞는 부분 하나씩은 남는다."""
        long = lambda mark: "\n\n".join(f"{mark} {n} 휴가 안내 " + "가나다라 " * 300 for n in range(9))
        class Reads(Connections):
            def call(self, ctx, connection_id, tool, arguments):
                super().call(ctx, connection_id, tool, arguments)
                return McpToolResult({}, False, "2025-11-25", "휴가는 3일 전에 신청한다." if arguments["id"] == "0" else long(arguments["id"]))
        found, _failed = self.gather(Reads(), [plan(("T2", {"id": str(n)})) for n in range(MAX_CALLS)])
        self.assertIn("휴가는 3일 전에 신청한다.", [item.text for item in found])

    def test_the_prompt_stays_bounded_and_keeps_the_newest_result(self):
        text = build_prompt("휴가는?", (), [SEARCH], [(f"결과 {n}", f"{n}번 " + "가" * 11000) for n in range(6)])
        self.assertLess(len(text), 32000)
        self.assertIn("5번 ", text)
        self.assertNotIn("0번 ", text)

    def test_the_same_call_again_is_asked_once_more(self):
        """목록만 찾고 같은 검색을 되풀이하면 본문을 읽지 못한 채 끝난다."""
        connections = Connections(results={"search_docs": '[{"id":"D-7"}]', "get_doc": "휴가는 3일 전에 신청한다."})
        again = plan(("T1", {"query": "휴가"}))
        found, _failed = self.gather(connections, [again, again, plan(("T2", {"id": "D-7"}))])
        self.assertEqual(found[0].text, "휴가는 3일 전에 신청한다.")
        self.assertIn('{"query": "휴가"}', self.prompts[1])  # 무엇을 이미 불렀는지 보여 준다

    def test_a_result_too_large_tells_to_ask_for_a_part(self):
        self.gather(Connections(results={"get_doc": McpConnectionError("MCP_RESULT_TOO_LARGE", 502)}), [plan(("T2", {"id": "D-7"}))])
        self.assertIn("너무 커서", self.prompts[1])

    def test_an_answer_instead_of_a_plan_is_told_to_plan(self):
        """본문을 읽지 않고 말로 답하면, 계획만 쓰라고 알리고 다시 묻는다."""
        connections = Connections(results={"search_docs": '[{"id":"D-7"}]', "get_doc": "휴가는 3일 전에 신청한다."})
        found, _failed = self.gather(connections, [plan(("T1", {"query": "휴가"})), "본문이 제공되지 않았습니다.", plan(("T2", {"id": "D-7"}))])
        self.assertEqual(found[0].text, "휴가는 3일 전에 신청한다.")
        self.assertEqual([ASK_AGAIN_NOTE in text for text in self.prompts], [False, False, True, False])

    def test_one_guessed_read_does_not_use_up_every_try(self):
        """검색 결과를 보기 전에 지어낸 번호로 여러 번 읽으려 해도, 하나가 실패하면 나머지는 부르지 않고 다시 계획한다."""
        class Reads(Connections):
            def call(self, ctx, connection_id, tool, arguments):
                result = super().call(ctx, connection_id, tool, arguments)
                if arguments.get("id", "1") not in {"1"}:
                    raise McpConnectionError("MCP_TOOL_FAILED", 502)
                return result
        connections = Reads()
        found, _failed = self.gather(connections, [plan(("T1", {"query": "휴가"}), ("T2", {"id": "가"}), ("T2", {"id": "나"}), ("T2", {"id": "다"})), plan(("T2", {"id": "1"}))])
        self.assertEqual([a.get("id") for _c, _t, a in connections.calls], [None, "가", "1"])

    def test_a_call_that_failed_for_a_moment_may_be_made_again(self):
        class Reads(Connections):
            def call(self, ctx, connection_id, tool, arguments):
                result = super().call(ctx, connection_id, tool, arguments)
                if len(self.calls) == 1:
                    raise McpConnectionError("MCP_UNREACHABLE", 502)
                return result
        connections = Reads()
        found, failed = self.gather(connections, [plan(("T2", {"id": "7"}))] * 2)
        self.assertEqual((len(found), [c[1] for c in connections.calls], failed), (1, ["get_doc", "get_doc"], ()))

    def test_only_failed_reads_end_with_a_search(self):
        connections = Connections(results={"get_doc": McpConnectionError("MCP_TOOL_FAILED", 502)})
        found, _failed = self.gather(connections, [plan(("T2", {"id": "가"}))] * 9)
        self.assertEqual((len(found), [c[1] for c in connections.calls]), (1, ["get_doc", "search_docs"]))

    def test_an_answer_given_before_does_not_replace_the_search(self):
        """앞 대화에 답이 있어 부를 것이 없다고 하면, 앞 답을 빼고 한 번 더 묻는다."""
        connections = Connections()
        found, _failed = self.gather(connections, ['{"calls":[]}', plan(("T1", {"query": "휴가"}))], history=(("휴가 규정 알려줘", "3일 전에 신청합니다."),))
        self.assertEqual(len(found), 1)
        self.assertIn("3일 전에 신청합니다.", self.prompts[0])
        self.assertNotIn("3일 전에 신청합니다.", self.prompts[1])
        self.assertIn("휴가 규정 알려줘", self.prompts[1])  # 「그건 언제까지야?」가 무엇을 가리키는지는 알아야 한다

    def test_no_fitting_tool_is_accepted_after_the_second_ask(self):
        connections = Connections()
        self.assertEqual(self.gather(connections, ['{"calls":[]}'] * 9, history=(("앞 질문", "앞 답"),)), ((), ()))
        self.assertEqual((connections.calls, len(self.prompts)), ([], 2))  # 앞 답을 빼고도 부를 것이 없다고 하면 그대로 받는다
        self.gather(connections, ['{"calls":[]}'] * 9)
        self.assertEqual(len(self.prompts), 1)  # 앞 대화가 없으면 다시 물을 까닭이 없다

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

    def test_never_more_than_the_limit_of_calls(self):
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
        self.gather(connections, [plan(("T1", {"query": "휴가"}), ("T2", {"id": ""})), *[plan(("T2", {"id": str(n)})) for n in range(1, 9)]])
        self.assertEqual([a.get("id") for _c, _t, a in connections.calls], [None, "", *[str(n) for n in range(1, MAX_CALLS)]])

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
        self.plans, self.cited, self.payloads, self.answer_text = list(plans), cited, [], "3일 전에 신청합니다."
        self.kept = "1,2,3,4,5"  # 질문과 관계있는 결과를 고르는 답

    def post_json(self, **kwargs):
        text = json.dumps(kwargs["payload"], ensure_ascii=False)
        self.payloads.append(text)
        if "[사용할 수 있는 MCP 도구]" in text:
            answer = {"answer": self.plans.pop(0) if self.plans else '{"calls":[]}'}
        elif "[관계를 볼 결과 1]" in text:
            answer = {"answer": self.kept}
        else:
            cited = self.cited(text) if callable(self.cited) else self.cited
            answer = {"answer": self.answer_text, "cited_chunk_ids": cited, "insufficient": False}
        if "ext-" not in text and callable(self.cited) and "cited_chunk_ids" in answer:
            answer = {"answer": "안녕하세요."}
        return {"choices": [{"message": {"content": json.dumps(answer, ensure_ascii=False)}}]}


def first_external(text):
    import re
    return re.findall(r"ext-[0-9a-f]{32}", text)[:1]


class _RecordingEgress(_PlanEgress):
    """답을 만들려고 보낸 글을 그대로 남긴다."""

    def __init__(self, allowed=True):
        super().__init__(allowed)
        self.sent = []

    def authorize(self, context, **kwargs):
        self.sent.append(kwargs["provider_payload"])
        return super().authorize(context, **kwargs)


class ServiceTests(unittest.TestCase):
    QUESTION = "휴가는 며칠 전에 신청하나요?"

    def service(self, connections=None, *, history=None, plans=(), cited=first_external, approved=None, knowledge_on=True, ids=frozenset({A}), chunks=(), allowed=True):
        self.repository, self.transport = _Repository(), _Transport(plans or [plan(("T1", {"query": "휴가"}))], cited)
        self.connections = connections or Connections()
        self.index = FakeIndex(chunks)
        service = QuestionAnsweringService(FakeProviderSettings(), self.repository, self.index, FakeCredential(), self.transport, _RecordingEgress(allowed))
        if approved is not None:
            service.set_external_evidence(lambda context, question: approved)
        service.set_mcp(QuestionMcp(self.connections), history=history)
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

    def mixed(self, kept, **options):
        """올린 문서에서도, MCP에서도 무엇인가 찾은 질문."""
        own = dataclasses.replace(local(1), text="신청서는 팀장에게 3일 전에 냅니다.")
        service = self.service(chunks=(own,), cited=[own.chunk_id], **options)
        self.transport.kept = kept
        return service

    def sorting(self):
        return [text for text in self.transport.payloads if "[관계를 볼 결과 1]" in text]

    def test_unrelated_mcp_results_are_left_out_when_the_source_has_evidence(self):
        service = self.mixed("none")
        prepared = service.prepare_authorization(CTX, source_id="source-a", source_version_id="version-a", question=self.QUESTION, run_id="run-a")
        self.ask(service, source_id="source-a", source_version_id="version-a")
        sent = self.transport.payloads[-1]
        self.assertIn("팀장에게", sent)
        self.assertNotIn("휴가 신청은 3일 전에", sent)
        self.assertEqual(service._egress.sent, [prepared.provider_payload])  # 승인받은 글과 보낸 글이 같다
        self.assertEqual(len(self.sorting()), 1)  # 승인 확인 때 고른 것을 다시 쓴다
        self.assertNotIn("팀장에게", self.sorting()[0])  # 승인 전이라 올린 문서 내용은 보내지 않는다
        self.assertEqual([i["origin"] for i in self.repository.persisted["process"]["evidence"]["selected"]], ["raw_source"])

    def test_related_or_unreadable_results_are_kept(self):
        for kept in ("1", "1,2,3,4,5", None, "", "{", "휴가에 대한 결과입니다.", "7", "0"):
            self.ask(self.mixed(kept), source_id="source-a", source_version_id="version-a")
            self.assertIn("휴가 신청은 3일 전에", self.transport.payloads[-1], kept)

    def test_results_are_not_sorted_without_evidence_of_the_users_own(self):
        self.ask(self.service())
        self.assertEqual(self.sorting(), [])

    def test_a_refused_check_keeps_the_results(self):
        self.ask(self.mixed("none", allowed=False), source_id="source-a", source_version_id="version-a")
        self.assertEqual(self.sorting(), [])
        self.assertIn("휴가", self.transport.payloads[-1])

    def test_a_failed_mcp_is_still_named_after_the_rest_is_left_out(self):
        service = self.mixed("none")
        gather = service._mcp.gather
        service._mcp.gather = lambda *args: (gather(*args)[0], ("다른 위키",))
        self.ask(service, source_id="source-a", source_version_id="version-a")
        self.assertIn("다른 위키에서 자료를 받지 못했습니다", self.repository.persisted["result"].answer)

    def test_the_choice_lasts_as_long_as_the_last_use(self):
        """승인 확인이 거의 끝난 선택을 다시 썼어도, 이어지는 질문은 같은 선택을 쓴다."""
        service = self.mixed("none")
        clock = [1000.0]
        with unittest.mock.patch("daon2_user_api.question_answering_service.time.monotonic", lambda: clock[0]):
            asked = lambda: service.prepare_authorization(CTX, source_id="source-a", source_version_id="version-a", question=self.QUESTION, run_id="run-a")
            asked()
            clock[0] += 178
            service._mcp_cache = {k: (clock[0] + 180, *v[1:]) for k, v in service._mcp_cache.items()}  # 대화가 바뀌어 방금 새로 찾은 것
            prepared = asked()
            clock[0] += 4
            self.transport.kept = "1"
            self.ask(service, source_id="source-a", source_version_id="version-a")
        self.assertEqual(service._egress.sent, [prepared.provider_payload])

    def test_an_answer_is_made_again_after_everything_is_left_out(self):
        service = self.mixed("none")
        texts = iter(["77일 전에 냅니다.", "팀장에게 3일 전에 냅니다."])
        post = self.transport.post_json
        def answer(**kwargs):
            if "cited_chunk_ids" in json.dumps(kwargs["payload"], ensure_ascii=False) and "MCP 도구]" not in str(kwargs["payload"]) and "관계를 볼" not in str(kwargs["payload"]):
                self.transport.answer_text = next(texts)
            return post(**kwargs)
        self.transport.post_json = answer
        self.ask(service, source_id="source-a", source_version_id="version-a")
        self.assertEqual(self.repository.persisted["result"].answer, "팀장에게 3일 전에 냅니다.")

    def test_the_saved_answer_and_process_after_leaving_results_out(self):
        service = self.mixed("none")
        self.transport.answer_text = "이 내용은 chunk-" + "a" * 32 + "에 있습니다."
        self.ask(service, source_id="source-a", source_version_id="version-a")
        self.assertEqual(self.repository.persisted["result"].answer, "이 내용은 근거 자료에 있습니다.")
        self.assertEqual(self.repository.persisted["process"]["evidence"]["searched"], 2)  # 뺀 것도 찾은 수에는 넣는다

    def test_approved_knowledge_stays_and_only_mcp_is_sorted(self):
        verdict = object.__new__(type("V", (), {"searched": False, "state": "x", "blocks": False}))
        approved = GatedEvidence.of((external(),), None)
        service = self.service(approved=approved)
        self.transport.kept = "none"
        found = service._external_evidence(CTX, self.QUESTION, service._question_tools(CTX))
        found.verdict, found.packages = verdict, ("제안서 작업",)
        left = service._related_evidence(CTX, self.QUESTION, self.QUESTION, (), found)
        self.assertEqual([item.origin for item in left], [external().origin])
        self.assertEqual((left.verdict, left.packages, left.mcp_used, left.pre_called), (verdict, ("제안서 작업",), True, True))
        self.assertNotIn(external().text, self.sorting()[0])

    def test_sorting_sees_what_a_pointing_question_points_to(self):
        service = self.mixed("none", history=lambda context: (("휴가는 어떻게 신청하나요?", "신청서를 냅니다."),))
        self.ask(service, "그건 언제까지야?", source_id="source-a", source_version_id="version-a")
        self.assertIn("휴가는 어떻게 신청하나요?\\n그건 언제까지야?", self.sorting()[0])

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

    def test_a_pointing_question_reaches_the_answer_with_the_earlier_one(self):
        turns = (("휴가는 어떻게 신청하나요?", "신청서를 냅니다."),)
        service = self.service(history=lambda context: turns)
        prepared = service.prepare_authorization(CTX, source_id=None, source_version_id=None, question="그건 언제까지야?", context_mode="general_ungrounded", run_id="run-a")
        self.ask(service, "그건 언제까지야?")
        self.assertEqual(service._egress.sent, [prepared.provider_payload])
        for payload in (prepared.provider_payload.decode(), self.transport.payloads[-1]):  # 승인받은 글과 보낸 글이 같아야 한다
            self.assertIn("휴가는 어떻게 신청하나요?", payload)
            self.assertIn("신청서를 냅니다.", payload)
        self.assertEqual(self.repository.persisted["question"], "그건 언제까지야?")  # 저장하는 질문은 사용자가 쓴 그대로다

    def test_a_question_that_stands_alone_is_sent_as_it_is(self):
        self.ask(self.service(history=lambda context: (("연차는 며칠인가요?", "15일입니다."),)))
        self.assertNotIn("연차는 며칠인가요?", self.transport.payloads[-1])

    def test_a_pointing_question_searches_uploaded_sources_with_the_earlier_one(self):
        service = self.service(history=lambda context: (("휴가는 어떻게 신청하나요?", "신청서를 냅니다."),), chunks=(local(1),), ids=frozenset(), cited=[local(1).chunk_id])
        self.transport.answer_text = "신청서를 먼저 냅니다."  # 근거에 없는 숫자가 없는 답
        asked, search = [], self.index.search
        self.index.search = lambda context, **kwargs: (asked.append(kwargs["query"]), search(context, **kwargs))[1]
        self.ask(service, "그건 언제까지야?", source_id="source-a", source_version_id="version-a")
        self.assertEqual(asked, ["그건 언제까지야?", "휴가는 어떻게 신청하나요?\n그건 언제까지야?"])
        self.assertIn("휴가는 어떻게 신청하나요?", self.transport.payloads[-1])

    def test_the_approved_request_is_sent_even_if_the_conversation_moves_on(self):
        """승인 확인과 실제 질문 사이에 다른 답이 끝나거나 대화를 못 읽어도 승인받은 글 그대로 보낸다."""
        first = (("휴가는 어떻게 신청하나요?", "신청서를 냅니다."),)
        def broken():
            raise RuntimeError("x")
        for later in (lambda: (*first, ("연차는 며칠인가요?", "15일입니다.")), broken):
            reads = iter([lambda: first])
            service = self.service(history=lambda context: next(reads, later)(), chunks=(local(1),), ids=frozenset(), cited=[local(1).chunk_id])
            self.transport.answer_text = "신청서를 먼저 냅니다."
            prepared = service.prepare_authorization(CTX, source_id="source-a", source_version_id="version-a", question="그건 언제까지야?", run_id="run-a")
            self.ask(service, "그건 언제까지야?", source_id="source-a", source_version_id="version-a")
            self.assertEqual(service._egress.sent, [prepared.provider_payload])

    def test_evidence_of_the_question_itself_is_never_pushed_out(self):
        """앞 질문이 길면 찾은 것이 앞 질문 것으로만 찬다. 이번 질문만으로 찾은 것을 먼저 번갈아 남긴다."""
        rows = [dataclasses.replace(local(1), chunk_id=f"chunk-{n}", score=0.9, text=f"앞 주제 {n}") for n in range(10)]
        own = dataclasses.replace(local(1), chunk_id="chunk-own", score=0.2, text="퇴직금은 14일 안에 지급한다.")
        service = self.service(history=lambda context: (("휴가는 어떻게 신청하나요?", "신청서를 냅니다."),), chunks=(), ids=frozenset(), cited=["chunk-own"])
        self.index.search = lambda context, **kwargs: rows if "\n" in kwargs["query"] else (own,)
        self.transport.answer_text = "퇴직금은 14일 안에 지급합니다."
        self.ask(service, "그럼 퇴직금은 언제 지급해?", source_id="source-a", source_version_id="version-a")
        saved = [item.chunk_id for item in self.repository.persisted["evidence"]]
        self.assertEqual((saved[0], len(saved)), ("chunk-own", 10))

    def test_a_history_that_cannot_be_read_does_not_stop_the_question(self):
        def broken(context):
            raise RuntimeError("x")
        self.ask(self.service(history=broken), "그건 언제까지야?")
        self.assertIsNotNone(self.repository.persisted)

    def test_approved_knowledge_stays_first_and_marked(self):
        self.ask(self.service(approved=(external(),)))
        answer = self.transport.payloads[-1]
        self.assertIn("외부 b1", answer)
        self.assertIn("휴가 신청은 3일 전에", answer)
        self.assertLess(answer.index("외부 b1"), answer.index("휴가 신청은 3일 전에"))

    def test_copied_response_fields_do_not_reach_the_saved_answer(self):
        service = self.service()
        self.transport.answer_text = '휴가는 3일 전에 신청합니다. (cited_chunk_ids: [""])'
        self.ask(service)
        self.assertEqual(self.repository.persisted["result"].answer, "휴가는 3일 전에 신청합니다.")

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