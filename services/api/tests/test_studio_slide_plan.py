"""스튜디오 슬라이드 v2 계획 검증(슬라이드·동영상 디자인 1단계 작업 1)."""
from __future__ import annotations

import pytest

from daon2_user_api.studio_context_builder import ContextPack, Passage
from daon2_user_api.studio_slide_plan import SCHEMA_NAME, STUDIO_SLIDE_SCHEMA, is_v2, plan_prompt, validate_v2
from daon2_user_api.studio_workspace import StudioError


def pack(refs, text="가상 도서관은 무인 대출 기기를 운영한다. 참여율 12%"):
    return ContextPack(tuple(Passage(r, "sv-1", "src-1", "a.txt", None, "page", "1", None, text) for r in refs), False, 1)


def s(visual, headline, *, items=None, refs=None):
    if items is None:
        items = [{"title": "가", "text": "무인 대출 기기", "value": None}, {"title": "나", "text": "회원증 인식", "value": None},
                 {"title": "다", "text": "반납함 운영", "value": None}]
    return {"visual": visual, "headline": headline, "items": items, "table": None, "chart": None, "notes": "노트",
            "refs": ["S1"] if refs is None else refs}


def test_첫_장은_표지로_고정한다():
    body, _, _ = validate_v2({"title": "T", "slides": [s("cards", "가"), s("steps", "나")]}, pack(["S1"]))
    assert body["slides"][0]["visual"] == "cover"


def test_모르는_근거_번호는_버리고_모두_없으면_경고():
    body, warnings, _ = validate_v2({"title": "T", "slides": [s("cover", "표지"), s("cards", "가", refs=["S9"]),
                                                               s("cards", "나")]}, pack(["S1"]))
    assert body["slides"][1]["refs"] == []
    assert any(w["code"] == "UNVERIFIED_CLAIM" for w in warnings)


def test_kpi_숫자가_근거에_없으면_값을_지운다():
    slide = s("kpi", "가", items=[{"title": "참여", "text": "기관", "value": "37%"}, {"title": "참여율", "text": "이용자", "value": "12%"}])
    body, warnings, _ = validate_v2({"title": "T", "slides": [s("cover", "표지"), slide]}, pack(["S1"]))
    values = [item["value"] for item in body["slides"][1]["items"]]
    assert values == [None, "12%"]
    assert any(w["code"] == "UNVERIFIED_CLAIM" for w in warnings)


def test_정해진_구성이_아니면_cards로_바꾼다():
    body, _, _ = validate_v2({"title": "T", "slides": [s("cover", "표지"), s("bogus", "가")]}, pack(["S1"]))
    assert body["slides"][1]["visual"] == "cards"


def test_장_수가_하한보다_적으면_STUDIO_VALIDATION_FAILED():
    with pytest.raises(StudioError) as error:
        validate_v2({"title": "T", "slides": [s("cover", "표지")]}, pack(["S1"]))
    assert error.value.code == "STUDIO_VALIDATION_FAILED"


def test_요청문에는_장_수와_글머리표_금지가_들어간다():
    text = plan_prompt("발표 자료 슬라이드 6장")
    assert "발표 자료 슬라이드 6장" in text and "글머리표" in text


def test_is_v2는_스키마_이름으로_판단한다():
    assert is_v2({"schema": SCHEMA_NAME}) and not is_v2({"schema": "studio.slides.v1"}) and SCHEMA_NAME == "studio.slides.v2"


# ---- 기본형 보강: 도식 7종·아이콘·center·axes

def _four(icon=None):
    names = ["씨앗", "싹", "열매", "수확"]
    return [{"title": n, "text": "무인 대출 기기", "value": None, "icon": icon} for n in names]


def _placed(items, axes=("효과", "비용")):
    """matrix 네 항목에 그리는 순서대로 칸 기준을 붙인다."""
    cells = [("작음", "큼"), ("큼", "큼"), ("작음", "작음"), ("큼", "작음")]
    return [{**item, "levels": f"{axes[0]} {x}, {axes[1]} {y}"} for item, (x, y) in zip(items, cells)]


def _diagram(visual, items=None, **extra):
    return {**s(visual, "순환으로 이어집니다", items=items if items is not None else _four()), **extra}


def _validated(slide, text="가상 도서관은 무인 대출 기기를 운영한다. 참여율 12%"):
    return validate_v2({"title": "T", "slides": [s("cover", "표지"), slide]}, pack(["S1"], text))


def test_prompt_lists_new_visuals_and_icons():
    text = plan_prompt("6장")
    assert all(v in text for v in ("cycle", "funnel", "pyramid", "hierarchy", "hub", "matrix", "before_after"))
    assert "users(" in text and "24자" in text and "12자" in text


