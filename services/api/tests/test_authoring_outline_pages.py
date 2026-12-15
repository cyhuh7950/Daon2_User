from __future__ import annotations

import unittest

from daon2_user_api.authoring.outline import validate_outline
from daon2_user_api.authoring.outline_pages import allocate, estimate, fixed_pages, outline_units, session_allocate
from daon2_user_api.authoring.templates import AuthoringError

NONE = {"cover": False, "toc": False, "divider": False}


def _outline(rows):
    items, _ = validate_outline([{"level": lv, "title": t, "pages": p} for lv, t, p in rows], next_key=1)
    return items


class FixedPagesTests(unittest.TestCase):
    def test_fixed_pages_ppt_and_docx(self):
        outline = _outline([(1, "가", None), (1, "나", None), (1, "다", None)])
        self.assertEqual(fixed_pages(outline, "pptx", NONE), {"cover": 1, "toc": 1, "divider": 3})
        self.assertEqual(fixed_pages(outline, "docx", NONE), {"cover": 1, "toc": 1, "divider": 0})

    def test_fixed_pages_agenda_two_slides(self):
        outline = _outline([(1, f"장 {n}", None) for n in range(9)])
        self.assertEqual(fixed_pages(outline, "pptx", NONE)["toc"], 2)

    def test_fixed_pages_excluded(self):
        outline = _outline([(1, "가", None)])
        self.assertEqual(fixed_pages(outline, "pptx", {"cover": True, "toc": True, "divider": False}),
                         {"cover": 0, "toc": 0, "divider": 1})


class RequirementPagesTests(unittest.TestCase):
    """화면 packages/ui/src/authoring-outline.js의 allocateOutline과 같은 값."""

    def test_pages_move_to_items_with_many_requirements(self):
        outline = _outline([(1, "A", None), (1, "B", None), (1, "C", 4), (1, "D", None)])
        meta = {"requirement_counts": {"o1": 20, "o2": 0, "o3": 30, "o4": 6}}
        # 고정 6, 목표 19 -> 본문 13, C 4, 남은 9를 3씩. A는 20건이라 4장이 필요해 남는 잎에서 받는다(목표·정한 장은 그대로)
        self.assertEqual(session_allocate(outline, {}, "pptx", 19), ({"o1": 3, "o2": 3, "o3": 4, "o4": 3}, 19))
        self.assertEqual(session_allocate(outline, meta, "pptx", 19), ({"o1": 4, "o2": 2, "o3": 4, "o4": 3}, 19))
        self.assertEqual(session_allocate(outline, meta, "docx", 19)[0], session_allocate(outline, {}, "docx", 19)[0])

    def test_an_item_keeps_at_least_half_of_its_pages(self):
        outline = _outline([(1, "A", 10), (1, "B", None), (1, "C", None)])
        # 고정 5, 목표 35 -> 본문 30, A 10, 남은 20을 10씩. C가 150건이어도 B는 절반(5장)까지만 준다
        self.assertEqual(session_allocate(outline, {"requirement_counts": {"o3": 150}}, "pptx", 35)[0], {"o1": 10, "o2": 5, "o3": 15})

    def test_no_page_moves_when_nothing_is_spare(self):
        outline = _outline([(1, "A", None), (1, "B", None)])
        self.assertEqual(session_allocate(outline, {"requirement_counts": {"o1": 40}}, "pptx", 6)[0], {"o1": 1, "o2": 1})


