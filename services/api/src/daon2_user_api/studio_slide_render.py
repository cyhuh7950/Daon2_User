"""스튜디오 슬라이드 v2 렌더러: 문서 작성 디자인 엔진으로 PPTX를 그리고, 화면·동영상용 그림을 만든다.

화면 그림은 PPTX → (LibreOffice) PDF → (pdftoppm) 장별 PNG를 세로로 이어 붙인 PNG 하나다(자산 kind "png").
도구가 없거나 실패·시간 초과면 None을 돌려주고, 부르는 쪽은 그림 없이 저장한다(설계 §8-3, 계획 작업 2).
"""
from __future__ import annotations

import io
import logging
import os
import re
import shutil
import signal
import subprocess
import tempfile
import zipfile
import zlib
from pathlib import Path
from typing import Any, Callable, Mapping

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


def deck_pptx(body: Mapping[str, Any], illustrations: Mapping[int, bytes] | None = None, *,
              title_pt: float | None = None, canvas: tuple[int, int] | None = None) -> tuple[bytes, list[int]]:
    """(pptx 바이트, 내장 틀에 다 넣지 못한 장 번호 목록, 1부터). illustrations는 {장 번호(0부터): PNG} 그림 묶음.
    title_pt는 덱 하나를 나눠 그릴 때(동영상) 전체가 함께 쓸 제목 크기(`deck_title`), canvas는 동영상 장면의 판 크기(EMU)."""
    slides = with_illustrations(labels_only(body.get("slides", [])), illustrations)
    result = render_deck(None, slides, title=str(body.get("title") or ""), closing_note=CLOSING_NOTE, shrink_title=True,
                         figures=True, title_pt=title_pt, canvas=canvas)  # 스튜디오 모양: kpi 숫자 그림(막대·도넛)과 글자 크기 단계
    return result.content, list(result.overflow)


_FONTS_CONF = """<?xml version="1.0"?>
<!DOCTYPE fontconfig SYSTEM "urn:fontconfig:fonts.dtd">
<fontconfig>
<include ignore_missing="yes">/etc/fonts/fonts.conf</include>
%s
</fontconfig>
""" % "\n".join(f'<match target="pattern"><test name="family"><string>{name}</string></test><edit name="family" mode="assign" '
                'binding="strong"><string>NanumGothic</string></edit></match>' for name in ("맑은 고딕", "Malgun Gothic"))


def close_script_gaps(odp: bytes) -> bytes:
    """LibreOffice가 한글과 숫자 사이를 벌려 「1,200 명」처럼 보이는 틈을 없앤 중간 파일. 이 설정(문단의 text-autospace)은
    PPTX로는 끌 수 없어 ODP에서 끈다. 직선 연결선은 LibreOffice가 ODP에 꺾인 경로를 잘못 적으므로 그 경로를 지운다."""
    def straight(match: re.Match[str]) -> str:
        tag = match.group(0)
        return re.sub(r' svg:(?:d|viewBox)="[^"]*"', "", tag) if 'draw:type="line"' in tag else tag

    buffer = io.BytesIO()
    with zipfile.ZipFile(io.BytesIO(odp)) as source, zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as target:
        for info in source.infolist():
            data = source.read(info)
            if info.filename in ("styles.xml", "content.xml"):
                text = re.sub(r' style:text-autospace="[^"]*"', "", data.decode("utf-8"))
                text = text.replace("<style:paragraph-properties", '<style:paragraph-properties style:text-autospace="none"')
                data = re.sub(r"<draw:connector [^>]*>", straight, text).encode("utf-8")
            target.writestr(info, data)
    return buffer.getvalue()


def _to_pdf(convert: Callable[[str, str], None], root: Path) -> None:
    """deck.pptx → deck.odp(틈 없앰) → deck.pdf. 어디서든 안 되면 PPTX를 바로 바꾼다(글자 틈만 다르다)."""
    try:
        convert("odp", "deck.pptx")
        odp = root / "deck.odp"
        odp.write_bytes(close_script_gaps(odp.read_bytes()))
        convert("pdf", odp.name)
        if (root / "deck.pdf").exists():
            return
        logger.warning("slide_pngs: 중간 파일에서 PDF가 나오지 않아 PPTX를 바로 그림")
    except (OSError, subprocess.SubprocessError, zipfile.BadZipFile, zlib.error, UnicodeDecodeError):
        logger.warning("slide_pngs: 글자 틈을 없애지 못해 PPTX를 바로 그림", exc_info=True)
    convert("pdf", "deck.pptx")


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
            (root / "fonts.conf").write_text(_FONTS_CONF, encoding="utf-8")  # 맑은 고딕이 없으면 숫자만 다른 글꼴로 나온다
            env = {**os.environ, "FONTCONFIG_FILE": str(root / "fonts.conf")}
            _to_pdf(lambda kind, source: _run(
                [soffice, f"-env:UserInstallation={(root / 'lo').as_uri()}", "--headless", "--norestore",
                 "--convert-to", kind, "--outdir", str(root), str(root / source)], timeout_s, env), root)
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


def _run(command: list[str], timeout_s: int, env: Mapping[str, str] | None = None) -> None:
    """자식 프로세스를 새 세션으로 띄우고, 시간을 넘기면 세션 전체를 끈다.
    soffice는 oosplash → soffice.bin으로 이어지므로 앞 프로세스만 끄면 soffice.bin이 남는다."""
    posix = hasattr(os, "setsid")
    process = subprocess.Popen(command, stdout=subprocess.PIPE, stderr=subprocess.PIPE, start_new_session=posix,
                               env=env)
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
