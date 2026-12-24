"""스튜디오 동영상 v2 장면 계획 검증(동영상 디자인 2단계 작업 1)."""
from __future__ import annotations

import pytest

import daon2_user_api.studio_video_plan as VP
from daon2_user_api.studio_video_plan import (SCHEMA_NAME, VIDEO_PLAN_SCHEMA, plan_prompt, scenes_from_confirmed,
                                              scenes_from_slides, validate_video_plan)
from daon2_user_api.studio_workspace import StudioError
from test_studio_slide_plan import pack, s


def scene(visual, headline, narration="내레이션입니다", **kw):
    return {**s(visual, headline, **kw), "narration": narration}


ITEMS = [{"title": "빠른 착수", "text": "2주 안에 시작합니다", "value": None},
         {"title": "무인 대출", "text": "기기를 운영합니다", "value": None}]


def test_validate_video_plan_keeps_plan_and_adds_compat_keys():
    data = {"title": "T", "scenes": [scene("cover", "표지"), scene("cards", "가", "말하는 문장", items=ITEMS)]}
    body, _, used = validate_video_plan(data, pack(["S1"]), max_scenes=10)
    second = body["scenes"][1]
    assert second["visual"] == "cards" and second["headline"] == "가" and second["title"] == "가"
    assert second["bullets"] == ["빠른 착수 2주 안에 시작합니다", "무인 대출 기기를 운영합니다"]
    assert second["narration"] == "말하는 문장" and used


def test_validate_video_plan_falls_back_narration():
    data = {"title": "T", "scenes": [scene("cover", "표지"), scene("cards", "가", "", items=ITEMS)]}
    body, warnings, _ = validate_video_plan(data, pack(["S1"]), max_scenes=10)
    assert any(w["code"] == "NARRATION_FALLBACK" for w in warnings)
    assert "가" in body["scenes"][1]["narration"]


def test_validate_video_plan_pairs_narration_after_dropped_scene():
    data = {"title": "T", "scenes": [scene("cover", "표지", "표지 말"), scene("cards", "", "버려질 말"),
                                     scene("cards", "나", "나 말", items=ITEMS)]}
    body, _, _ = validate_video_plan(data, pack(["S1"]), max_scenes=10)
    assert [x["narration"] for x in body["scenes"]] == ["표지 말", "나 말"]


def test_validate_video_plan_keeps_speech_only_when_different():
    a = {**scene("cover", "표지", "90일"), "speech": "구십 일"}
    b = {**scene("cards", "가", "같다", items=ITEMS), "speech": "같다"}
    body, _, _ = validate_video_plan({"title": "T", "scenes": [a, b]}, pack(["S1"]), max_scenes=10)
    assert body["scenes"][0]["speech"] == "구십 일" and "speech" not in body["scenes"][1]


def test_validate_video_plan_needs_two_scenes():
    with pytest.raises(StudioError) as error:
        validate_video_plan({"title": "T", "scenes": [scene("cover", "표지")]}, pack(["S1"]), max_scenes=10)
    assert error.value.code == "STUDIO_VALIDATION_FAILED"


def test_schema_and_prompt():
    props = VIDEO_PLAN_SCHEMA["properties"]["slides"]["items"]
    assert "narration" in props["required"] and "speech" in props["properties"] and SCHEMA_NAME == "studio.video.v2"
    text = plan_prompt(5, 8, "약 3분")
    assert "5~8" in text and "speech" in text and "표지" in text and "정리" in text


def test_scenes_from_confirmed_maps_cover_cards_text():
    confirmed = {"title": "T", "scenes": [{"title": "표지", "bullets": ["무시"], "narration_summary": "인사"},
                                          {"title": "둘", "bullets": ["가", "나"], "narration_summary": "둘 말"},
                                          {"title": "셋", "bullets": [], "narration_summary": ""}]}
    body, warnings, used = scenes_from_confirmed(confirmed)
    one, two, three = body["scenes"]
    assert one["visual"] == "cover" and two["visual"] == "cards" and three["visual"] == "text"
    assert two["items"] == [{"title": "", "text": "가", "value": None}, {"title": "", "text": "나", "value": None}]
    assert two["bullets"] == ["가", "나"] and two["title"] == "둘" and two["narration"] == "둘 말"
    assert [w["path"] for w in warnings] == ["scenes[2]"] and "셋" in three["narration"] and used == []


