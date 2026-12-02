from __future__ import annotations

import unittest

from daon2_user_api.authoring.outline import (
    MAX_ITEMS,
    ancestors,
    leaves,
    outline_labels,
    outline_signature,
    plan_from_outline,
    validate_outline,
)
from daon2_user_api.authoring.templates import AuthoringError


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


if __name__ == "__main__":
    unittest.main()
