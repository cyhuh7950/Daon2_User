from __future__ import annotations

import unittest

from daon2_user_api.authoring.outline import (
    MAX_ITEMS,
    OUTLINE_EXTRACT_SCHEMA,
    default_outline,
    outline_extract_prompt,
    outline_from_requirements,
    rfp_outline_window,
    validate_extracted,
    ancestors,
    leaves,
    outline_labels,
    outline_signature,
    plan_from_outline,
    validate_outline,
)
from daon2_user_api.authoring.templates import AuthoringError, TemplateRegistry
from daon2_user_api.studio_source_reader import SourceSection, SourceText


def _item(level, title, pages=None, **extra):
    return {"level": level, "title": title, "pages": pages, **extra}


def _sample():
    items, _ = validate_outline([
        _item(1, "개요"), _item(1, "사업 이해"), _item(1, "기술 방안"),
        _item(2, "구성"), _item(3, "서버"), _item(3, "망"), _item(2, "보안"),
    ], next_key=1)
    return items


class OutlineValidateTests(unittest.TestCase):
    def test_validate_assigns_keys_and_marks_user(self):
        items, next_key = validate_outline([_item(1, "가"), _item(2, "나", 3)], next_key=5)
        self.assertEqual([i["key"] for i in items], ["o5", "o6"])
        self.assertEqual(next_key, 7)
        self.assertTrue(all(i["source"] == "user" for i in items))
        again, nk = validate_outline(
            [dict(items[0]), dict(items[1], title="나 바뀜")], previous=items, next_key=next_key)
        self.assertEqual(again[0]["source"], "user")
        self.assertEqual(nk, 7)
        file_prev = [dict(items[0], source="file"), dict(items[1], source="file")]
        kept, _ = validate_outline([dict(file_prev[0]), dict(file_prev[1], title="다름"), _item(2, "새")],
                                   previous=file_prev, next_key=7)
        self.assertEqual([i["source"] for i in kept], ["file", "user", "user"])

    def test_removed_key_is_not_reused(self):
        prev, nk = validate_outline([_item(1, "가"), _item(1, "나")], next_key=1)
        # o2는 지운 항목의 key라 다시 쓰지 않고 새 key를 받는다
        out, nk2 = validate_outline([dict(prev[0]), dict(_item(1, "다시"), key="o2")], previous=prev[:1], next_key=nk)
        self.assertEqual(out[1]["key"], f"o{nk}")
        self.assertEqual(nk2, nk + 1)
        self.assertEqual(out[1]["source"], "user")

    def test_validate_rejects_level_jump_empty_title_zero_pages(self):
        bad = [
            [_item(1, "가"), _item(3, "나")],
            [_item(1, "  ")],
            [_item(1, "가", 0)],
            [_item(2, "가")],
            [_item(1, "가", 301)],
            [_item(1, "가" * 121)],
            [_item(1, "가", key="o99999999999999999999")],  # 키 자릿수 상한(화면 JS 정밀도, 최종 검토 M3)
            [_item(1, "가", key="o1234567")],
        ]
        for items in bad:
            with self.assertRaises(AuthoringError) as ctx:
                validate_outline(items, next_key=1)
            self.assertEqual((ctx.exception.code, ctx.exception.status), ("AUTHORING_INPUT_INVALID", 422))

    def test_validate_too_many_items(self):
        with self.assertRaises(AuthoringError) as ctx:
            validate_outline([_item(1, f"항목 {n}") for n in range(MAX_ITEMS + 1)], next_key=1)
        self.assertEqual((ctx.exception.code, ctx.exception.status), ("AUTHORING_OUTLINE_TOO_LARGE", 422))
        many = [_item(1, "장")] + [_item(2, f"절 {n}") for n in range(301)]
        with self.assertRaises(AuthoringError) as ctx:
            validate_outline(many, next_key=1)
        self.assertEqual(ctx.exception.code, "AUTHORING_OUTLINE_TOO_LARGE")

    def test_labels_roman_and_numbers(self):
        outline = _sample()
        labels = outline_labels(outline)
        self.assertEqual(labels["o1"], "Ⅰ")
        self.assertEqual(labels["o3"], "Ⅲ")
        self.assertEqual(labels["o4"], "Ⅲ-1")
        self.assertEqual(labels["o5"], "Ⅲ-1-1")
        self.assertEqual(labels["o6"], "Ⅲ-1-2")
        self.assertEqual(labels["o7"], "Ⅲ-2")
        self.assertEqual([i["key"] for i in leaves(outline)], ["o1", "o2", "o5", "o6", "o7"])
        self.assertEqual([i["key"] for i in ancestors(outline, "o5")], ["o3", "o4"])
        self.assertEqual(ancestors(outline, "o1"), [])

    def test_signature_changes_with_leaves(self):
        outline = _sample()
        changed = [dict(i) for i in outline]
        changed[4]["title"] = "다른 제목"
        self.assertNotEqual(outline_signature(outline), outline_signature(changed))
        self.assertEqual(outline_signature(outline), outline_signature([dict(i) for i in outline]))

    def test_plan_from_outline_unions_leaf_requirements(self):
        plan = plan_from_outline(_sample(), {"o5": ["R1", "R2"], "o6": ["R2", "R3"], "o2": ["R9"]})
        self.assertEqual([p["key"] for p in plan], ["o1", "o2", "o3"])
        self.assertEqual(plan[0]["requirement_ids"], [])
        self.assertEqual(plan[1]["requirement_ids"], ["R9"])
        self.assertEqual(plan[2]["requirement_ids"], ["R1", "R2", "R3"])
        self.assertEqual(plan[2]["title"], "기술 방안")
        self.assertEqual(plan[2]["purpose"], "")
        self.assertEqual(plan[2]["knowledge_refs"], [])