def test_validate_keeps_icon_center_axes():
    items = [{**i, "icon": "sprout"} for i in _four()]
    body, _, _ = _validated(_diagram("cycle", items, center="1년"))
    slide = body["slides"][1]
    assert slide["visual"] == "cycle" and slide["center"] == "1년" and slide["items"][0]["icon"] == "sprout"
    body, _, _ = _validated(_diagram("matrix", _placed(_four()), axes=["효과", "비용"]))
    assert body["slides"][1]["visual"] == "matrix" and body["slides"][1]["axes"] == ["효과", "비용"]
    assert "center" not in body["slides"][1]


def test_unknown_icon_saved_as_none():
    items = [{**item, "title": title} for item, title in zip(_four("사람"), ["가", "나", "다", "라"])]  # 제목에도 뜻 낱말이 없다
    body, _, _ = _validated(_diagram("cycle", items, center="1년"))
    assert all(item["icon"] is None for item in body["slides"][1]["items"])


def test_matrix_without_axes_becomes_grid():
    body, _, _ = _validated(_diagram("matrix"))
    assert body["slides"][1]["visual"] == "grid" and "axes" not in body["slides"][1]


def test_hub_without_center_becomes_cards():
    body, _, _ = _validated(_diagram("hub"))
    assert body["slides"][1]["visual"] == "cards"


def test_diagram_item_count_out_of_range_becomes_cards():
    two = _four()[:2]
    assert _validated(_diagram("cycle", two, center="1년"))[0]["slides"][1]["visual"] == "cards"  # steps는 3~6이라 못 쓴다
    assert _validated(_diagram("before_after", _four()[:3]))[0]["slides"][1]["visual"] == "cards"  # compare는 2뿐
    assert _validated(_diagram("funnel", two))[0]["slides"][1]["visual"] == "cards"


def test_funnel_value_not_in_source_is_removed():
    items = [{"title": "가", "text": "", "value": "999", "icon": None}, {"title": "나", "text": "", "value": "12%", "icon": None},
             {"title": "다", "text": "", "value": None, "icon": None}]
    body, warnings, _ = _validated(_diagram("funnel", items))
    assert [i["value"] for i in body["slides"][1]["items"]] == [None, "12%", None]
    assert any(w["code"] == "UNVERIFIED_CLAIM" for w in warnings)


def test_old_body_without_new_keys_still_valid():
    body, _, _ = _validated(s("cards", "가"))
    assert body["slides"][1]["visual"] == "cards"
    assert all(item.get("icon") is None for item in body["slides"][1]["items"])


def test_cover_table_split_keeps_icons_by_number():
    cover = {**s("cover", "표지"), "table": {"columns": ["a"], "rows": [["b"]]}}
    slide = _diagram("cycle", [{**i, "icon": "sprout"} for i in _four()], center="1년")
    body, _, _ = validate_v2({"title": "T", "slides": [cover, slide]}, pack(["S1"]))
    cyc = [x for x in body["slides"] if x["visual"] == "cycle"][0]
    assert cyc["items"][0]["icon"] == "sprout" and cyc["center"] == "1년"


@pytest.mark.parametrize("visual,count,expected", [("cycle", 2, "cards"), ("cycle", 8, "cards"), ("before_after", 3, "cards"),
                                                   ("before_after", 1, "cards"), ("cycle", 7, "cards"), ("funnel", 2, "cards")])
def test_count_fallback_stays_inside_fallback_budget(visual, count, expected):
    items = [{"title": f"항{i}", "text": "무인 대출 기기", "value": None, "icon": None} for i in range(count)]
    body, _, _ = _validated(_diagram(visual, items, center="1년"))
    assert body["slides"][1]["visual"] == expected


def test_count_fallback_uses_mapped_visual_when_in_range():
    two = [{"title": "가", "text": "무인 대출 기기", "value": None}, {"title": "나", "text": "회원증", "value": None}]
    three = two + [{"title": "다", "text": "반납함", "value": None}]
    assert _validated(_diagram("cycle", two, center="1"))[0]["slides"][1]["visual"] == "cards"  # steps는 3~6, cards 2~4
    assert _validated(_diagram("before_after", three))[0]["slides"][1]["visual"] == "cards"


@pytest.mark.parametrize("visual,count,axes", [("before_after", 2, None), ("cycle", 3, None), ("pyramid", 3, None),
                                               ("hierarchy", 3, None), ("hub", 3, None), ("matrix", 4, ["효과", "비용"])])
def test_diagram_value_not_in_source_is_removed(visual, count, axes):
    """before_after는 값을 크게 그린다. 도식은 모두 funnel처럼 근거 없는 값을 지우고 경고한다."""
    values = ["777일", "12%", None, None][:count]
    items = [{"title": f"항{i}", "text": "무인 대출 기기", "value": v, "icon": None} for i, v in enumerate(values)]
    body, warnings, _ = _validated(_diagram(visual, _placed(items) if visual == "matrix" else items, center="1년", axes=axes))
    assert body["slides"][1]["visual"] == visual
    assert [i["value"] for i in body["slides"][1]["items"]] == [None, "12%", None, None][:count]
    assert any(w["code"] == "UNVERIFIED_CLAIM" for w in warnings)


