"""동영상 장면 그림 구간(2단계 디자인): 장면·내레이션 시간 → 정지 그림 구간(Frame) 목록.

장면마다 슬라이드 디자인 엔진으로 그린 그림을 쓰고, 항목이 있는 유형은 내레이션 문장에 맞춰 항목이 차례로
나타나는 「등장 단계 변형 장」을 함께 그린다. 모든 변형 장은 덱 하나에 넣어 `slide_pngs` 한 번으로 만든다.
자막을 켜면 구간을 자막 경계에서 더 나누고 그림 아래 띠에 그 시각의 자막을 얹는다.
그림 도구가 없으면 장면마다 1단계 Pillow 그림 한 장으로 대신하고 경고를 남긴다. ffmpeg는 여기서 쓰지 않는다.
"""
from __future__ import annotations

import io
from dataclasses import dataclass
from typing import Any, Mapping, Sequence

from .authoring.pptx_layouts import REVEAL_VISUALS
from .studio_infographic import _font, wrap
from .studio_slide_render import deck_pptx, slide_pngs

SCENE, ITEM, CUT = "scene", "item", "cut"
REVEAL_TAIL_MS = 500  # 마지막 항목은 장면 끝 500ms 전까지는 나타난다
BAND_HEIGHT, BAND_ALPHA, SUBTITLE_SIZE, SUBTITLE_MARGIN = 120, 170, 32, 60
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


def overlay_subtitle(png: bytes, text: str) -> bytes:
    """그림 아래쪽 띠(높이 120px, 반투명 어두운 바탕)에 흰 글자 32px 자막을 얹는다. 두 줄까지, 넘치면 말줄임."""
    from PIL import Image, ImageDraw
    base = Image.open(io.BytesIO(png)).convert("RGBA")
    width, height = base.size
    band = Image.new("RGBA", base.size, (0, 0, 0, 0))
    draw = ImageDraw.Draw(band)
    top = height - BAND_HEIGHT
    draw.rectangle([0, top, width, height], fill=(0, 0, 0, BAND_ALPHA))
    lines, _ = wrap(text, SUBTITLE_SIZE, width - 2 * SUBTITLE_MARGIN, 2)
    font = _font(SUBTITLE_SIZE)
    line_height = round(SUBTITLE_SIZE * 1.3)
    y = top + (BAND_HEIGHT - line_height * len(lines)) / 2 + line_height / 2
    for line in lines:
        draw.text((width / 2, y), line, font=font, fill=(255, 255, 255, 255), anchor="mm")
        y += line_height
    out = io.BytesIO()
    Image.alpha_composite(base, band).convert("RGB").save(out, "PNG", optimize=True)
    return out.getvalue()


def build_frames(scenes: Sequence[dict], scene_spans: Sequence[Mapping[str, int]],
                 sentence_spans: Sequence[Sequence[tuple[int, int]]], cues_by_scene: Sequence[Sequence[Mapping[str, Any]]],
                 motion: Motion) -> tuple[list[Frame], list[dict]]:
    """(구간 목록, 경고). 구간은 0부터 마지막 장면 끝까지 빈틈없이 이어진다."""
    steps = [_reveal_steps(scene, motion) for scene in scenes]
    pictures, warnings = _draw_steps(scenes, steps)
    frames: list[Frame] = []
    for index, scene_steps in enumerate(steps):
        span = scene_spans[index]
        end_ms = int(span["end_ms"])
        starts = reveal_times(scene_steps, sentence_spans[index] if index < len(sentence_spans) else (), span)
        if len(pictures[index]) == 1:
            starts = starts[:1]
        cues = cues_by_scene[index] if motion.subtitles and index < len(cues_by_scene) else ()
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


def _reveal_steps(scene: Mapping[str, Any], motion: Motion) -> int:
    """장면의 등장 단계 수. 등장이 켜져 있고 REVEAL_VISUALS이며 항목이 2개 이상일 때만 항목 수, 아니면 1."""
    items = scene.get("items") or []
    if motion.reveal and str(scene.get("visual") or "") in REVEAL_VISUALS and len(items) >= 2:
        return len(items)
    return 1


def _draw_steps(scenes: Sequence[dict], steps: Sequence[int]) -> tuple[list[list[bytes]], list[dict]]:
    """장면별 등장 단계 그림 목록. 덱 하나 → slide_pngs 한 번. 실패하면 장면마다 1단계 그림 한 장."""
    specs: list[dict] = []
    for scene, count in zip(scenes, steps):
        spec = {key: value for key, value in scene.items() if key not in _PLAN_ONLY}
        specs.extend([{**spec, "reveal": n} for n in range(1, count + 1)] if count > 1 else [spec])
    pngs: list[bytes] | None
    try:
        pptx, _overflow = deck_pptx({"slides": specs, "title": ""})
        pngs = slide_pngs(pptx)
    except Exception:  # noqa: BLE001 — 디자인 그림을 못 만들면 1단계 그림으로 대신한다
        pngs = None
    if not pngs or len(pngs) != len(specs):
        return _fallback_pictures(scenes), [{"code": "VIDEO_DESIGN_UNAVAILABLE", "path": "scenes"}]
    pictures: list[list[bytes]] = []
    position = 0
    for count in steps:
        pictures.append(list(pngs[position:position + count]))
        position += count
    return pictures, []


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
