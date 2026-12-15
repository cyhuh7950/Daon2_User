"""스튜디오 슬라이드 생성기 v2 전환(슬라이드·동영상 디자인 1단계 작업 3)."""
from __future__ import annotations

import json

import pytest

from daon2_user_api import studio_slide_render as render
from daon2_user_api.studio_generators import SlidesGenerator
from daon2_user_api.studio_v2_generation import StudioCancelled
from daon2_user_api.studio_workspace import StudioError
from test_studio_v2_generation import TEXT_A, TEXT_B, FakeReader, ScriptedLLM, gen_ctx, source

PNG = b"\x89PNG\r\n\x1a\nfake"


def items(*texts):
    return [{"title": t[:6], "text": t, "value": None} for t in texts]


PLAN_3 = {"title": "보험 안내", "slides": [
    {"visual": "cover", "headline": "보험 안내", "items": [], "table": None, "chart": None, "notes": "", "refs": []},
    {"visual": "cards", "headline": "접수 3일 안에 보험금을 지급합니다",
     "items": items("청구서류 접수일부터 3일 이내 지급", "지급 한도 1,000,000원"), "table": None, "chart": None, "notes": "노트", "refs": ["S1"]},
    {"visual": "steps", "headline": "면책 기간 뒤 사고는 바로 알립니다",
     "items": items("계약일부터 90일 면책", "사고 발생", "즉시 통지"), "table": None, "chart": None, "notes": "노트", "refs": ["S2"]},
]}


@pytest.fixture
def strip(monkeypatch):
    monkeypatch.setattr(render, "preview_strip", lambda pptx, **kw: PNG)


def test_슬라이드_생성은_v2와_그림_자산을_낸다(strip):
    result = SlidesGenerator(FakeReader(), ScriptedLLM(PLAN_3)).generate(gen_ctx("slides", {"length": "short"})[0])
    assert result.content["schema"] == "studio.slides.v2"
    assert [s["visual"] for s in result.content["body"]["slides"]] == ["cover", "cards", "steps"]
    assert len(result.assets) == 1 and result.assets[0]["kind"] == "png" and result.assets[0]["content"] == PNG
    assert result.assets[0]["content_type"] == "image/png"


def test_그림이_없어도_생성은_성공하고_경고를_남긴다(monkeypatch):
    monkeypatch.setattr(render, "preview_strip", lambda pptx, **kw: None)
    result = SlidesGenerator(FakeReader(), ScriptedLLM(PLAN_3)).generate(gen_ctx("slides", {"length": "short"})[0])
    assert tuple(result.assets) == ()
    assert any(w["code"] == "SLIDE_PREVIEW_UNAVAILABLE" for w in result.warnings)


def test_요청은_슬라이드_계획_스키마로_묻는다(strip):
    llm = ScriptedLLM(PLAN_3)
    SlidesGenerator(FakeReader(), llm).generate(gen_ctx("slides", {"length": "short"})[0])
    assert "visual" in json.dumps(llm.prompts[0].json_schema) and "글머리표" in llm.prompts[0].user


def test_확정한_구성은_순서와_제목을_지킨다(strip):
    confirmed = {"title": "고친 발표", "slides": [{"title": "고친 표지", "points": []}, {"title": "기한 정리", "points": ["3일 이내 지급"]},
                                                 {"title": "새로 넣은 장", "points": ["즉시 통지"]}]}
    reply = {"title": "x", "slides": [PLAN_3["slides"][0], {**PLAN_3["slides"][1], "headline": "다르게 붙인 제목"}]}
    settings = {"confirm_outline": "no", "confirmed_outline": json.dumps(confirmed, ensure_ascii=False)}
    result = SlidesGenerator(FakeReader(), ScriptedLLM(reply)).generate(gen_ctx("slides", settings)[0])
    body = result.content["body"]
    assert [s["headline"] for s in body["slides"]] == ["고친 표지", "기한 정리", "새로 넣은 장"]
    assert body["slides"][2]["items"][0]["text"] == "즉시 통지"  # 모델이 빠뜨린 장은 확정한 요지로
    assert body["title"] == "고친 발표" and result.content["schema"] == "studio.slides.v2"


