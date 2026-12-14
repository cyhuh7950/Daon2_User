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

from .authoring.pptx_diagrams import DIAGRAM_VISUALS
from .authoring.pptx_render import render_deck

logger = logging.getLogger(__name__)
PREVIEW_KIND = "png"
MAX_STRIP_BYTES = 32 * 1024 * 1024  # studio_v2_postgres.MAX_ASSET_BYTES와 같다
CLOSING_NOTE = "AI 작성 초안, 전문가 검토 필요"
# 장 위에는 이름표(제목·값)만 두고 항목 설명은 발표자 노트로 옮기는 장 유형
LABEL_ONLY_VISUALS = frozenset({"cards", "icon_rows", "steps", "timeline", "grid", "kpi", *DIAGRAM_VISUALS})


def labels_only(slides: Any) -> list[dict[str, Any]]:
    """장 사양 사본에서 LABEL_ONLY_VISUALS 항목의 설명(text)을 비우고, 비운 설명을 notes 끝에 "· 제목: 설명" 줄로 붙인다.
    입력은 바꾸지 않는다. 저장 본문은 그대로이고 렌더 직전에만 쓴다."""
    out: list[dict[str, Any]] = []
    for slide in slides or []:
        copy = dict(slide)
        items = copy.get("items")
        if copy.get("visual") in LABEL_ONLY_VISUALS and isinstance(items, list):
            moved: list[str] = []
            new_items = []
            for item in items:
                if not isinstance(item, Mapping):
                    new_items.append(item)
                    continue
                item = dict(item)
                text = str(item.get("text") or "").strip()
                title = str(item.get("title") or "").strip()
                value = str(item.get("value") or "").strip()
                # 이름표(제목, kpi는 값도)가 장에 남는 항목만 설명을 노트로 옮긴다. 아니면 빈 상자가 되므로 글을 둔다
                shows = bool(title) or (slide.get("visual") == "kpi" and bool(value))
                if slide.get("visual") == "before_after" and not value:
                    shows = False  # 값 없는 전후 비교에서 설명까지 옮기면 무엇이 달라졌는지 장에 남지 않는다
                if text and shows:
                    moved.append(f"· {title}: {text}" if title else f"· {text}")
                    item["text"] = ""
                new_items.append(item)
            copy["items"] = new_items
            if moved:
                notes = str(copy.get("notes") or "").strip()
                copy["notes"] = (notes + "\n\n" if notes else "") + "\n".join(moved)
        out.append(copy)
    return out


# 넘침을 잴 때 deck_pptx가 실제로 그리는 모양과 맞추는 fit_plan·keep_whole 인자. 도식은 나누지 않는다
FIT: dict[str, Any] = {"view": labels_only, "figures": True, "shrink_title": True, "whole": DIAGRAM_VISUALS}


def with_illustrations(slides: Any, images: Mapping[int, bytes] | None) -> list[dict[str, Any]]:
    """장 사양 사본에 삽화(선택 키 `illustration`)를 채운다. 저장 본문에는 넣지 않고 렌더 직전에만 쓴다."""
    out = [dict(slide) for slide in slides or []]
    for index, png in (images or {}).items():
        if 0 <= index < len(out) and png:
            out[index]["illustration"] = png
    return out


def deck_pptx(body: Mapping[str, Any], illustrations: Mapping[int, bytes] | None = None) -> tuple[bytes, list[int]]:
    """(pptx 바이트, 내장 틀에 다 넣지 못한 장 번호 목록, 1부터). illustrations는 {장 번호(0부터): PNG} 그림 묶음."""
    slides = with_illustrations(labels_only(body.get("slides", [])), illustrations)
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
