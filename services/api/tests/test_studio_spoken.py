"""이르는 말투의 계획은 글을 고치지 않고 한 번만 다시 묻는다."""
from __future__ import annotations

import pytest

from daon2_user_api.studio_spoken import REMINDER, STRANGE_REMINDER, THIN_REMINDER, better_plan, paired_without_rules, spoken_notes, without_rules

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


def test_비운_숫자_장도_다시_묻는다():
    """2026-12-15 실제 슬라이드: 「9분에서 6분 이하로 줄인다」 숫자 장이 항목 없이 와서 제목만 있는 빈 장이 됐다."""
    first, again = picture(0, 1, visual="kpi"), picture(2, 1, visual="kpi")
    assert asked(first, again) == (again, ["", THIN_REMINDER])
    one = picture(1, 1, visual="kpi")  # 숫자 장은 하나여도 채워진 것이다
    assert asked(first, one)[0] == one
    blank = {"slides": [first["slides"][0], {**first["slides"][1], "items": [{"title": "", "text": ""}]}, first["slides"][2]]}
    assert asked(blank, one)[0] == one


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
          "앞의 장과 달리 이번 장은 혼자 먹는 저녁 횟수만 다루고 있습니다.",
          "앞 장과 달리 여기서는 식사 횟수 변화만 말합니다.", "버리는 식재료가 줄어든 변화가 이 장의 핵심입니다.",
          "혼자 먹는 저녁 횟수가 줄어든 변화가 이 장면의 핵심입니다.", "이 슬라이드의 요점은 함께 먹는 즐거움입니다."]


@pytest.mark.parametrize("leaked", LEAKED)
def test_노트에_섞인_지시문_말은_뺀다(leaked):
    assert spoken_notes(f"참여 가구가 늘었습니다. {leaked} 만족도는 87%입니다.") == "참여 가구가 늘었습니다. 만족도는 87%입니다."
    assert without_rules(f"늘었습니다. {leaked}") == "늘었습니다."
    assert without_rules(f"늘었습니다. {leaked}", source=f"머리말 {leaked} 꼬리말") == f"늘었습니다. {leaked}"  # 소스에 있는 말이면 둔다
    assert without_rules(leaked) == leaked  # 남는 문장이 없으면 빼지 않는다


@pytest.mark.parametrize("plain", ["나눔은 다시 처음으로 돌아오는 흐름입니다.", "올해 KPI는 매출 10억 원입니다.", "한 번에 한 가지 변화만 시도합니다.",
                                   "맨 아래 바탕은 위생 교육입니다.", "두 시점의 숫자를 비교하면 차이가 큽니다.", "다음 장에서 이어 보겠습니다.", "첫 항목이 가장 비쌉니다.",
                                   "맨 아래 바탕을 1로 보면 위원회는 그 위, 세 팀은 같은 층에 놓입니다.", "두 시점에 잰 숫자로 보면 함께 먹는 경험이 늘었습니다.",
                                   "이 장의 핵심은 참여 가구가 340가구로 늘었다는 점입니다.", "이 정책의 핵심입니다.", "이 장비의 핵심 부품입니다.",
                                   "이 장에서 가장 중요한 것은 안전입니다."])
def test_지시문과_비슷한_보통_말은_빼지_않는다(plain):
    assert without_rules(f"늘었습니다. {plain}") == f"늘었습니다. {plain}"


def test_항목이_늘지_않은_답은_모자란_장이_사라졌어도_쓰지_않는다():
    """2026-12-15 독립 검토: 모자란 장을 없애거나 이름만 바꾸고 다른 장의 항목을 줄인 답이 쓰였다."""
    first = picture(1, 4, 6, 4)
    relabelled, emptied = picture(1, 4, 6, 4), picture(0, 4, 6, 4)
    relabelled["slides"][1]["visual"] = "text"
    emptied["slides"][1]["chart"] = {"categories": [], "series": []}
    for again in (picture(2, 2, 2, 2), relabelled, emptied, picture(4, 6, 4)):
        assert asked(first, again)[0] == first
    assert asked(first, picture(5, 4, 6, 4))[0] == picture(5, 4, 6, 4)


def test_빈_표나_차트는_내용으로_치지_않는다():
    plan = picture(1, 5, 5)
    plan["slides"][1] |= {"table": {"columns": [], "rows": []}, "chart": {"categories": [], "series": []}}
    assert len(asked(plan, plan)[1]) == 2


def test_항목이_늘어도_이르는_말투가_더_많아진_답은_쓰지_않는다():
    first, again = picture(1, 5, 4, 4, note=TOLD[0]), picture(5, 5, 4, 4, note="숫자를 그대로 말씀하시면 됩니다.")
    for row in first["slides"][:2]:
        row["notes"] = PLAIN[0]
    assert asked(first, again)[0] == first