def test_확정한_장의_항목이_빈_껍데기면_확정한_요지로_채운다(strip):
    confirmed = {"title": "발표", "slides": [{"title": "표지", "points": []}, {"title": "지급", "points": ["3일 이내 지급", "한도 안내"]}]}
    reply = {"slides": [PLAN_3["slides"][0], {**PLAN_3["slides"][1], "headline": "지급", "items": [{"title": "", "text": "", "value": None}]}]}
    result = SlidesGenerator(FakeReader(), ScriptedLLM(reply, reply)).generate(gen_ctx("slides", _confirmed(confirmed["slides"]))[0])
    assert [i["text"] for i in result.content["body"]["slides"][1]["items"]] == ["3일 이내 지급", "한도 안내"]


def test_구성_검토는_예전처럼_outline_review를_낸다():
    reply = {"title": "보험 안내", "slides": [{"title": "보험 안내", "points": []}, {"title": "지급 기한", "points": ["3일"]}]}
    result = SlidesGenerator(FakeReader(), ScriptedLLM(reply)).generate(gen_ctx("slides", {"confirm_outline": "yes"})[0])
    assert result.content["body"]["slides"] == [] and len(result.content["body"]["outline_review"]) == 2


def _confirmed(slides):
    return {"confirm_outline": "no", "confirmed_outline": json.dumps({"title": "확정", "slides": slides}, ensure_ascii=False)}


def test_확정한_긴_제목은_자르지_않는다(strip):
    long_title = "가" * 90
    confirmed = [{"title": "표지", "points": []}, {"title": long_title, "points": ["3일 이내 지급"]}]
    reply = {"slides": [PLAN_3["slides"][0], {**PLAN_3["slides"][1], "headline": long_title}]}
    result = SlidesGenerator(FakeReader(), ScriptedLLM(reply, {})).generate(gen_ctx("slides", _confirmed(confirmed))[0])  # 둘째 응답: 줄이기
    assert result.content["body"]["slides"][1]["headline"] == long_title


def test_확정한_장의_차트가_빠져도_제목과_요지가_남는다(strip):
    confirmed = [{"title": "표지", "points": []}, {"title": "지급 추이", "points": ["3일 이내 지급"]}]
    chart = {"kind": "bar", "categories": ["a"], "series": [{"name": "x", "values": [777]}]}
    reply = {"slides": [PLAN_3["slides"][0], {"visual": "chart", "headline": "지급 추이", "items": [], "table": None, "chart": chart, "notes": "", "refs": ["S1"]}]}
    result = SlidesGenerator(FakeReader(), ScriptedLLM(reply)).generate(gen_ctx("slides", _confirmed(confirmed))[0])
    slide = result.content["body"]["slides"][1]
    assert slide["headline"] == "지급 추이" and slide["chart"] is None and slide["items"][0]["text"] == "3일 이내 지급"


def test_줄이기가_확정한_제목을_바꿔도_되돌린다(strip, monkeypatch):
    import daon2_user_api.studio_generators as G

    def rewrite(slides, template, **kw):
        return [{**s, "headline": "모델이 바꾼 제목"} for s in slides], []
    monkeypatch.setattr(G, "fit_plan", rewrite)
    confirmed = [{"title": "고친 표지", "points": []}, {"title": "기한 정리", "points": ["3일 이내 지급"]}]
    reply = {"slides": [PLAN_3["slides"][0], {**PLAN_3["slides"][1], "headline": "기한 정리"}]}
    result = SlidesGenerator(FakeReader(), ScriptedLLM(reply)).generate(gen_ctx("slides", _confirmed(confirmed))[0])
    assert [s["headline"] for s in result.content["body"]["slides"]] == ["고친 표지", "기한 정리"]


def test_줄이기_호출이_실패해도_생성은_성공한다(strip, monkeypatch):
    import daon2_user_api.studio_generators as G
    from daon2_user_api.studio_workspace import StudioError

    def call_shorten(slides, template, *, shorten, **kw):
        assert shorten(object()) is None
        return slides, []
    monkeypatch.setattr(G, "fit_plan", call_shorten)

    class FailingSecond(ScriptedLLM):
        def generate(self, context, prompt, cancel_check=None):
            if self.prompts:
                raise StudioError("STUDIO_MODEL_UNAVAILABLE", 503)
            return super().generate(context, prompt, cancel_check)
    result = SlidesGenerator(FakeReader(), FailingSecond(PLAN_3)).generate(gen_ctx("slides", {"length": "short"})[0])
    assert result.content["schema"] == "studio.slides.v2"


def _over(visual, count, **extra):
    long = "청구서류 접수일부터 3일 이내 지급하며 한도는 1,000,000원이다 " * 3
    return {"visual": visual, "headline": "접수 3일 안에 보험금을 지급합니다",
            "items": [{"title": f"항목{i}", "text": long, "value": None, "icon": None} for i in range(count)],
            "table": None, "chart": None, "notes": "노트", "refs": ["S1"], **extra}


