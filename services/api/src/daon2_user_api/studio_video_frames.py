"""동영상 장면 그림 구간(2단계 디자인): 장면·내레이션 시간 → 정지 그림 구간(Frame) 목록.

장면마다 슬라이드 디자인 엔진으로 그린 그림을 쓰고, 항목이 있는 유형은 내레이션 문장에 맞춰 항목이 차례로
나타나는 「등장 단계 변형 장」을 함께 그린다. 모든 변형 장은 덱 하나에 넣어 `slide_pngs` 한 번으로 만든다.
자막을 켜면 구간을 자막 경계에서 더 나누고 그림 아래 띠에 그 시각의 자막을 얹는다.
그림 도구가 없으면 장면마다 1단계 Pillow 그림 한 장으로 대신하고 경고를 남긴다. ffmpeg는 여기서 쓰지 않는다.
"""
from __future__ import annotations

import io
import logging
import re
from dataclasses import dataclass
from typing import Any, Mapping, Sequence

from .authoring.pptx_layouts import REVEAL_VISUALS
from .authoring.pptx_render import deck_title
from .studio_infographic import _font, wrap
from .studio_slide_render import deck_pptx, slide_pngs
from .studio_v2_types import strip_ref_labels

logger = logging.getLogger(__name__)
SCENE, ITEM, CUT = "scene", "item", "cut"
# 장면을 그리는 판 너비(인치). 슬라이드(13.33인치)보다 작아 화면에서 글과 그림이 크다. 앞에서부터 내용이 다 들어가는 첫 크기를 쓴다
STAGE_WIDTHS = (8.4, 9.6, 11.2, 13.333)
RENDER_CHUNK = 40  # soffice 한 번에 그리는 장 수 상한(덩이마다 slide_pngs 시간 한도를 따로 쓴다). 덱 길이 제한이 아니다
REVEAL_TAIL_MS = 500  # 마지막 항목은 장면 끝 500ms 전까지는 나타난다
BAND_HEIGHT, BAND_ALPHA, SUBTITLE_SIZE, SUBTITLE_MARGIN = 120, 170, 32, 60
SUBTITLE_WIDTH = 1280 - 2 * SUBTITLE_MARGIN  # 동영상 그림 폭(1280)에서 자막 글이 들어가는 폭
_SENTENCE_END = re.compile(r"(?<=[.!?。！？…])\s+")  # studio_video.split_sentences와 같은 경계
_PLAN_ONLY = ("narration", "speech", "title", "bullets")  # 슬라이드 덱에 넘기지 않는 동영상 전용 키


@dataclass(frozen=True)
class Motion:
    """움직임 설정. 장면 전환(서서히 바뀜)·항목 등장·자막 얹기."""
    transitions: bool = True
    reveal: bool = True
    subtitles: bool = True

    @classmethod
    def from_settings(cls, settings: Mapping[str, Any]) -> "Motion":
        """설정 키 scene_transition·item_reveal·subtitles("on"|"off"). 없거나 "off"가 아니면 켠다."""
        def on(key: str) -> bool:
            return str(settings.get(key) or "on").strip().lower() != "off"
        return cls(transitions=on("scene_transition"), reveal=on("item_reveal"), subtitles=on("subtitles"))


@dataclass(frozen=True)
class Frame:
    """정지 그림 한 구간. transition은 이 구간으로 들어올 때의 전환: scene(400ms)·item(250ms)·cut(바로)."""
    png: bytes
    start_ms: int
    end_ms: int
    transition: str


