"""이르는 말투의 계획은 글을 고치지 않고 한 번만 다시 묻는다."""
from __future__ import annotations

import pytest

from daon2_user_api.studio_spoken import REMINDER, THIN_REMINDER, better_plan, spoken_notes, without_rules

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


def picture(*counts, visual="hub", note="늘었습니다."):
    return {"slides": [{"visual": "cover", "headline": "표지", "items": [], "refs": ["S1"], "notes": note},
                       *({"visual": visual, "headline": f"제목 {i}", "items": [{"title": f"항목 {n}"} for n in range(count)], "refs": ["S1"], "notes": note}
                         for i, count in enumerate(counts))]}


def test_항목이_하나뿐인_장이_있으면_일러_주고_한_번_다시_묻는다():
    """2026-12-15 실제 동영상: 협력 기관 다섯 곳 가운데 「농가」만 나왔다."""
    assert asked(picture(1, 5, 4), picture(5, 5, 4)) == (picture(5, 5, 4), ["", THIN_REMINDER])
    first = picture(1, 5, 4)
    for again in (picture(1, 5, 4), picture(5), {}, ValueError(), picture(1, 1, 5)):  # 그대로, 장이 줄어듦, 빈 답, 실패, 더 나쁨
        assert asked(first, again)[0] == first
    told = picture(5, 5, 4, note=TOLD[0])
    assert asked(first, told)[0] == first  # 항목은 늘었어도 말투가 나빠진 답은 쓰지 않는다


@pytest.mark.parametrize("visual", ["text", "kpi", "section", "cover", "agenda", "table", "chart", None])
def test_항목이_하나여도_되는_장은_다시_묻지_않는다(visual):
    assert asked(picture(1, 1, 1, visual=visual))[1] == [""]


def test_표나_차트가_있는_장은_항목이_없어도_다시_묻지_않는다():
    plan = picture(0, 5, 5)
    plan["slides"][1]["table"] = {"columns": ["가"], "rows": [["나"]]}
    assert asked(plan)[1] == [""]


def test_말투와_모자란_항목을_함께_일러_준다():
    assert asked(picture(1, 5, 4, note=TOLD[0]), picture(5, 5, 4)) == (picture(5, 5, 4), ["", REMINDER + THIN_REMINDER])


LEAKED = ["layer는 맨 아래 바탕을 1로 한 층 번호이며, 맨 아래 바탕은 1, 맨 위는 4입니다.", "같은 것을 두 시점에 잰 숫자는 시점과 값을 나누어 적고 있습니다.",
          "앞의 kpi 장과 숫자가 겹치지만, 여기서는 시기와 변화의 흐름을 이어서 말합니다.", "pyramid의 층은 맨 아래 바탕을 1로 하여 난 숫자를 적습니다.",
          "첫 항목이 꼭대기이고 마지막 항목이 맨 아래 바탕이며, 바탕 번호는 1입니다.", "한 장에는 한 가지 변화만 담고, headline도 그 변화만 말합니다.",
          "바꾼 것이 둘이면 장을 나누었고, 여기서는 혼자 먹는 저녁 횟수만 다룹니다.", "narration 텍스트는 5단계 순환 구조를 그대로 전달해야 합니다.",
          "앞의 장과 달리 이번 장은 혼자 먹는 저녁 횟수만 다루고 있습니다."]


@pytest.mark.parametrize("leaked", LEAKED)
def test_노트에_섞인_지시문_말은_뺀다(leaked):
    assert spoken_notes(f"참여 가구가 늘었습니다. {leaked} 만족도는 87%입니다.") == "참여 가구가 늘었습니다. 만족도는 87%입니다."
    assert without_rules(f"늘었습니다. {leaked}") == "늘었습니다."
    assert without_rules(f"늘었습니다. {leaked}", source=f"머리말 {leaked} 꼬리말") == f"늘었습니다. {leaked}"  # 소스에 있는 말이면 둔다
    assert without_rules(leaked) == leaked  # 남는 문장이 없으면 빼지 않는다


@pytest.mark.parametrize("plain", ["나눔은 다시 처음으로 돌아오는 흐름입니다.", "올해 KPI는 매출 10억 원입니다.", "한 번에 한 가지 변화만 시도합니다.",
                                   "맨 아래 바탕은 위생 교육입니다.", "두 시점의 숫자를 비교하면 차이가 큽니다.", "다음 장에서 이어 보겠습니다.", "첫 항목이 가장 비쌉니다.",
                                   "맨 아래 바탕을 1로 보면 위원회는 그 위, 세 팀은 같은 층에 놓입니다.", "두 시점에 잰 숫자로 보면 함께 먹는 경험이 늘었습니다."])
def test_지시문과_비슷한_보통_말은_빼지_않는다(plain):
    assert without_rules(f"늘었습니다. {plain}") == f"늘었습니다. {plain}"