@pytest.mark.parametrize("visual,count,expected", [("funnel", 2, "cards"), ("funnel", 6, "cards"), ("before_after", 3, "cards")])
def test_count_fallback_moves_only_verified_values_into_title(visual, count, expected):
    """값을 그리지 않는 구성으로 바뀌어도 확인된 값은 이름표에 남고, 근거 없는 값은 이름표로도 가지 않는다."""
    values = ["12%", "777일", None, None, None, None][:count]
    items = [{"title": f"항목{'가나다라마바'[i]}", "text": "무인 대출 기기", "value": v, "icon": None} for i, v in enumerate(values)]
    body, warnings, _ = _validated(_diagram(visual, items))
    slide = body["slides"][1]
    assert slide["visual"] == expected and [i["title"] for i in slide["items"]][:2] == ["항목가 12%", "항목나"]
    assert all(i["value"] is None for i in slide["items"])
    assert any(w["code"] == "UNVERIFIED_CLAIM" for w in warnings)


@pytest.mark.parametrize("visual,count", [("cards", 2), ("icon_rows", 3), ("steps", 3), ("compare", 2), ("grid", 4), ("text", 1)])
def test_value_is_checked_on_every_visual(visual, count):
    """값을 그리지 않는 구성이라도 항목 목록·글 내보내기에는 나가므로 근거 없는 값은 지우고 경고한다."""
    values = ["777일", "12%", None, None][:count]
    items = [{"title": f"항목{'가나다라'[i]}", "text": "무인 대출 기기", "value": v} for i, v in enumerate(values)]
    body, warnings, _ = _validated(s(visual, "가", items=items))
    assert [i["value"] for i in body["slides"][1]["items"]] == [None, "12%", None, None][:count]
    assert any(w["code"] == "UNVERIFIED_CLAIM" for w in warnings)


# ---- 실제 화면 시험(2026-12-14)에서 찾은 결함

def _flagged_matrix(flags, axes=("효과", "준비 부담"), levels="효과 {}, 준비 부담 {}"):
    names = ["도시락 나눔", "부엌 넓히기", "소식지 만들기", "야외 잔치"]
    items = [{"title": n, "text": "", "value": None, "icon": None, "levels": levels.format(*f) if all(f) else None} for n, f in zip(names, flags)]
    slide = {**s("matrix", "네 칸"), "items": items, "axes": axes and list(axes)}
    body, _, _ = validate_v2({"title": "T", "slides": [s("cover", "표지"), slide]}, pack(["S1"]))
    return body["slides"][1]


def test_matrix_항목은_두_기준의_크고_작음에_맞는_칸_순서로_놓는다():
    slide = _flagged_matrix([("큼", "작음"), ("큼", "큼"), ("작음", "작음"), ("작음", "큼")])
    assert slide["visual"] == "matrix"
    # 그리는 순서: 왼쪽 위(가로 작음·세로 큼), 오른쪽 위, 왼쪽 아래, 오른쪽 아래(가로 큼·세로 작음)
    assert [i["title"] for i in slide["items"]] == ["야외 잔치", "부엌 넓히기", "소식지 만들기", "도시락 나눔"]
    assert all("levels" not in i for i in slide["items"])


@pytest.mark.parametrize("flags", [[("큼", "큼")] * 4, [(None, None)] * 4, [("큼", "작음"), ("큼", "큼"), ("작음", "작음"), ("작음", None)]])
def test_matrix_칸을_정할_수_없으면_축_없는_grid로_바꾼다(flags):
    slide = _flagged_matrix(flags)
    assert slide["visual"] == "grid" and not slide.get("axes")


def test_목록에_없는_아이콘_이름은_비슷한_이름이나_제목_낱말로_고른다():
    items = [{"title": "가", "text": "무인 대출 기기", "value": None, "icon": "home"},
             {"title": "동네 학교", "text": "회원증 인식", "value": None, "icon": None},
             {"title": "다", "text": "반납함 운영", "value": None, "icon": "hand-coin"},
             {"title": "라", "text": "반납함 운영", "value": None, "icon": "zzz"}]
    body, _, _ = validate_v2({"title": "T", "slides": [s("cover", "표지"), s("cards", "나", items=items)]}, pack(["S1"]))
    assert [i["icon"] for i in body["slides"][1]["items"]] == ["house", "school", "hand-coins", None]


def test_요청문은_칸_기준과_전후_숫자를_묻는다():
    text = plan_prompt("발표 자료 슬라이드 6장")
    assert "cells" in text and "효과 큼, 준비 부담 작음" in text
    assert "pyramid는 첫 항목이 맨 위" in text
    assert "before_after" in text and "500kg" in text