def reveal_times(n_items: int, sentence_spans: Sequence[tuple[int, int]], scene_span: Mapping[str, int]) -> list[int]:
    """항목 i(0부터)가 나타나는 시각. 항목 0은 장면 시작, 나머지는 문장 m개일 때 문장 floor(i*m/n)의 시작.
    문장이 2개 미만이면 장면 길이를 n등분한다. 시각은 늘 증가하고 장면 끝 - 500ms를 넘지 않는다
    (같은 문장에 걸린 항목은 앞뒤 시각 사이로 고르게 펼친다. 장면이 너무 짧으면 같은 시각이 남을 수 있다)."""
    if n_items <= 0:
        return []
    start, end = int(scene_span["start_ms"]), int(scene_span["end_ms"])
    limit = max(start, end - REVEAL_TAIL_MS)
    m = len(sentence_spans)
    if m >= 2:
        raw = [start] + [int(sentence_spans[i * m // n_items][0]) for i in range(1, n_items)]
    else:
        raw = [start + (end - start) * i // n_items for i in range(n_items)]
    times = [min(max(t, start), limit) for t in raw]
    times[0] = start
    i = 1
    while i < n_items:
        if times[i] > times[i - 1]:
            i += 1
            continue
        j = i
        while j < n_items and times[j] <= times[i - 1]:
            j += 1
        low = times[i - 1]
        high = times[j] if j < n_items else limit
        count = j - i
        steps = count + 1 if j < n_items else count  # 뒤에 기준 시각이 없으면 마지막 항목은 한도에 둔다
        for k in range(count):
            times[i + k] = low + (high - low) * (k + 1) // steps
        i = j
    return times


def _subtitle_lines(text: str, max_width: float) -> tuple[list[str], bool]:
    """자막 두 줄. 띄어쓰기에서만 줄을 바꾸고, 띠보다 넓은 낱말 하나만 글자 단위로 나눈다. 두 줄을 넘으면 말줄임과 True."""
    font = _font(SUBTITLE_SIZE)
    lines: list[str] = []
    for word in text.split():
        joined = f"{lines[-1]} {word}" if lines else word
        if font.getlength(joined) <= max_width:
            lines[-1:] = [joined]
        elif font.getlength(word) <= max_width:
            lines.append(word)
        else:
            lines[-1:] = wrap(joined, SUBTITLE_SIZE, max_width, len(joined))[0]  # 앞 줄의 빈자리부터 채운다
    if len(lines) <= 2:
        return lines, False
    return [lines[0], wrap(" ".join(lines[1:]), SUBTITLE_SIZE, max_width, 1)[0][0]], True


def overlay_subtitle(png: bytes, text: str) -> bytes:
    """그림 아래쪽 띠(높이 120px, 반투명 어두운 바탕)에 흰 글자 32px 자막을 얹는다. 두 줄까지, 넘치면 말줄임."""
    from PIL import Image, ImageDraw
    base = Image.open(io.BytesIO(png)).convert("RGBA")
    width, height = base.size
    band = Image.new("RGBA", base.size, (0, 0, 0, 0))
    draw = ImageDraw.Draw(band)
    top = height - BAND_HEIGHT
    draw.rectangle([0, top, width, height], fill=(0, 0, 0, BAND_ALPHA))
    lines, _ = _subtitle_lines(text, width - 2 * SUBTITLE_MARGIN)
    font = _font(SUBTITLE_SIZE)
    line_height = round(SUBTITLE_SIZE * 1.3)
    y = top + (BAND_HEIGHT - line_height * len(lines)) / 2 + line_height / 2
    for line in lines:
        draw.text((width / 2, y), line, font=font, fill=(255, 255, 255, 255), anchor="mm")
        y += line_height
    out = io.BytesIO()
    Image.alpha_composite(base, band).convert("RGB").save(out, "PNG", optimize=True)
    return out.getvalue()


def _above_band(png: bytes) -> bytes:
    """자막 띠가 내용을 가리지 않게 그림을 띠 위로 줄여 올린다(비율 유지, 가운데). 남는 양옆과 띠 자리는 가장자리 색으로 채운다."""
    from PIL import Image
    picture = Image.open(io.BytesIO(png)).convert("RGB")
    width, height = picture.size
    if height < 720:  # 처음부터 띠 자리를 뺀 판에 그린 그림: 줄이지 않고 아래만 가장자리 색으로 잇는다
        canvas = Image.new("RGB", (width, 720))
        canvas.paste(picture.crop((0, height - 4, width, height - 3)).resize((width, 720)), (0, 0))
        canvas.paste(picture.crop((0, 0, width, height - 2)), (0, 0))
        out = io.BytesIO()
        canvas.save(out, "PNG")
        return out.getvalue()
    tall = height - BAND_HEIGHT
    wide = round(width * tall / height)

    def side(x: int) -> tuple[int, ...]:
        column = sorted(picture.getpixel((x, y)) for y in range(0, height, 8))
        return column[len(column) // 2]

    # 변환 때 가장자리 한두 줄이 흐려지고 대체 그림은 왼쪽에 14px 강조 막대가 있어 조금 안쪽 색을 쓴다
    left, right = side(width // 50), side(width - 1 - width // 50)
    if left == right:
        split = width
    else:  # 표지의 오른쪽 그림처럼 좌우 색이 다르면 왼쪽 색이 끝나는 곳에서 띠 색도 바꾼다
        row = height - 1 - height // 50
        split = next((x for x in range(width // 50, width)
                      if max(abs(a - b) for a, b in zip(picture.getpixel((x, row)), left)) > 12), width)
    # 왼쪽 강조 막대는 그림과 함께 안쪽으로 밀리지 않게 떼어 화면 끝에 다시 놓는다
    accent = picture.getpixel((4, height // 2))
    bar = next((x for x in range(4, width // 50) if max(abs(a - b) for a, b in zip(picture.getpixel((x, height // 2)), accent)) > 12), 0) if accent != left else 0
    if bar:
        picture.paste(left, (0, 0, bar + 3, height))
    margin = (width - wide) // 2
    canvas = Image.new("RGB", (width, height), left)
    canvas.paste(right, (width - margin - 1, 0, width, height))
    if split < width:
        canvas.paste(right, (margin + split * tall // height, tall, width, height))
    canvas.paste(picture.crop((2, 0, width - 2, height)).resize((wide, tall), Image.LANCZOS), (margin, 0))
    if bar:
        canvas.paste(accent, (0, 0, bar, height))
    out = io.BytesIO()
    canvas.save(out, "PNG")
    return out.getvalue()


def build_frames(scenes: Sequence[dict], scene_spans: Sequence[Mapping[str, int]],
                 sentence_spans: Sequence[Sequence[tuple[int, int]]], cues_by_scene: Sequence[Sequence[Mapping[str, Any]]],
                 motion: Motion, illustrations: Mapping[int, bytes] | None = None) -> tuple[list[Frame], list[dict]]:
    """(구간 목록, 경고). 구간은 0부터 마지막 장면 끝까지 빈틈없이 이어진다.
    illustrations는 {장면 번호(0부터): PNG} 삽화 묶음이다. 장면 사양에 채워 슬라이드와 같은 방식으로 그린다."""
    steps = [_reveal_steps(scene, motion) for scene in scenes]
    band = motion.subtitles and any(str(cue.get("text") or "").strip() for cues in cues_by_scene for cue in cues)
    pictures, warnings = _draw_steps(scenes, steps, illustrations, band=band)
    if band:
        pictures = [[_above_band(png) for png in scene] for scene in pictures]  # 장면마다 크기가 달라지지 않게 전체에 같게 적용
    frames: list[Frame] = []
    for index, scene_steps in enumerate(steps):
        span = scene_spans[index]
        end_ms = int(span["end_ms"])
        starts = reveal_times(scene_steps, sentence_spans[index] if index < len(sentence_spans) else (), span)
        if len(pictures[index]) == 1:
            starts = starts[:1]
        cues = burn_cues(cues_by_scene[index]) if motion.subtitles and index < len(cues_by_scene) else []
        first_of_scene = True
        for step, (begin, picture) in enumerate(zip(starts, pictures[index])):
            finish = starts[step + 1] if step + 1 < len(starts) else end_ms
            if finish <= begin:
                continue  # 시각이 겹친 등장 단계는 다음 단계가 대신한다
            entry = (SCENE if motion.transitions else CUT) if first_of_scene else ITEM
            first_of_scene = False
            for part, (a, b, text) in enumerate(_subtitle_parts(begin, finish, cues)):
                transition = entry if part == 0 else CUT
                frames.append(Frame(overlay_subtitle(picture, text) if text else picture, a, b, transition))
    if frames:
        first = frames[0]
        frames[0] = Frame(first.png, first.start_ms, first.end_ms, CUT)
    return frames, warnings


def burn_cues(cues: Sequence[Mapping[str, Any]]) -> list[dict[str, Any]]:
    """그림에 얹을 자막 줄. 근거 표시([S1] 등)를 지우고, 띠 두 줄에 다 들어가지 않는 줄(문장 수가 맞지 않아 장면 전체에
    붙은 한 줄 등)은 두 줄 안에 드는 조각으로 나눠 그 줄 시간을 글 길이에 비례해 차례로 나눈다.
    저장하는 자막(scenes[].cues, WebVTT)은 그대로 둔다 — 재생기는 긴 줄도 다 보여 준다."""
    out: list[dict[str, Any]] = []
    for cue in cues:
        start, end = int(cue["start_ms"]), int(cue["end_ms"])
        text = strip_ref_labels(" ".join(str(cue.get("text") or "").split()))
        pieces = _subtitle_chunks(text) if text else []
        if len(pieces) <= 1:
            out.append({"start_ms": start, "end_ms": end, "text": text})
            continue
        total = sum(len(piece) for piece in pieces)
        done = 0
        for piece in pieces:
            a = start + (end - start) * done // total
            done += len(piece)
            out.append({"start_ms": a, "end_ms": start + (end - start) * done // total, "text": piece})
    return out


def _fits(text: str) -> bool:
    return not _subtitle_lines(text, SUBTITLE_WIDTH)[1]


def _subtitle_chunks(text: str) -> list[str]:
    """글을 띠 두 줄 안에 드는 조각들로. 문장을 앞에서부터 이어 붙이고, 한 문장이 두 줄을 넘으면 띄어쓰기에서 두 줄씩 자른다."""
    if _fits(text):
        return [text]
    chunks: list[str] = []
    current = ""
    for sentence in _SENTENCE_END.split(text):
        candidate = f"{current} {sentence}".strip()
        if _fits(candidate):
            current = candidate
            continue
        if current:
            chunks.append(current)
        if _fits(sentence):
            current = sentence
            continue
        current = ""
        for word in sentence.split(" "):  # 긴 문장은 띄어쓰기 단위로 두 줄씩(띄어쓰기 없는 아주 긴 낱말은 얹을 때 말줄임)
            candidate = f"{current} {word}".strip()
            if current and not _fits(candidate):
                chunks.append(current)
                candidate = word
            current = candidate
    if current:
        chunks.append(current)
    return chunks


def _reveal_steps(scene: Mapping[str, Any], motion: Motion) -> int:
    """장면의 등장 단계 수. 등장이 켜져 있고 REVEAL_VISUALS이며 항목이 2개 이상일 때만 항목 수, 아니면 1."""
    items = scene.get("items") or []
    if motion.reveal and str(scene.get("visual") or "") in REVEAL_VISUALS and len(items) >= 2:
        return len(items)
    return 1


def _draw_steps(scenes: Sequence[dict], steps: Sequence[int],
                illustrations: Mapping[int, bytes] | None = None, *, band: bool = False) -> tuple[list[list[bytes]], list[dict]]:
    """장면별 등장 단계 그림 목록. 변형 장을 RENDER_CHUNK장씩 덩이로 나눠 그린다(긴 덱 하나가 시간 한도에 걸리지 않게).
    실패하면 ① 등장 단계 없이 장면마다 한 장으로 다시 그리고(VIDEO_REVEAL_UNAVAILABLE) ② 그것도 실패하면 장면마다
    1단계 Pillow 그림 한 장(VIDEO_DESIGN_UNAVAILABLE). 대신할 때마다 원인을 로그에 남긴다."""
    canvases = _stages(scenes, illustrations or {}, band)
    pictures = _render_steps(scenes, steps, illustrations, canvases)
    if pictures is not None:
        return pictures, []
    if any(count > 1 for count in steps):
        single = _render_steps(scenes, [1] * len(scenes), illustrations, canvases)
        if single is not None:
            return single, [{"code": "VIDEO_REVEAL_UNAVAILABLE", "path": "scenes"}]
    return _fallback_pictures(scenes), [{"code": "VIDEO_DESIGN_UNAVAILABLE", "path": "scenes"}]


def _scene_spec(scene: Mapping[str, Any], illustration: bytes | None) -> dict[str, Any]:
    spec = {**{key: value for key, value in scene.items() if key not in _PLAN_ONLY}, "stage": True}
    return {**spec, "illustration": illustration} if illustration else spec


def _stages(scenes: Sequence[Mapping[str, Any]], illustrations: Mapping[int, bytes], band: bool) -> list[tuple[int, int] | None]:
    """장면마다 판 크기. 표지·장 구분은 어느 판에나 들어가므로 내용 장면이 가장 많이 쓰는 판을 따른다."""
    full = [str(scene.get("visual") or "") in ("cover", "section") for scene in scenes]
    sizes = [None if whole else _stage(scene, illustrations.get(index), band) for index, (scene, whole) in enumerate(zip(scenes, full))]
    content = [size for size, whole in zip(sizes, full) if not whole]
    common = max(content, key=content.count) if content else _stage({"visual": "cover"}, None, band)
    return [common if whole else size for size, whole in zip(sizes, full)]


def _stage(scene: Mapping[str, Any], illustration: bytes | None, band: bool) -> tuple[int, int] | None:
    """장면을 그릴 판 크기(EMU): 내용이 다 들어가는 가장 작은 판. 자막 띠가 있으면 그 자리를 뺀 비율이다.
    어느 판에도 다 들어가지 않으면 None(슬라이드 크기로 그린다)."""
    ratio = (720 - BAND_HEIGHT if band else 720) / 1280
    for inches in STAGE_WIDTHS:
        canvas = (round(inches * 914400), round(inches * 914400 * ratio))
        try:
            if not deck_pptx({"slides": [_scene_spec(scene, illustration)], "title": ""}, title_pt=deck_title([scene], canvas[0]), canvas=canvas)[1]:
                return canvas
        except Exception:  # noqa: BLE001 — 재지 못하면 슬라이드 크기로 그리고, 그것도 안 되면 _render_steps가 원인을 남긴다
            return None
    return None


def _render_steps(scenes: Sequence[dict], steps: Sequence[int], illustrations: Mapping[int, bytes] | None = None,
                  canvases: Sequence[tuple[int, int] | None] | None = None) -> list[list[bytes]] | None:
    """장면별 단계 그림(판 크기·덩이별 덱 → slide_pngs). 한 덩이라도 실패하면 None(원인은 로그)."""
    sizes = list(canvases or [None] * len(scenes))
    pictures: list[list[bytes]] = [[] for _ in scenes]
    for canvas in dict.fromkeys(sizes):
        chosen = [index for index, size in enumerate(sizes) if size == canvas]
        specs: list[tuple[int, dict]] = []
        for index in chosen:
            spec = _scene_spec(scenes[index], (illustrations or {}).get(index))
            specs.extend((index, {**spec, "reveal": n} if steps[index] > 1 else spec) for n in range(1, steps[index] + 1))
        # 덩이가 달라도 제목 크기는 같은 판을 쓰는 장면끼리 같다
        options: dict[str, Any] = {"title_pt": deck_title([scenes[index] for index in chosen], canvas[0]), "canvas": canvas} if canvas else {"title_pt": deck_title(scenes)}
        for offset in range(0, len(specs), RENDER_CHUNK):
            chunk = specs[offset:offset + RENDER_CHUNK]
            try:
                pptx, _overflow = deck_pptx({"slides": [spec for _index, spec in chunk], "title": ""}, **options)
                rendered = slide_pngs(pptx)
            except Exception:  # noqa: BLE001 — 그림을 못 만들면 부르는 쪽이 더 단순한 그림으로 대신한다
                logger.warning("장면 그림 실패(장 %d~%d / %d, 단계 %s)", offset + 1, offset + len(chunk), len(specs),
                               "있음" if any(c > 1 for c in steps) else "없음", exc_info=True)
                return None
            if not rendered or len(rendered) != len(chunk):
                logger.warning("장면 그림 결과가 맞지 않음(장 %d~%d / %d: 받은 그림 %s장)", offset + 1, offset + len(chunk), len(specs),
                               len(rendered) if rendered else 0)
                return None
            for (index, _spec), png in zip(chunk, rendered):
                pictures[index].append(png)
    return pictures


def _fallback_pictures(scenes: Sequence[dict]) -> list[list[bytes]]:
    from .studio_video import render_scene_png  # studio_video가 이 모듈을 불러오므로 여기서 늦게 불러온다
    return [[render_scene_png(scene, number, len(scenes))[0]] for number, scene in enumerate(scenes, start=1)]


def _subtitle_parts(begin: int, finish: int, cues: Sequence[Mapping[str, Any]]) -> list[tuple[int, int, str]]:
    """[begin, finish)를 자막 시작·끝 경계에서 나누고 각 조각 시작 시각에 걸린 자막을 붙인다(없으면 "")."""
    bounds = {begin, finish}
    for cue in cues:
        for edge in (int(cue["start_ms"]), int(cue["end_ms"])):
            if begin < edge < finish:
                bounds.add(edge)
    edges = sorted(bounds)
    parts = []
    for a, b in zip(edges, edges[1:]):
        text = next((str(cue.get("text") or "") for cue in cues if int(cue["start_ms"]) <= a < int(cue["end_ms"])), "")
        parts.append((a, b, " ".join(text.split())))
    return parts