def test_scenes_from_slides_uses_notes_as_narration():
    slides = {"title": "T", "slides": [{**s("cover", "표지"), "notes": "표지 노트"}, {**s("cards", "가", items=ITEMS), "notes": "둘째 노트"}]}
    body, warnings, used = scenes_from_slides(slides)
    assert [x["narration"] for x in body["scenes"]] == ["표지 노트", "둘째 노트"] and warnings == [] and used == ["S1"]
    assert body["scenes"][1]["bullets"][0] == "빠른 착수 2주 안에 시작합니다" and body["scenes"][1]["refs"] == ["S1"]


def test_scenes_from_slides_fallback_when_notes_empty():
    slides = {"title": "T", "slides": [{**s("cover", "표지"), "notes": ""}, {**s("cards", "가", items=ITEMS), "notes": ""}]}
    body, warnings, _ = scenes_from_slides(slides)
    assert len(warnings) == 2 and all(w["code"] == "NARRATION_FALLBACK" for w in warnings)
    assert "가" in body["scenes"][1]["narration"] and "빠른 착수" in body["scenes"][1]["narration"]


def test_scenes_from_confirmed_clips_cards_to_slide_limits():
    from daon2_user_api.authoring import slide_plan as P
    confirmed = {"title": "T", "scenes": [{"title": "표지", "narration_summary": "a"},
                                          {"title": "둘", "bullets": ["가" * 200, "나", "다", "라", "마", "바"], "narration_summary": "b"}]}
    two = scenes_from_confirmed(confirmed)[0]["scenes"][1]
    assert two["visual"] == "cards" and len(two["items"]) == 4 and len(two["items"][0]["text"]) == P.SLIDE_TYPES["cards"]["text"]


def test_scenes_from_confirmed_one_bullet_is_text_not_cards():
    confirmed = {"title": "T", "scenes": [{"title": "표지", "narration_summary": "a"},
                                          {"title": "둘", "bullets": ["하나"], "narration_summary": "b"}]}
    two = scenes_from_confirmed(confirmed)[0]["scenes"][1]
    assert two["visual"] == "text" and [i["text"] for i in two["items"]] == ["하나"]


def test_scenes_from_confirmed_clips_narration():
    confirmed = {"title": "T", "scenes": [{"title": "표지", "narration_summary": "가" * 900},
                                          {"title": "둘", "bullets": ["나" * 700, "다"], "narration_summary": ""}]}
    scenes = scenes_from_confirmed(confirmed)[0]["scenes"]
    assert len(scenes[0]["narration"]) == 600 and len(scenes[1]["narration"]) == 600


def test_empty_scenes_raise_validation_failed():
    for call, arg in ((scenes_from_confirmed, {"title": "T", "scenes": []}), (scenes_from_slides, {"title": "T", "slides": []})):
        with pytest.raises(StudioError) as error:
            call(arg)
        assert error.value.code == "STUDIO_VALIDATION_FAILED"


def test_scenes_from_slides_clips_long_notes_at_sentence_boundary():
    sentence = "이 문장은 발표자 노트의 한 문장입니다. "
    notes = sentence * 40  # 600자를 넘는다
    slides = {"title": "T", "slides": [{**s("cover", "표지"), "notes": notes}, {**s("cards", "가", items=ITEMS), "notes": "짧은 노트."}]}
    body, warnings, _ = scenes_from_slides(slides)
    narration = body["scenes"][0]["narration"]
    assert len(narration) <= 600 and narration.endswith("입니다.")
    assert [w for w in warnings if w["code"] == "NARRATION_TRUNCATED"] == [{"code": "NARRATION_TRUNCATED", "path": "scenes[0]"}]
    assert body["scenes"][1]["narration"] == "짧은 노트." and len(warnings) == 1