def test_도식에_필요한_값은_스키마에서_빼먹을_수_없다():
    """선택 항목이면 모델이 axes·center를 통째로 빼서 도식이 카드로 바뀐다(2026-12-14 실제 모델 답)."""
    from daon2_user_api.authoring.slide_plan import SLIDE_PLAN_SCHEMA
    from daon2_user_api.studio_slide_plan import STUDIO_SLIDE_SCHEMA
    slide = STUDIO_SLIDE_SCHEMA["properties"]["slides"]["items"]
    assert {"center", "axes"} <= set(slide["required"])
    # 항목마다 빈 값까지 적게 하면 모델이 한두 장만 쓰고 끝내는 일이 늘었다(실측 8회 중 2회) → 항목의 추가 값은 선택으로 둔다
    assert slide["properties"]["items"]["items"]["required"] == ["title", "text", "value"]
    original = SLIDE_PLAN_SCHEMA["properties"]["slides"]["items"]  # 문서 작성(제안서) 스키마는 그대로
    assert "axes" not in original["required"] and original["properties"]["items"]["items"]["required"] == ["title", "text", "value"]


def test_hub_둘레에_가운데와_같은_항목을_되풀이하지_않는다():
    items = [{"title": t, "text": "무인 대출 기기", "value": None, "icon": None} for t in ("동네  부엌", "농가", "학교", "시장")]
    body, _, _ = _validated(_diagram("hub", items, center="동네 부엌"))
    assert [i["title"] for i in body["slides"][1]["items"]] == ["농가", "학교", "시장"]
    body, _, _ = _validated(_diagram("hub", items[:3], center="동네 부엌"))  # 빼면 3개에 못 미치면 그대로 둔다
    assert body["slides"][1]["visual"] == "hub" and len(body["slides"][1]["items"]) == 3


def test_요청문은_숫자에_단위를_붙이라고_한다():
    text = plan_prompt("6장")
    assert "단위" in text and "가운데 글과 같은 항목" in text


def test_표지_제목이_비면_표지를_버리지_않고_항목이나_자료_제목으로_채운다():
    cover = {**s("cover", "", items=[{"title": "공유부엌", "text": "안내", "value": None}], refs=[])}
    body, _, _ = validate_v2({"slides": [cover, s("cards", "가")]}, pack(["S1"]))
    assert body["slides"][0]["visual"] == "cover" and body["slides"][0]["headline"] == "공유부엌"
    body, _, _ = validate_v2({"title": "동네 안내", "slides": [{**cover, "items": []}, s("cards", "가")]}, pack(["S1"]))
    assert body["slides"][0]["headline"] == "동네 안내"


def test_도식의_숫자_없는_값은_지운다():
    items = [{"title": t, "text": "무인 대출 기기", "value": v, "icon": None} for t, v in (("농가", "농가"), ("학교", "12%"), ("시장", "맨 위"))]
    body, _, _ = _validated(_diagram("hub", items, center="부엌"))
    assert [(i["title"], i["value"]) for i in body["slides"][1]["items"]] == [("농가", None), ("학교", "12%"), ("시장", None)]


def test_숫자_없는_전후_값은_지우지_않고_다른_도식의_값은_설명으로_옮긴다():
    items = [{"title": t, "text": "", "value": v, "icon": None} for t, v in (("도입 전", "종이"), ("도입 후", "전자"))]
    body, _, _ = _validated(_diagram("before_after", items))
    assert [i["value"] for i in body["slides"][1]["items"]] == ["종이", "전자"]
    items = [{"title": t, "text": "", "value": v, "icon": None} for t, v in (("안 사람", "수천 명"), ("온 사람", "수백 명"), ("남은 사람", "열 명"))]
    body, _, _ = _validated(_diagram("funnel", items))
    assert [i["value"] for i in body["slides"][1]["items"]] == ["수천 명", "수백 명", "열 명"]
    items = [{"title": t, "text": "", "value": v, "icon": None} for t, v in (("농가", "농가"), ("학교", "급식"), ("시장", None))]
    body, _, _ = _validated(_diagram("hub", items, center="부엌"))
    assert [(i["value"], i["text"]) for i in body["slides"][1]["items"]] == [(None, ""), (None, "급식"), (None, "")]


@pytest.mark.parametrize("layers, order", [((1, 2, 3, 4), "라다나가"), ((4, 3, 2, 1), "가나다라"), ((None, 1, 2, 3), "가나다라"), ((1, 1, 2, 3), "가나다라")])
def test_피라미드는_층_번호가_작은_항목을_아래에_놓는다(layers, order):
    """모델이 바탕부터 적으면 위아래가 뒤집혔다(2026-12-14 실제 화면). 층 번호를 믿을 수 없으면 적힌 순서를 둔다."""
    items = [{"title": t, "text": "무인 대출 기기", "value": None, "icon": None, "layer": n} for t, n in zip("가나다라", layers)]
    body, _, _ = _validated(_diagram("pyramid", items))
    assert "".join(i["title"] for i in body["slides"][1]["items"]) == order
    assert all("layer" not in i for i in body["slides"][1]["items"])


