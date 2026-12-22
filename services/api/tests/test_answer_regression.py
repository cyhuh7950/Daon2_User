"""청약철회 비교 질문 회귀 사례. 실서버에서 나왔던 표 모양을 합성 글로 옮겨 채점 기준을 고정한다."""
import unittest

from answer_regression import CORRECT, MISSING, PARTIAL, WRONG, WITHDRAWAL_COMPARISON, grade, in_source, main
from daon2_user_api.question_answerability import is_withdrawal_period_question


def by_column(*rows):
    return "\n".join(["설명", "", "| 구분 | 청약철회 | 계약취소 | 계약해지 |", "|---|---|---|---|", *(f"| {a} | {b} | 3개월 이내 | 언제든지 |" for a, b in rows), "", "끝"])


def by_row(period, refund):
    return f"| 구분 | 취소·철회 가능 기간 | 환급 기준 |\n| --- | --- | --- |\n| 청약철회 | {period} | {refund} |\n| 계약취소 | 3개월 이내 | 납입한 보험료 |"


class WithdrawalComparisonTests(unittest.TestCase):
    def check(self, answer, *expected):
        self.assertEqual(tuple(grade(answer).values()), expected)

    def test_every_value_in_its_own_cell(self):
        self.check(by_column(("**가능 기간**", "보험증권을 받은 날부터 **15일** 이내(청약일부터 30일 한도)"), ("효력 발생 시기", "서면 등을 발송한 때"),
                             ("환급 기준", "접수일부터 3영업일 이내 전액")), CORRECT, CORRECT, CORRECT)

    def test_refund_deadline_written_as_the_period(self):
        self.check(by_row("3영업일 이내", "이미 납입한 보험료 반환"), WRONG, MISSING, MISSING)

    def test_effect_written_as_the_period(self):
        self.check(by_column(("청약 철회·취소 가능 기간", "의사표시 발송 시 효력 발생"), ("환급 기한", "접수일부터 3영업일 이내")), WRONG, MISSING, CORRECT)

    def test_right_number_with_the_wrong_start_is_wrong(self):
        self.check(by_row("청약한 날부터 15일, 증권을 받은 날부터 30일", "서면 발송일부터 3영업일 이내"), WRONG, MISSING, WRONG)
        self.check(by_row("증권을 받은 날부터 15일(청약일부터 30일 한도)", "접수일부터 13영업일 이내"), CORRECT, MISSING, WRONG)
        self.check(by_row("30일 이내", "10일 이내 반환"), WRONG, MISSING, WRONG)

    def test_effect_on_arrival_is_wrong(self):
        for text in ("발송한 때가 아니라 회사에 도달한 때", "회사에 도달한 때", "접수 시"):
            with self.subTest(text):
                self.check(by_column(("효력 발생", text)), MISSING, WRONG, MISSING)

    def test_refund_amount_without_a_deadline_is_missing(self):
        self.check(by_row("증권을 받은 날부터 15일 이내, 청약일부터 30일 한도", "15일 이내 철회 시 납입보험료 전액"), CORRECT, MISSING, MISSING)

    def test_subject_named_in_a_heading_is_still_a_row_table(self):
        answer = ("| 번호 | 구분 | 청약철회·취소 가능 기간 | 환급 기한 및 지연이자 |\n|---|---|---|---|\n"
                  "| 1 | 청약철회 | 증권을 받은 날부터 15일, 청약일부터 30일 이내 | 접수한 날부터 3영업일 이내 |\n| 2 | 계약취소 | 3개월 | - |")
        self.check(answer, CORRECT, MISSING, CORRECT)

    def test_only_a_full_answer_passes(self):
        import json
        import tempfile
        from pathlib import Path
        good = by_column(("가능 기간", "증권을 받은 날부터 15일, 청약일부터 30일 이내"), ("효력 발생", "발송한 때"), ("환급 기한", "접수일부터 3영업일"))
        question = WITHDRAWAL_COMPARISON["question"]
        for rows, code in (([(question, good)], 0), ([(question, good), (question, by_column(("근거", "약관")))], 1), ([("다른 질문", good)], 1)):
            with self.subTest(code=code, rows=len(rows)), tempfile.TemporaryDirectory() as folder:
                path = Path(folder) / "answers.jsonl"
                path.write_text("".join(json.dumps({"q": q, "a": a}) + "\n" for q, a in rows), encoding="utf-8")
                self.assertEqual(main(str(path)), code)

    def test_missing_application_limit_is_partial(self):
        self.check(by_row("증권을 받은 날부터 15일 이내", "접수일부터 3영업일 이내 반환"), PARTIAL, MISSING, CORRECT)

    def test_other_columns_and_missing_table_do_not_count(self):
        self.check(by_column(("근거", "약관")), MISSING, MISSING, MISSING)
        self.check("청약철회는 15일, 30일, 발송, 3영업일입니다.", MISSING, MISSING, MISSING)

    def test_source_is_read_across_line_breaks(self):
        text = "증권을 받은 \n날부터 15일 이내, 청약한 날부터 30일이 지나면 안 됩니다. 서면을 발송한 때 효력이 생기고 접수한 날부터 3\n영업일 이내에 돌려줍니다."
        self.assertEqual(set(in_source(text).values()), {True})
        self.assertTrue(in_source("의사를 발송한 때에 효력이 발생합니다")["효력 발생"])
        self.assertEqual(set(in_source("약관").values()), {False})

    def test_the_question_goes_to_the_model_and_not_to_the_fixed_notice(self):
        """정해진 안내로 끝나면 모델 답을 채점할 수 없다."""
        self.assertFalse(is_withdrawal_period_question(WITHDRAWAL_COMPARISON["question"]))


if __name__ == "__main__":
    unittest.main()
