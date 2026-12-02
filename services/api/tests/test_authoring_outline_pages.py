from __future__ import annotations

import unittest

from daon2_user_api.authoring.outline import validate_outline
from daon2_user_api.authoring.outline_pages import allocate, estimate, fixed_pages, outline_units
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
        units = outline_units(outline, {"o2": 6}, fmt="docx")  # 워드 6쪽 = 작성 요청 9,000자(쪽당 1,500자) → 4부분
        self.assertEqual([u["key"] for u in units], ["o1__u201", "o1__u202", "o1__u203", "o1__u204"])
        self.assertEqual([u["target_chars"] for u in units], [2250, 2250, 2250, 2250])
        self.assertEqual([(u["part"], u["parts"]) for u in units], [(1, 4), (2, 4), (3, 4), (4, 4)])
        first = units[0]
        self.assertEqual((first["section_key"], first["section_title"], first["outline_key"]), ("o1", "장", "o2"))
        self.assertEqual(first["status"], "pending")
        self.assertEqual(first["requirement_ids"], [])
        self.assertNotIn("target_slides", first)

    def test_docx_write_and_measure_chars_per_page_are_separate(self):
        from daon2_user_api.authoring import outline_pages
        from daon2_user_api.authoring.agent import CHARS_PER_PAGE
        # 워드 목차 세션: 작성 요청 1쪽 = 1,500자(모델이 짧게 써 본문이 목표에 가까움), 쪽수 점검 1쪽 = 1,000자(렌더 실측).
        self.assertEqual((outline_pages.DOCX_WRITE_CHARS_PER_PAGE, outline_pages.DOCX_MEASURE_CHARS_PER_PAGE, CHARS_PER_PAGE),
                         (1500, 1000, 1500))
        outline = _outline([(1, "장", None), (2, "절", None)])
        self.assertEqual([u["target_chars"] for u in outline_units(outline, {"o2": 1}, fmt="docx")], [1500])
        self.assertEqual([u["target_chars"] for u in outline_units(outline, {"o2": 2}, fmt="docx")], [1500, 1500])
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
        # 호출 종류별 가중치(실서버 재시험 두 번의 가운데): 장표 기획 40초 × 잎 2 + 장표 3장 묶음 20초 × 4 = 160초 → 3분
        ppt = estimate(outline, alloc, fmt="pptx", excludes=NONE)
        self.assertEqual(ppt, {"pages": 8 + 1 + 1 + 1, "units": 2, "calls": 10, "minutes": 3})
        # 워드 4쪽 = 작성 요청 6,000자 → 잎마다 3부분, 단위 30초 × 6 = 180초 → 3분(모델 호출 수는 단위 × 2)
        docx = estimate(outline, alloc, fmt="docx", excludes=NONE)
        self.assertEqual(docx, {"pages": 8 + 2, "units": 6, "calls": 12, "minutes": 3})

    def test_estimate_retest_outline_between_two_measurements(self):
        # 실서버 재시험 목차: 잎 7개 · 장표 23장(장 3개, 고정 5장). 1차 약 10분, 2차 약 5분 → 약 8분
        rows = [(1, "사업 이해", None), (2, "가", 3), (2, "나", 2), (1, "수행 방안", None), (2, "다", 4), (2, "라", 4), (2, "마", 4),
                (1, "사업 관리", None), (2, "바", 3), (2, "사", 3)]
        outline = _outline(rows)
        alloc = {item["key"]: item["pages"] for item in outline if item["pages"]}
        self.assertEqual(sum(alloc.values()), 23)
        self.assertEqual(estimate(outline, alloc, fmt="pptx", excludes=NONE)["minutes"], 8)
        # 워드 재시험: 6항목 · 본문 12쪽(잎마다 2쪽 = 3,000자 → 2부분) = 12단위 × 30초 = 6분(실측 5분~5분 30초)
        words = _outline([(1, f"장 {n}", 2) for n in range(6)])
        self.assertEqual(estimate(words, {item["key"]: 2 for item in words}, fmt="docx", excludes=NONE)["minutes"], 6)

    def test_estimate_weights_shared_with_screen(self):
        from daon2_user_api.authoring import outline_pages
        # 화면 packages/ui/src/authoring-outline.js와 같은 값(공용 시험 값)
        self.assertEqual((outline_pages.PLAN_SECONDS, outline_pages.SLIDE_BATCH_SECONDS, outline_pages.DOCX_UNIT_SECONDS), (40, 20, 30))


if __name__ == "__main__":
    unittest.main()
