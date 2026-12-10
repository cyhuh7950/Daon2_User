"""v2 슬라이드 내보내기·편집과 v1 호환(슬라이드·동영상 디자인 1단계 작업 4)."""
from __future__ import annotations

import io

import pytest
from pptx import Presentation

from daon2_user_api import studio_slide_render as render
from daon2_user_api import studio_v2_export as E
from daon2_user_api.studio_user_edit import edit_assets, validate_user_edit
from daon2_user_api.studio_workspace import StudioError

V2_BODY = {"title": "보험 안내", "slides": [
    {"visual": "cover", "headline": "보험 안내", "items": [], "table": None, "chart": None, "notes": "", "refs": []},
    {"visual": "cards", "headline": "접수 3일 안에 지급합니다",
     "items": [{"title": "기한", "text": "접수일부터 3일", "value": None}, {"title": "한도", "text": "100만 원", "value": None}],
     "table": None, "chart": None, "notes": "노트", "refs": ["S1"]},
]}
V1_BODY = {"title": "보험 안내", "slides": [{"layout": "title", "title": "보험 안내", "bullets": [], "notes": "", "refs": []},
                                         {"layout": "bullets", "title": "지급", "bullets": ["3일 이내"], "notes": "", "refs": ["S1"]}]}


def output(content):
    return {"output_id": "sv2-x", "type_id": "slides", "title": "보험 안내", "revision": {"content": content}, "evidence": []}


def test_v2_PPTX_내보내기는_디자인_엔진을_쓴다(monkeypatch):
    called = []
    monkeypatch.setattr(E, "build_pptx", lambda *a, **k: called.append("v1") or b"")
    result = E._slides_pptx_renderer("stem", output({"schema": "studio.slides.v2", "body": V2_BODY}))
    assert called == [] and len(Presentation(io.BytesIO(result.content)).slides) == 2


def test_v1_PPTX_내보내기는_예전_그대로():
    result = E._slides_pptx_renderer("stem", output({"schema": "studio.slides.v1", "body": V1_BODY}))
    assert result.content == E.build_pptx(V1_BODY["slides"], "보험 안내")


def test_v2_글_내보내기에_헤드라인과_항목이_나온다():
    text = E.render_markdown(output({"schema": "studio.slides.v2", "body": V2_BODY}))
    assert "접수 3일 안에 지급합니다" in text and "기한" in text and "접수일부터 3일" in text


def test_v2_편집은_정해진_구성만_받고_모르는_근거를_뺀다():
    edited = {"title": "보험 안내", "slides": [V2_BODY["slides"][0],
                                            {**V2_BODY["slides"][1], "visual": "bogus", "headline": "고친 헤드라인", "refs": ["S1", "S9"]}]}
    cleaned = validate_user_edit("slides", edited, {"S1"}, V2_BODY)
    assert cleaned["slides"][1]["visual"] == "cards" and cleaned["slides"][1]["headline"] == "고친 헤드라인"
    assert cleaned["slides"][1]["refs"] == ["S1"]


def test_v2_편집에_헤드라인이_비면_거부한다():
    edited = {"title": "x", "slides": [{**V2_BODY["slides"][0], "headline": " "}]}
    with pytest.raises(StudioError):
        validate_user_edit("slides", edited, {"S1"}, V2_BODY)


def test_v2_편집_저장은_새_그림_자산을_낸다(monkeypatch):
    monkeypatch.setattr(render, "preview_strip", lambda pptx, **kw: b"PNG")
    assets = edit_assets("slides", {"schema": "studio.slides.v2", "body": V2_BODY})
    assert [(a["kind"], a["content"]) for a in assets] == [("png", b"PNG")]


def test_v1_편집은_그림을_만들지_않고_예전_그대로():
    assert edit_assets("slides", {"schema": "studio.slides.v1", "body": V1_BODY}) == ()
    cleaned = validate_user_edit("slides", V1_BODY, {"S1"}, V1_BODY)
    assert cleaned["slides"][1]["bullets"] == ["3일 이내"] and "visual" not in cleaned["slides"][1]


def _service(output):
    from daon2_user_api.studio_v2_service import StudioV2Service
    service = StudioV2Service.__new__(StudioV2Service)
    service.get_output = lambda ctx, oid, rev: output
    service.get_asset = lambda ctx, oid, kind: {"kind": kind}
    return service


def test_그림_조회는_완료된_슬라이드만():
    assert _service({"type_id": "slides", "status": "completed"}).get_slides_preview(None, "sv2-x") == {"kind": "png"}
    for output in ({"type_id": "report", "status": "completed"}, {"type_id": "slides", "status": "running"}):
        with pytest.raises(StudioError) as caught:
            _service(output).get_slides_preview(None, "sv2-x")
        assert caught.value.code == "RESOURCE_UNAVAILABLE"


def test_편집_규칙은_본문이_아니라_저장된_형식을_따른다():
    with pytest.raises(StudioError):  # v2 결과물에 v1 모양 본문
        validate_user_edit("slides", V1_BODY, {"S1"}, V2_BODY, schema="studio.slides.v2")
    with pytest.raises(StudioError):  # v1 결과물에 v2 모양 본문
        validate_user_edit("slides", V2_BODY, {"S1"}, V1_BODY, schema="studio.slides.v1")


def test_편집_그림은_요청을_기다리지_않고_실패해도_조용하다(monkeypatch):
    import threading
    from daon2_user_api.studio_v2_postgres import PostgresStudioV2Repository
    repo = PostgresStudioV2Repository.__new__(PostgresStudioV2Repository)
    started = threading.Event()

    def boom(*args):
        started.set()
        raise RuntimeError("render failed")
    repo._attach_edit_assets = boom
    worker = repo._attach_edit_assets_soon(None, "sv2-x", "slides", 2)
    worker.join(5)
    assert started.is_set() and not worker.is_alive() and worker.daemon
    assert repo._attach_edit_assets_soon(None, "sv2-x", "report", 2) is None


def test_대화_수정_비교글은_v2_헤드라인과_항목을_보인다():
    from daon2_user_api.studio_chat_edit import piece_text
    text = piece_text(V2_BODY["slides"][1])
    assert "접수 3일 안에 지급합니다" in text and "기한" in text and "접수일부터 3일" in text and "{" not in text
