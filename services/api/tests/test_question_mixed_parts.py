"""여러 가지를 함께 물은 질문: 확인된 부분은 답하고 나머지만 근거 부족으로 알린다."""
import json
import unittest
from unittest.mock import patch

from daon2_user_api.document_coverage import CANNOT_ANSWER, without_refused_labels
from daon2_user_api.question_answerability import NO_BASIS, GatedEvidence, Verdict
from daon2_user_api.question_answering import INSUFFICIENT_ANSWER_NOTICE
from daon2_user_api.question_answering_service import QuestionAnsweringError
from daon2_user_api.question_parts import UNCONFIRMED_VALUE_NOTICE, confirmed_part_answer, covered_parts, question_parts, quoted_evidence
import test_question_coverage_answers as base
from test_question_coverage_evidence import row

PHONE = "1. 물빛 회관 안내\n\n물빛 회관의 당직 전화 번호는 내선 4821번입니다."
HOURS = "2. 물빛 이용 안내\n\n주중 개방 시간은 오전 8시 10분부터 오후 5시 30분까지입니다."
OTHER = "3. 들녘 상품 표\n\n| 회차 | 만기 지급금 |\n| 60회 | 1,234,000 |"
MIXED = "물빛 회관의 당직 전화 번호와 60회 만기 지급금을 알려 주세요."
HOURS_MIXED = "물빛 회관의 주중 개방 시간과 새벽반의 담당자를 알려 주세요."


