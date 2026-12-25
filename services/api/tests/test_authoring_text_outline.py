"""목차 도구가 없는 지식 서버: 전문에서 제목을 찾아 절을 만든다(F5-03)."""
from __future__ import annotations

import unittest
from types import SimpleNamespace
from unittest import mock

from daon2_user_api.authoring.pipeline import KnowledgeCollector, MAX_KNOWLEDGE_PASSAGES
from daon2_user_api.authoring.session import AuthoringError
from daon2_user_api.authoring.text_outline import pick_sections, text_sections
from daon2_user_api.knowledge_connector_service import ConnectorContext
from daon2_user_api.mcp_client import McpError

BODY = "이 조항의 본문이다. 정한 바에 따라 회사와 계약자는 의무를 진다."


def blocks(*pages):
    return [{"block_id": f"b{i}", "page_no": i, "text": text} for i, text in enumerate(pages, start=1)]


TERMS = blocks(
    "목 차\n제1조 [목적] 3\n제2조 [용어의 정의] 3\n제3조 [보험금의 지급사유] 4",
    f"제1관 목적 및 용어의 정의\n제1조 [목적]\n{BODY}\n제2조 [용어의 정의]\n{BODY}",
    f"앞 조항에서 이어지는 글\n제2조(용어의 정의)에 따라 정한다.\n제2관 보험금의 지급\n제3조 [보험금의 지급사유]\n{BODY}\n제3조의2 [보험금을 지급하지 않는 사유]\n{BODY}",
    f"제4조 (계약의 해지)\n1. 첫째 항목이다\n2. 둘째 항목이다\n{BODY}")