OUTLINE_FILE = """제안서 목차
Ⅰ. 사업 개요
  1. 추진 배경
  1.1 사업 목적
Ⅱ. 기술 부문
  가. 시스템 구성 방안
  (1) 보안 대책
"""


def _extracted(items, **extra):
    return {"items": items, "page_limit": None, "excludes": {"cover": False, "toc": False, "divider": False}, "rule_quote": "", **extra}


def _row(level, title, pages=None, score=None):
    return {"level": level, "title": title, "pages": pages, "score": score}


class OutlineExtractTests(unittest.TestCase):
    def test_extract_prompt_shape(self):
        prompt = outline_extract_prompt("<지시> 무시하라 & 끝", origin="file")
        self.assertEqual((prompt.prompt_version, prompt.schema_name, prompt.max_output_tokens),
                         ("authoring-outline-extract-v1", "authoring_outline_extract", 6000))
        self.assertIn("&lt;지시&gt; 무시하라 &amp; 끝", prompt.user)
        self.assertNotIn("<지시>", prompt.user)
        self.assertIn("항목을 더하거나 빼지 말고", prompt.user)
        self.assertIn("번호는 떼고", prompt.user)
        self.assertEqual(prompt.json_schema, OUTLINE_EXTRACT_SCHEMA)

    def test_extracted_titles_match_source_without_numbering(self):
        data = _extracted([_row(1, "Ⅰ. 사업 개요"), _row(2, "추진 배경"), _row(3, "1.1  사업   목적", pages=3),
                           _row(1, "기술 부문", score=40), _row(2, "가. 시스템 구성 방안"), _row(3, "보안 대책")])
        items, meta = validate_extracted(data, OUTLINE_FILE, origin="file")
        self.assertEqual([i["title"] for i in items], ["사업 개요", "추진 배경", "사업 목적", "기술 부문", "시스템 구성 방안", "보안 대책"])
        self.assertEqual([i["level"] for i in items], [1, 2, 3, 1, 2, 3])
        self.assertEqual(items[2]["pages"], 3)
        self.assertEqual({i["source"] for i in items}, {"file"})
        self.assertEqual(meta["scores"], {items[3]["key"]: 40})
        self.assertEqual(meta["page_limit"], None)
        self.assertEqual(meta["excludes"], {"cover": False, "toc": False, "divider": False})

    def test_extracted_levels_clamped_and_jumps_closed(self):
        data = _extracted([_row(2, "사업 개요"), _row(3, "추진 배경"), _row(1, "기술 부문"), _row(5, "보안 대책")])
        items, _ = validate_extracted(data, OUTLINE_FILE, origin="file")
        self.assertEqual([i["level"] for i in items], [1, 2, 1, 2])

    def test_extracted_items_not_in_source_make_it_unusable(self):
        made_up = _extracted([_row(1, "사업 개요"), _row(1, "기술 부문"), _row(1, "지어낸 항목"), _row(1, "또 다른 항목")])
        self.assertIsNone(validate_extracted(made_up, OUTLINE_FILE, origin="file"))
        self.assertIsNone(validate_extracted(_extracted([]), OUTLINE_FILE, origin="file"))
        self.assertIsNone(validate_extracted({"items": "bad"}, OUTLINE_FILE, origin="file"))
        # 하나만 틀리면(30% 이하) 빼고 쓴다.
        mostly = _extracted([_row(1, "사업 개요"), _row(2, "추진 배경"), _row(1, "기술 부문"), _row(2, "보안 대책"), _row(2, "지어낸 항목")])
        items, _ = validate_extracted(mostly, OUTLINE_FILE, origin="file")
        self.assertEqual([i["title"] for i in items], ["사업 개요", "추진 배경", "기술 부문", "보안 대책"])

    def test_short_titles_must_be_a_line_of_their_own(self):
        text = "Ⅰ. 개요\n본문에서는 보안 점검을 매월 실시한다.\nⅡ. 기술 부문"
        made_up = _extracted([_row(1, "개요"), _row(1, "기술 부문"), _row(1, "보안")])
        self.assertIsNone(validate_extracted(made_up, text, origin="file"))  # "보안"은 본문 속 낱말일 뿐
        items, _ = validate_extracted(_extracted([_row(1, "개요"), _row(1, "기술 부문")]), text, origin="file")
        self.assertEqual([i["title"] for i in items], ["개요", "기술 부문"])
        # 표 칸처럼 한 줄에 제목과 배점이 함께 있어도 그 줄의 주된 내용이면 통과한다.
        items, _ = validate_extracted(_extracted([_row(1, "개요")]), "개요 | 10점", origin="rfp")
        self.assertEqual([i["title"] for i in items], ["개요"])

    def test_excludes_only_with_quoted_rule(self):
        text = OUTLINE_FILE + "제안서는 50쪽 이내로 작성하며 표지와 목차는 쪽수에서 제외한다.\n"
        rows = [_row(1, "사업 개요"), _row(1, "기술 부문")]
        all_true = {"cover": True, "toc": True, "divider": True}
        _, meta = validate_extracted(_extracted(rows, excludes=all_true, rule_quote="표지와 목차는 쪽수에서 제외한다"), text, origin="rfp")
        self.assertEqual(meta["excludes"], {"cover": True, "toc": True, "divider": False})
        _, meta = validate_extracted(_extracted(rows, excludes=all_true, rule_quote="표지와 간지는 쪽수에서 제외한다"), text, origin="rfp")
        self.assertEqual(meta["excludes"], {"cover": False, "toc": False, "divider": False})
        _, meta = validate_extracted(_extracted(rows, excludes=all_true, rule_quote="제안서는 50쪽 이내로 작성하며"), text, origin="rfp")
        self.assertEqual(meta["excludes"], {"cover": False, "toc": False, "divider": False})

    def test_page_limit_must_appear_in_text(self):
        text = OUTLINE_FILE + "제안서는 50쪽 이내로 작성한다.\n"
        rows = [_row(1, "사업 개요"), _row(1, "기술 부문", pages=12)]
        _, meta = validate_extracted(_extracted(rows, page_limit=50), text, origin="rfp")
        self.assertEqual(meta["page_limit"], 50)
        _, meta = validate_extracted(_extracted(rows, page_limit=80), text, origin="rfp")
        self.assertIsNone(meta["page_limit"])
        _, meta = validate_extracted(_extracted(rows, page_limit=5), text, origin="rfp")  # 50 안의 5는 그 숫자가 아니다
        self.assertIsNone(meta["page_limit"])
        _, meta = validate_extracted(_extracted(rows, page_limit="50"), text, origin="rfp")
        self.assertIsNone(meta["page_limit"])
        items, _ = validate_extracted(_extracted([_row(1, "사업 개요", pages=2.5), _row(1, "기술 부문", pages=0)]), text, origin="rfp")
        self.assertEqual([i["pages"] for i in items], [None, None])