class PartTests(unittest.TestCase):
    def test_split(self):
        self.assertEqual(len(question_parts("물빛 회관의 요금 변경과 관계자 연락처를 알려 주세요.")), 2)
        self.assertEqual(len(question_parts(MIXED)), 2)
        self.assertEqual(len(question_parts("물빛 회관 저녁반에는 누가 있고 점검 주기는 어떻게 되나요?")), 2)
        for single in ("물빛 회관의 당직 전화 번호는 몇 번인가요?", "처리 결과 보고일은 언제인가요?"):
            self.assertEqual(len(question_parts(single)), 1, single)

    def test_only_parts_written_in_one_evidence_about_the_same_subject_are_covered(self):
        self.assertEqual(covered_parts(MIXED, [PHONE, HOURS, OTHER]), ("물빛 회관의 당직 전화 번호",))  # 다른 대상의 표는 세지 않는다
        self.assertEqual(covered_parts(HOURS_MIXED, [PHONE, HOURS]), ("물빛 회관의 주중 개방 시간",))
        self.assertEqual(covered_parts("물빛 회관 저녁반에는 누가 있고 점검 주기는 어떻게 되나요?", [PHONE, HOURS]), ())
        self.assertEqual(covered_parts("물빛 회관의 당직 전화 번호는 몇 번인가요?", [PHONE]), ())  # 하나만 물었으면 모델의 판단을 따른다

    def test_answer_is_kept_only_when_what_it_says_is_a_covered_part(self):
        self.assertEqual(confirmed_part_answer(MIXED, "당직 전화 번호는 내선 4821번입니다.", [PHONE]), f"물빛 회관의 당직 전화 번호는 내선 4821번입니다.\n\n그 밖에 물은 내용: {CANNOT_ANSWER}.")
        for answer, texts in (("60회 만기 지급금은 1,234,000원입니다.", [OTHER]),
                              ("이용 시간은 오전 8시 10분부터입니다.", [HOURS]), (f"{CANNOT_ANSWER}.", [PHONE]), ("당직 전화 번호는 내선 4821번입니다.", [HOURS])):
            self.assertEqual(confirmed_part_answer(MIXED, answer, texts), "", answer)


    def test_the_missing_part_said_in_other_words_is_not_let_through(self):
        hours = "주중 개방 시간은 오전 8시 10분부터 오후 5시 30분까지입니다."
        self.assertEqual(confirmed_part_answer(HOURS_MIXED, f"{hours} 새벽반은 가람솔이 맡습니다.", [HOURS]), f"[2. 물빛 이용 안내] {hours}\n\n그 밖에 물은 내용: {CANNOT_ANSWER}.")
        self.assertEqual(confirmed_part_answer(HOURS_MIXED, f"{hours} 새벽반의 담당자는 확인되지 않습니다.", [HOURS]), f"[2. 물빛 이용 안내] {hours}\n\n그 밖에 물은 내용: {CANNOT_ANSWER}.")


    def test_only_sentences_written_with_the_words_of_the_evidence_are_kept(self):
        phone, shown, rest = "당직 전화 번호는 내선 4821번입니다.", "물빛 회관의 당직 전화 번호는 내선 4821번입니다.", f"그 밖에 물은 내용: {CANNOT_ANSWER}."
        for extra in ("해지하면 낸 돈을 모두 돌려받습니다.", "나머지는 김가람 과장이 맡습니다.", "60회 만기 지급금은 1,234,000원입니다."):
            self.assertEqual(confirmed_part_answer(MIXED, f"{phone} {extra}", [PHONE]), f"{shown}\n\n{rest}", extra)
        self.assertEqual(confirmed_part_answer(MIXED, f"당직 전화 번호는 내선 4821번이며, 60회 만기 지급금은 {CANNOT_ANSWER}.", [PHONE]), f"{shown}\n\n{rest}")
        hours = "물빛 회관의 주중 개방 시간은 오전 8시 10분부터 오후 5시 30분까지입니다."  # 그 쪽에 없는 「회관」은 물은 항목의 이름이다
        self.assertEqual(confirmed_part_answer(HOURS_MIXED, f"{hours} 새벽반의 담당자는 가람솔입니다.", [HOURS]), f"[2. 물빛 이용 안내] 주중 개방 시간은 오전 8시 10분부터 오후 5시 30분까지입니다.\n\n{rest}")
        memo = "물빛 회관 안내\n새벽반 이용자는 담당자에게 문의하십시오."
        self.assertEqual(confirmed_part_answer(HOURS_MIXED, "새벽반의 담당자는 김가람입니다.", [memo]), "")
        self.assertEqual(covered_parts("물빛 회관의 60회 지급금과 주차 요금은 얼마인가요?", ["물빛 회관 60회 만기 환급률과 84회 지급금 1,234,000원"]), ())

    def test_the_evidence_is_shown_instead_of_what_the_model_wrote(self):
        rest = f"그 밖에 물은 내용: {CANNOT_ANSWER}."
        group = "물빛 회관 안내\n\n단체 예약은 가능하지 않습니다."
        self.assertEqual(confirmed_part_answer("물빛 회관의 단체 예약과 주차 요금을 알려 주세요.", "단체 예약은 가능합니다.", [group]), f"[물빛 회관 안내] 단체 예약은 가능하지 않습니다.\n\n{rest}")
        two = "물빛 회관의 당직 전화 번호는 4821번입니다.\n들녘 회관의 당직 전화 번호는 9999번입니다."
        self.assertEqual(confirmed_part_answer(MIXED, "물빛 회관의 당직 전화 번호는 9999번입니다.", [two]), "")
        two = "물빛 회관 안내\n\n당직 전화 번호는 4821번입니다.\n\n들녘 회관 안내\n\n당직 전화 번호는 9999번입니다."
        self.assertEqual(confirmed_part_answer(MIXED, "당직 전화 번호는 9999번입니다.", [two]), "")
        roles = "물빛 회관 안내\n\n담당자는 김가람, 관장은 이하늘입니다."
        self.assertEqual(confirmed_part_answer("물빛 회관의 담당자와 주차 요금을 알려 주세요.", "담당자는 이하늘입니다.", [roles]), f"[물빛 회관 안내] 담당자는 김가람, 관장은 이하늘입니다.\n\n{rest}")
        self.assertEqual(confirmed_part_answer(MIXED, "| 항목 | 내용 |\n|---|---|\n| 당직 전화 번호 | 내선 4821번 |", [PHONE]), f"물빛 회관의 당직 전화 번호는 내선 4821번입니다.\n\n{rest}")

    def test_wrapped_or_broken_sentences_do_not_lose_their_condition(self):
        ask, values = "연체료는 얼마인가요?", {"number:170", "number:300"}
        whole = "물빛 서가 안내\n\n시범 기간에는 연체료 170원을 책 한 권마다\n받지 않습니다."
        self.assertEqual(quoted_evidence(ask, values, [whole]), f"{UNCONFIRMED_VALUE_NOTICE}\n- [물빛 서가 안내] 시범 기간에는 연체료 170원을 책 한 권마다 받지 않습니다.")
        condition = "일반 이용자가 정해진 기한을 넘겨 반납하고 그 사유를 미리 알리지 않았으며 담당자가 이를 확인하여 기록한 경우에만 하루"
        self.assertIn(f"{condition} 170원을 냅니다.", quoted_evidence(ask, values, [f"물빛 서가 안내\n\n{condition}\n170원을 냅니다."]))
        self.assertEqual(quoted_evidence(ask, values, [f"물빛 서가 안내\n\n{condition}\n\n170원을 냅니다."]), "")
        long_title = "들녘 서가의 이용과 반납과 연체와 분실과 훼손과 배상과 그 밖의 여러 가지 절차에 관하여 이용자에게 알리는 자세한 안내"
        self.assertEqual(quoted_evidence(ask, values, [f"물빛 서가 안내\n\n{long_title}\n\n연체료는 하루 300원입니다."]), "")

    def test_a_label_with_another_claim_keeps_its_number(self):
        ask = "연체료는 5,000원인가요? 60회 지급금 상한은 얼마인가요?"
        for claim in (f"연체료는 5,000원, 상한은 {CANNOT_ANSWER}.", f"연체료는 5,000원 상한은 {CANNOT_ANSWER}."):
            self.assertIn("5,000", without_refused_labels(claim, ask))
        self.assertNotIn("60", without_refused_labels(f"60회 지급금 상한은 {CANNOT_ANSWER}.", ask))

    def test_one_topic_is_not_split_and_common_ways_of_joining_are(self):
        for single in ("물빛 회관의 당직 전화 번호와 관련된 벌금은 얼마인가요?", "물빛 회관과 들녘 회관의 거리는 얼마인가요?", "60회와 84회 지급금의 차이는 얼마인가요?", "어린이와 성인의 입장료는 얼마인가요?"):
            self.assertEqual(covered_parts(single, [PHONE, HOURS]), (), single)
        for mixed in ("물빛 회관의 당직 전화 번호는 몇 번이고, 60회 만기 지급금은 얼마인가요?", "물빛 회관의 당직 전화 번호를 알려 주시고 주차 요금도 알려 주세요.", "물빛 회관의 당직 전화 번호랑 주차 요금을 알려 주세요."):
            self.assertEqual(covered_parts(mixed, [PHONE, HOURS]), ("물빛 회관의 당직 전화 번호",), mixed)


