"""근거에 있는 값을 검사가 읽지 못해 맞는 답을 버린 두 경우.

M08: 「지급률(%)」 머리글 아래 「10~100」을 답이 「10~100%」로 말했다. M02: 원본 줄바꿈이 「3개월」을 「3개 / 월」로 끊었다."""
from __future__ import annotations

import pytest

from daon2_user_api.document_understanding_adapter import _evidence_anchors
from daon2_user_api.question_answering import cited_anchors

ITEMS = "장해의 분류\n지급률(%)\n1) 기본동작에 제한을 남긴 때\n2) 심한 장해를 남긴 때\n3) 약간의 장해를 남긴 때\n"


def supported(answer: str, *texts: str) -> bool:
    return _evidence_anchors(answer) <= cited_anchors(texts)


@pytest.mark.parametrize("cells", ["10~100 \n100 \n 75 \n", "10∼100\n100\n75\n", "10 ~ 100\n100\n75\n"])
def test_percent_in_the_column_heading_belongs_to_the_cells(cells: str) -> None:
    text = ITEMS + cells + "나. 판정기준\n"
    assert supported("지급률은 10~100% 범위입니다.", text)
    assert supported("2번은 100%, 3번은 75%입니다.", text)


def test_value_outside_the_table_is_still_rejected() -> None:
    text = ITEMS + "10~100\n100\n75\n나. 판정기준\n30일 안에 신청하고 50 이상이면 인정한다.\n"
    assert not supported("지급률은 60%입니다.", text)
    assert not supported("30%입니다.", text)
    assert not supported("50%입니다.", text)


def test_cells_do_not_gain_other_units() -> None:
    assert not supported("100일 동안 지급합니다.", ITEMS + "10~100\n100\n75\n")


def test_numbers_without_a_percent_heading_are_not_percent() -> None:
    assert not supported("100%입니다.", "장해의 분류\n지급액(만원)\n1) 심한 장해\n100\n75\n")
    assert not supported("100%입니다.", "지급률은 (%)로 적는다고 정한 본문 문장이다.\n100\n75\n")


def test_another_unit_heading_makes_the_column_unknown() -> None:
    assert not supported("100%입니다.", "지급률(%)\n지급액(만원)\n1) 심한 장해\n100\n75\n")


def test_a_lone_number_line_is_not_a_column() -> None:
    assert not supported("895%입니다.", ITEMS + "895\n나. 판정기준\n")


def test_heading_does_not_reach_the_next_evidence() -> None:
    assert not supported("100%입니다.", ITEMS, "100\n75\n50\n")


@pytest.mark.parametrize(("text", "answer"), [
    ("상실일부터 3개\n월 이내에 신청한다.", "3개월 이내에 신청합니다."),
    ("상실일부터 3개 \r\n 월이 지난 뒤", "3개월이 지난 뒤입니다."),
    ("치료 뒤 48시\n간 동안 관찰한다.", "48시간 동안 관찰합니다."),
    ("모두 5단\n계로 나눈다.", "5단계로 나눕니다."),
])
def test_unit_broken_by_a_line_end_is_one_unit(text: str, answer: str) -> None:
    assert supported(answer, text)


@pytest.mark.parametrize(("text", "answer"), [
    ("특약 3개\n월 보험료를 더한다.", "3개월입니다."),
    ("특약 3개\n월납 계약", "3개월입니다."),
    ("상품 5단\n계약을 맺는다.", "5단계입니다."),
    ("회의는 9시\n간사가 연다.", "9시간입니다."),
    ("상실일부터 3개\n월 이내에 신청한다.", "6개월 이내입니다."),
])
def test_words_after_a_line_end_are_not_joined_into_a_unit(text: str, answer: str) -> None:
    assert not supported(answer, text)


def test_line_end_between_two_evidences_is_not_joined() -> None:
    assert not supported("3개월입니다.", "특약 3개", "월 이내에 신청한다.")
