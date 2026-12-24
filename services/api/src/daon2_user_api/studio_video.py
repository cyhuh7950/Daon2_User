"""동영상 개요(WO-F7V F7-05): 소스 → 장면(슬라이드+내레이션, LLM) → 내레이션 TTS → 슬라이드 PNG → ffmpeg로 mp4.

모든 장면은 1280x720 정지 화면이고 오디오는 내레이터 1명의 연결된 음성이다. 장면 하나가 챕터 하나이며
자막(WebVTT)은 문장 단위 시간으로 만든다. 본문 JSON에 장면별 시작·끝 시간과 자막 줄(cues)을 저장한다.
"""

from __future__ import annotations

import io
import os
import re
import shutil
import subprocess
import tempfile
import time
import wave
from pathlib import Path
from typing import Any, Callable, Mapping, Sequence

from .studio_audio import _EgressModel
from .studio_egress import StudioEgressGate, mask_text
from .studio_generators import _Base, _said, _user_block, confirmed_list, styled
from .studio_grounding import grounding
from .studio_illustrations import illustrations_for
from .studio_infographic import _font, _width, wrap
from .studio_slide_labels import with_true_labels
from .studio_slide_words import with_short_words
from .studio_spoken import better_plan
from .studio_v2_generation import GenerationContext, GenerationResult
from .studio_workspace import StudioContext, StudioError
from .tts_engines import AudioResult, Spoken, TtsClient, TtsConfig, TtsEngine, TtsError, synthesize_dialogue
from .studio_v2_types import strip_ref_labels
from .studio_video_frames import CUT, Frame, Motion, build_frames
from .studio_video_plan import (SCHEMA_NAME as VIDEO_V2, VIDEO_PLAN_SCHEMA, plan_prompt, review_points, scenes_from_confirmed,
                                scenes_from_slides, validate_video_plan, with_shapes)

WIDTH, HEIGHT, FPS = 1280, 720, 24
MARGIN = 80
GAP_SCENE_MS = 450
TAIL_MS = 600
SENTENCE_LIMIT = 200
LENGTHS = {"short": (3, 5, "약 2분"), "normal": (5, 9, "약 4분"), "long": (9, 14, "약 7분")}
FFMPEG_TIMEOUT = 300
TICK_SECONDS = 15   # 합성 중 작업 점유 연장·취소 확인 간격(조각 사이 tick을 이 간격으로 줄인다)
_FFMPEG_CODES = {"VIDEO_ENCODER_UNAVAILABLE": 503, "VIDEO_ENCODE_FAILED": 502, "VIDEO_TIME_BUDGET_EXCEEDED": 502}
_SENTENCE_END = re.compile(r"(?<=[.!?。！？…])\s+")
_COLORS = {"bg": "#f6f7fb", "title": "#1b2230", "body": "#2a3347", "muted": "#5b6577", "accent": "#2f55d4", "card": "#ffffff", "line": "#d5dae5"}


def ffmpeg_path() -> str | None:
    """DAON_FFMPEG > imageio-ffmpeg 번들 > PATH 순으로 실행 파일을 찾는다. 없으면 None(동영상 비활성)."""
    explicit = os.environ.get("DAON_FFMPEG", "").strip()
    if explicit:
        return explicit if Path(explicit).is_file() else None
    try:
        import imageio_ffmpeg
        found = imageio_ffmpeg.get_ffmpeg_exe()
        if found and Path(found).is_file():
            return found
    except Exception:
        pass
    return shutil.which("ffmpeg")


def split_sentences(text: str, limit: int = SENTENCE_LIMIT) -> list[str]:
    """문장 부호 기준으로 나누고, 한 문장이 limit보다 길면 띄어쓰기에서 자른다."""
    pieces: list[str] = []
    for sentence in _SENTENCE_END.split(" ".join(str(text).split())):
        sentence = sentence.strip()
        while len(sentence) > limit:
            cut = sentence.rfind(" ", 0, limit)
            cut = cut if cut > limit // 2 else limit
            pieces.append(sentence[:cut].strip())
            sentence = sentence[cut:].strip()
        if sentence:
            pieces.append(sentence)
    return pieces


# ------------------------------------------------------------------ 슬라이드 그리기
def _draw_lines(draw: Any, x: float, y: float, lines: Sequence[str], size: int, fill: str, gap: float = 1.35) -> float:
    for line in lines:
        draw.text((x, y), line, font=_font(size), fill=fill, anchor="ls")
        y += round(size * gap)
    return y