def test_노트는_청중에게_말할_문장으로_요청한다():
    """노트는 동영상 내레이션으로 그대로 읽힌다. 「~을 설명합니다」식 장 소개를 쓰지 말라고 한다."""
    text = plan_prompt("6장")
    assert "소리 내어" in text and "layer" in text and "설명합니다" in text.split("6) ")[1]


RIGHT = [("큼", "작음"), ("큼", "큼"), ("작음", "작음"), ("작음", "큼")]  # 도시락 나눔은 효과가 크고 부담이 작다


@pytest.mark.parametrize("axes, shown, levels", [
    (("효과", "준비 부담"), ["효과", "준비 부담"], "효과 {}, 준비 부담 {}"),
    (("효과 큼/작음", "부담(작음↔큼)"), ["효과", "부담"], "효과 {}, 준비 부담 {}"),
    (("사업 효과", "사업 부담"), ["사업 효과", "사업 부담"], "사업 효과 {} / 사업 부담 {}"),
    (None, ["효과", "준비 부담"], "효과 {}, 준비 부담 {}"),
    (("효과: 작음/큼", "비용 (만 원)"), ["효과", "비용 (만 원)"], "효과: {}, 비용: {}"),
    (("사업효과", "비용 적음↔많음"), ["사업효과", "비용"], "사업 효과({}), 비용({})"),
])
def test_matrix는_기준_이름으로_칸을_찾는다(axes, shown, levels):
    """모델이 축 순서와 항목의 크고 작음 순서를 다르게 적어 틀린 칸에 놓이는 답이 있었다(2026-12-14 실측 16회 중 4회)."""
    slide = _flagged_matrix(RIGHT, axes, levels)
    assert slide["visual"] == "matrix" and slide["axes"] == shown
    assert [i["title"] for i in slide["items"]] == ["야외 잔치", "부엌 넓히기", "소식지 만들기", "도시락 나눔"]


def test_matrix_축_순서가_반대여도_뜻에_맞는_칸에_놓는다():
    slide = _flagged_matrix(RIGHT, ("준비 부담", "효과"))
    assert slide["axes"] == ["준비 부담", "효과"]
    assert [i["title"] for i in slide["items"]] == ["도시락 나눔", "부엌 넓히기", "소식지 만들기", "야외 잔치"]


def test_matrix_기준_이름이_축과_안_맞으면_grid로_바꾼다():
    assert _flagged_matrix(RIGHT, ("비용", "기간"))["visual"] == "grid"


@pytest.mark.parametrize("notes, kept", [
    ("이 슬라이드는 운영 체계를 보여 줍니다. 맨 위에는 운영 위원회가 있습니다.", "맨 위에는 운영 위원회가 있습니다."),
    ("표지입니다. 무인 대출 기기를 운영합니다.", "무인 대출 기기를 운영합니다."),
    ("대출이 늘었습니다. 두 수치는 kpi 항목으로 보여 드립니다.", "대출이 늘었습니다."),
    ("이 그림은 참여율 12%를 보여 줍니다. 대출이 늘었습니다.", "이 그림은 참여율 12%를 보여 줍니다. 대출이 늘었습니다."),  # 숫자는 남긴다
    ("이 슬라이드는 운영 체계를 보여 줍니다.", "이 슬라이드는 운영 체계를 보여 줍니다."),  # 다 빼면 비므로 둔다
    ("부서마다 kpi를 정했습니다. 대출이 늘었습니다.", "부서마다 kpi를 정했습니다. 대출이 늘었습니다."),  # 소스의 낱말일 수 있다
    ("이 그림은 대출이 두 배로 늘었음을 보여 줍니다. 감사합니다.", "이 그림은 대출이 두 배로 늘었음을 보여 줍니다. 감사합니다."),
    ("이 슬라이드는 체계를 보여 주며 맨 위에는 위원회가 있습니다. 매주 모입니다.", "이 슬라이드는 체계를 보여 주며 맨 위에는 위원회가 있습니다. 매주 모입니다."),
    ("부서마다 kpi를 나누어 관리합니다. 대출이 늘었습니다.", "부서마다 kpi를 나누어 관리합니다. 대출이 늘었습니다."),
    ("이 장은 안 쓰는 물건을 정리하는 날입니다. 누구나 옵니다.", "이 장은 안 쓰는 물건을 정리하는 날입니다. 누구나 옵니다."),
    ("표지로 시작하는 책은 사람을 끕니다. 대출이 늘었습니다.", "표지로 시작하는 책은 사람을 끕니다. 대출이 늘었습니다."),
    ("이번 슬라이드에서는 운영 체계를 설명합니다. 매주 모입니다.", "매주 모입니다."),
    ("이 장비는 무인 대출 기기입니다. 이 장은 매주 열립니다.", "이 장비는 무인 대출 기기입니다. 이 장은 매주 열립니다."),
])
def test_노트에서_장을_소개하는_문장은_내용_문장이_있으면_뺀다(notes, kept):
    """지시문으로도 덱 하나 정도는 장마다 「이 슬라이드는 …을 보여 줍니다」로 시작했다(2026-12-14 실측 139장 중 18장)."""
    body, _, _ = _validated({**s("cards", "가"), "notes": notes})
    assert body["slides"][1]["notes"] == kept


