"""스튜디오 슬라이드 v2 계획 검증(슬라이드·동영상 디자인 1단계 작업 1)."""
from __future__ import annotations

import pytest

from daon2_user_api.studio_context_builder import ContextPack, Passage
from daon2_user_api.studio_slide_plan import SCHEMA_NAME, is_v2, plan_prompt, validate_v2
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


def _placed(items):
    """matrix 네 항목에 그리는 순서대로 칸 기준을 붙인다."""
    cells = [("작음", "큼"), ("큼", "큼"), ("작음", "작음"), ("큼", "작음")]
    return [{**item, "x_level": x, "y_level": y} for item, (x, y) in zip(items, cells)]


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

def _flagged_matrix(flags):
    names = ["도시락 나눔", "부엌 넓히기", "소식지 만들기", "야외 잔치"]
    items = [{"title": n, "text": "", "value": None, "icon": None, "x_level": f[0], "y_level": f[1]} for n, f in zip(names, flags)]
    slide = {**s("matrix", "네 칸"), "items": items, "axes": ["효과", "준비 부담"]}
    body, _, _ = validate_v2({"title": "T", "slides": [s("cover", "표지"), slide]}, pack(["S1"]))
    return body["slides"][1]


def test_matrix_항목은_두_기준의_크고_작음에_맞는_칸_순서로_놓는다():
    slide = _flagged_matrix([("큼", "작음"), ("큼", "큼"), ("작음", "작음"), ("작음", "큼")])
    assert slide["visual"] == "matrix"
    # 그리는 순서: 왼쪽 위(가로 작음·세로 큼), 오른쪽 위, 왼쪽 아래, 오른쪽 아래(가로 큼·세로 작음)
    assert [i["title"] for i in slide["items"]] == ["야외 잔치", "부엌 넓히기", "소식지 만들기", "도시락 나눔"]
    assert all("x_level" not in i and "y_level" not in i for i in slide["items"])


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
    assert "x_level" in text and "y_level" in text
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