class TextOutlineTests(unittest.TestCase):
    def test_articles_are_found_with_their_chapter_and_page(self):
        found = text_sections(TERMS)
        self.assertEqual([(s.title, s.chapter, s.page, s.block_id) for s in found], [
            ("제1조 [목적]", "제1관 목적 및 용어의 정의", 2, "b2"), ("제2조 [용어의 정의]", "제1관 목적 및 용어의 정의", 2, "b2"),
            ("제3조 [보험금의 지급사유]", "제2관 보험금의 지급", 3, "b3"), ("제3조의2 [보험금을 지급하지 않는 사유]", "제2관 보험금의 지급", 3, "b3"),
            ("제4조 (계약의 해지)", "제2관 보험금의 지급", 4, "b4")])

    def test_a_section_keeps_text_that_runs_over_the_page(self):
        second = text_sections(TERMS)[1]
        self.assertIn("앞 조항에서 이어지는 글\n제2조(용어의 정의)에 따라 정한다.", second.text)  # 본문 속 조 인용은 제목이 아니다
        self.assertNotIn("제2관", second.text)

    def test_contents_pages_do_not_become_sections(self):
        self.assertFalse(any(s.page == 1 for s in text_sections(TERMS)))

    def test_contents_with_page_numbers_on_their_own_line_are_skipped(self):
        contents = "제1조 [목적]\n3\n제2조 [보험료의 납입이 연체되는 경우\n납입최고와 계약의 해지]\n19\n제3조 [예금보험]\n24\n[별표1] 보험금 지급기준표\n25"
        guide = "제1조 [목적]\nhttps://example.test/1\n제2조 [정의]\nhttps://example.test/2\n제3조 [지급]\nhttps://example.test/3\n안내 글이 길게 이어진다. 조항의 본문이 아니다."
        found = text_sections(blocks(contents, guide, "별첨 안내 글이다. 조항이 아니다.", f"제1조 [목적]\n{BODY}", f"제2조 [정의]\n{BODY}"))
        self.assertEqual([(s.title, s.page, s.text) for s in found], [("제1조 [목적]", 4, BODY), ("제2조 [정의]", 5, BODY)])

    def test_a_path_line_repeated_on_every_page_names_the_section(self):
        path = "Ⅴ. 프로젝트 관리 > 2. 일정계획 > 1. 총괄 일정"
        found = text_sections(blocks(f"{path}\n{BODY}", f"{path}\n이어지는 둘째 쪽이다.", f"Ⅵ. 프로젝트 지원 > 1. 품질보증\n{BODY}"))
        self.assertEqual([(s.title, s.page) for s in found], [("1. 총괄 일정", 1), ("1. 품질보증", 3)])
        self.assertIn("이어지는 둘째 쪽이다.", found[0].text)
        self.assertEqual([s.page for s in pick_sections(found, ["일정계획"], 5)], [1])

    def test_article_titles_without_brackets(self):
        text = f"제 1 조 목적\n{BODY}\n제 5 조 제2항에 따라 지급한다\n제 6 조 및 제 7 조\n제 1 조의 2 보험금의 지급사유\n{BODY}\n제 3 조 회사는 이 계약에서 정한 돈을 지급한다."
        found = text_sections(blocks(text, f"제 2 조 용어의 정의\n{BODY}"))
        self.assertEqual([s.title for s in found], ["제 1 조 목적", "제 1 조의 2 보험금의 지급사유", "제 2 조 용어의 정의"])
        self.assertIn("제 5 조 제2항에 따라 지급한다", found[0].text)

    def test_a_guide_page_that_only_points_at_articles_is_skipped(self):
        guide = "상황별 목차 안내\n청약을 철회하고 싶어요\n제2조(청약의 철회)\n계약을 해지하고 싶어요\n제33조(계약자의 임의해지)\n주소가 바뀌었어요\n제11조(주소변경통지)\n보험나이는 어떻게 계산하나요"
        found = text_sections(blocks(guide, f"제1조(목적)\n{BODY}", f"제2조(청약의 철회)\n{BODY}"))
        self.assertEqual([(s.title, s.page) for s in found], [("제1조(목적)", 2), ("제2조(청약의 철회)", 3)])

    def test_a_real_page_with_numbers_on_their_own_lines_is_kept(self):
        page = "\n".join(f"제 {n} 조 {title}\n{BODY}\n{BODY}\n{BODY}\n{n}" for n, title in enumerate(("목적", "제1회 보험료의 납입", "회사의 손해배상책임"), start=1))
        self.assertEqual([s.title for s in text_sections(blocks(page))], ["제 1 조 목적", "제 2 조 제1회 보험료의 납입", "제 3 조 회사의 손해배상책임"])

    def test_an_annex_is_not_the_body_of_the_last_article(self):
        for start in ("[별표1] 보험금 지급기준표", "별표1", "<별지 2>"):
            with self.subTest(start):
                found = text_sections(blocks(f"제1조 [예금보험]\n{BODY}\n{start}\n표의 글이 길게 이어진다. 조항의 본문이 아니다."))
                self.assertEqual([(s.title, s.text) for s in found], [("제1조 [예금보험]", BODY)])

    def test_numbered_items_inside_articles_are_not_titles(self):
        self.assertIn("1. 첫째 항목이다", text_sections(TERMS)[-1].text)

    def test_a_proposal_uses_its_numbered_titles(self):
        found = text_sections(blocks("목차\nⅠ. 사업개요 ..... 3\n1. 추진배경 ..... 3", f"Ⅰ. 사업개요\n1. 추진\uf000배경\n{BODY}\n1.1 추진\uf000목표\n{BODY}", f"Ⅱ. 수행 방안\n2. 일정계획\n{BODY}"))
        self.assertEqual([(s.title, s.chapter) for s in found], [("1. 추진 배경", "Ⅰ. 사업개요"), ("1.1 추진 목표", "Ⅰ. 사업개요"), ("2. 일정계획", "Ⅱ. 수행 방안")])

    def test_text_without_titles_has_no_sections(self):
        self.assertEqual(text_sections(blocks("제목이 없는 글이다.")), [])
        self.assertEqual(text_sections([]), [])

    def test_every_hint_gets_a_share_in_document_order(self):
        sections = text_sections(blocks(*(f"제{n}조 [보험금의 지급 {n}]\n{BODY}" for n in range(1, 60)), f"제60조 [분쟁의 조정]\n{BODY}"))
        picked = pick_sections(sections, ["지급", "분쟁"], 10)
        self.assertEqual(len(picked), 10)
        self.assertEqual(picked[-1].title, "제60조 [분쟁의 조정]")
        self.assertEqual([s.page for s in picked], sorted(s.page for s in picked))
        self.assertEqual(pick_sections(sections, ["없는 말"], 10), [])
        self.assertEqual(len(pick_sections(sections, [], 10)), 10)

    def test_hints_ignore_spacing(self):
        sections = text_sections(blocks(f"제1조 [보험금의지급사유]\n{BODY}"))
        self.assertEqual(len(pick_sections(sections, ["보험금의 지급"], 5)), 1)


class Connector:
    """목차 도구 없이 전문만 주는 실제 서버 모양."""

    def __init__(self, pages, tools=("get_document_text", "list_approved_documents")):
        self.pages, self.tools, self.calls = pages, tools, []

    def list(self, context):
        return [{"connector_id": "kc", "allowed_tools": list(self.tools)}]

    def tool_limit(self, context, connector_id, tool):
        return 50

    def call(self, context, connector_id, tool, arguments):
        self.calls.append((tool, dict(arguments)))
        if tool != "get_document_text":
            raise McpError("MCP_TOOL_NOT_ALLOWED")
        page = self.pages.pop(0) if len(self.pages) > 1 else self.pages[0]
        if isinstance(page, Exception):
            raise page
        return SimpleNamespace(structured={"document_id": arguments["document_id"], "document_name": "약관", "version_id": "v1", "run_id": "r1", **page})


