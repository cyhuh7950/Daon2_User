"""스튜디오 슬라이드 v2 렌더러: 문서 작성 디자인 엔진으로 PPTX를 그리고, 화면·동영상용 그림을 만든다.

화면 그림은 PPTX → (LibreOffice) PDF → (pdftoppm) 장별 PNG를 세로로 이어 붙인 PNG 하나다(자산 kind "png").
도구가 없거나 실패·시간 초과면 None을 돌려주고, 부르는 쪽은 그림 없이 저장한다(설계 §8-3, 계획 작업 2).
"""
from __future__ import annotations

import io
import logging
import os
import shutil
import signal
import subprocess
import tempfile
from pathlib import Path
from typing import Any, Mapping

from .authoring.pptx_render import render_deck

logger = logging.getLogger(__name__)
PREVIEW_KIND = "png"
MAX_STRIP_BYTES = 32 * 1024 * 1024  # studio_v2_postgres.MAX_ASSET_BYTES와 같다
CLOSING_NOTE = "AI 작성 초안, 전문가 검토 필요"


def with_illustrations(slides: Any, images: Mapping[int, bytes] | None) -> list[dict[str, Any]]:
    """장 사양 사본에 삽화(선택 키 `illustration`)를 채운다. 저장 본문에는 넣지 않고 렌더 직전에만 쓴다."""
    out = [dict(slide) for slide in slides or []]
    for index, png in (images or {}).items():
        if 0 <= index < len(out) and png:
            out[index]["illustration"] = png
    return out


def deck_pptx(body: Mapping[str, Any], illustrations: Mapping[int, bytes] | None = None) -> tuple[bytes, list[int]]:
    """(pptx 바이트, 내장 틀에 다 넣지 못한 장 번호 목록, 1부터). illustrations는 {장 번호(0부터): PNG} 그림 묶음."""
    slides = with_illustrations(body.get("slides", []), illustrations)
    result = render_deck(None, slides, title=str(body.get("title") or ""), closing_note=CLOSING_NOTE, shrink_title=True,
                         figures=True)  # 스튜디오는 kpi 숫자 그림(막대·도넛)을 쓴다
    return result.content, list(result.overflow)


def preview_strip(pptx: bytes, *, timeout_s: int = 60, width: int = 1280) -> bytes | None:
    pages = slide_pngs(pptx, timeout_s=timeout_s, width=width)
    if not pages:
        return None
    try:
        return _stack(pages)
    except (OSError, ValueError):
        return None


def slide_pngs(pptx: bytes, *, timeout_s: int = 120, width: int = 1280) -> list[bytes] | None:
    """PPTX → (LibreOffice) PDF → (pdftoppm) 장별 PNG 목록. 도구가 없거나 실패·시간 초과·빈 결과면 None."""
    soffice = shutil.which("soffice") or shutil.which("libreoffice")
    pdftoppm = shutil.which("pdftoppm")
    if not soffice or not pdftoppm:
        logger.warning("slide_pngs: 그림 도구 없음(soffice=%s, pdftoppm=%s)", bool(soffice), bool(pdftoppm))
        return None
    try:
        with tempfile.TemporaryDirectory(prefix="daon-slides-") as tmp:
            root = Path(tmp)
            (root / "deck.pptx").write_bytes(pptx)
            _run([soffice, f"-env:UserInstallation={(root / 'lo').as_uri()}", "--headless", "--norestore",
                  "--convert-to", "pdf", "--outdir", str(root), str(root / "deck.pptx")], timeout_s)
            _run([pdftoppm, "-png", "-scale-to-x", str(width), "-scale-to-y", "-1", str(root / "deck.pdf"), str(root / "page")], timeout_s)
            pages = sorted(root.glob("page*.png"), key=lambda p: int(p.stem.rsplit("-", 1)[-1]))
            if not pages:
                logger.warning("slide_pngs: 변환 결과 그림이 없음")
            return [page.read_bytes() for page in pages] or None
    except subprocess.TimeoutExpired:
        logger.warning("slide_pngs: 변환 시간 초과(%ss)", timeout_s, exc_info=True)
        return None
    except (OSError, subprocess.SubprocessError, ValueError):
        logger.warning("slide_pngs: 변환 실패", exc_info=True)
        return None


def _run(command: list[str], timeout_s: int) -> None:
    """자식 프로세스를 새 세션으로 띄우고, 시간을 넘기면 세션 전체를 끈다.
    soffice는 oosplash → soffice.bin으로 이어지므로 앞 프로세스만 끄면 soffice.bin이 남는다."""
    posix = hasattr(os, "setsid")
    process = subprocess.Popen(command, stdout=subprocess.PIPE, stderr=subprocess.PIPE, start_new_session=posix)
    try:
        process.communicate(timeout=timeout_s)
    except subprocess.TimeoutExpired:
        try:
            if posix:
                os.killpg(process.pid, signal.SIGKILL)
            else:
                process.kill()
        except OSError:
            pass
        process.communicate()
        raise
    if process.returncode:
        raise subprocess.CalledProcessError(process.returncode, command)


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
