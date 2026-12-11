"""스튜디오 슬라이드 생성기 v2 전환(슬라이드·동영상 디자인 1단계 작업 3)."""
from __future__ import annotations

import json

import pytest

from daon2_user_api import studio_slide_render as render
from daon2_user_api.studio_generators import SlidesGenerator
from test_studio_v2_generation import FakeReader, ScriptedLLM, gen_ctx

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
