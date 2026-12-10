"""스튜디오 슬라이드 v2 렌더러: 문서 작성 디자인 엔진으로 PPTX를 그리고, 화면·동영상용 그림을 만든다.

화면 그림은 PPTX → (LibreOffice) PDF → (pdftoppm) 장별 PNG를 세로로 이어 붙인 PNG 하나다(자산 kind "png").
도구가 없거나 실패·시간 초과면 None을 돌려주고, 부르는 쪽은 그림 없이 저장한다(설계 §8-3, 계획 작업 2).
"""
from __future__ import annotations

import io
import shutil
import subprocess
import tempfile
from pathlib import Path
from typing import Any, Mapping

from .authoring.pptx_render import render_deck

PREVIEW_KIND = "png"
MAX_STRIP_BYTES = 32 * 1024 * 1024  # studio_v2_postgres.MAX_ASSET_BYTES와 같다
CLOSING_NOTE = "AI 작성 초안, 전문가 검토 필요"


def deck_pptx(body: Mapping[str, Any]) -> tuple[bytes, list[int]]:
    """(pptx 바이트, 내장 틀에 다 넣지 못한 장 번호 목록, 1부터)."""
    slides = [dict(slide) for slide in body.get("slides", [])]
    result = render_deck(None, slides, title=str(body.get("title") or ""), closing_note=CLOSING_NOTE)
    return result.content, list(result.overflow)


def preview_strip(pptx: bytes, *, timeout_s: int = 60, width: int = 1280) -> bytes | None:
    soffice = shutil.which("soffice") or shutil.which("libreoffice")
    pdftoppm = shutil.which("pdftoppm")
    if not soffice or not pdftoppm:
        return None
    try:
        with tempfile.TemporaryDirectory(prefix="daon-slides-") as tmp:
            root = Path(tmp)
            (root / "deck.pptx").write_bytes(pptx)
            subprocess.run([soffice, f"-env:UserInstallation={(root / 'lo').as_uri()}", "--headless", "--norestore",
                            "--convert-to", "pdf", "--outdir", str(root), str(root / "deck.pptx")],
                           check=True, timeout=timeout_s, capture_output=True)
            subprocess.run([pdftoppm, "-png", "-scale-to-x", str(width), "-scale-to-y", "-1", str(root / "deck.pdf"), str(root / "page")],
                           check=True, timeout=timeout_s, capture_output=True)
            pages = sorted(root.glob("page*.png"), key=lambda p: int(p.stem.rsplit("-", 1)[-1]))
            if not pages:
                return None
            return _stack([page.read_bytes() for page in pages])
    except (OSError, subprocess.SubprocessError, ValueError):
        return None


def _stack(pngs: list[bytes]) -> bytes | None:
    from PIL import Image
    images = [Image.open(io.BytesIO(data)).convert("RGB") for data in pngs]
    width, height = images[0].size
    sheet = Image.new("RGB", (width, height * len(images)), "white")
    for index, image in enumerate(images):
        sheet.paste(image.resize((width, height)) if image.size != (width, height) else image, (0, index * height))
    buffer = io.BytesIO()
    sheet.save(buffer, "PNG", optimize=True)
    data = buffer.getvalue()
    return data if len(data) <= MAX_STRIP_BYTES else None


def strip_frames(strip: bytes, count: int) -> list[bytes]:
    """이어 붙인 그림을 장 수만큼 같은 높이로 자른다(2단계 동영상 장면용)."""
    from PIL import Image
    sheet = Image.open(io.BytesIO(strip)).convert("RGB")
    height = sheet.height // max(1, count)
    frames = []
    for index in range(count):
        buffer = io.BytesIO()
        sheet.crop((0, index * height, sheet.width, (index + 1) * height)).save(buffer, "PNG")
        frames.append(buffer.getvalue())
    return frames
