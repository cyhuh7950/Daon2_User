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


def test_인포그래픽_그림은_완료된_본문을_PNG로_그린다():
    body = {"title": "보험금 안내", "sections": [{"headline": "지급 기한", "value": "3일", "refs": ["S1"]}, {"headline": "지급 한도", "refs": ["S1"]}]}
    output = {"type_id": "infographic", "status": "completed", "title": "그림", "revision": {"revision_no": 1, "content": {"body": body}}, "evidence": []}
    image = _service(output).get_infographic_image(None, "sv2-x")
    assert image["content"][:8] == b"\x89PNG\r\n\x1a\n" and len(image["sha256"]) == 64
    for other in ({**output, "type_id": "report"}, {**output, "status": "running"}, {**output, "revision": None}):
        with pytest.raises(StudioError) as caught:
            _service(other).get_infographic_image(None, "sv2-x")
        assert caught.value.code == "RESOURCE_UNAVAILABLE"


def test_동영상_자막은_완료된_동영상만():
    body = {"scenes": [{"cues": [{"start_ms": 0, "end_ms": 1000, "text": "안내"}]}]}
    output = {"type_id": "video_overview", "status": "completed", "revision": {"revision_no": 1, "content": {"body": body}}}
    captions = _service(output).get_video_captions(None, "sv2-x")
    assert captions["content"].startswith(b"WEBVTT") and len(captions["sha256"]) == 64
    for other in ({**output, "type_id": "slides"}, {**output, "status": "running"}, {**output, "revision": None}):
        with pytest.raises(StudioError) as caught:
            _service(other).get_video_captions(None, "sv2-x")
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


# ---- 최종 검토 4: 편집(사용자·대화)이 아이콘·center·axes·continued를 지우지 않는다

def _edit_slide(visual, count, **extra):
    items = [{"title": f"이름 {i}", "text": "설명", "value": None, "icon": "clock"} for i in range(count)]
    return {"visual": visual, "headline": "도식 장", "items": items, "table": None, "chart": None, "notes": "", "refs": ["S1"], **extra}


def _edited(slide):
    body = {"title": "t", "slides": [V2_BODY["slides"][0], slide]}
    return validate_user_edit("slides", body, {"S1"}, body, schema="studio.slides.v2")["slides"][1]


@pytest.mark.parametrize("slide", [_edit_slide("hub", 4, center="보험금"), _edit_slide("cycle", 5, center="한 해"),
                                   _edit_slide("matrix", 4, axes=["효과", "비용"]), _edit_slide("cards", 3),
                                   _edit_slide("steps", 3, continued=True)])
def test_v2_편집은_아이콘과_도식_값을_지킨다(slide):
    assert _edited({**slide, "headline": "도식 장을 고침"}) == {**slide, "headline": "도식 장을 고침"}


def test_v2_편집은_생성과_같은_규칙으로_정리하고_대체한다():
    broken = _edit_slide("cycle", 4, center="가운데 글이 여덟 자를 넘는다")
    broken["items"][0]["icon"] = "없는아이콘"
    cleaned = _edited(broken)
    assert len(cleaned["center"]) <= 8 and cleaned["items"][0]["icon"] is None and cleaned["items"][1]["icon"] == "clock"
    assert "continued" not in cleaned
    assert _edited(_edit_slide("matrix", 3, axes=["효과", "비용"]))["visual"] == "cards"  # 항목 수가 범위를 벗어남
    assert _edited(_edit_slide("matrix", 4))["visual"] == "grid"  # axes 없음
    assert _edited(_edit_slide("hub", 4, center=" "))["visual"] == "cards"  # center 없음
    assert "axes" not in _edited(_edit_slide("matrix", 3, axes=["효과", "비용"]))


def test_대화_수정도_아이콘과_도식_값을_지킨다():
    from daon2_user_api.studio_chat_edit import apply_changes
    hub, matrix = _edit_slide("hub", 4, center="보험금"), _edit_slide("matrix", 4, axes=["효과", "비용"])
    content = {"schema": "studio.slides.v2", "body": {"title": "t", "slides": [V2_BODY["slides"][0], hub, matrix]}}
    out = apply_changes("slides", content, [{"op": "replace", "id": "s2", "content": {**hub, "headline": "고침"}}], {"S1"})
    assert out["body"]["slides"][1:] == [{**hub, "headline": "고침"}, matrix]


@pytest.mark.parametrize("visual,count,expected", [("funnel", 2, "cards"), ("before_after", 3, "cards")])
def test_v2_편집에서_도식이_대체되면_값은_이름표에_남는다(visual, count, expected):
    slide = _edit_slide(visual, count)
    slide["items"][0]["value"] = "500명"
    slide["items"][1] = {**slide["items"][1], "title": "남은 300명", "value": "300명"}
    edited = _edited(slide)
    assert edited["visual"] == expected and [i["title"] for i in edited["items"]][:2] == ["이름 0 500명", "남은 300명"]
    assert all(i["value"] is None for i in edited["items"])
    assert _edited(edited) == edited  # 다시 저장해도 값이 겹쳐 붙지 않는다