@pytest.mark.parametrize("slide", [_over("cards", 7), _over("matrix", 5, axes=["가", "나"]), _over("hub", 7, center="핵심"),
                                   _over("funnel", 7), _over("cards", 4)])
def test_예산을_넘는_장도_실제_경로가_KeyError_없이_끝난다(strip, slide):
    """validate_v2가 continued를 빼도 fit_plan이 읽는다: _designed가 기본값을 채워 준다(실제 경로 보호)."""
    plan = {"title": "t", "slides": [PLAN_3["slides"][0], slide, PLAN_3["slides"][2]]}
    result = SlidesGenerator(FakeReader(), ScriptedLLM(plan, {"items": []})).generate(gen_ctx("slides", {"length": "short"})[0])
    assert result.content["schema"] == "studio.slides.v2" and len(result.content["body"]["slides"]) >= 3


# ---- 최종 검토 1: 넘침은 실제로 그릴 모양(이름표만·숫자 그림)으로 잰다

ICONS5 = ("clock", "users", "shield", "phone", "wallet")


def _ring_slide(visual, title="절차", count=5):
    """항목 설명이 33자 안팎인 도식(설명은 노트로 가고 장에는 이름표만 남는다)."""
    text = "청구서류 접수일부터 3일 이내에 보험금을 지급하고 바로 알린다"
    assert 30 <= len(text) <= 36
    return {"visual": visual, "headline": "접수 3일 안에 지급합니다", "center": "보험금",
            "items": [{"title": f"{title} {i + 1}", "text": text, "value": None, "icon": ICONS5[i % 5]} for i in range(count)],
            "table": None, "chart": None, "notes": "노트", "refs": ["S1"]}


def _generated(slide, *more, settings=None):
    llm = ScriptedLLM({"title": "t", "slides": [PLAN_3["slides"][0], slide]}, *more)
    result = SlidesGenerator(FakeReader(), llm).generate(gen_ctx("slides", settings or {"length": "short"})[0])
    return result.content["body"]["slides"], llm


def test_두_줄_제목은_한_번_물어_한_줄로_줄인다(strip):
    """2026-12-15 실제 슬라이드: 47~59자 제목 다섯 장이 두 줄로 나왔다."""
    source = {**_ring_slide("hub"), "headline": "상담 이력 통합부터 규정 검색, 답변 초안 추천, 확인, 품질 관리까지 여섯 기능으로 구성한다"}
    slides, llm = _generated(source, {"items": [{"id": "1:headline", "text": "여섯 기능으로 상담을 한곳에 모은다"}]})
    assert slides[1]["headline"] == "여섯 기능으로 상담을 한곳에 모은다" and len(llm.prompts) == 2


@pytest.mark.parametrize("visual", ["cycle", "hub"])
def test_도식은_설명이_노트로_가므로_나누거나_줄이지_않는다(strip, visual):
    source = _ring_slide(visual)
    slides, llm = _generated(source)
    assert [s["visual"] for s in slides] == ["cover", visual] and len(llm.prompts) == 1  # 줄이기(유료) 요청 없음
    assert slides[1]["items"] == source["items"] and slides[1]["center"] == "보험금"


def test_카드도_장에_없는_설명_때문에_줄이거나_나누지_않는다(strip):
    long = "청구서류 접수일부터 3일 이내에 보험금을 지급하고 바로 알린다 " * 4
    source = {**_ring_slide("cards", count=4), "items": [{"title": f"항목 {i}", "text": long.strip(), "value": None} for i in range(4)]}
    slides, llm = _generated(source)
    assert [s["visual"] for s in slides] == ["cover", "cards"] and len(llm.prompts) == 1
    assert [i["text"] for i in slides[1]["items"]] == [long.strip()] * 4


def test_정말_넘치는_도식은_카드로_바꾸고_원문을_잃지_않는다(strip):
    source = _ring_slide("hub", title="아주 긴 이름표라서 둘레 자리에 도저히 들어가지 않는 글 " * 2)
    slides, llm = _generated(source, {"items": []})
    body = slides[1:]
    assert {s["visual"] for s in body} == {"cards"} and all("center" not in s for s in body)
    found = [i for s in body for i in s["items"]]
    assert [i["text"] for i in found] == [i["text"] for i in source["items"]]
    assert [i["icon"] for i in found] == list(ICONS5)


