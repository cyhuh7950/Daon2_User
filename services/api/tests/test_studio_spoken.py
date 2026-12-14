"""이르는 말투의 계획은 글을 고치지 않고 한 번만 다시 묻는다."""
from __future__ import annotations

import pytest

from daon2_user_api.studio_spoken import REMINDER, better_plan

TOLD = ["나눔은 순환이라고 말합니다.", "효과가 크다고 덧붙입니다.", "깔때기 모양이라는 점을 짚어 줍니다."]
PLAIN = ["나눔은 순환입니다.", "효과가 큽니다.", "깔때기 모양입니다."]


def plan(*texts, key="notes"):
    return {"slides" if key == "notes" else "scenes": [{"headline": f"제목 {i}", "items": [{"text": "글"}], "refs": ["S1"], key: one}
                                                        for i, one in enumerate(texts)]}


def asked(*answers, wanted=3, **more):
    reminders = []

    def ask(reminder):
        reminders.append(reminder)
        answer = answers[len(reminders) - 1]
        if isinstance(answer, Exception):
            raise answer
        return answer
    return better_plan(ask, wanted, ValueError, **more), reminders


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


@pytest.mark.parametrize("key", ["headline", "items", "refs", "notes"])
def test_다시_물은_답에_빠진_것이_있으면_첫_답을_쓴다(key):
    again = {"slides": [{**row, key: None} for row in plan(*PLAIN)["slides"]]}
    assert asked(plan(*TOLD), again)[0] == plan(*TOLD)


def test_장이_한둘_적은_것은_받지만_확정한_제목은_하나도_빠지면_안_된다():
    first, fewer = plan(*TOLD, *PLAIN[:2]), plan(*PLAIN, "좋습니다.")
    titles = [row["headline"] for row in first["slides"]]
    assert asked(first, fewer)[0] == fewer and asked(first, fewer, titles=titles)[0] == first
    full = plan(*PLAIN, *PLAIN[:2])
    renamed = {"slides": [*full["slides"][:4], {**full["slides"][4], "headline": "다른 제목"}]}
    assert asked(first, full, titles=titles)[0] == full and asked(first, renamed, titles=titles)[0] == first


def test_소스가_주장이나_증언을_적었으면_말했다는_말투로는_다시_묻지_않는다():
    quoted = plan("원고는 계약이 유효하다고 말합니다.", "피고는 계약이 무효라고 말합니다.", "선고는 다음 달입니다.")
    claims = "원고의 주장: 계약은 유효하다. 피고의 주장: 계약은 무효다."
    assert asked(quoted, source=claims) == (quoted, [""])
    coached = plan("숫자를 그대로 말씀하시면 됩니다.", *PLAIN[:2])
    assert asked(coached, plan(*PLAIN), source=claims)[0] == plan(*PLAIN)
    assert asked(plan(*TOLD), plan(*PLAIN), source="먹은 이웃의 의견을 들어 다음 달에 반영한다.")[0] == plan(*PLAIN)