TEMPLATE = SimpleNamespace(inputs=[{"key": "base_terms", "kind": "knowledge_ref"}], sections=[{"knowledge_hints": ["지급"]}, {"knowledge_hints": ["해지"]}])
INPUTS = {"base_terms": {"connector_id": "kc", "project_id": "p", "work_package_id": "w", "document_ids": ["doc-1"]}}


class CollectorTests(unittest.TestCase):
    def collect(self, connector):
        return KnowledgeCollector(connector).collect(ConnectorContext("t", "u"), TEMPLATE, INPUTS)

    def test_sections_are_read_from_the_full_text(self):
        connector = Connector([{"blocks": TERMS[:2], "next_cursor": "c1"}, {"blocks": TERMS[2:], "next_cursor": None}])
        passages, warnings = self.collect(connector)
        self.assertEqual(warnings, [])
        self.assertEqual([p["heading"] for p in passages], ["제3조 [보험금의 지급사유]", "제3조의2 [보험금을 지급하지 않는 사유]", "제4조 (계약의 해지)"])
        self.assertEqual([p["ref"] for p in passages], ["K1", "K2", "K3"])
        first = passages[0]
        self.assertEqual((first["version_id"], first["block_id"], first["page"], first["tool"], first["input_key"]), ("v1", "b3", 3, "get_document_text", "base_terms"))
        self.assertIn(BODY, first["text"])
        self.assertEqual(connector.calls, [("get_document_text", {"document_id": "doc-1", "limit": 50}), ("get_document_text", {"document_id": "doc-1", "limit": 50, "cursor": "c1"})])

    def test_a_document_that_changes_while_reading_is_not_mixed(self):
        connector = Connector([{"blocks": TERMS[:2], "next_cursor": "c1"}, {"blocks": TERMS[2:], "next_cursor": None, "run_id": "r2"}])
        with self.assertRaises(AuthoringError):
            self.collect(connector)

    def test_a_document_without_titles_is_reported(self):
        with self.assertRaises(AuthoringError) as failed:
            self.collect(Connector([{"blocks": blocks("제목 없는 글"), "next_cursor": None}]))
        self.assertEqual(failed.exception.code, "AUTHORING_KNOWLEDGE_UNAVAILABLE")

    def test_the_start_is_used_when_no_title_matches_the_template(self):
        passages, _ = self.collect(Connector([{"blocks": blocks(f"제1조 [목적]\n{BODY}", f"제2조 [정의]\n{BODY}"), "next_cursor": None}]))
        self.assertEqual([p["heading"] for p in passages], ["제1조 [목적]", "제2조 [정의]"])

    def test_a_long_section_is_split_not_cut(self):
        long = "\n".join(f"{n}번째 줄의 내용이다. 약속한 지급 기준을 적는다." for n in range(120))
        passages, _ = self.collect(Connector([{"blocks": blocks(f"제1조 [보험금의 지급]\n{long}"), "next_cursor": None}]))
        self.assertGreater(len(passages), 1)
        self.assertEqual("\n".join(p["text"] for p in passages), long)

    def test_one_very_long_section_does_not_push_out_the_others(self):
        long = "\n".join(f"{n}번째 줄의 내용이다. 약속한 지급 기준을 적는다." for n in range(3000))
        passages, warnings = self.collect(Connector([{"blocks": blocks(f"제1조 [보험금의 지급]\n{long}", f"제2조 [계약의 해지]\n{BODY}"), "next_cursor": None}]))
        self.assertEqual((passages[-1]["heading"], len(passages), warnings), ("제2조 [계약의 해지]", MAX_KNOWLEDGE_PASSAGES // 4 + 1, ["KNOWLEDGE_TRUNCATED"]))

    def test_the_call_limit_is_waited_for(self):
        with mock.patch("daon2_user_api.authoring.pipeline.time.sleep") as sleep:
            passages, _ = self.collect(Connector([McpError("LIMIT_EXCEEDED", retryable=True), {"blocks": TERMS, "next_cursor": None}]))
        self.assertTrue(passages)
        sleep.assert_called_once()

    def test_too_many_sections_are_cut_with_a_notice(self):
        many = blocks(*(f"제{n}조 [보험금의 지급 {n}]\n{BODY}" for n in range(1, 80)))
        passages, warnings = self.collect(Connector([{"blocks": many, "next_cursor": None}]))
        self.assertEqual((len(passages), warnings), (MAX_KNOWLEDGE_PASSAGES, ["KNOWLEDGE_TRUNCATED"]))


if __name__ == "__main__":
    unittest.main()