def _ring(visual, title="단계", **extra):
    items = [{"title": f"{title} {i + 1}", "text": "청구서류 접수일부터 보험금을 지급하고 바로 알린다", "value": None, "icon": "clock"} for i in range(5)]
    return {**scene(visual, "가", items=items), "center": "보험금", **extra}


def test_video_schema_offers_diagrams_icons_center_and_axes():
    """지시문이 청하는 도식 7종·icon·center·axes가 스키마에도 있어야 한다."""
    props = VIDEO_PLAN_SCHEMA["properties"]["slides"]["items"]["properties"]
    assert {"cycle", "hub", "matrix", "funnel", "before_after"} <= set(props["visual"]["enum"])
    assert "icon" in props["items"]["items"]["properties"] and {"center", "axes", "narration"} <= set(props)


def test_video_plan_keeps_diagram_fields():
    flags = [("작음", "큼"), ("큼", "큼"), ("작음", "작음"), ("큼", "작음")]
    cells = [{**item, "levels": f"효과 {x}, 비용 {y}"} for item, (x, y) in zip(_ring("cycle")["items"], flags)]
    matrix = {**scene("matrix", "나", items=cells), "axes": ["효과", "비용"]}
    data = {"title": "T", "slides": [scene("cover", "표지"), _ring("cycle"), matrix]}
    body, _, _ = validate_video_plan(data, pack(["S1"]), max_scenes=10)
    cycle, grid = body["scenes"][1:]
    assert cycle["visual"] == "cycle" and cycle["center"] == "보험금" and cycle["items"][0]["icon"] == "clock"
    assert grid["visual"] == "matrix" and grid["axes"] == ["효과", "비용"]


def test_video_plan_turns_overflowing_diagram_into_cards():
    """동영상도 실제로 그릴 모양으로 재서 들어가는 도식은 그대로, 정말 넘치는 도식만 카드로(장면 수·원문 유지)."""
    long = _ring("hub", title="아주 긴 이름표라서 둘레 자리에 도저히 들어가지 않는 글 " * 2)
    data = {"title": "T", "slides": [scene("cover", "표지"), _ring("hub"), {**long, "headline": "나"}]}
    body, _, _ = validate_video_plan(data, pack(["S1"]), max_scenes=10)
    assert [s["visual"] for s in body["scenes"]] == ["cover", "hub", "cards"]
    assert [i["text"] for i in body["scenes"][2]["items"]] == [i["text"] for i in long["items"]]


def test_video_plan_keeps_values_when_funnel_becomes_cards():
    funnel = _ring("funnel", title="주민이 함께 확인하는 길고 자세한 단계 이름표라서 깔때기 옆에 도저히 들어가지 않는 글 " * 2)
    funnel["items"][0]["value"] = "3일"
    body, _, _ = validate_video_plan({"title": "T", "slides": [scene("cover", "표지"), funnel]}, pack(["S1"], "접수 3일 안에 지급"), max_scenes=10)
    got = body["scenes"][1]
    assert got["visual"] == "cards" and got["items"][0]["title"].endswith(" 3일") and got["items"][0]["value"] is None


def test_제목이_빈_표지도_제_내레이션을_읽는다():
    cover = {**scene("cover", "", "표지 1"), "speech": "표지 일"}
    data = {"title": "제목", "scenes": [cover, scene("cards", "제목", "둘째 말", items=ITEMS)]}
    body, warnings, _ = validate_video_plan(data, pack(["S1"]), max_scenes=10)
    assert [x["narration"] for x in body["scenes"]] == ["표지 1", "둘째 말"] and body["scenes"][0]["speech"] == "표지 일"
    assert not any(w["code"] == "NARRATION_FALLBACK" for w in warnings)