def test_확정한_구성에서_요지가_하나뿐이거나_빈_장은_다시_묻지_않는다():
    titles = ["표지", "제목 0", "제목 1"]
    assert asked(picture(1, 5), titles=titles, few=["제목 0"])[1] == [""]
    assert asked(picture(0, 5), titles=titles)[1] == [""]  # 빈 장은 확정한 요지로 채운다
    assert len(asked(picture(1, 5), picture(1, 5), titles=titles)[1]) == 2


@pytest.mark.parametrize("said, plain", [("Application Layer 방어", "application layer는 공격의 70%를 막습니다."), ("", "confusion matrix는 오답 12건을 보여 줍니다."),
                                         ("T cell", "T cells가 30% 늘었습니다."), ("", "앞 장과 달리 올해는 비용이 30억 원 늘었습니다."), ("KPI 장을 봅니다", "kpi 장은 넷입니다.")])
def test_사실을_담은_보통_말은_지시문_낱말과_같아도_둔다(said, plain):
    assert without_rules(f"늘었습니다. {plain}", said) == f"늘었습니다. {plain}"


def test_내레이션과_읽는_글은_같은_문장을_함께_뺀다():
    base, rule, read = "안전은 바탕부터 쌓습니다.", "맨 아래 바탕을 1로 하여 네 층입니다.", "맨 아래 바탕을 일로 하여 네 층입니다."
    assert paired_without_rules(f"{base} {rule}", f"{base} {read}") == (base, base)
    assert paired_without_rules(f"{base} 레이어는 번호입니다.", f"{base} layer는 번호입니다.") == (base, base)
    assert paired_without_rules(f"{base} {rule}", f"{base} {read} 끝입니다.") == (base, "")  # 문장 수가 다르면 읽는 글을 버린다
    assert paired_without_rules(base, "안전은 바탕부터 싸습니다. 끝.") == (base, "안전은 바탕부터 싸습니다. 끝.")
    assert paired_without_rules(rule, read) == (rule, read) and paired_without_rules(None, 3) == ("", "")


def test_모자란_장이_나아졌으면_다른_장의_항목이_조금_적은_것은_받는다():
    assert asked(picture(1, 6, 6, 6), picture(4, 5, 4, 4))[0] == picture(4, 5, 4, 4)


def test_모자랐던_그림이_채워졌으면_전체_장이_하나_적어도_받는다():
    first, again = picture(1, 4, 4, 4, 4, 4), picture(5, 4, 4, 4, 4)
    for plan in (first, again):
        for row, visual in zip(plan["slides"][2:], ("cycle", "funnel", "matrix", "pyramid", "steps")):
            row["visual"] = visual
    assert asked(first, again)[0] == again
    again["slides"][1]["visual"] = "steps"  # 모자랐던 hub가 사라졌다
    assert asked(first, again)[0] == first


@pytest.mark.parametrize("said, leaked", [("올해 KPI는 매출", LEAKED[2]), ("Matrix 조직", "matrix의 네 칸에 나누어 적습니다."), ("players는 열 명", "layer는 층 번호입니다.")])
def test_소스에_같은_낱말이_있어도_지시문_말은_뺀다(said, leaked):
    assert without_rules(f"늘었습니다. {leaked}", said) == "늘었습니다."


def test_표지에_항목이_늘어난_것은_모자란_장을_채운_것이_아니다():
    first, again = picture(1, 4, 4), picture(1, 4, 4)
    again["slides"][1]["visual"] = "text"
    again["slides"][0]["items"] = [{"title": "가"}, {"title": "나"}]
    assert asked(first, again)[0] == first


def graded(data):
    """시험용 가려내기: 제목이 「지어낸」으로 시작하는 장의 수, 있는 근거(S1)를 댄 장의 수, 지어냈는데 근거 번호까지 없는 번호인 장의 수."""
    rows = data.get("slides") or []
    strange = [row for row in rows if row["headline"].startswith("지어낸")]
    return len(strange), sum("S1" in row["refs"] for row in rows), sum(bool(row["refs"]) and "S1" not in row["refs"] for row in strange)


def made_up(data, *indexes):
    return {"slides": [{**row, "headline": f"지어낸 {i}"} if i in indexes else row for i, row in enumerate(data["slides"])]}


def each(data, **more):
    return {"slides": [data["slides"][0], *({**row, **more} for row in data["slides"][1:])]}


def cards(count, items=3, **more):
    return {"slides": [{"headline": f"제목 {i}", "visual": "cards" if i else "cover", "items": [{"title": "이름", "text": "설명 글"}] * (items if i else 0), "refs": ["S1"], "notes": "글", **more}
                       for i in range(count)]}