def test_확정한_구성의_넘치는_도식은_장_수를_지키고_카드로_바꾼다(strip):
    source = {**_ring_slide("hub", title="아주 긴 이름표라서 둘레 자리에 도저히 들어가지 않는 글 " * 2), "headline": "기한 정리"}
    confirmed = [{"title": "보험 안내", "points": []}, {"title": "기한 정리", "points": ["3일 이내 지급"]}]
    slides, _ = _generated(source, {"items": []}, settings=_confirmed(confirmed))
    assert [s["visual"] for s in slides] == ["cover", "cards"] and len(slides[1]["items"]) == 5


def test_숫자_장도_숫자_그림으로_재서_한_장으로_둔다(strip):
    """figures=True로 잰다: 막대·도넛의 글 상자를 넘침으로 잘못 보지 않고 설명도 줄이지 않는다."""
    long = "청구서류 접수일부터 3일 이내에 보험금을 지급하고 바로 알린다 " * 4
    source = {**_ring_slide("kpi"), "items": [{"title": "2024년 지급", "text": long.strip(), "value": "90일", "icon": None},
                                              {"title": "2026년 지급", "text": long.strip(), "value": "3일", "icon": None}], "refs": ["S1", "S2"]}
    slides, llm = _generated(source)
    assert [s["visual"] for s in slides] == ["cover", "kpi"] and len(llm.prompts) == 1
    assert [(i["value"], i["text"]) for i in slides[1]["items"]] == [("90일", long.strip()), ("3일", long.strip())]


def test_긴_제목을_줄여_그리면_들어가는_도식은_카드로_바꾸지_않는다(strip):
    """렌더는 긴 제목을 줄여 그린다(shrink_title). 제목 줄이기 요청이 실패해도 그 모양으로 재서 도식을 지킨다."""
    source = {**_ring_slide("hub", count=6), "headline": ("순환 구조로 이어지는 사업 " * 9)[:80]}
    slides, llm = _generated(source, {"items": []}, {"items": []})
    # 한 줄로 줄이기와 넘침 맞추기가 한 번씩 묻는다
    assert len(llm.prompts) == 3 and all(r["id"].endswith("headline") for p in llm.prompts[1:] for r in json.loads(p.user))
    assert slides[1]["visual"] == "hub" and render.deck_pptx({"title": "", "slides": slides[1:]})[1] == []


def test_답이_청한_장_수의_삼분의_일에_못_미치면_한_번만_다시_묻고_긴_쪽을_쓴다(strip):
    """모델이 표지 한 장만 쓰고 끝내는 일이 있다(2026-12-14 실제 모델 답)."""
    short = {"slides": PLAN_3["slides"][:1]}
    llm = ScriptedLLM(short, PLAN_3)
    result = SlidesGenerator(FakeReader(), llm).generate(gen_ctx("slides", {"length": "short"})[0])
    assert len(result.content["body"]["slides"]) == 3 and len(llm.prompts) == 2
    two = {"slides": PLAN_3["slides"][:2]}
    llm = ScriptedLLM(two, short)  # 다시 물어도 짧으면 더 묻지 않고 처음 답을 쓴다
    result = SlidesGenerator(FakeReader(), llm).generate(gen_ctx("slides", {"length": "normal"})[0])
    assert len(result.content["body"]["slides"]) == 2 and len(llm.prompts) == 2


@pytest.mark.parametrize("code", ["STUDIO_LLM_TIMEOUT", "STUDIO_CANCELLED"])
def test_다시_묻기가_실패하면_첫_답을_쓰고_취소는_그대로_멈춘다(strip, code):
    class SecondFails(ScriptedLLM):
        def generate(self, context, prompt, cancel_check=None):
            if self.prompts:
                raise StudioCancelled() if code == "STUDIO_CANCELLED" else StudioError(code, 504)
            return super().generate(context, prompt, cancel_check)
    generator = SlidesGenerator(FakeReader(), SecondFails({"slides": PLAN_3["slides"][:2]}))
    context = gen_ctx("slides", {"length": "normal"})[0]
    if code == "STUDIO_CANCELLED":
        with pytest.raises(StudioCancelled):
            generator.generate(context)
    else:
        assert len(generator.generate(context).content["body"]["slides"]) == 2


