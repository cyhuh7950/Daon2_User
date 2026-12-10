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