def test_내레이션은_문장을_빼거나_고치지_않는다():
    """「이 그림은 …보여 줍니다」는 미술·영화 자료에서 내용 그 자체다(2026-12-15 독립 검토)."""
    said = "신윤복의 미인도입니다. 이 그림은 조선 여인의 옷차림과 수줍은 마음을 보여 줍니다."
    rows = [scene("cover", "표지"), {**scene("cards", "가", said), "speech": "읽는 글입니다."}]  # 다른 말이라 쓰지 않는다
    body, _, _ = validate_video_plan({"title": "T", "scenes": rows}, pack(["S1"]), max_scenes=5)
    assert body["scenes"][1]["narration"] == said and "speech" not in body["scenes"][1]


@pytest.mark.parametrize("narration", [{"text": "늘었습니다."}, ["첫 문장입니다."], True])
def test_내레이션이_글이_아니면_대체_내레이션을_쓴다(narration):
    rows = [scene("cover", "표지"), {**scene("cards", "가", items=ITEMS), "narration": narration, "speech": ["소리"]}]
    body, warnings, _ = validate_video_plan({"title": "T", "scenes": rows}, pack(["S1"]), max_scenes=5)
    assert body["scenes"][1]["narration"].startswith("가 빠른 착수") and "speech" not in body["scenes"][1]
    assert any(w["code"] == "NARRATION_FALLBACK" for w in warnings)


def test_내레이션과_읽는_글에_섞인_지시문_말은_뺀다():
    leaked = "layer는 맨 아래 바탕을 1로 한 층 번호입니다."
    row = {**scene("cards", "가", f"안전은 3층부터 쌓습니다. {leaked}"), "speech": f"안전은 삼 층부터 쌓습니다. {leaked}"}
    body, _, _ = validate_video_plan({"title": "T", "scenes": [scene("cover", "표지"), row]}, pack(["S1"]), max_scenes=5)
    assert body["scenes"][1]["narration"] == "안전은 3층부터 쌓습니다." and body["scenes"][1]["speech"] == "안전은 삼 층부터 쌓습니다."


@pytest.mark.parametrize("visual, count", [("cycle", 6), ("funnel", 3), ("pyramid", 4)])
def test_번호뿐인_도식은_이름을_받아_도식으로_남는다(visual, count):
    """이름을 붙이기 전에 넘침을 재면 긴 설명 때문에 카드로 바뀐다."""
    from daon2_user_api.studio_slide_words import with_short_words
    rows = [{"title": str(i), "text": "상담 이력을 한 화면에서 시간 순서로 모아 담당자에게 바로 보여 주는 단계입니다", "value": None} for i in range(1, count + 1)]
    data = {"title": "T", "slides": [scene("cover", "표지"), scene(visual, "흐름", "흐름을 설명합니다", items=rows)]}
    names = {"items": [{"id": f"1:items.{k}.title", "text": f"이름{'가나다라마바'[k]}"} for k in range(count)]}
    body, _, _ = validate_video_plan(data, pack(["S1"]), max_scenes=10, words=lambda slides: with_short_words(slides, lambda prompt: names))
    shown = body["scenes"][1]
    assert shown["visual"] == visual and all(item["title"].startswith("이름") for item in shown["items"])
    assert shown["narration"] == "흐름을 설명합니다"


def _confirmed(*bullets, title="둘"):
    return scenes_from_confirmed({"title": "T", "scenes": [{"title": "표지", "narration_summary": "인사"},
                                                            {"title": title, "bullets": list(bullets), "narration_summary": "말"}]})[0]


def _shape(body, visual, items, seen=None):
    def ask(prompt):
        if seen is not None:
            seen.append(prompt)
        return {"scenes": [{"scene": 1, "visual": visual, "items": items}]}
    return VP.with_shapes(body, ask)["scenes"][1]


