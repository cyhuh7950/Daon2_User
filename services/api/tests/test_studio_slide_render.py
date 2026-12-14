"""스튜디오 슬라이드 PPTX·화면 그림 렌더러(슬라이드·동영상 디자인 1단계 작업 2)."""
from __future__ import annotations

import io
import json
import shutil
import subprocess
from pathlib import Path

import pytest
from PIL import Image
from pptx import Presentation

from daon2_user_api import studio_slide_render as R
from daon2_user_api.studio_slide_render import PREVIEW_KIND, deck_pptx, preview_strip, strip_frames


def _items(n):
    return [{"title": f"제목{i}", "text": f"설명 글 {i}", "value": None} for i in range(n)]


BODY_3 = {"title": "가상 도서관", "slides": [
    {"visual": "cover", "headline": "가상 도서관 무인 대출", "items": [], "table": None, "chart": None, "notes": "", "refs": []},
    {"visual": "cards", "headline": "회원증만 대면 대출이 끝납니다", "items": _items(3), "table": None, "chart": None, "notes": "n", "refs": ["S1"]},
    {"visual": "steps", "headline": "반납은 세 단계로 끝납니다", "items": _items(3), "table": None, "chart": None, "notes": "n", "refs": ["S1"]},
]}


def make_strip(count, width, height):
    image = Image.new("RGB", (width, height * count), "white")
    buffer = io.BytesIO()
    image.save(buffer, "PNG")
    return buffer.getvalue()


def test_deck_pptx는_장_수만큼_슬라이드를_만든다():
    pptx, overflow = deck_pptx(BODY_3)
    assert len(Presentation(io.BytesIO(pptx)).slides) == 3
    assert overflow == []


def test_soffice가_없으면_None(monkeypatch):
    monkeypatch.setattr(shutil, "which", lambda name: None)
    assert preview_strip(deck_pptx(BODY_3)[0]) is None


def test_변환이_시간을_넘기면_None(monkeypatch):
    monkeypatch.setattr(shutil, "which", lambda name: f"/usr/bin/{name}")

    def raise_timeout(*args, **kwargs):
        raise subprocess.TimeoutExpired(cmd="soffice", timeout=1)

    monkeypatch.setattr(subprocess, "run", raise_timeout)
    assert preview_strip(b"pptx") is None


def test_strip_frames는_같은_높이로_자른다():
    frames = strip_frames(make_strip(3, 1280, 720), 3)
    assert [Image.open(io.BytesIO(f)).size for f in frames] == [(1280, 720)] * 3


def test_그림_종류는_png():
    assert PREVIEW_KIND == "png" and R.MAX_STRIP_BYTES == 32 * 1024 * 1024


@pytest.mark.skipif(shutil.which("soffice") is None or shutil.which("pdftoppm") is None, reason="LibreOffice·poppler 없음")
def test_실제_변환은_장_수만큼_높이를_가진다():
    image = Image.open(io.BytesIO(preview_strip(deck_pptx(BODY_3)[0])))
    assert image.width == 1280 and image.height == 720 * 3


@pytest.mark.skipif(shutil.which("soffice") is None or shutil.which("pdftoppm") is None, reason="LibreOffice·poppler 없음")
def test_slide_pngs_returns_one_png_per_slide():
    pngs = R.slide_pngs(deck_pptx(BODY_3)[0])
    assert pngs is not None and len(pngs) == 3
    assert all(Image.open(io.BytesIO(png)).size == (1280, 720) for png in pngs)


def test_slide_pngs는_도구가_없으면_None(monkeypatch):
    monkeypatch.setattr(shutil, "which", lambda name: None)
    assert R.slide_pngs(deck_pptx(BODY_3)[0]) is None


def test_preview_strip은_slide_pngs를_이어_붙인다(monkeypatch):
    page = make_strip(1, 64, 36)
    monkeypatch.setattr(R, "slide_pngs", lambda pptx, **kw: [page, page])
    assert Image.open(io.BytesIO(preview_strip(b"pptx"))).size == (64, 72)
    monkeypatch.setattr(R, "slide_pngs", lambda pptx, **kw: None)
    assert preview_strip(b"pptx") is None


def test_시간이_넘으면_프로세스_묶음을_통째로_끈다(monkeypatch):
    import os
    killed = []

    class FakeProcess:
        pid = 4321
        returncode = None

        def communicate(self, timeout=None):
            if timeout is not None:
                raise subprocess.TimeoutExpired(cmd="soffice", timeout=timeout)
            return b"", b""

        def kill(self):
            killed.append("kill")

    monkeypatch.setattr(subprocess, "Popen", lambda *a, **k: FakeProcess())
    monkeypatch.setattr(os, "killpg", lambda pid, sig: killed.append(("killpg", pid)), raising=False)
    with pytest.raises(subprocess.TimeoutExpired):
        R._run(["soffice"], 1)
    assert ("killpg", 4321) in killed or (not hasattr(os, "setsid") and "kill" in killed)


