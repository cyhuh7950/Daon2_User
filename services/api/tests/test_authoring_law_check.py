"""계약서 법령 대조(S4-12): 실제 조문 제목에서 고르고, 문장 번호로 답하고, 위반 의심은 한 번 더 본다. 모든 자료는 합성이다."""
from __future__ import annotations

import unittest
from types import SimpleNamespace

from daon2_user_api.authoring import law_check as L
from daon2_user_api.authoring.export import RELATION_LABEL, authored_appendix
from daon2_user_api.authoring.pipeline import AuthoringPipeline
from daon2_user_api.mcp_connections import McpConnectionError
from daon2_user_api.studio_v2_generation import StudioCancelled
from daon2_user_api.studio_workspace import StudioError

LAW = """가상거래법 (시행 20260101)

  제1장 총칙

제6조(선급금의 지급)
① 위탁자는 선급금을 받은 날부터 15일 이내에 지급하여야 한다. <개정 2024. 1. 1.>
② 예외는 대통령령으로 정한다.

제7조 삭제

제13조의2(대금의 지급)
① 대금은 물건을 받은 날부터 60일 이내에 지급하여야 한다.
[본조신설 2024. 1. 1.]"""
SECTIONS = [{"key": "pay", "title": "제3조(대금)", "paragraphs": [{"text": "대금은 물건을 받은 날부터 90일 이내에 지급한다. 세금은 별도로 한다.", "refs": []}]},
            {"key": "term", "title": "제5조(기간)", "paragraphs": [{"text": "계약 기간은 1년으로 한다.", "refs": []}]}]
FOUND = {"applies": True, "can_agree_otherwise": False, "can_follow_both": False}


class Law:
    """이름이 비슷한 법령이 먼저 나오는 가짜 법령 서버."""

    def __init__(self, *, busy=0, error=None):
        self.calls, self.busy, self.error = [], busy, error

    def __call__(self, tool, arguments):
        self.calls.append((tool, dict(arguments)))
        if self.busy:
            self.busy -= 1
            raise McpConnectionError("MCP_BUSY", 429)
        if self.error:
            raise McpConnectionError(self.error, 502)
        if tool == "search_law":
            return SimpleNamespace(structured={"items": [{"mst": "9", "title": "비가상거래법", "effective_date": "20200101"},
                                                         {"mst": "1", "title": "가상거래법", "effective_date": "20260101"}]}, text="")
        return SimpleNamespace(structured={}, text=LAW)


class Model:
    def __init__(self, **answers):
        self.answers = {"law_names": {"laws": [{"name": "가상거래법"}]}, "law_articles": {"articles": [{"article": "제13조의2"}, {"article": "제99조"}]},
                        "law_compare": {"rows": [{"line": 1, "law_line": 2, "relation": "conflict", "note": "기한이 더 깁니다."}]}, "law_confirm": FOUND, **answers}
        self.prompts = []

    def __call__(self, prompt):
        self.prompts.append(prompt)
        answer = self.answers[prompt.schema_name]
        if isinstance(answer, list):
            answer = answer.pop(0)
        if isinstance(answer, Exception):
            raise answer
        return answer

    def named(self, name):
        return [p for p in self.prompts if p.schema_name == name]


def run(model=None, law=None, sections=SECTIONS):
    return L.run_law_check(law or Law(), sections, model or Model(), sleep=lambda _s: None)


class ArticleTests(unittest.TestCase):
    def test_law_text_is_split_into_titled_articles_without_history_notes(self):
        articles = L.articles_of("가상거래법", LAW)
        self.assertEqual([(a.number, a.title) for a in articles], [("제6조", "선급금의 지급"), ("제13조의2", "대금의 지급")])
        self.assertNotIn("개정", articles[0].text)
        self.assertNotIn("본조신설", articles[1].text)