class AllocateTests(unittest.TestCase):
    def test_allocate_specified_kept_rest_by_score(self):
        outline = _outline([(1, "A", 5), (1, "B", None), (1, "C", None)])
        # 고정 5(표지 1 + 목차 1 + 장 구분 3), 목표 20 -> 본문 15, A 5, 남은 10을 30:10으로
        alloc, target = allocate(outline, fmt="pptx", target=20, scores={"o2": 30, "o3": 10}, excludes=NONE)
        self.assertEqual(alloc, {"o1": 5, "o2": 8, "o3": 2})
        self.assertEqual(target, 20)

    def test_allocate_equal_without_scores(self):
        outline = _outline([(1, "A", None), (1, "B", None), (1, "C", None)])
        alloc, target = allocate(outline, fmt="pptx", target=14, scores={}, excludes=NONE)
        self.assertEqual(alloc, {"o1": 3, "o2": 3, "o3": 3})
        self.assertEqual(target, 14)
        alloc, _ = allocate(outline, fmt="pptx", target=15, scores={}, excludes=NONE)
        self.assertEqual(alloc, {"o1": 4, "o2": 3, "o3": 3})  # 같으면 앞 항목

    def test_parent_pages_split_to_children(self):
        outline = _outline([(1, "장", 6), (2, "가", None), (2, "나", None), (2, "다", None)])
        alloc, _ = allocate(outline, fmt="docx", target=None, scores={}, excludes=NONE)
        self.assertEqual(alloc, {"o2": 2, "o3": 2, "o4": 2})

    def test_parent_pages_fewer_than_children(self):
        outline = _outline([(1, "장", 2), (2, "가", None), (2, "나", None), (2, "다", None)])
        alloc, target = allocate(outline, fmt="docx", target=None, scores={}, excludes=NONE)
        self.assertEqual(alloc, {"o2": 1, "o3": 1, "o4": 1})
        self.assertEqual(sum(alloc.values()), 3)  # 상위 = 3
        self.assertEqual(target, 2 + 3)

    def test_parent_pages_with_partial_children(self):
        outline = _outline([(1, "장", 10), (2, "가", 3), (2, "나", None)])
        alloc, _ = allocate(outline, fmt="docx", target=None, scores={}, excludes=NONE)
        self.assertEqual(alloc, {"o2": 3, "o3": 7})
        outline = _outline([(1, "장", 4), (2, "가", 6), (2, "나", None)])
        alloc, _ = allocate(outline, fmt="docx", target=None, scores={}, excludes=NONE)
        self.assertEqual(alloc, {"o2": 6, "o3": 1})

    def test_parent_score_split_to_leaves(self):
        outline = _outline([(1, "A", None), (2, "a1", None), (2, "a2", None), (1, "B", None), (2, "b1", None)])
        alloc, target = allocate(outline, fmt="pptx", target=40, scores={"o1": 30, "o4": 10}, excludes=NONE)
        self.assertEqual(target, 40)
        self.assertEqual(alloc, {"o2": 14, "o3": 13, "o5": 9})

    def test_unscored_leaf_not_starved(self):
        outline = _outline([(1, "A", None), (1, "B", None), (1, "U", None)])
        alloc, _ = allocate(outline, fmt="docx", target=37, scores={"o1": 30, "o2": 10}, excludes=NONE)
        # 본문 35, 배점 30 / 10 / 평균 20
        self.assertEqual(alloc, {"o1": 17, "o2": 6, "o3": 12})

    def test_bad_format_rejected(self):
        outline = _outline([(1, "A", None)])
        with self.assertRaises(AuthoringError) as ctx:
            allocate(outline, fmt="pdf", target=None, scores={}, excludes=NONE)
        self.assertEqual((ctx.exception.code, ctx.exception.status), ("AUTHORING_INPUT_INVALID", 422))

    def test_children_sum_wins_over_parent(self):
        outline = _outline([(1, "장", 10), (2, "가", 3), (2, "나", 4)])
        alloc, _ = allocate(outline, fmt="docx", target=None, scores={}, excludes=NONE)
        self.assertEqual(alloc, {"o2": 3, "o3": 4})

    def test_specified_pages_over_target_raise_target(self):
        outline = _outline([(1, "A", 30), (1, "B", 30)])
        alloc, target = allocate(outline, fmt="pptx", target=50, scores={}, excludes=NONE)
        self.assertEqual(alloc, {"o1": 30, "o2": 30})
        self.assertEqual(target, 1 + 1 + 2 + 60)

    def test_allocate_without_target_uses_page_limit_then_default(self):
        outline = _outline([(1, "A", None), (1, "B", None)])
        alloc, target = allocate(outline, fmt="docx", target=None, scores={}, excludes=NONE, page_limit=20)
        self.assertEqual(sum(alloc.values()), 20 - 2)
        self.assertEqual(target, 20)
        alloc, target = allocate(outline, fmt="docx", target=None, scores={}, excludes=NONE)
        self.assertEqual(alloc, {"o1": 2, "o2": 2})
        self.assertEqual(target, 2 + 4)
        alloc, target = allocate(outline, fmt="pptx", target=None, scores={}, excludes=NONE)
        self.assertEqual(alloc, {"o1": 3, "o2": 3})
        self.assertEqual(target, 1 + 1 + 2 + 6)

    def test_target_too_small_gives_one_page_each(self):
        outline = _outline([(1, "A", None), (1, "B", None)])
        alloc, target = allocate(outline, fmt="pptx", target=3, scores={}, excludes=NONE)
        self.assertEqual(alloc, {"o1": 1, "o2": 1})
        self.assertEqual(target, 1 + 1 + 2 + 2)