def test_studio_deck_shrinks_long_headlines_instead_of_overflowing() -> None:
    """스튜디오 덱은 긴 헤드라인을 줄여 그린다(넘침 장으로 보고하지 않는다)."""
    from daon2_user_api.studio_slide_render import deck_pptx
    long = "세 가지 강점으로 사업 위험을 줄이고 착수부터 운영까지 끊김 없이 이어 가며 품질을 단계마다 점검해 확인합니다 그리고 더 길게"
    body = {"title": "시험", "slides": [
        {"visual": "cover", "headline": "시험 덱", "items": [], "table": None, "chart": None, "notes": "", "refs": []},
        {"visual": "cards", "headline": long, "items": [{"title": "가", "text": "하나", "value": None},
                                                       {"title": "나", "text": "둘", "value": None}],
         "table": None, "chart": None, "notes": "", "refs": ["S1"]}]}
    import io as _io
    from pptx import Presentation
    from daon2_user_api.authoring.text_fit import measure_height
    content, overflow = deck_pptx(body)
    assert overflow == []
    slide = Presentation(_io.BytesIO(content)).slides[1]
    title = next(shape for shape in slide.shapes if shape.has_text_frame and shape.text_frame.text == long)
    run = title.text_frame.paragraphs[0].runs[0]
    need = measure_height(long, font_name=run.font.name or "Malgun Gothic", size_pt=run.font.size.pt, width_emu=title.width - 2 * 91440)
    assert need <= title.height, "긴 헤드라인이 제목 상자 안에 들어간다(아래 카드와 겹치지 않음)"


def test_slide_pngs_logs_the_cause_on_timeout(monkeypatch, caplog):
    import logging
    monkeypatch.setattr(shutil, "which", lambda name: f"/usr/bin/{name}")

    def raise_timeout(command, timeout_s):
        raise subprocess.TimeoutExpired(cmd="soffice", timeout=timeout_s)

    monkeypatch.setattr(R, "_run", raise_timeout)
    with caplog.at_level(logging.WARNING, logger=R.__name__):
        assert R.slide_pngs(b"pptx", timeout_s=7) is None
    record = next(r for r in caplog.records if r.name == R.__name__)
    assert record.levelno == logging.WARNING and record.exc_info is not None


FIXTURE = Path(__file__).parent / "fixtures" / "slides_basic_visuals_sample.json"


def _shown(slide):
    return " ".join(s.text_frame.text for s in slide.shapes if s.has_text_frame)


def test_deck_moves_item_text_to_notes():
    body = json.loads(FIXTURE.read_text(encoding="utf-8"))
    pptx, _ = deck_pptx(body)
    prs = Presentation(io.BytesIO(pptx))
    slide = prs.slides[1]  # icon_rows
    notes = slide.notes_slide.notes_text_frame.text
    assert "함께 물을 주고" not in _shown(slide) and "함께 물을 주고" in notes
    assert "· 이웃과 가까워진다: 함께 물을 주고" in notes
    assert "이웃과 가까워진다" in _shown(slide)


def test_kpi_keeps_title_and_value_on_slide():
    body = json.loads(FIXTURE.read_text(encoding="utf-8"))
    prs = Presentation(io.BytesIO(deck_pptx(body)[0]))
    shown = _shown(prs.slides[0])
    assert "120" in shown and "340" in shown and "첫해에는" not in shown


def test_compare_keeps_text_on_slide():
    body = {"title": "t", "slides": [{"visual": "compare", "headline": "비교합니다", "items": [
        {"title": "가", "text": "왼쪽 설명입니다", "value": None}, {"title": "나", "text": "오른쪽 설명입니다", "value": None}],
        "table": None, "chart": None, "notes": "", "refs": []}]}
    assert R.labels_only(body["slides"])[0]["items"][0]["text"] == "왼쪽 설명입니다"
    prs = Presentation(io.BytesIO(deck_pptx(body)[0]))
    assert "왼쪽 설명입니다" in _shown(prs.slides[0])


def test_labels_only_does_not_mutate_input():
    body = json.loads(FIXTURE.read_text(encoding="utf-8"))
    before = json.dumps(body, ensure_ascii=False, sort_keys=True)
    out = R.labels_only(body["slides"])
    assert json.dumps(body, ensure_ascii=False, sort_keys=True) == before
    assert out[1]["items"][0]["text"] == "" and out[1]["notes"].startswith("· 이웃과 가까워진다: ")


def test_labels_only_appends_after_existing_notes_and_skips_empty():
    slides = [{"visual": "steps", "headline": "h", "notes": "기존 노트", "items": [
        {"title": "가", "text": "설명", "value": None}, {"title": "나", "text": "", "value": None}]},
        {"visual": "steps", "headline": "h", "notes": "그대로", "items": [{"title": "다", "text": "", "value": None}]}]
    out = R.labels_only(slides)
    assert out[0]["notes"] == "기존 노트\n\n· 가: 설명"
    assert out[1]["notes"] == "그대로"


def test_labels_only_keeps_text_when_nothing_else_shows():
    grid = {"visual": "grid", "headline": "h", "notes": "", "items": [{"title": "", "text": "설명만", "value": None}]}
    kpi_value = {"visual": "kpi", "headline": "h", "notes": "", "items": [{"title": "", "text": "값 설명", "value": "12"}]}
    kpi_none = {"visual": "kpi", "headline": "h", "notes": "", "items": [{"title": "", "text": "남김", "value": None}]}
    g, kv, kn = R.labels_only([grid, kpi_value, kpi_none])
    assert g["items"][0]["text"] == "설명만" and g["notes"] == ""
    assert kv["items"][0]["text"] == "" and kv["notes"] == "· 값 설명"
    assert kn["items"][0]["text"] == "남김" and kn["notes"] == ""


def test_전후_비교는_값이_없으면_설명을_장에_남긴다():
    from daon2_user_api.studio_slide_render import labels_only
    items = [{"title": "열기 전", "text": "한 달 500kg", "value": None}, {"title": "지금", "text": "한 달에 버린 양", "value": "150kg"}]
    out = labels_only([{"visual": "before_after", "headline": "h", "items": items, "notes": ""}])[0]
    assert out["items"][0]["text"] == "한 달 500kg"
    assert out["items"][1]["text"] == "" and "한 달에 버린 양" in out["notes"]