def test_확인_목록은_이름표와_값과_차트_표를_글로_남긴다():
    scene = {"items": [{"title": "재고 정확도", "text": "창고마다 따로 관리합니다.", "value": "82%"}, {"title": "반품 6일", "text": "", "value": "6일"}]}
    assert VP.review_points(scene) == ["재고 정확도 82%: 창고마다 따로 관리합니다.", "반품 6일"]
    chart = {"items": [], "chart": {"categories": ["1월", "2월"], "series": [{"name": "건수", "values": [3, 4.5]}], "unit": "건"}}
    assert VP.review_points(chart) == ["1월: 3건", "2월: 4.5건"]
    assert VP.review_points({"items": [], "table": {"rows": [["3~4월", "정리", "본사"]]}}) == ["3~4월: 정리, 본사"]


def test_확정한_글머리는_낱말_가운데서_자르지_않는다():
    two = _confirmed("재고 정보가 창고마다 따로 관리되어 정확도가 82%에 머물고 오출고와 반품 지연이 함께 생깁니다", "나")["scenes"][1]
    text = two["items"][0]["text"]
    assert len(text) <= 40 and two["bullets"][0].startswith(text + " ")


def test_설명이_긴_둘은_설명이_보이는_비교가_된다():
    long = "재고 정확도 82%, 한 달 평균 오출고 140건, 반품 처리 평균 6일이 걸립니다"
    two = _confirmed("바꾸기 전: " + long, "바꾼 뒤: 좋아집니다")["scenes"][1]
    assert two["visual"] == "compare" and [i["title"] for i in two["items"]] == ["바꾸기 전", "바꾼 뒤"] and two["items"][0]["text"] == long


def test_확정한_장면은_모양만_고르고_글은_그대로다():
    body, seen = _confirmed("개선 전: 하루 평균 48시간", "개선 후: 하루 평균 20시간"), []
    scene = _shape(body, "before_after", [{"title": "개선 전", "value": "48시간", "icon": "clock"}, {"title": "개선 후", "value": "20시간", "icon": "clock"}], seen)
    assert scene["visual"] == "before_after" and [i["value"] for i in scene["items"]] == ["48시간", "20시간"] and scene["items"][0]["icon"] == "clock"
    before = body["scenes"][1]
    assert all(scene[key] == before[key] for key in ("title", "headline", "bullets", "narration"))
    assert len(seen) == 1 and "개선 전: 하루 평균 48시간" in seen[0].user and "[0]" not in seen[0].user


def test_글머리에_없는_말과_숫자는_장면에_넣지_않는다():
    body = _confirmed("3월부터 4월까지 요구사항을 정리합니다", "5월부터 8월까지 개발합니다", "9월부터 시범 운영합니다")
    items = [{"title": "요구사항 확정", "value": "3~4월", "icon": ""}, {"title": "개발", "value": "5~9월", "icon": ""}, {"title": "시범 운영", "value": "", "icon": ""}]
    scene = _shape(body, "timeline", items)
    assert [i["title"] for i in scene["items"]] == ["3~4월 요구사항", "개발", "시범 운영"]
    wrong = _shape(body, "kpi", [{"title": "정리", "value": "4월", "icon": ""}, {"title": "개발", "value": "7월", "icon": ""}, {"title": "운영", "value": "9월", "icon": ""}])
    assert wrong["visual"] == "cards" and all(i["value"] is None and "7월" not in i["title"] for i in wrong["items"])


def test_모양_답이_없거나_맞지_않으면_원래_장면을_쓴다():
    body = _confirmed("가 하나", "나 둘")
    assert VP.with_shapes(body, lambda _p: None)["scenes"] == body["scenes"]
    for visual, items in (("없는모양", [{}, {}]), ("cards", [{"title": "가"}]), ("cards", [{"title": "없는말"}, {"title": "나"}]), ("cards", ["글", "글"]), (None, None)):
        assert _shape(body, visual, items) == body["scenes"][1]
    calls = []
    VP.with_shapes(_confirmed("하나"), calls.append)
    assert calls == []