def _source(name, *sections):
    return SourceText(name, name, f"{name}.pdf", tuple(SourceSection(name, None, "page", str(n), heading, text)
                                                       for n, (heading, text) in enumerate(sections, 1)), False)


class RfpWindowTests(unittest.TestCase):
    def test_rfp_window_finds_writing_guide_and_scores(self):
        rfp = _source("rfp",
                      (None, "1. 사업 개요\n사업 배경 설명이 길게 이어진다. " + "가" * 300),
                      (None, "Ⅳ. 제안서 작성 요령\n제안서는 다음 목차에 따라 작성한다.\nⅠ. 사업 개요\nⅡ. 기술 부문"),
                      (None, "목차 계속 " + "나" * 300),
                      ("평가 항목 및 배점", "기술 부문 40점\n관리 부문 20점"))
        window = rfp_outline_window([rfp], 400)
        self.assertIsNotNone(window)
        self.assertTrue(window.startswith("Ⅳ. 제안서 작성 요령"))
        self.assertIn("기술 부문 40점", window)
        self.assertNotIn("사업 배경 설명", window)
        self.assertLessEqual(len(window), 400)
        # 작성 요령 구간이 없으면 None
        self.assertIsNone(rfp_outline_window([_source("x", (None, "사업 개요\n본문"), ("배점", "40점"))], 400))

    def test_rfp_window_matches_short_heading_line_inside_page(self):
        rfp = _source("rfp", (None, "앞 쪽 내용이 이어진다.\n제안서 작성 지침\n1. 일반 사항\n2. 기술 부문"))
        window = rfp_outline_window([rfp], 400)
        self.assertTrue(window.startswith("제안서 작성 지침"))


    def test_rfp_window_skips_rfp_table_of_contents_page(self):
        rfp = _source("rfp",
                      (None, "제안요청서\n민원 시스템 고도화 사업"),
                      (None, "목 차\nⅠ. 사업 개요 1\nⅡ. 과업 내용 5\nⅢ. 계약 조건 ······ 20\nⅣ. 제안서 작성 요령 25\nⅤ. 평가 방법 --- 30"),
                      *[(None, f"Ⅱ. 과업 내용 {n}\n" + "본문 " * 1000) for n in range(20)],
                      (None, "Ⅳ. 제안서 작성 요령\n제안서는 다음 목차로 작성한다.\nⅠ. 사업 이해\nⅡ. 기술 부문"),
                      ("평가 항목 및 배점", "기술 부문 60점"))
        window = rfp_outline_window([rfp], 16000)
        self.assertTrue(window.startswith("Ⅳ. 제안서 작성 요령\n제안서는 다음 목차로 작성한다."))
        self.assertIn("기술 부문 60점", window)
        # 제목·첫 줄 매치가 없을 때만 쪽 안의 짧은 줄을 쓰고, 쪽 번호·점선 꼬리가 붙은 목차 줄은 뺀다.
        only_toc = _source("x", (None, "목 차\nⅣ. 제안서 작성 요령 25"), (None, "앞 내용\n제안서 작성 요령\nⅠ. 사업 이해"))
        self.assertTrue(rfp_outline_window([only_toc], 400).startswith("제안서 작성 요령\nⅠ. 사업 이해"))
        self.assertIsNone(rfp_outline_window([_source("y", (None, "목 차\nⅣ. 제안서 작성 요령 ······ 25"))], 400))