@pytest.mark.parametrize("confirmed", [False, True])
def test_노트가_이르는_말투면_한_번_다시_물은_답을_쓴다(strip, confirmed):
    def deck(*notes):
        return {"title": "T", "slides": [PLAN_3["slides"][0], *({**x, "notes": n} for x, n in zip(PLAN_3["slides"][1:], notes))]}
    settings = {"length": "short"}
    if confirmed:
        outline = {"title": "T", "slides": [{"title": x["headline"], "points": []} for x in PLAN_3["slides"]]}
        settings = {"confirm_outline": "no", "confirmed_outline": json.dumps(outline, ensure_ascii=False)}
    llm = ScriptedLLM(deck("지급이 빠르다고 말합니다.", "바로 알린다고 덧붙입니다."), deck("지급이 빠릅니다.", "바로 알립니다."))
    result = SlidesGenerator(FakeReader(), llm).generate(gen_ctx("slides", settings)[0])
    assert [x["notes"] for x in result.content["body"]["slides"][1:]] == ["지급이 빠릅니다.", "바로 알립니다."] and len(llm.prompts) == 2


@pytest.mark.parametrize("confirmed", [False, True])
@pytest.mark.parametrize("mended", [False, True])
def test_소스에_없는_이야기를_지어낸_장이_있으면_다시_묻고_나은_답을_쓴다(strip, confirmed, mended):
    made_up = {**PLAN_3["slides"][2], "headline": "동네마당 행사 참여가 공동체 가입으로 이어진다", "refs": ["S28"],
               "items": [{"title": f"{who} 모임", "text": f"{who} 이웃이 동네마당 행사에서 함께 결심했다", "value": None} for who in ("버드나무", "느티나무", "은행나무")]}
    fixed = {**PLAN_3["slides"][2], "headline": made_up["headline"],
             "items": [{"title": "지급 기한", "text": "청구서류 접수일부터 3일 이내에 보험금을 지급한다", "value": None}] * 3}
    deck = {"title": "T", "slides": [*PLAN_3["slides"], made_up]}
    settings = {"length": "short"}
    if confirmed:
        outline = {"title": "T", "slides": [*({"title": x["headline"], "points": []} for x in PLAN_3["slides"]), {"title": made_up["headline"], "points": ["확정한 요지"]}]}
        settings = {"confirm_outline": "no", "confirmed_outline": json.dumps(outline, ensure_ascii=False)}
    llm = ScriptedLLM(deck, {"title": "T", "slides": [*PLAN_3["slides"], fixed]} if mended else deck)
    reader = FakeReader((source(texts=(TEXT_A, TEXT_B * 25)),))  # 짧은 소스는 판단하지 않는다
    slides = SlidesGenerator(reader, llm).generate(gen_ctx("slides", settings)[0]).content["body"]["slides"]
    assert len(llm.prompts) == 2 and len(slides) == 4  # 다시 물어도 그대로면 장을 지우지 않는다
    assert ("느티나무" in json.dumps(slides, ensure_ascii=False)) == (not mended)


def test_설명과_반대인_항목_이름을_고쳐_쓴다(strip):
    wrong = {"title": "접수 거절", "text": "청구서류 접수일부터 3일 이내 지급", "value": None}
    llm = ScriptedLLM({**PLAN_3, "slides": [PLAN_3["slides"][0], {**PLAN_3["slides"][1], "items": [wrong, *items("지급 한도 1,000,000원")]}, PLAN_3["slides"][2]]})
    llm.labels = {"items": [{"id": "1:0", "verdict": "opposite", "new_title": "3일 이내 지급"}]}
    body = SlidesGenerator(FakeReader(), llm).generate(gen_ctx("slides", {"length": "short"})[0]).content["body"]
    assert [i["title"] for i in body["slides"][1]["items"]][0] == "3일 이내 지급"


def test_확정한_구성에_적은_말은_틀린_이름으로_보지_않는다(strip):
    confirmed = {"title": "발표", "slides": [{"title": "표지", "points": []}, {"title": "교육", "points": ["협력사 방문 교육"]}]}
    item = {"title": "협력사 방문", "text": "청구서류 접수일부터 3일 이내 지급", "value": None}
    llm = ScriptedLLM({"title": "x", "slides": [PLAN_3["slides"][0], {**PLAN_3["slides"][1], "headline": "교육", "items": [item, *items("지급 한도 1,000,000원")]}]})
    llm.labels = {"items": [{"id": "1:0", "verdict": "unrelated", "new_title": "3일 이내 지급"}]}
    settings = {"confirm_outline": "no", "confirmed_outline": json.dumps(confirmed, ensure_ascii=False)}
    body = SlidesGenerator(FakeReader(), llm).generate(gen_ctx("slides", settings)[0]).content["body"]
    assert body["slides"][1]["items"][0]["title"] == "협력사 방문"
