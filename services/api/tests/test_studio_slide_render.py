"""스튜디오 슬라이드 PPTX·화면 그림 렌더러(슬라이드·동영상 디자인 1단계 작업 2)."""
from __future__ import annotations

import io
import shutil
import subprocess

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
