"""이르는 말투의 계획은 글을 고치지 않고 한 번만 다시 묻는다."""
from __future__ import annotations

import pytest

from daon2_user_api.studio_spoken import REMINDER, better_plan

TOLD = ["나눔은 순환이라고 말합니다.", "효과가 크다고 덧붙입니다.", "깔때기 모양이라는 점을 짚어 줍니다."]
PLAIN = ["나눔은 순환입니다.", "효과가 큽니다.", "깔때기 모양입니다."]


def plan(*texts, key="notes"):
    return {"slides" if key == "notes" else "scenes": [{key: one} for one in texts]}


def asked(*answers, wanted=3):
    reminders = []

    def ask(reminder):
        reminders.append(reminder)
        answer = answers[len(reminders) - 1]
        if isinstance(answer, Exception):
            raise answer
        return answer
    return better_plan(ask, wanted, ValueError), reminders


@pytest.mark.parametrize("key", ["notes", "narration"])
def test_이르는_말투면_일러_주고_한_번_다시_묻는다(key):
    assert asked(plan(*TOLD, key=key), plan(*PLAIN, key=key)) == (plan(*PLAIN, key=key), ["", REMINDER])


def test_발표자에게_이르는_문장은_하나만_있어도_다시_묻는다():
    first = plan("늘었습니다.", "숫자와 단위를 그대로 말씀하시면 됩니다.", "줄었습니다.")
    assert asked(first, plan(*PLAIN)) == (plan(*PLAIN), ["", REMINDER])


def test_바로_말하는_글이나_남의_말_한_문장은_다시_묻지_않는다():
    for texts in (PLAIN, ["피고는 계약이 무효라고 말합니다.", *PLAIN], ["", "", ""]):
        assert asked(plan(*texts)) == (plan(*texts), [""])


def test_다시_물은_답이_낫지_않거나_실패하면_첫_답을_쓴다():
    first = plan(*TOLD)
    for again in (plan(*TOLD), plan(*PLAIN[:2]), {}, ValueError()):  # 그대로, 장이 줄어듦, 빈 답, 실패
        assert asked(first, again)[0] == first


def test_한두_장만_쓴_답은_다시_물어_긴_쪽을_쓴다():
    assert asked(plan("가"), plan(*PLAIN), wanted=6) == (plan(*PLAIN), ["", ""])
    assert asked(plan("가"), {}, wanted=6)[0] == plan("가")


@pytest.mark.parametrize("answer", [{}, {"slides": None}, {"slides": ["글", {"notes": ["목록"]}, {"notes": None}]}])
def test_모양이_틀린_답도_받는다(answer):
    assert asked(answer, answer)[0] == answer
