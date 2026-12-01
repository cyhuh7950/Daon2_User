"""WO-N11 ② 작업 1: 학습 문서 문체 통계·예시·장절 목록."""

from __future__ import annotations

import unittest

from daon2_user_api.authoring.style_profile import (
    banned_terms, mask, outline, pick_examples, sentence_ending, split_sentences, style_stats,
)
from daon2_user_api.studio_source_reader import SourceSection


def section(text, *, kind="section", heading=None, n=1):
    return SourceSection("v1", f"e{n}", kind, str(n), heading, text)


class StyleProfileTests(unittest.TestCase):
    def test_sentence_ending_categories(self):
        cases = {"매월 보고한다.": "da", "매월 보고합니다.": "nida", "보고함.": "noun",
                 "검토 완료임": "noun", "확인해요.": "yo", "Report monthly.": "other"}
        for text, key in cases.items():
            self.assertEqual(sentence_ending(text), key, text)

    def test_stats_counts_numbering_and_bullets(self):
        text = "제1조(목적)\n1. 가나다\n1) 라마바\n가. 사아자\n① 차카타\nⅠ. 파하\n• 하나\n• 둘\n- 셋"
        stats = style_stats([section(text)], slides=False)
        for key in ("article", "decimal_dot", "decimal_paren", "hangul_dot", "circled", "roman"):
            self.assertEqual(stats["numbering"].get(key), 1, key)
        self.assertEqual(stats["bullets"], {"•": 2, "-": 1})
        self.assertNotIn("bullets_per_slide", stats)

    def test_slide_stats_only_for_slides(self):
        slides = [section("제목\n• a\n• b\n• c", kind="pptx_slide", n=1), section("제목\n• d", kind="pptx_slide", n=2)]
        stats = style_stats(slides, slides=True)
        self.assertEqual(stats["bullets_per_slide"], 2.0)
        self.assertIn("bullet_chars", stats)
        self.assertNotIn("bullets_per_slide", style_stats(slides, slides=False))

    def test_examples_mask_filename_words_and_digits(self):
        banned = banned_terms(["한빛공사_2024_제안서.pptx"])
        self.assertIn("한빛공사", banned)
        secs = [section("한빛공사는 2024년 품질 계획을 매월 보고합니다. 품질 계획을 성실하게 수립하여 운영합니다.")]
        stats = style_stats(secs, slides=False)
        examples = pick_examples(secs, stats["endings"], banned)
        self.assertTrue(examples)
        for ex in examples:
            self.assertNotIn("한빛공사", ex)
            self.assertNotIn("2024", ex)
        self.assertNotIn("2024", mask("한빛공사는 2024년", banned))
        self.assertIn("○", mask("123년", banned))

    def test_short_or_mixed_text_still_profiles(self):
        text = "We deliver weekly reports to the team. 품질 계획을 매월 보고합니다. Status is green. 일정은 지연 없이 진행함."
        secs = [section(text)]
        stats = style_stats(secs, slides=False)
        self.assertAlmostEqual(sum(stats["endings"].values()), 1.0, delta=0.01)
        self.assertLessEqual(len(pick_examples(secs, stats["endings"], [])), 2)
        self.assertEqual(style_stats([], slides=False)["endings"], {})

    def test_outline_keeps_numbering_and_order(self):
        secs = [section("1. 추진 배경\n일반 문장입니다.\n가. 현황", heading="제1장 사업 개요")]
        self.assertEqual(outline(secs, []), ["제1장 사업 개요", "1. 추진 배경", "가. 현황"])

    def test_mask_removes_mixed_filename_words_before_digits(self):
        banned = banned_terms(["KT2024_한빛2024_제안서.pptx"])
        out = mask("KT2024 사업 한빛2024", banned)
        self.assertNotIn("KT", out)
        self.assertNotIn("한빛", out)
        out = mask("한빛공사는 매월 보고한다.", banned_terms(["한빛공사(주)_제안서.pptx"]))
        self.assertNotIn("한빛공사", out)

    def test_title_lines_do_not_count_in_endings(self):
        secs = [section("사업 개요" + chr(10) + "필요" + chr(10) + "매월 보고합니다." + chr(10) + "품질을 관리합니다.")]
        stats = style_stats(secs, slides=False)
        self.assertEqual(stats["endings"], {"nida": 1.0})

    def test_unpunctuated_lines_count_only_nida_or_da(self):
        bullets = [section("• 사업 개요"+chr(10)+"• 필요"+chr(10)+"• 매월 보고한다"+chr(10)+"• 품질 관리 방안")]
        self.assertEqual(style_stats(bullets, slides=False)["endings"], {"da": 1.0})
        plain = [section("매월 보고한다"+chr(10)+"품질을 확인함")]
        self.assertEqual(style_stats(plain, slides=False)["endings"], {"da": 1.0})
        self.assertEqual(mask("2024년", banned_terms(["한빛공사_2024_제안서.pptx"])), "년")

    def test_ending_ignores_citation_and_colon(self):
        for text in ("보고합니다:", "보고합니다.[S1]", "보고합니다. [S1]", "보고합니까?", "보고합니다.[K2]"):
            self.assertEqual(sentence_ending(text), "nida", text)

    def test_split_sentences_strips_bullets(self):
        self.assertEqual(split_sentences("• 보고한다.\n- 확인한다. 끝낸다?"), ["보고한다.", "확인한다.", "끝낸다?"])


if __name__ == "__main__":
    unittest.main()