def render_scene_png(scene: Mapping[str, Any], number: int, total: int) -> tuple[bytes, list[str]]:
    """장면 하나를 1280x720 PNG로 그린다. (PNG, 넘친 영역 경로 목록). 제목 44px·본문 28px 이상을 지킨다."""
    from PIL import Image, ImageDraw
    image = Image.new("RGB", (WIDTH, HEIGHT), _COLORS["bg"])
    draw = ImageDraw.Draw(image)
    overflow: list[str] = []
    layout = str(scene.get("layout", "bullets"))
    title = str(scene.get("title", ""))
    bullets = [str(b) for b in scene.get("bullets", [])]
    draw.rectangle([0, 0, 14, HEIGHT], fill=_COLORS["accent"])
    if layout == "title":
        lines, over = wrap(title, 64, WIDTH - 2 * MARGIN - 40, 3)
        if over:
            overflow.append("title")
        top = HEIGHT / 2 - len(lines) * 44 - (20 if bullets else 0)
        _draw_lines(draw, MARGIN + 20, top + 64, lines, 64, _COLORS["title"], 1.25)
        if bullets:
            sub, over = wrap(" ".join(bullets), 32, WIDTH - 2 * MARGIN - 40, 3)
            if over:
                overflow.append("bullets")
            _draw_lines(draw, MARGIN + 20, HEIGHT / 2 + 70, sub, 32, _COLORS["muted"])
    else:
        lines, over = wrap(title, 48, WIDTH - 2 * MARGIN, 2)
        if over:
            overflow.append("title")
        y = _draw_lines(draw, MARGIN, 120, lines, 48, _COLORS["title"], 1.2)
        draw.rectangle([MARGIN, y - 20, MARGIN + 120, y - 14], fill=_COLORS["accent"])
        top = y + 30
        if layout == "table" and isinstance(scene.get("table"), Mapping):
            _draw_table(draw, scene["table"], top, overflow)  # type: ignore[arg-type]
        elif layout == "two_column" and len(bullets) >= 2:
            half = (len(bullets) + 1) // 2
            for column, items in enumerate((bullets[:half], bullets[half:])):
                x = MARGIN + column * ((WIDTH - 2 * MARGIN) // 2 + 10)
                _draw_bullets(draw, x, top, items, (WIDTH - 2 * MARGIN) // 2 - 30, overflow, f"bullets{column}")
        else:
            _draw_bullets(draw, MARGIN, top, bullets, WIDTH - 2 * MARGIN, overflow, "bullets")
    draw.text((WIDTH - MARGIN, HEIGHT - 36), f"{number} / {total}", font=_font(24), fill=_COLORS["muted"], anchor="rs")
    out = io.BytesIO()
    image.save(out, "PNG", optimize=True)
    return out.getvalue(), overflow


def _draw_bullets(draw: Any, x: float, y: float, items: Sequence[str], width: float, overflow: list[str], path: str) -> None:
    room = HEIGHT - 90 - y
    size = 32
    for item in items:
        lines, over = wrap(item, size, width - 40, 3)
        height = len(lines) * round(size * 1.35) + 18
        if room < height:
            overflow.append(path)
            break
        draw.ellipse([x, y - 20, x + 12, y - 8], fill=_COLORS["accent"])
        y = _draw_lines(draw, x + 32, y, lines, size, _COLORS["body"])
        y += 18
        room = HEIGHT - 90 - y
        if over:
            overflow.append(path)


def _draw_table(draw: Any, table: Mapping[str, Any], top: float, overflow: list[str]) -> None:
    columns = [str(c) for c in table.get("columns", [])][:6]
    rows = [[str(c) for c in r] for r in table.get("rows", [])][:8]
    if not columns:
        return
    cell_w = (WIDTH - 2 * MARGIN) / len(columns)
    size = 28
    y = top
    for r, row in enumerate([columns, *rows]):
        draw.rectangle([MARGIN, y - 36, WIDTH - MARGIN, y + 14], fill=_COLORS["card"] if r else "#e6ebfa", outline=_COLORS["line"])
        for c, value in enumerate(row[: len(columns)]):
            lines, over = wrap(value, size, cell_w - 20, 1)
            if over:
                overflow.append(f"table[{r}][{c}]")
            draw.text((MARGIN + c * cell_w + 10, y), lines[0] if lines else "", font=_font(size), fill=_COLORS["title"] if not r else _COLORS["accent"], anchor="ls")
        y += 58
        if y > HEIGHT - 90:
            if r < len(rows):
                overflow.append("table")
            break


# ------------------------------------------------------------------ 오디오 연결·자막·챕터
def _wav_bytes(pcm: bytes, rate: int) -> bytes:
    buffer = io.BytesIO()
    with wave.open(buffer, "wb") as writer:
        writer.setnchannels(1)
        writer.setsampwidth(2)
        writer.setframerate(rate)
        writer.writeframes(pcm)
    return buffer.getvalue()


def assemble_timeline(scene_audio: Sequence[AudioResult], rate: int) -> tuple[bytes, list[dict[str, int]], list[list[tuple[int, int]]]]:
    """장면별 PCM을 무음(장면 사이 450ms, 끝 600ms)과 함께 잇는다.
    (연결 PCM, 장면 구간[{start_ms,end_ms}], 장면별 문장 구간(전체 시간 기준))."""
    pcm = bytearray()
    spans: list[dict[str, int]] = []
    cues: list[list[tuple[int, int]]] = []
    for index, audio in enumerate(scene_audio):
        start_ms = round(len(pcm) / 2 * 1000 / rate)
        pcm += audio.pcm
        pcm += b"\x00\x00" * (rate * (GAP_SCENE_MS if index < len(scene_audio) - 1 else TAIL_MS) // 1000)
        end_ms = round(len(pcm) / 2 * 1000 / rate)
        spans.append({"start_ms": start_ms, "end_ms": end_ms})
        cues.append([(start_ms + a, start_ms + b) for a, b in audio.segments])
    return bytes(pcm), spans, cues


def build_cues(narration: str, speech: str | None, sentence_spans: Sequence[tuple[int, int]], scene_span: Mapping[str, int]) -> list[dict[str, Any]]:
    """자막 줄. 읽는 문장 수와 자막 문장 수가 같으면 문장별로, 다르면 장면 전체에 한 줄로 붙인다."""
    shown = split_sentences(narration)
    if len(shown) == len(sentence_spans) and shown:
        return [{"start_ms": a, "end_ms": b, "text": text} for text, (a, b) in zip(shown, sentence_spans)]
    return [{"start_ms": scene_span["start_ms"], "end_ms": scene_span["end_ms"], "text": " ".join(narration.split())}]


def _vtt_time(ms: int) -> str:
    hours, rest = divmod(max(0, int(ms)), 3_600_000)
    minutes, rest = divmod(rest, 60_000)
    seconds, millis = divmod(rest, 1000)
    return f"{hours:02d}:{minutes:02d}:{seconds:02d}.{millis:03d}"


def render_vtt(body: Mapping[str, Any]) -> bytes:
    """본문(scenes[].cues)에서 WebVTT를 만든다."""
    out = ["WEBVTT", ""]
    number = 0
    for scene in body.get("scenes", []):
        for cue in scene.get("cues", []):
            number += 1
            text = str(cue.get("text", "")).replace("-->", "→").replace("&", "&amp;").replace("<", "&lt;")
            out += [str(number), f"{_vtt_time(cue['start_ms'])} --> {_vtt_time(cue['end_ms'])}", text, ""]
    return "\n".join(out).encode("utf-8")


def chapter_metadata(chapters: Sequence[Mapping[str, Any]]) -> str:
    def esc(value: str) -> str:
        return re.sub(r"([=;#\\\n])", r"\\\1", value)
    lines = [";FFMETADATA1"]
    for chapter in chapters:
        lines += ["[CHAPTER]", "TIMEBASE=1/1000", f"START={int(chapter['start_ms'])}", f"END={int(chapter['end_ms'])}", f"title={esc(str(chapter['title']))}"]
    return "\n".join(lines) + "\n"


# ------------------------------------------------------------------ ffmpeg 합성
FADE_MS = {"scene": 400, "item": 250}   # cut은 0(바로 바뀜)
FRAME_MS = -(-1000 // FPS)   # 영상 한 프레임(42ms). 이보다 짧은 구간은 앞 구간에 합치고, 이보다 짧은 전환은 cut으로 본다
_VIDEO = ["-c:v", "libx264", "-preset", "veryfast", "-tune", "stillimage", "-crf", "30", "-pix_fmt", "yuv420p", "-threads", "2"]
AUDIO_KBPS = (64, 48, 32)   # 음성 비트레이트 후보(높은 것부터). 긴 영상이 자산 한도를 넘을 것 같으면 낮춘다
MAX_VIDEO_BYTES = 32 * 1024 * 1024   # studio_v2_postgres.MAX_ASSET_BYTES와 같다
SIZE_TARGET_BYTES = int(MAX_VIDEO_BYTES * 0.85)   # 추정치가 이보다 작도록 고른다(추정 오차 여유 15%)
# 합성 시간·크기 추정(2026-12-10 실측: Windows 개발기, imageio-ffmpeg 7.1, -threads 2, 1280x720 슬라이드+자막 띠 그림).
#   전환 경로: 조각 하나당 약 0.17초 + 영상 1분당 약 2.84초. 이어 붙이기 경로: 영상 1분당 약 2.12초.
#   크기: 전환 경로는 조각마다 첫 프레임(I)이 약 19.7KB + 1분당 약 120KB(영상·컨테이너), 이어 붙이기 경로는 1분당 약 250KB, 음성은 비트레이트대로.
#   서버 실측(2026-12-10 ysna aarch64 작업자 컨테이너, 14장면 7분·전환 구간 112개): 합성 249.8초 = 위 추정의 약 6.4배.
#   시간 추정은 개발기 추정의 8배(실측 대비 약 25% 여유)로 본다.
CROSS_SECONDS_PER_SEGMENT, CROSS_SECONDS_PER_MINUTE, CONCAT_SECONDS_PER_MINUTE = 0.17, 2.84, 2.12
SERVER_MARGIN = 8.0
CROSS_BYTES_PER_SEGMENT, CROSS_BYTES_PER_MINUTE, CONCAT_BYTES_PER_MINUTE = 19_700, 120_000, 250_000
# 합성 시간 한도 = max(FFMPEG_TIMEOUT, 영상 초 × 0.8). 4초마다 구간이 바뀌는 전환 영상의 추정(여유 포함) 약 0.72초/영상초보다 조금 크다.
BUDGET_PER_VIDEO_SECOND = 0.8


def compose_budget(duration_s: float) -> int:
    """합성 한 번(전환 경로 또는 이어 붙이기 경로 각각)의 시간 한도(초). 영상 길이에 비례하고 FFMPEG_TIMEOUT보다 작지 않다."""
    return max(FFMPEG_TIMEOUT, round(duration_s * BUDGET_PER_VIDEO_SECOND))


def estimate_compose_seconds(duration_s: float, segments: int, *, crossfade: bool) -> float:
    """합성 시간 추정(서버 여유 포함)."""
    minutes = duration_s / 60
    raw = (segments * CROSS_SECONDS_PER_SEGMENT + minutes * CROSS_SECONDS_PER_MINUTE) if crossfade else minutes * CONCAT_SECONDS_PER_MINUTE
    return raw * SERVER_MARGIN


def estimate_mp4_bytes(duration_s: float, segments: int, *, crossfade: bool, audio_kbps: int) -> int:
    """mp4 크기 추정(바이트)."""
    minutes = duration_s / 60
    video = segments * CROSS_BYTES_PER_SEGMENT + minutes * CROSS_BYTES_PER_MINUTE if crossfade else minutes * CONCAT_BYTES_PER_MINUTE
    return int(video + duration_s * audio_kbps * 1000 / 8)


def _audio(kbps: int) -> list[str]:
    return ["-c:a", "aac", "-b:a", f"{kbps}k", "-ar", "44100", "-ac", "1", "-movflags", "+faststart", "-shortest", "out.mp4"]


def _merge_short(frames: Sequence[Frame]) -> list[Frame]:
    """한 영상 프레임보다 짧은 구간은 앞 구간에 합친다(앞 그림 유지). 첫 구간이 짧으면 다음 구간이 0부터 시작한다."""
    merged: list[Frame] = []
    for frame in frames:
        if merged and frame.end_ms - frame.start_ms < FRAME_MS:
            last = merged[-1]
            merged[-1] = Frame(last.png, last.start_ms, frame.end_ms, last.transition)
        elif merged and merged[-1].end_ms - merged[-1].start_ms < FRAME_MS:   # 짧은 첫 구간
            merged[-1] = Frame(frame.png, merged[-1].start_ms, frame.end_ms, CUT)
        else:
            merged.append(frame)
    return merged


def _seconds(ms: float) -> str:
    return f"{ms / 1000:.3f}"


def _segments(frames: Sequence[Frame]) -> list[tuple[int, int, int]]:
    """구간마다 (그림 번호, 영상 프레임 수, 다음 그림으로 넘어가는 전환 ms). 프레임 수는 누적 경계를 반올림해 정하므로
    전체 길이는 마지막 구간 끝과 한 프레임 안에서 같다. 전환은 min(정해진 전환, 이 구간 길이, 다음 구간 길이)이고
    한 프레임보다 짧으면 0(cut)이다. 프레임 수가 0인 구간은 뺀다."""
    bounds = [0] + [round(f.end_ms * FPS / 1000) for f in frames]
    counts = [b - a for a, b in zip(bounds, bounds[1:])]
    kept = [(i, n) for i, n in enumerate(counts) if n > 0]
    out = []
    for position, (index, count) in enumerate(kept):
        fade = 0
        if position + 1 < len(kept):
            nxt_index, nxt_count = kept[position + 1]
            nominal = FADE_MS.get(frames[nxt_index].transition, 0)
            fade = min(nominal, count * 1000 // FPS, nxt_count * 1000 // FPS,
                       frames[index].end_ms - frames[index].start_ms, frames[nxt_index].end_ms - frames[nxt_index].start_ms)
            fade = fade if fade >= FRAME_MS else 0
        out.append((index, count, fade))
    return out


def compose_mp4(frames: Sequence[Frame], wav: bytes, chapters: Sequence[Mapping[str, Any]], *, ffmpeg: str | None = None,
                timeout: int | None = None, runner: Callable[..., Any] = subprocess.run, transitions: bool = True,
                tick: Callable[[], None] | None = None, warnings: list[dict[str, Any]] | None = None,
                max_bytes: int = MAX_VIDEO_BYTES) -> bytes:
    """정지 그림 구간(전환 포함)과 연결 음성을 H.264+AAC mp4(24fps) 한 파일로 만든다. 챕터 메타데이터 포함.

    전환이 있으면 구간마다 짧은 영상 조각(그림을 들고 있다가 끝에서 xfade로 다음 그림이 서서히 나타남)을 따로 만들고
    concat으로 복사해 이어 붙인 뒤 오디오를 얹는다. 한 번에 입력 두 개만 열어 구간이 수백 개여도 메모리가 늘지 않는다
    (구간마다 입력을 여는 xfade 사슬 한 번은 5분짜리 120구간에서 9GB+였다). 전환을 끄거나 전환이 하나도 없으면
    concat 한 번. 전환 합성이 시간 초과이거나 실패하면 전환 없이 한 번 다시 합성하고, 그래도 실패하면 VIDEO_ENCODE_FAILED.

    긴 영상: 시간 한도는 영상 길이에 비례하고(compose_budget, 두 경로 각각), tick은 ffmpeg 실행 사이마다 불러 작업 점유를
    늘리고 취소를 확인한다(tick이 올린 예외는 그대로 올라간다). 크기 추정이 자산 한도 여유(SIZE_TARGET_BYTES)를 넘으면
    음성 비트레이트를 낮추고, 전환 경로는 시간·크기 추정이 맞지 않으면 처음부터 이어 붙이기로 간다. 결과가 max_bytes를
    넘으면 이어 붙이기·가장 낮은 비트레이트로 한 번 다시 만든다. 전환을 원했는데 빼면 warnings에
    VIDEO_TRANSITIONS_SKIPPED를 더한다. 영상 길이는 마지막 구간 끝이며 오디오와는 -shortest로 맞춘다."""
    exe = ffmpeg or ffmpeg_path()
    if exe is None:
        raise StudioError("VIDEO_ENCODER_UNAVAILABLE", 503)
    merged = _merge_short(frames)
    duration_s = merged[-1].end_ms / 1000 if merged else 0.0
    budget = timeout if timeout is not None else compose_budget(duration_s)
    segments = _segments(merged)
    crossfade = transitions and any(fade for _, _, fade in segments)
    kbps = _fitting_kbps(duration_s, len(segments), crossfade=True) if crossfade else None
    if crossfade and (kbps is None or estimate_compose_seconds(duration_s, len(segments), crossfade=True) > budget):
        crossfade = False   # 추정이 시간 한도나 크기 한도를 넘으면 처음부터 전환 없이
        _skipped(warnings)
    if crossfade:
        try:
            out = _encode(exe, merged, wav, chapters, budget, runner, crossfade=True, kbps=kbps or AUDIO_KBPS[0], tick=tick)
            if len(out) <= max_bytes:
                return out
        except subprocess.TimeoutExpired:
            pass   # 전환 없이 한 번 더
        except StudioError as error:
            if error.code != "VIDEO_ENCODE_FAILED":
                raise
            # 전환 합성이 실패(ffmpeg 오류 종료)해도 결과 전체를 실패시키지 않고 전환 없이 한 번 더
        _skipped(warnings)
        if tick is not None:
            tick()
        kbps = None
    if kbps is None:
        kbps = _fitting_kbps(duration_s, len(segments), crossfade=False) or AUDIO_KBPS[-1]
    try:
        out = _encode(exe, merged, wav, chapters, budget, runner, crossfade=False, kbps=kbps, tick=tick)
        if len(out) > max_bytes and kbps != AUDIO_KBPS[-1]:
            if tick is not None:
                tick()
            out = _encode(exe, merged, wav, chapters, budget, runner, crossfade=False, kbps=AUDIO_KBPS[-1], tick=tick)
        return out
    except subprocess.TimeoutExpired:
        raise StudioError("VIDEO_ENCODE_FAILED", 502) from None


def _fitting_kbps(duration_s: float, segments: int, *, crossfade: bool) -> int | None:
    """크기 추정이 SIZE_TARGET_BYTES 안에 드는 가장 높은 음성 비트레이트. 없으면 None."""
    for kbps in AUDIO_KBPS:
        if estimate_mp4_bytes(duration_s, segments, crossfade=crossfade, audio_kbps=kbps) <= SIZE_TARGET_BYTES:
            return kbps
    return None


def _skipped(warnings: list[dict[str, Any]] | None) -> None:
    if warnings is not None and {"code": "VIDEO_TRANSITIONS_SKIPPED", "path": "video"} not in warnings:
        warnings.append({"code": "VIDEO_TRANSITIONS_SKIPPED", "path": "video"})


def _segment_command(exe: str, number: int, segment: tuple[int, int, int], nxt: int) -> list[str]:
    """조각 하나: 그림을 count 프레임 동안 보이고, fade가 있으면 마지막 fade ms 동안 다음 그림이 xfade로 나타난다.
    다음 그림 입력은 전환 길이만큼만 열어 기다리는 프레임이 쌓이지 않는다."""
    index, count, fade = segment
    length = count * 1000 / FPS
    prep = f"fps={FPS},scale={WIDTH}:{HEIGHT},setsar=1,format=yuv420p,settb=AVTB"
    command = [exe, "-hide_banner", "-loglevel", "error", "-y", "-loop", "1", "-framerate", str(FPS), "-t", _seconds(length), "-i", f"f{index}.png"]
    if fade:
        command += ["-loop", "1", "-framerate", str(FPS), "-t", _seconds(fade), "-i", f"f{nxt}.png", "-filter_complex",
                    f"[0:v]{prep}[a];[1:v]{prep}[b];[a][b]xfade=transition=fade:duration={_seconds(fade)}:offset={_seconds(length - fade)}[v]",
                    "-map", "[v]"]
    else:
        command += ["-vf", prep]
    return command + ["-frames:v", str(count), "-an"] + _VIDEO + [f"seg{number}.mp4"]


def _encode(exe: str, frames: Sequence[Frame], wav: bytes, chapters: Sequence[Mapping[str, Any]], timeout: int,
            runner: Callable[..., Any], *, crossfade: bool, kbps: int = AUDIO_KBPS[0], tick: Callable[[], None] | None = None) -> bytes:
    """ffmpeg 실행(전환이면 조각마다 한 번 + 이어 붙이기 한 번, 실행 사이마다 tick). 시간 초과(전체 합)는 호출자가 다루도록 그대로 올린다."""
    deadline = time.monotonic() + timeout
    with tempfile.TemporaryDirectory(prefix="daon-video-") as directory:
        base = Path(directory)

        def run(command: list[str]) -> None:
            left = deadline - time.monotonic()
            if left <= 0:
                raise subprocess.TimeoutExpired(command[0], timeout)
            try:
                done = runner(command, cwd=directory, capture_output=True, timeout=left)
            except OSError:
                raise StudioError("VIDEO_ENCODER_UNAVAILABLE", 503) from None
            if done.returncode != 0:
                raise StudioError("VIDEO_ENCODE_FAILED", 502)

        for index, frame in enumerate(frames):
            (base / f"f{index}.png").write_bytes(frame.png)
        (base / "audio.wav").write_bytes(wav)
        (base / "chapters.txt").write_text(chapter_metadata(chapters), encoding="utf-8")
        if crossfade:
            segments = _segments(frames)
            for number, segment in enumerate(segments):
                nxt = segments[number + 1][0] if number + 1 < len(segments) else segment[0]
                run(_segment_command(exe, number, segment, nxt))
                if tick is not None:
                    tick()
            listing = [f"file 'seg{number}.mp4'" for number in range(len(segments))]
            video = ["-map", "0:v", "-c:v", "copy"]
        else:
            listing = []
            for index, frame in enumerate(frames):
                listing += [f"file 'f{index}.png'", f"duration {_seconds(frame.end_ms - frame.start_ms)}"]
            listing.append(f"file 'f{len(frames) - 1}.png'")   # concat demuxer는 마지막 duration을 무시하므로 한 번 더 적는다
            video = ["-map", "0:v", "-vf", f"fps={FPS},format=yuv420p"] + _VIDEO
        (base / "list.txt").write_text("\n".join(listing) + "\n", encoding="utf-8")
        run([exe, "-hide_banner", "-loglevel", "error", "-y", "-f", "concat", "-safe", "0", "-i", "list.txt", "-i", "audio.wav",
             "-i", "chapters.txt"] + video + ["-map", "1:a", "-map_metadata", "2", "-map_chapters", "2"] + _audio(kbps))
        output = base / "out.mp4"
        if not output.is_file() or output.stat().st_size == 0:
            raise StudioError("VIDEO_ENCODE_FAILED", 502)
        return output.read_bytes()


# ------------------------------------------------------------------ 생성기
def _scene_review(scenes: Sequence[Mapping[str, Any]]) -> list[dict[str, object]]:
    """장면 목록 확인 항목(제목·내레이션 요지·글머리). 모델이 붙인 근거 표시([S1] 등)는 지운다."""
    return [{"title": strip_ref_labels(s["title"]), "narration_summary": strip_ref_labels(s["narration"]),
             **({"bullets": [b for b in (strip_ref_labels(x) for x in points) if b]} if points else {})}
            for s in scenes for points in (review_points(s) or s.get("bullets") or [],)]


class VideoOverviewGenerator(_Base):
    """동영상 개요 v2(디자인 2단계): 장면 = 슬라이드 계획 한 장 + 내레이션. 장면 그림은 슬라이드 디자인 엔진으로 그리고
    움직임 설정(장면 전환·항목 등장·자막 얹기)에 따라 그림 구간을 나눠 mp4로 합성한다.
    장면 출처: 슬라이드에서 만들기(from_slides_output_id, LLM 없음) > 확정 장면 목록 > LLM 장면 계획."""
    type_id = "video_overview"
    fix_names = True
    max_tokens = 6000

    def __init__(self, reader, llm, config: "TtsConfig | Callable[[str], TtsConfig | None]", *, egress_gate: StudioEgressGate | None = None,  # type: ignore[no-untyped-def]
                 client_factory: Callable[[TtsEngine], TtsClient] = TtsClient, composer: Callable[..., bytes] = compose_mp4,
                 context_chars: int = 24_000,
                 slides_loader: Callable[[StudioContext, str, int | None], Mapping[str, Any] | None] | None = None) -> None:
        super().__init__(reader, llm, context_chars=context_chars)
        self._config = config
        self._gate = egress_gate
        self._client_factory = client_factory
        self._composer = composer
        self._slides_loader = slides_loader

    def _config_for(self, ctx: GenerationContext) -> TtsConfig:
        config = self._config(ctx.context.tenant_id) if callable(self._config) else self._config
        if config is None:
            raise StudioError("TTS_ENGINE_UNKNOWN", 409)
        return config

    def _engine_and_voice(self, ctx: GenerationContext, config: TtsConfig) -> tuple[TtsEngine, str]:
        try:
            engine = config.resolve(str(ctx.settings.get("engine") or "") or None)
        except TtsError as error:
            raise StudioError(error.code, 409) from None
        voice = engine.voices["A"]
        chosen = ctx.settings.get("voice_a")
        if chosen:
            if chosen not in engine.voice_choices:
                raise StudioError("TTS_VOICE_UNKNOWN", 409)
            voice = str(chosen)
        return engine, voice

    def _authorize(self, ctx: GenerationContext, engine: TtsEngine, size_bytes: int) -> bool:
        if self._gate is None:
            if engine.provider_kind == "external_api":
                raise StudioError("EGRESS_POLICY_UNAVAILABLE", 409)
            return False
        decision = self._gate.authorize(ctx.context, _EgressModel(engine), size_bytes)
        if not decision.allowed:
            raise StudioError(decision.reason, 409)
        return decision.masked

    def _slides(self, ctx: GenerationContext, output_id: str) -> Mapping[str, Any]:
        """같은 노트북 v2 슬라이드의 고정한 리비전({"body", "revision_no", "sources", "evidence"}).
        읽을 수 없으면(없음·완성 전·v1·리비전 없음 등) STUDIO_INPUT_INVALID(400)."""
        pinned = ctx.settings.get("from_slides_revision")
        revision = pinned if type(pinned) is int else None
        slides = self._slides_loader(ctx.context, output_id, revision) if self._slides_loader is not None else None
        if not slides or not isinstance(slides.get("body"), Mapping):
            raise StudioError("STUDIO_INPUT_INVALID", 400)
        return slides

    def _finish_from_slides(self, ctx: GenerationContext, slides: Mapping[str, Any], body: dict[str, object],
                            warnings: list[dict[str, object]], used: list[str]) -> GenerationResult:
        """슬라이드에서 만든 동영상의 마무리. 근거 번호(S1…)는 슬라이드의 것이므로 새 팩을 만들지 않고, 그 슬라이드 리비전에
        저장된 근거 행 중 쓰인 번호만, 소스는 그 근거가 가리키는 슬라이드 소스(없으면 슬라이드 소스 전부)를 그대로 옮긴다."""
        wanted = set(used)
        evidence = [dict(row) for row in slides.get("evidence") or [] if row.get("ref_id") in wanted]
        versions = {row.get("source_version_id") for row in evidence}
        stored = [dict(row) for row in slides.get("sources") or []]
        sources = ([row for row in stored if row.get("source_version_id") in versions] or stored
                   or [{"source_version_id": v} for v in ctx.source_version_ids])
        generated_with = {"provider": "", "model": "", "connection": "", "prompt_version": f"{self.prompt_version}-{self.type_id}",
                          "from_slides_revision": slides.get("revision_no")}
        content = {"schema": VIDEO_V2, "language": ctx.language, "body": body, "warnings": warnings}
        ctx.progress(95, "검증 완료")
        return GenerationResult(content=content, warnings=warnings, generated_with=generated_with, sources=sources, evidence=evidence)

    def generate(self, ctx: GenerationContext) -> GenerationResult:
        if ffmpeg_path() is None:
            raise StudioError("VIDEO_ENCODER_UNAVAILABLE", 503)
        config = self._config_for(ctx)
        engine, voice = self._engine_and_voice(ctx, config)
        motion = Motion.from_settings(ctx.settings)
        from_slides = str(ctx.settings.get("from_slides_output_id") or "").strip()
        slides = self._slides(ctx, from_slides) if from_slides else None
        # 슬라이드에서 만들 때는 팩을 만들지 않는다(근거 번호는 슬라이드의 것이고, 지식 연결 시 팩 구성은 LLM을 부른다).
        pack = self._pack(ctx) if slides is None else None
        confirmed = confirmed_list(ctx, self.type_id) if slides is None else None
        # 삽화: 단독 동영상만 그린다. 슬라이드에서 만든 동영상은 그 슬라이드 리비전의 그림 묶음을 다시 쓴다(그리지 않는다).
        plan = self._illustration_plan(ctx) if slides is None else None
        if slides is not None:
            # 슬라이드에서 만들기: 각 장의 발표자 노트를 내레이션으로 쓴다. 장면 작성(LLM)·장면 목록 확인을 하지 않는다.
            ctx.progress(8, "슬라이드 장면 사용")
            body, warnings, used = scenes_from_slides(slides["body"])
        elif confirmed is not None:
            if plan is not None and confirmed.get("illustration_choice") is None:
                # 모든 장면·고른 장면은 확정 목록으로 수를 안다: 상한을 넘으면 처리를 묻고 멈춘다(통제 B).
                known = (len(confirmed["scenes"]) if plan.mode == "all"
                         else len(self._flagged(confirmed, "scenes")) if plan.mode == "pick" else 0)
                if known > plan.settings.max_images:
                    return self._choice_pause(ctx, pack, str(confirmed.get("title") or ""), "scenes",
                                              [dict(item) for item in confirmed["scenes"]], plan, known, schema=VIDEO_V2)
            # 사람이 확정한 장면 목록(WO-N1 NB3-F1): 장면 작성을 다시 하지 않고 그 목록으로 바로 음성·화면을 만든다. 글은 그대로 두고 화면 모양만 고른다.
            ctx.progress(8, "확정한 장면 사용")
            body, warnings, used = scenes_from_confirmed(confirmed)
            body = with_shapes(body, self._shortener(ctx))
        else:
            lo, hi, span = LENGTHS.get(str(ctx.settings.get("length", "normal")), LENGTHS["normal"])
            ctx.progress(8, "장면 작성")
            data = better_plan(lambda reminder: self._ask(ctx, plan_prompt(lo, hi, span) + reminder, VIDEO_PLAN_SCHEMA, pack,
                                                          tokens=self.max_tokens), hi, StudioError,
                               source="\n".join(p.text for p in pack.passages),
                               grounded=grounding(pack, said=_user_block(ctx), styled=styled(ctx)))
            body, warnings, used = validate_video_plan(data, pack, max_scenes=hi + 4,
                                                       words=lambda scenes: with_short_words(
                                                           with_true_labels(scenes, self._shortener(ctx), _said(ctx, pack)), self._shortener(ctx)))
            if ctx.settings.get("confirm_outline") == "yes" or (plan is not None and plan.mode == "pick"):
                # 장면 목록에서 멈춘다(보고서와 같은 outline_review 봉투). TTS·화면 그리기·MP4 합성은 확정한 뒤에만 한다.
                # 화면에 보이는 장면 목록에서는 모델이 붙인 근거 표시([S1] 등)를 지운다(후속 A-3). 「장마다 고르기」도 여기서 고른다.
                return self._finish(ctx, pack, {"title": body["title"], "scenes": [], "outline_review": _scene_review(body["scenes"])},
                                    [], [], schema=VIDEO_V2)
        scenes: list[dict[str, Any]] = body["scenes"]
        images: dict[int, bytes] = {}
        illustration: dict[str, object] | None = None
        bundle: tuple[Mapping[str, object], ...] = ()
        if slides is not None:
            images = illustrations_for(slides.get("illustrations"), slides["body"].get("slides") or [])  # 장면 = 슬라이드 장(같은 순서)
        elif plan is not None:
            indexes, wanted = self._illustration_indexes(plan, scenes, confirmed, "scenes")
            if indexes is None:
                review = [dict(item) for item in confirmed["scenes"]] if confirmed is not None else _scene_review(scenes)
                return self._choice_pause(ctx, pack, str(body.get("title") or ""), "scenes", review, plan, wanted, schema=VIDEO_V2)
            # 내레이션 합성 전에 그린다: 실패 정책이 stop이면 음성 합성 비용을 쓰기 전에 끝난다.
            images, warnings, illustration = self._draw_illustrations(ctx, plan, scenes, indexes, warnings, span=(9, 14))
            images, bundle, warnings = self._bundle(images, illustration, warnings, scenes)
        spoken_texts = [str(s.get("speech") or s["narration"]) for s in scenes]
        sentences = [split_sentences(text) for text in spoken_texts]
        if self._authorize(ctx, engine, sum(len(t.encode("utf-8")) for t in spoken_texts)):
            sentences = [[mask_text(x) for x in group] for group in sentences]
        started = time.monotonic()
        client = self._client_factory(engine)
        scene_audio: list[AudioResult] = []
        try:
            if not client.health():
                raise StudioError("TTS_ENGINE_UNREACHABLE", 503)
            for index, group in enumerate(sentences):
                ctx.progress(15 + int(55 * index / len(sentences)), f"내레이션 합성 {index + 1}/{len(sentences)}")
                ctx.cancel_check()
                try:
                    scene_audio.append(synthesize_dialogue(client, engine, [Spoken("A", text) for text in group], voices={"A": voice, "B": voice},
                                                           max_total_seconds=config.max_total_seconds, encode=False, started=started))
                except TtsError as error:
                    raise StudioError(error.code, 503 if error.retryable else 502) from None
        finally:
            client.close()
        rates = {a.rate for a in scene_audio}
        if len(rates) != 1:
            raise StudioError("TTS_AUDIO_INVALID", 502)
        rate = rates.pop()
        pcm, spans, sentence_spans = assemble_timeline(scene_audio, rate)
        cues = [build_cues(str(scene["narration"]), scene.get("speech"), sentence_spans[index], spans[index])
                for index, scene in enumerate(scenes)]
        # 장면 그림은 덱 하나로 한 번에 그린다(등장 단계 변형 장 포함). 그림 도구가 없으면 1단계 그림으로 대신하고 경고가 붙는다.
        ctx.progress(72, "장면 그림")
        ctx.cancel_check()
        frames, frame_warnings = build_frames(scenes, spans, sentence_spans, cues, motion, illustrations=images)
        warnings = [*warnings, *frame_warnings]
        for index, scene in enumerate(scenes):
            scene.update(spans[index])
            scene["cues"] = cues[index]
        chapters = [{"title": str(s["title"]), "start_ms": s["start_ms"], "end_ms": s["end_ms"]} for s in scenes]
        # 합성(최대 수 분) 직전에 진행 알림으로 작업 점유를 늘리고 취소를 확인한다.
        ctx.progress(80, "영상 합성")
        ctx.cancel_check()
        # 장면 전환을 꺼도 항목 등장(250ms)은 남는다. 장면 경계는 build_frames가 이미 cut으로 만들었으므로 합성기는 구간 전환 종류로 정한다.
        # 긴 합성은 ffmpeg 실행 사이마다 tick으로 작업 점유(900초)를 늘리고 취소를 확인한다.
        last_tick = [time.monotonic()]

        def tick() -> None:
            if time.monotonic() - last_tick[0] >= TICK_SECONDS:
                last_tick[0] = time.monotonic()
                ctx.progress(80, "영상 합성")
                ctx.cancel_check()
        compose_warnings: list[dict[str, Any]] = []
        video = self._composer(frames, _wav_bytes(pcm, rate), chapters, transitions=True, tick=tick, warnings=compose_warnings)
        warnings = [*warnings, *compose_warnings]
        duration_ms = spans[-1]["end_ms"]
        body.update({"chapters": chapters, "duration_ms": duration_ms, "engine": engine.engine_id, "voice": voice,
                     "video": {"width": WIDTH, "height": HEIGHT, "fps": FPS, "burned_subtitles": motion.subtitles,
                               "transitions": motion.transitions, "item_reveal": motion.reveal}})
        if from_slides:
            body["from_slides_output_id"] = from_slides
        result = (self._finish_from_slides(ctx, slides, dict(body), warnings, used) if slides is not None
                  else self._finish(ctx, pack, dict(body), warnings, used, schema=VIDEO_V2))
        generated_with = {**dict(result.generated_with), "tts_engine": engine.engine_id, "tts_voice": voice}
        if illustration is not None:
            generated_with["illustration"] = illustration
        # 단독 편집형 동영상은 mp4와 그림 묶음(json) 두 자산을 갖는다(종류마다 하나).
        return GenerationResult(content=result.content, warnings=result.warnings, generated_with=generated_with, sources=result.sources,
                                evidence=result.evidence,
                                assets=({"kind": "mp4", "content_type": "video/mp4", "content": video, "duration_ms": duration_ms}, *bundle))