def test_matrix는_영어_기준과_high_low도_알아듣는다():
    flags = [("high", "low"), ("high", "high"), ("low", "low"), ("low", "high")]
    slide = _flagged_matrix(flags, ("Impact", "Effort"), "impact {}, effort {}")
    assert [i["title"] for i in slide["items"]] == ["야외 잔치", "부엌 넓히기", "소식지 만들기", "도시락 나눔"]


def test_matrix_기준의_방향이_다르면_grid로_바꾼다():
    """「비용이 큼」은 「비용 절감이 큼」이 아니다."""
    assert _flagged_matrix(RIGHT, ("비용 절감", "기간"), "비용 {}, 기간 {}")["visual"] == "grid"


def test_피라미드는_빈_항목이_섞여도_층_번호를_따른다():
    items = [{"title": t, "text": "무인 대출 기기" if t else "", "value": None, "icon": None, "layer": n} for t, n in zip(["", "가", "나", "다"], [None, 1, 2, 3])]
    body, _, _ = _validated(_diagram("pyramid", items))
    assert [i["title"] for i in body["slides"][1]["items"] if i["title"]] == ["다", "나", "가"]


def _one(slide, **extra):
    body, _, _ = validate_v2({"title": "T", "slides": [s("cover", "표지"), {**slide, **extra}]}, pack(["S1"]))
    return body["slides"][1]


def _named(*titles, text="무인 대출 기기"):
    return [{"title": t, "text": text, "value": None, "icon": None} for t in titles]


def test_hub_가운데_글도_낱말_중간에서_자르지_않는다():
    assert _one(s("hub", "협력"), center="우리동네 공유부엌")["center"] == "공유부엌"


def test_matrix에_섞인_기준_이름_항목은_뺀다():
    raw = [{**i, "levels": f"효과 {a}, 준비 부담 {b}"} for i, (a, b) in
                            zip(_named("가", "나", "다", "라"), [("큼", "작음"), ("큼", "큼"), ("작음", "작음"), ("작음", "큼")])]
    extra = {"title": "효과", "text": "효과가 큼과 작음으로 나뉜 기준", "value": None, "icon": None, "levels": None}
    slide = _one(s("matrix", "기준", items=[*raw, extra]), axes=["효과", "준비 부담"])
    assert slide["visual"] == "matrix" and [i["title"] for i in slide["items"]] == ["라", "나", "다", "가"]


def test_matrix는_levels가_없으면_항목_글에서_칸을_찾는다():
    cells = [("크고", "작은"), ("크고", "큰"), ("작고", "작은"), ("작고", "큰")]
    items = [{**i, "text": f"효과는 {a} 준비 부담도 {b} 일"} for i, (a, b) in zip(_named("가", "나", "다", "라"), cells)]
    slide = _one(s("matrix", "기준", items=items), axes=["효과", "준비 부담"])
    assert slide["visual"] == "matrix" and [i["title"] for i in slide["items"]] == ["라", "나", "다", "가"]
    items[0]["text"] = "무인 대출 기기"
    assert _one(s("matrix", "기준", items=items), axes=["효과", "준비 부담"])["visual"] == "grid"


@pytest.mark.parametrize("last", ["다시 시작", "다시 첫째로", "처음으로 돌아가기", "가 모으기"])
def test_cycle에서_처음으로_돌아간다는_항목은_뺀다(last):
    slide = _one(s("cycle", "순환", items=_named("가 모으기", "나누기", "요리", last)))
    assert slide["visual"] == "cycle" and [i["title"] for i in slide["items"]] == ["가 모으기", "나누기", "요리"]


@pytest.mark.parametrize("last", ["반복", "다시 돌아오기", "처음으로 열매 맺기", "다시 반복 개선", "다시 시작하는 용기"])
def test_cycle의_진짜_마지막_단계는_둔다(last):
    assert len(_one(s("cycle", "순환", items=_named("모으기", "나누기", "요리", last)))["items"]) == 4


def test_cycle에서_다시로_시작하는_진짜_단계는_둔다():
    assert len(_one(s("cycle", "순환", items=_named("모으기", "나누기", "요리", "다시 심기")))["items"]) == 4
    assert len(_one(s("cycle", "순환", items=_named("모으기", "나누기", "다시 시작")))["items"]) == 3


@pytest.mark.parametrize("center, shown", [("식재료", None), ("나눔 순환", "나눔 순환"), ("cycle", None), ("순환", "순환"),
                                           ("우리동네 공유부엌", None),
                                           ({"text": "나눔"}, None), (["나눔 순환"], None), (True, None)])