class UnitTests(unittest.TestCase):
    def test_docx_units_split_long_leaf(self):
        outline = _outline([(1, "장", None), (2, "절", None)])
        units = outline_units(outline, {"o2": 6}, fmt="docx")  # 워드 6쪽 = 6,000자(쪽당 1,000자) → 3부분
        self.assertEqual([u["key"] for u in units], ["o1__u201", "o1__u202", "o1__u203"])
        self.assertEqual([u["target_chars"] for u in units], [2000, 2000, 2000])
        self.assertEqual([(u["part"], u["parts"]) for u in units], [(1, 3), (2, 3), (3, 3)])
        first = units[0]
        self.assertEqual((first["section_key"], first["section_title"], first["outline_key"]), ("o1", "장", "o2"))
        self.assertEqual(first["status"], "pending")
        self.assertEqual(first["requirement_ids"], [])
        self.assertNotIn("target_slides", first)

    def test_docx_chars_per_page_from_rendered_measurement(self):
        from daon2_user_api.authoring import outline_pages
        from daon2_user_api.authoring.agent import CHARS_PER_PAGE
        # 워드 목차 세션의 1쪽 = 본문 1,000자(④ 내장·학습 틀 실측). 목차 세션이 아닌 세션·PPT 단위 글자는 1,500자 그대로.
        self.assertEqual((outline_pages.DOCX_CHARS_PER_PAGE, CHARS_PER_PAGE), (1000, 1500))
        outline = _outline([(1, "장", None), (2, "절", None)])
        self.assertEqual([u["target_chars"] for u in outline_units(outline, {"o2": 2}, fmt="docx")], [2000])
        self.assertEqual([u["target_chars"] for u in outline_units(outline, {"o2": 1}, fmt="pptx")], [1500])

    def test_ppt_one_unit_per_leaf_with_target_slides(self):
        outline = _outline([(1, "장", None), (2, "절", None), (1, "다음", None)])
        units = outline_units(outline, {"o2": 4, "o3": 2}, fmt="pptx")
        self.assertEqual([u["key"] for u in units], ["o1__u201", "o3__u301"])
        self.assertEqual([u["target_slides"] for u in units], [4, 2])
        self.assertEqual((units[0]["storyline"], units[0]["slides"]), ([], []))
        self.assertEqual((units[1]["section_key"], units[1]["outline_key"]), ("o3", "o3"))

    def test_units_keep_unchanged_previous(self):
        outline = _outline([(1, "장", None), (2, "절", None), (2, "둘", None)])
        first = outline_units(outline, {"o2": 3, "o3": 3}, fmt="pptx")
        first[0]["status"] = "done"
        first[0]["slides"] = [{"headline": "x"}]
        again = outline_units(outline, {"o2": 3, "o3": 5}, fmt="pptx", previous_units=first)
        self.assertEqual(again[0]["status"], "done")
        self.assertEqual(again[0]["slides"], [{"headline": "x"}])
        self.assertEqual(again[1]["status"], "pending")
        self.assertEqual(again[1]["target_slides"], 5)

    def test_reused_unit_gets_new_titles_and_is_copied(self):
        outline = _outline([(1, "장", None), (2, "절", None)])
        first = outline_units(outline, {"o2": 3}, fmt="pptx")
        first[0]["slides"] = [{"headline": "x"}]
        renamed = [dict(row) for row in outline]
        renamed[0]["title"] = "바뀐 장"
        again = outline_units(renamed, {"o2": 3}, fmt="pptx", previous_units=first)
        self.assertEqual(again[0]["section_title"], "바뀐 장")
        self.assertEqual(again[0]["purpose"], "바뀐 장")
        self.assertEqual(again[0]["slides"], [{"headline": "x"}])
        self.assertIsNot(again[0]["slides"], first[0]["slides"])

    def test_units_too_many(self):
        outline = _outline([(1, f"장 {n}", None) for n in range(300)])
        with self.assertRaises(AuthoringError) as ctx:
            outline_units(outline, {f"o{n + 1}": 3 for n in range(300)}, fmt="docx")
        self.assertEqual((ctx.exception.code, ctx.exception.status), ("AUTHORING_OUTLINE_TOO_LARGE", 422))