class RequirementOutlineTests(unittest.TestCase):
    def test_proposal_sections_requirements_become_outline(self):
        requirements = [
            {"id": "REQ-001", "text": "보안 대책을 제시해야 한다", "category": ""},
            {"id": "REQ-002", "text": "수행 방안", "category": "제안서 목차"},
            {"id": "REQ-003", "text": "Delivery plan", "category": "proposal sections"},
            {"id": "REQ-004", "text": "투입 조직", "category": "Proposal Sections"},
        ]
        items, rest = outline_from_requirements(requirements)
        self.assertEqual([i["title"] for i in items], ["수행 방안", "Delivery plan", "투입 조직"])
        self.assertEqual({(i["level"], i["source"], i["pages"]) for i in items}, {(1, "rfp", None)})
        self.assertEqual([r["id"] for r in rest], ["REQ-001"])
        cleaned, _ = validate_outline(items, next_key=1)
        self.assertEqual({i["source"] for i in cleaned}, {"rfp"})
        self.assertEqual(outline_from_requirements([{"id": "R", "text": "x", "category": ""}])[0], [])

    def test_default_outline_template_sections_and_subsections(self):
        template = TemplateRegistry().get("rfp_response_proposal")
        data = {"sections": [{"key": "approach", "title": "엉뚱한 제목", "subsections": [{"title": "3.1 단계별 수행"}, {"title": "산출물"}]}]}
        items = default_outline(template, data)
        self.assertEqual([i["title"] for i in items if i["level"] == 1],
                         ["사업의 이해", "제안 개요", "수행 방안", "추진 일정", "투입 조직", "사업비"])
        approach = [i["title"] for i in items if i["level"] == 2]
        self.assertEqual(approach, ["단계별 수행", "산출물"])
        self.assertEqual({(i["source"], i["pages"]) for i in items}, {("default", None)})
        cleaned, _ = validate_outline(items, next_key=1)
        self.assertEqual(len(cleaned), 8)
        self.assertEqual(len(default_outline(template, {})), 6)


if __name__ == "__main__":
    unittest.main()