def test_cycle_가운데_글이_한_단계의_낱말이면_비운다(center, shown):
    slide = _one(s("cycle", "순환", items=_named("식재료 모으기", "나누기", "요리")), center=center)
    assert slide["visual"] == "cycle" and slide.get("center") == shown


def test_지시문은_전하는_말투와_순환_가운데_글을_일러_준다():
    text = plan_prompt("만드세요")
    assert "라고 말합니다" in text and "다시 시작" in text


def test_matrix_글에서_다른_속성의_크기나_부정문을_읽지_않는다():
    def visual(*texts):
        items = [{**i, "text": t} for i, t in zip(_named("가", "나", "다", "라"), texts)]
        return _one(s("matrix", "기준", items=items), axes=["중요도", "긴급도"])
    texts = ["중요도가 높고 긴급도가 높은데 비용이 작은 일", "중요도가 높고 긴급도가 낮은데 비용이 큰 일", "중요도가 낮고 긴급도가 낮음", "중요도가 낮고 긴급도가 높음"]
    assert visual(*texts)["visual"] == "grid"
    assert [i["title"] for i in visual("중요도가 높고 긴급도가 높은 일", "중요도가 높고 긴급도가 낮은 일", *texts[2:])["items"]] == ["라", "가", "다", "나"]
    assert visual(*(f"중요도가 {a} 편이 아니고 긴급도가 {b} 일" for a in ("큰", "작은") for b in ("큰", "작은")))["visual"] == "grid"
    assert visual(*(f"중요도가 {a} 편이고 처리 긴급도가 {b} 일" for a in ("큰", "작은") for b in ("큰", "작은")))["visual"] == "matrix"


def test_matrix_기준_이름이_두_낱말이면_끝_낱말만_같은_다른_기준은_받지_않는다():
    items = [{**i, "text": f"효과가 {a} 비용 부담이 {b} 일"} for i, (a, b) in
             zip(_named("가", "나", "다", "라"), [("크고", "작은"), ("크고", "큰"), ("작고", "작은"), ("작고", "큰")])]
    assert _one(s("matrix", "기준", items=items), axes=["효과", "준비 부담"])["visual"] == "grid"


@pytest.mark.parametrize("note", ["피고는 계약이 무효라고 말합니다.", "임대인 이씨는 보증금을 이미 돌려주었다고 말합니다.", "산불이 나면 바로 떠나라고 안내합니다.",
                                  "민원 전화를 겁니다. 접수 번호를 그대로 말씀하시면 됩니다."])
def test_노트의_말은_고쳐_쓰지_않는다(note):
    """규칙으로 고쳐 쓰면 남의 말이 사실이 된다(2026-12-15 독립 검토). 말투는 모델에게 다시 묻는다(studio_spoken)."""
    slides = [s("cover", "표지"), *({**s("cards", h), "notes": note} for h in "가나다")]
    body, _, _ = validate_v2({"title": "T", "slides": slides}, pack(["S1"]))
    assert [x["notes"] for x in body["slides"][1:]] == [note] * 3


def test_matrix는_장에_한_번_적은_cells로_칸을_찾는다():
    """항목마다 적는 levels는 모델이 3번에 한 번꼴로 빼먹었다(2026-12-15 실제 모델 답 64개)."""
    items = [{**i, "text": "효과와 부담은 작지만 꾸준히 이어 갑니다."} for i in _named("가", "나", "다", "라")]
    cells = ["효과 큼, 준비 부담 작음", "효과 큼, 준비 부담 큼", "효과 작음, 준비 부담 작음", "효과 작음, 준비 부담 큼"]
    for axes in (["효과", "준비 부담"], None):
        slide = _one(s("matrix", "기준", items=items), axes=axes, cells=cells)
        assert slide["visual"] == "matrix" and [i["title"] for i in slide["items"]] == ["라", "나", "다", "가"]
        assert "cells" not in slide and slide["axes"] == ["효과", "준비 부담"]
    five = [*items, {"title": "효과", "text": "", "value": None, "icon": None}]
    assert _one(s("matrix", "기준", items=five), axes=["효과", "준비 부담"], cells=[*cells, ""])["visual"] == "matrix"
    for wrong in (None, cells[:3], "효과 큼", [1, 2, 3, 4], [cells[0]] * 4, [{}] * 4):
        assert _one(s("matrix", "기준", items=items), axes=["효과", "준비 부담"], cells=wrong)["visual"] == "grid"


def test_cells는_모든_장에_적게_하고_항목의_levels는_묻지_않는다():
    slide = STUDIO_SLIDE_SCHEMA["properties"]["slides"]["items"]
    assert "cells" in slide["required"] and "levels" not in slide["properties"]["items"]["items"]["properties"]


def test_지시문은_전후_비교_한_장에_한_가지_변화만_담게_한다():
    assert "바뀐 것이 둘이면 장을 나눕니다" in plan_prompt("만드세요")