class RunTests(unittest.TestCase):
    def test_confirmed_conflict_points_at_the_clause_and_the_real_article(self):
        result = run()
        self.assertEqual((result["status"], result["summary"]), ("done", {"related": 0, "unchecked": 0, "possible_conflict": 1}))
        row = result["rows"][0]
        self.assertEqual((row["section_key"], row["law_ref"], row["law"], row["relation"], row["note"]),
                         ("pay", "L1", "가상거래법 제13조의2(대금의 지급)", "possible_conflict", "기한이 더 깁니다."))

    def test_only_the_law_name_leaves_and_only_the_exactly_named_law_is_read(self):
        law = Law()
        run(law=law)
        self.assertEqual(law.calls, [("search_law", {"query": "가상거래법"}), ("get_law_text", {"mst": "1", "effective_date": "20260101"})])

    def test_articles_are_picked_from_the_real_title_list(self):
        model = Model()
        run(model)
        self.assertIn("제13조의2 대금의 지급", model.named("law_articles")[0].user)
        self.assertEqual(len(model.named("law_compare")), 1)  # 목록에 없는 제99조는 대조하지 않는다

    def test_a_suspected_conflict_is_dropped_or_lowered_when_the_second_look_disagrees(self):
        for answer, expected in [({**FOUND, "applies": False}, []), ({**FOUND, "can_agree_otherwise": True}, ["related"]), ({**FOUND, "can_follow_both": True}, ["related"]),
                                 ({"applies": True}, ["unchecked"]), (StudioError("STUDIO_MODEL_FAILED"), ["unchecked"])]:
            with self.subTest(answer=answer):
                self.assertEqual([row["relation"] for row in run(Model(law_confirm=answer))["rows"]], expected)

    def test_failed_comparison_is_not_shown_as_related(self):
        result = run(Model(law_compare=StudioError("STUDIO_MODEL_FAILED")))
        self.assertEqual([(row["relation"], row["law"]) for row in result["rows"]], [("unchecked", "가상거래법 제13조의2(대금의 지급)")])

    def test_line_numbers_outside_the_contract_are_ignored(self):
        self.assertEqual(run(Model(law_compare={"rows": [{"line": 9, "law_line": 1, "relation": "conflict", "note": ""}]}))["reason"], "no_law_articles")

    def test_the_conflict_wins_when_one_clause_has_two_rows_for_an_article(self):
        rows = [{"line": 2, "law_line": 2, "relation": "related", "note": "세금"}, {"line": 1, "law_line": 2, "relation": "conflict", "note": "기한"}]
        self.assertEqual([(r["relation"], r["note"]) for r in run(Model(law_compare={"rows": rows}))["rows"]], [("possible_conflict", "기한")])

    def test_empty_law_names_are_asked_once_more(self):
        self.assertEqual(run(Model(law_names=[{"laws": []}, {"laws": [{"name": "가상거래법"}]}]))["status"], "done")

    def test_a_busy_server_is_waited_for_and_other_failures_are_named(self):
        self.assertEqual(run(law=Law(busy=2))["status"], "done")
        self.assertEqual(run(law=Law(error="MCP_UPSTREAM_FAILED"))["reason"], "law_server_failed")
        self.assertEqual(run(Model(law_names=StudioError("STUDIO_MODEL_FAILED")))["reason"], "law_model_failed")
        self.assertEqual(L.run_law_check(None, SECTIONS, Model())["reason"], "no_law_connection")

    def test_cancel_is_not_swallowed(self):
        with self.assertRaises(StudioCancelled):
            run(Model(law_compare=StudioCancelled()))


class ConnectionTests(unittest.TestCase):
    CONTEXT = SimpleNamespace(tenant_id="t", actor_id="a", trace_id="r", workspace_id="w", notebook_id="n", policy_version="p")

    def tools(self, *rows):
        service = SimpleNamespace(list=lambda _ctx: list(rows), call=lambda _ctx, connection_id, tool, arguments: (connection_id, tool, arguments))
        return L.law_tools(service, self.CONTEXT)

    @staticmethod
    def row(connection_id, *, mine=False, preset="open_law", off=()):
        return {"connection_id": connection_id, "preset": preset, "mine": mine, "tools": [{"name": n, "enabled": n not in off} for n in ("search_law", "get_law_text")]}

    def test_own_connection_first_and_only_with_both_tools_on(self):
        self.assertEqual(self.tools(self.row("shared"), self.row("own", mine=True))("search_law", {}), ("own", "search_law", {}))
        self.assertEqual(self.tools(self.row("own", mine=True, off=("get_law_text",)), self.row("shared"))("search_law", {})[0], "shared")
        self.assertIsNone(self.tools(self.row("other", preset="custom")))


class PipelineTests(unittest.TestCase):
    def check(self, law, *, knowledge=(), generate=None):
        self.progress = []
        llm = SimpleNamespace(generate=lambda _context, prompt, cancel_check=None: SimpleNamespace(data=(generate or Model())(prompt)))
        pipeline = AuthoringPipeline(None, None, llm, None, None, law=law)
        ctx = SimpleNamespace(context=None, cancel_check=None, progress=lambda value, note: self.progress.append((value, note)))
        return pipeline.law_crosscheck(ctx, None, SECTIONS, knowledge)

    def test_registered_law_connection_is_used(self):
        result = self.check(lambda _context: Law())
        self.assertEqual((result["status"], result["rows"][0]["relation"]), ("done", "possible_conflict"))
        self.assertEqual({value for value, _note in self.progress}, {93})

    def test_unexpected_failure_keeps_the_document_and_hides_the_message(self):
        def broken(_context):
            raise RuntimeError("비밀")

        result = self.check(broken)
        self.assertEqual((result["status"], result["reason"], result["rows"]), ("skipped", "law_check_failed", []))

    def test_cancel_stops_the_work(self):
        with self.assertRaises(StudioCancelled):
            self.check(lambda _context: Law(), generate=Model(law_names=StudioCancelled()))


class ExportTests(unittest.TestCase):
    def test_document_uses_words_not_codes(self):
        self.assertEqual(RELATION_LABEL["unchecked"], "대조하지 못함")
        for reason in ("no_law_connection", "no_law_articles", "law_server_failed", "law_model_failed", "law_check_failed"):
            text = str(authored_appendix({"title": "계약서", "sections": [], "coverage": [], "notice": "", "assumptions": [], "open_items": [], "style": "contract", "checks": [
                {"id": "law_crosscheck", "title": "법령 대조표", "status": "skipped", "reason": reason, "rows": []}]}, []))
            self.assertIn("법령 대조표", text)
            self.assertNotIn(reason, text)


if __name__ == "__main__":
    unittest.main()
