"""앞 질문을 가리키는 질문(「그건 언제까지야?」)에 앞 대화를 붙이는 규칙."""
from __future__ import annotations

import unittest

from daon2_user_api.question_followup import MAX_TEXT, question_for_answer, question_for_search, refers_back

FIRST = "개인정보가 유출되면 무엇을 알려야 하나요?"
TURNS = ((FIRST, "유출된 항목과 시점을 알려야 합니다."),)


class RefersBackTests(unittest.TestCase):
    def test_questions_that_point_to_an_earlier_one(self):
        for question in ("그건 언제까지 해야 해?", "그럼 누구에게 신고해?", "그러면 벌금은 얼마야?", "그 기간을 넘기면?", "이건 누가 정해?", "그때는 어떻게 해?",
                         "혹시 그거 안 하면 어떻게 돼?", "두 번째는 무슨 뜻이야?", "언제까지야?", "왜?", "얼마인가요?", "더 자세히 알려줘", "예를 들어 설명해줘",
                         "방금 말한 내용 요약해줘", "위 항목을 표로 정리해줘", "그 외에 다른 의무는 없나요?", "그렇다면 예외는 없어?"):
            self.assertTrue(refers_back(question), question)

    def test_questions_that_stand_alone(self):
        for question in (FIRST, "퇴직금은 언제까지 줘야 하나요?", "연차는 며칠이야?", "그런데 퇴직금은 언제까지 줘야 해?", "그림 파일도 올릴 수 있어?", "그래프로 보여줄 자료가 있나요?",
                         "이 문서 요약해줘", "이 계약의 기간은 언제까지인가요?", "그룹 보험의 해지 조건은?", "두 번째 조항의 해지 조건과 위약금 계산 방법을 알려줘",
                         "퇴직금을 14일 안에 못 주면 그때는 이자를 얼마나 내야 하나요?", "", "   "):
            self.assertFalse(refers_back(question), question)


class JoinTests(unittest.TestCase):
    def test_the_earlier_question_is_added_only_when_pointed_to(self):
        asked = question_for_answer("그건 언제까지 해야 해?", TURNS)
        self.assertIn(FIRST, asked)
        self.assertIn("유출된 항목과 시점", asked)
        self.assertTrue(asked.endswith("그건 언제까지 해야 해?"))
        self.assertEqual(question_for_search("그건 언제까지 해야 해?", TURNS), FIRST + "\n그건 언제까지 해야 해?")  # 앞 답은 찾는 말이 아니다
        for question, turns in (("퇴직금은 언제까지 줘야 하나요?", TURNS), ("그건 언제까지 해야 해?", ())):
            self.assertEqual(question_for_answer(question, turns), question)
            self.assertEqual(question_for_search(question, turns), question)

    def test_pointing_questions_in_a_row_lead_back_to_the_first(self):
        turns = (("연차는 며칠이야?", "15일"), (FIRST, "항목을 알립니다."), ("그건 언제까지야?", "지체 없이 알립니다."))
        self.assertEqual(question_for_search("그럼 누가 해?", turns), FIRST + "\n그건 언제까지야?\n그럼 누가 해?")
        asked = question_for_answer("그럼 누가 해?", turns)
        self.assertNotIn("연차", asked)
        self.assertIn("지체 없이 알립니다.", asked)
        self.assertNotIn("항목을 알립니다.", asked)  # 답은 바로 앞 것만 붙인다

    def test_long_turns_stay_within_the_request_limit(self):
        turns = tuple(("그건 " + "가" * 1900, "나" * 8000) for _ in range(3))
        question = "그건 " + "다" * 90 + "?"
        self.assertLessEqual(len(question_for_answer(question, turns)), MAX_TEXT)
        self.assertTrue(question_for_answer(question, turns).endswith(question))
        self.assertLessEqual(len(question_for_search(question, turns)), MAX_TEXT)

    def test_an_earlier_question_without_an_answer_is_still_used(self):
        asked = question_for_answer("그건 언제까지야?", ((FIRST, ""),))
        self.assertIn(FIRST, asked)
        self.assertNotIn("답:", asked)


if __name__ == "__main__":
    unittest.main()