@pytest.mark.parametrize("order", ["번갈아", "기준별로"])
def test_matrix는_기준을_하나씩_쪼개_적은_cells_여덟_개도_읽는다(order):
    """모델은 네 항목을 「효과 큼」·「준비 부담 작음」으로 쪼개 여덟 개로 적는 일이 잦다(실제 모델 답)."""
    items = [{**i, "text": "꾸준히 이어 갑니다."} for i in _named("가", "나", "다", "라")]
    effect, burden = ["효과 큼", "효과 큼", "효과 작음", "효과 작음"], ["부담 작음", "부담 큼", "부담 작음", "부담 큼"]
    cells = [one for pair in zip(effect, burden) for one in pair] if order == "번갈아" else effect + burden
    slide = _one(s("matrix", "기준", items=items), axes=["효과", "준비 부담"], cells=cells)
    assert slide["visual"] == "matrix" and [i["title"] for i in slide["items"]] == ["라", "나", "다", "가"]
    for wrong in (cells[:7], ["효과 큼", "부담 작음"] * 2 + ["효과 큼", "효과 큼", "부담 큼", "부담 큼"], [effect[0]] * 8):
        assert _one(s("matrix", "기준", items=items), axes=["효과", "준비 부담"], cells=wrong)["visual"] == "grid"


def test_matrix는_기준별로_한_줄에_이어_적은_cells도_읽는다():
    items = [{**i, "text": "꾸준히 이어 갑니다."} for i in _named("가", "나", "다", "라")]
    cells = ["효과 큼 효과 큼 효과 작음 효과 작음", "부담 작음 부담 큼 부담 작음 부담 큼"]
    slide = _one(s("matrix", "기준", items=items), axes=["효과", "준비 부담"], cells=cells)
    assert slide["visual"] == "matrix" and [i["title"] for i in slide["items"]] == ["라", "나", "다", "가"]


def test_matrix는_cells에_한_기준만_있으면_설명의_말끝이_달라도_칸을_찾는다():
    texts = ["효과는 크고 부담은 작습니다.", "효과는 크지만 준비 부담도 큽니다.", "효과는 작지만 부담도 작습니다.", "효과도 작고 준비 부담은 큽니다."]
    items = [{**i, "text": t} for i, t in zip(_named("가", "나", "다", "라"), texts)]
    cells = ["효과 큼", "효과 큼", "효과 작음", "효과 작음"]
    slide = _one(s("matrix", "기준", items=items), axes=["효과", "준비 부담"], cells=cells)
    assert slide["visual"] == "matrix" and [i["title"] for i in slide["items"]] == ["라", "나", "다", "가"]


RIGHT_CELLS = ["효과 큼, 준비 부담 작음", "효과 큼, 준비 부담 큼", "효과 작음, 준비 부담 작음", "효과 작음, 준비 부담 큼"]


def _cells_slide(cells, texts=("",) * 4, names=("가", "나", "다", "라"), axes=("효과", "준비 부담")):
    items = [{"title": n, "text": t, "value": None, "icon": None} for n, t in zip(names, texts)]
    slide = _one(s("matrix", "기준", items=items), axes=list(axes), cells=cells)
    return slide["visual"], [i["title"] for i in slide["items"]]


def test_cells가_항목_설명과_어긋나면_틀린_칸에_놓지_않고_grid로_둔다():
    texts = ("효과가 작고 준비 부담이 큰 일", "효과가 작고 준비 부담이 작은 일", "효과가 크고 준비 부담이 큰 일", "효과가 크고 준비 부담이 작은 일")
    assert _cells_slide(RIGHT_CELLS, texts)[0] == "grid"


def test_cells에_이름표가_붙어_있으면_순서가_달라도_이름표로_찾는다():
    named = [f"{n}: {c}" for n, c in zip(("가", "나", "다", "라"), RIGHT_CELLS)]
    assert _cells_slide([named[3], named[2], named[1], named[0]]) == ("matrix", ["라", "나", "다", "가"])
    assert _cells_slide(["다른 것: " + RIGHT_CELLS[0], *named[1:]])[1][3] == "가"


@pytest.mark.parametrize("extra", [("효과",), ("효과", "준비 부담")])
def test_기준_이름이_항목에_섞여도_네_개뿐인_cells를_쓴다(extra):
    names = ("가", "나", "다", "라", *extra)
    assert _cells_slide(RIGHT_CELLS, ("",) * len(names), names) == ("matrix", ["라", "나", "다", "가"])


def test_cells에_부정하는_말이_있으면_칸을_정하지_않는다():
    assert _cells_slide(["효과 큼, 준비 부담 높은 편 아님", *RIGHT_CELLS[1:]])[0] == "grid"


def test_항목이_셋_이상인_compare는_cards로_바꿔_셋째부터_사라지지_않게_한다():
    slide = _one(s("compare", "비교", items=_named("가", "나", "다")))
    assert slide["visual"] == "cards" and [i["title"] for i in slide["items"]] == ["가", "나", "다"]
    assert _one(s("compare", "비교", items=_named("가", "나")))["visual"] == "compare"