class EstimateTests(unittest.TestCase):
    def test_estimate_ppt_and_docx(self):
        outline = _outline([(1, "장", None), (2, "가", None), (2, "나", None)])
        alloc = {"o2": 4, "o3": 4}
        # 호출 종류별 가중치(실서버 실측): 장표 기획 40초 × 잎 2 + 장표 3장 묶음 20초 × 4 = 160초 → 3분
        ppt = estimate(outline, alloc, fmt="pptx", excludes=NONE)
        self.assertEqual(ppt, {"pages": 8 + 1 + 1 + 1, "units": 2, "calls": 10, "minutes": 3})
        # 워드 4쪽 = 4,000자 → 잎마다 2부분, 단위 40초 × 4 = 160초 → 3분(모델 호출 수는 단위 × 2)
        docx = estimate(outline, alloc, fmt="docx", excludes=NONE)
        self.assertEqual(docx, {"pages": 8 + 2, "units": 4, "calls": 8, "minutes": 3})

    def test_estimate_retest_outline_between_two_measurements(self):
        # 실서버 재시험 목차: 잎 7개 · 장표 23장. 실측 약 10분·5분 → 8분
        outline = _outline([(1, "사업 이해", None), (2, "가", 3), (2, "나", 2), (1, "수행 방안", None), (2, "다", 4), (2, "라", 4),
                            (2, "마", 4), (1, "사업 관리", None), (2, "바", 3), (2, "사", 3)])
        alloc = {item["key"]: item["pages"] for item in outline if item["pages"]}
        self.assertEqual(sum(alloc.values()), 23)
        self.assertEqual(estimate(outline, alloc, fmt="pptx", excludes=NONE)["minutes"], 8)
        # 워드 재시험 6단위(실측 5분 30초, 늘려 쓰기 많음) → 4분
        words = _outline([(1, f"장 {n}", 2) for n in range(6)])
        result = estimate(words, {item["key"]: 2 for item in words}, fmt="docx", excludes=NONE)
        self.assertEqual((result["units"], result["minutes"]), (6, 4))

    def test_estimate_weights_shared_with_screen(self):
        from daon2_user_api.authoring import outline_pages
        # 화면 packages/ui/src/authoring-outline.js와 같은 값(공용 시험 값)
        self.assertEqual((outline_pages.PLAN_SECONDS, outline_pages.SLIDE_BATCH_SECONDS, outline_pages.DOCX_UNIT_SECONDS), (40, 20, 40))


if __name__ == "__main__":
    unittest.main()


class SourceScaleTests(unittest.TestCase):
    """F8-06: 쪽수를 정하지 않았고 근거 원문이 짧으면 워드 기본 분량을 원문 양(× SOURCE_EXPANSION)에 맞춰 줄인다."""

    def setUp(self):
        from daon2_user_api.authoring.outline_pages import SOURCE_EXPANSION, source_scale
        self.expansion, self.scale = SOURCE_EXPANSION, source_scale
        self.outline = _outline([(1, "가", None), (1, "나", None), (1, "다", None), (1, "라", None)])
        self.alloc, _ = allocate(self.outline, fmt="docx", target=None, scores={}, excludes=NONE)

    def test_thin_source_scales_default_docx(self):
        meta = {"page_limit": None, "source_chars": 1000}
        self.assertEqual(self.scale(meta, "docx", None, self.alloc), 1000 * self.expansion / 8000)

    def test_no_scale_when_author_or_rfp_sets_pages_or_pptx_or_unknown(self):
        self.assertEqual(self.scale({"page_limit": None, "source_chars": 1000}, "docx", 8, self.alloc), 1.0)
        self.assertEqual(self.scale({"page_limit": 8, "source_chars": 1000}, "docx", None, self.alloc), 1.0)
        self.assertEqual(self.scale({"page_limit": None, "source_chars": 1000}, "pptx", None, self.alloc), 1.0)
        self.assertEqual(self.scale({"page_limit": None}, "docx", None, self.alloc), 1.0)
        self.assertEqual(self.scale({"page_limit": None, "source_chars": 100000}, "docx", None, self.alloc), 1.0)

    def test_units_and_estimate_follow_scale(self):
        units = outline_units(self.outline, self.alloc, fmt="docx", scale=0.375)
        self.assertEqual([u["target_chars"] for u in units], [750, 750, 750, 750])
        tiny = outline_units(self.outline, self.alloc, fmt="docx", scale=0.01)
        self.assertTrue(all(u["target_chars"] == 150 for u in tiny))  # MIN_UNIT_CHARS 아래로는 줄이지 않는다
        self.assertEqual(estimate(self.outline, self.alloc, fmt="docx", excludes=NONE, scale=0.375)["pages"], 2 + 3)
        self.assertEqual(estimate(self.outline, self.alloc, fmt="docx", excludes=NONE)["pages"], 2 + 8)


class SourceScaleReviewTests(unittest.TestCase):
    def test_author_pinned_leaf_pages_disable_scale(self):
        from daon2_user_api.authoring.outline_pages import source_scale
        outline = _outline([(1, "가", 10), (1, "나", None)])
        alloc, _ = allocate(outline, fmt="docx", target=None, scores={}, excludes=NONE)
        self.assertEqual(source_scale({"page_limit": None, "source_chars": 100}, "docx", None, alloc, outline), 1.0)

    def test_scaled_leaf_parts_follow_scaled_chars(self):
        outline = _outline([(1, "가", None)])
        units = outline_units(outline, {"o1": 10}, fmt="docx", scale=0.1)
        self.assertEqual([u["target_chars"] for u in units], [1000])  # 10쪽 × 0.1 = 1,000자 한 부분(200자 다섯 부분이 아님)
        self.assertEqual(estimate(outline, {"o1": 10}, fmt="docx", excludes=NONE, scale=0.1)["units"], 1)