class MixedAnswerTests(unittest.TestCase):
    """규칙이 없어 승인 지식으로 답하는 실제 화면과 같은 길(Verdict.searched)로 묻는다."""

    build, ask, chunk = base.CoverageAnswerTests.build, base.CoverageAnswerTests.ask, base.CoverageAnswerTests.chunk

    def mixed(self, answers, question=MIXED, rows=None):
        service = self.build(rows or [row(1, text=PHONE), row(2, text=HOURS), row(5, text=OTHER)], answers)
        found = service._gated_evidence

        def searched(*args):
            evidence = found(*args)
            return GatedEvidence.of(evidence, Verdict(NO_BASIS, searched=True, evidence=tuple(evidence), trace={}))

        with patch.object(service, "_gated_evidence", searched):
            return self.ask(service, question)

    def cited(self):
        return [item.page for item in self.repository.persisted["external_citations"]]

    def test_part_answer_marked_insufficient_is_kept(self):
        answer = self.mixed([(f"당직 전화 번호는 내선 4821번입니다. 60회 만기 지급금: {CANNOT_ANSWER}.", [self.chunk(1)], True)])
        self.assertIn("4821", answer)
        self.assertIn(CANNOT_ANSWER, answer)
        self.assertIn("제외된 쪽 3–4쪽", answer)
        self.assertEqual((self.cited(), self.transport.calls), ([1], 1))
        self.assertFalse(self.repository.persisted["result"].insufficient)

    def test_only_the_numbers_of_the_question_are_let_into_a_refused_label(self):
        answer = self.mixed([(f"당직 전화 번호는 내선 4821번입니다. 60회 만기 지급금은 {CANNOT_ANSWER}.", [self.chunk(1)])])
        self.assertIn("4821", answer)
        self.assertEqual(self.transport.calls, 1)
        for bad in (f"당직 전화 번호는 내선 4821번입니다. 60회 만기 지급금 7,770,000원은 {CANNOT_ANSWER}.", f"당직 전화 번호는 60번입니다. {CANNOT_ANSWER}.", f"당직 전화 번호는 60번이며 만기 지급금은 {CANNOT_ANSWER}."):
            answer = self.mixed([(bad, [self.chunk(1)]), (INSUFFICIENT_ANSWER_NOTICE, [], True)])
            self.assertTrue(answer.startswith(CANNOT_ANSWER), answer)
            self.assertEqual(self.transport.calls, 2)

    def test_whole_refusal_is_asked_once_more_for_the_covered_part(self):
        for question, page, value in ((MIXED, 1, "4821"), (HOURS_MIXED, 2, "8시 10분")):
            text = "당직 전화 번호는 내선 4821번입니다." if page == 1 else "주중 개방 시간은 오전 8시 10분부터 오후 5시 30분까지입니다."
            answer = self.mixed([(INSUFFICIENT_ANSWER_NOTICE, [], True), (f"{text} 나머지: {CANNOT_ANSWER}.", [self.chunk(page)])], question)
            self.assertIn(value, answer)
            self.assertIn(CANNOT_ANSWER, answer)
            self.assertEqual((self.cited(), self.transport.calls), ([page], 2))
            sent = [json.dumps(item, ensure_ascii=False) for item in self.transport.payloads]
            self.assertIn(covered_parts(question, [PHONE, HOURS, OTHER])[0], sent[1].replace(question, ""))
            self.assertEqual(self.transport.payloads[0]["messages"][1], self.transport.payloads[1]["messages"][1])  # 같은 근거
            self.assertEqual(self.repository.persisted["process"]["verification"]["retried"], True)

    def test_refusal_stays_when_the_second_answer_is_not_better(self):
        for second in ((INSUFFICIENT_ANSWER_NOTICE, [], True), ("60회 만기 지급금은 1,234,000원입니다.", [self.chunk(5)]), ("당직 전화 번호는 내선 9999번입니다.", [self.chunk(1)])):
            answer = self.mixed([(INSUFFICIENT_ANSWER_NOTICE, [], True), second])
            self.assertTrue(answer.startswith(CANNOT_ANSWER), answer)
            self.assertEqual((self.cited(), self.transport.calls), ([], 2))

    def test_nothing_covered_is_refused_without_another_call(self):
        for question in ("물빛 회관 저녁반에는 누가 있고 점검 주기는 어떻게 되나요?", "물빛 회관의 84회 중도 인출금은 얼마인가요?", "물빛 회관의 주차 요금은 얼마인가요?"):
            answer = self.mixed([(INSUFFICIENT_ANSWER_NOTICE, [], True)], question)
            self.assertTrue(answer.startswith(CANNOT_ANSWER))
            self.assertEqual((self.cited(), self.transport.calls), ([], 1))

    def test_irrelevant_answer_marked_insufficient_is_still_refused(self):
        answer = self.mixed([("당직 전화 번호는 내선 4821번입니다.", [self.chunk(1)], True)], "물빛 회관의 주차 요금은 얼마인가요?")
        self.assertTrue(answer.startswith(CANNOT_ANSWER))
        self.assertEqual(self.cited(), [])

    def test_a_calculated_amount_ends_with_the_evidence_instead_of_an_error(self):
        fee = "[doc-1.pdf 1쪽]\n2. 물빛 서가 연체 안내\n\n연체하면 하루에 책 한 권마다 170원을 냅니다.\n\n연체료의 상한은 책 한 권마다 4,200원입니다.\n\n문의는 4일 안에 답합니다."
        question = "책 세 권을 4일 늦게 반납하면 연체료는 얼마인가요? 연체료 상한도 알려 주세요."
        answers = [("170원 × 3권 × 4일 = 2,040원입니다.", [self.chunk(1)]), ("4일이면 2,040원이고 상한은 4,200원입니다.", [self.chunk(1)])]
        answer = self.mixed(list(answers), question, [row(1, text=fee)])
        self.assertTrue(answer.startswith(UNCONFIRMED_VALUE_NOTICE + "\n- [2. 물빛 서가 연체 안내] 연체하면 하루에 책 한 권마다 170원을 냅니다.\n- [2. 물빛 서가 연체 안내] 연체료의 상한은 책 한 권마다 4,200원입니다.\n\n"), answer)
        self.assertNotIn("2,040", answer)
        self.assertNotIn("4일 안에", answer)
        self.assertEqual((self.cited(), self.transport.calls), ([1], 2))
        with self.assertRaises(QuestionAnsweringError):  # 옮길 근거 문장이 없으면 지금처럼 오류다
            self.mixed([("2,040원입니다.", [self.chunk(1)])] * 2, question, [row(1, text=fee)])


if __name__ == "__main__":
    unittest.main()