def test_지어낸_장이_있으면_한_번_다시_물어_지어낸_장이_적은_쪽을_쓴다():
    good = plan(*PLAIN)
    assert asked(made_up(good, 1), good, grounded=graded) == (good, ["", STRANGE_REMINDER])
    assert asked(good, grounded=graded) == (good, [""])


def test_다시_물어도_지어냈거나_실패하면_첫_답을_그대로_쓴다():
    """낱말로 어림한 판단이라 틀릴 수 있다: 장을 빼지 않고, 되던 생성이 실패하지 않는다."""
    good = plan(*PLAIN)
    for bad in (made_up(good, 1), made_up(good, 1, 2)):
        for again in (bad, made_up(good, 1, 2), ValueError(), {}):
            assert asked(bad, again, grounded=graded)[0] == bad


def test_반_넘게_지어내고_근거도_가짜인_답은_짧아도_온전한_답으로_바꾼다():
    """실제 모델 답: 16장 중 15장을 지어내고 없는 번호를 댔고, 다시 물은 답은 6장이나 9장이었다."""
    first = made_up(each(cards(16), refs=["S28"]), *range(1, 16))
    longer = cards(16)  # 시킨 것보다 길면 항목이 모자란 장이 하나 있어도 나머지가 시킨 만큼 온전하다
    longer["slides"][5]["items"] = [{"text": "가"}]
    for again in (cards(9), cards(6), longer):
        assert asked(first, again, wanted=9, grounded=graded)[0] == again
    for again in (cards(2), each(cards(9), items=[]), each(cards(9), refs=[]), cards(9, 1), made_up(each(cards(16), refs=["S28"]), *range(1, 16)),
                  made_up(each(cards(9), refs=["S28"]), *range(1, 9)), made_up(cards(9), 1, 2, 3), each(cards(9), refs=["S28"])):
        assert asked(first, again, wanted=9, grounded=graded)[0] == first


@pytest.mark.parametrize("refs", [["S1"], []])
def test_근거가_있거나_비었으면_시킨_것보다_길어도_줄어든_답은_쓰지_않는다(refs):
    first = made_up(each(cards(13), refs=refs), *range(1, 13))
    assert asked(first, cards(10), wanted=10, grounded=graded)[0] == first


@pytest.mark.parametrize("worse", [cards(9), cards(5), each(cards(10), items=[]), each(cards(10), refs=["S9"]), each(cards(10), refs=[]), each(cards(10), notes=""),
                                   cards(10, 1), each(cards(10), headline=""), each(cards(10), headline=" "), each(cards(10), notes=TOLD[0]),
                                   each(cards(10), items=[{"title": "이름", "text": ""}] * 3)])
@pytest.mark.parametrize("flagged", [(3,), tuple(range(1, 10))])
@pytest.mark.parametrize("titles", [(), tuple(f"제목 {i}" for i in range(10))])
def test_바른_답을_지어낸_것으로_잘못_봐도_첫_답만_못한_답은_쓰지_않는다(worse, flagged, titles):
    """2026-12-15 재검토: 장·본문·근거가 준 답이 의심이 적다는 이유로 쓰였고, 근거가 없는 답은 생성이 실패했다."""
    first = made_up(cards(10), *flagged)
    assert asked(first, worse, wanted=10, titles=titles, grounded=graded)[0] == first


def test_확정한_제목을_잃은_답은_지어낸_장이_적어도_쓰지_않는다():
    first, again = cards(3), cards(3)
    again["slides"][2]["headline"] = "다른 제목"
    flag = lambda data: (int(data is first), 3, 0)
    assert asked(first, again, titles=[f"제목 {i}" for i in range(3)], grounded=flag)[0] == first
    assert asked(first, again, grounded=flag)[0] == again


@pytest.mark.parametrize("first, again", [(cards(2), cards(10)), (cards(10, 1), cards(10)), (each(cards(10), notes="숫자를 그대로 말씀하시면 됩니다."), cards(10))])
def test_짧거나_모자라거나_이르는_말투인_답은_다음_답이_의심받아도_전처럼_고친다(first, again):
    """의심은 전부터 있던 고르기를 바꾸지 않는다: 잘 채운 장일수록 낱말이 많아 의심받기 쉽다."""
    again = made_up(again, *range(1, 10))
    assert asked(first, again, wanted=10, grounded=graded)[0] == again


@pytest.mark.parametrize("rows", [[], [["가", "나"]]])
def test_표의_줄이_준_답은_의심이_적어도_쓰지_않는다(rows):
    first, again = (each(cards(6, 0), visual="table", items=[], table={"columns": ["구분", "내용"], "rows": one}) for one in ([["가", "나"]] * 3, rows))
    assert asked(made_up(first, 1, 2), again, wanted=6, grounded=graded)[0] == made_up(first, 1, 2)
