"""Studio 삽화 만들기: 장 고르기·그림 설명·동시 그리기·검사·실패 처리. 디자인 3단계.

- 이미지 클라이언트(작업 2)와 설정(작업 3)을 받아 쓰는 자기완결 모듈이다. 생성기(작업 6)가 이어 붙인다.
- 그림 하나가 실패해도 그 장만 missing으로 두고 나머지는 계속 그린다. 외부 전송 거부 등은 코드만 기록한다(비밀값 금지).
"""

from __future__ import annotations

import base64
import binascii
import io
import json
import logging
from concurrent.futures import FIRST_COMPLETED, ThreadPoolExecutor, wait
from dataclasses import dataclass, field
from typing import Any, Callable, Mapping, Sequence

from .studio_image_generation import ImageClient, ImageUnavailable
from .studio_image_settings import ImageSettings
from .studio_text_generation import StudioPrompt
from .studio_workspace import StudioError

_log = logging.getLogger(__name__)
MAX_PARALLEL = 4
INSPECT_MAX_SIDE = 768
PROVIDER_ERROR = "IMAGE_PROVIDER_ERROR"
DRAW_TIMEOUT_S = 120
PROMPT_MAX_CHARS = 400
# 그리는 요청마다 붙인다. 그림 설명은 글 모델이 쓰므로 금지 문구가 빠지거나 「도표」를 묘사할 수 있다.
NO_TEXT = ("Purely pictorial scene. Absolutely no text, letters, words, labels, captions, numbers, logos or watermarks anywhere; "
           "leave signs, screens, papers and packages blank.")
STYLE_TEXT = {
    "clean": "clean flat vector illustration, soft colors",
    "watercolor": "soft watercolor illustration",
    "whiteboard": "hand-drawn whiteboard marker sketch",
    "brand": "flat illustration using navy #1F3A5F and teal #2A9D8F palette",
}
INSPECT_QUESTION = (
    "Look at this image. Reply with JSON only: "
    '{"has_text": boolean, "has_numbers_or_logos": boolean}. '
    "has_text is true if any readable letters or words appear. "
    "has_numbers_or_logos is true if any digits, numbers, brand logos or watermarks appear."
)
_COVER_SECTION = {"cover", "section"}
BUNDLE_MAX_BYTES = 32 * 1024 * 1024  # studio_v2_postgres.MAX_ASSET_BYTES와 같다
BUNDLE_KIND, BUNDLE_CONTENT_TYPE = "json", "application/json"


def select_slides(slides: Sequence[Mapping[str, Any]], mode: str, picked: Sequence[int] | None) -> list[int]:
    """삽화를 넣을 장 번호(0부터). pick은 범위 밖 번호를 버리고 중복을 없앤다."""
    if mode == "all":
        return list(range(len(slides)))
    if mode == "pick":
        seen: list[int] = []
        for value in picked or ():
            if isinstance(value, int) and not isinstance(value, bool) and 0 <= value < len(slides) and value not in seen:
                seen.append(value)
        return seen
    return [i for i, slide in enumerate(slides) if slide.get("visual") in _COVER_SECTION]


def apply_cap(indexes: Sequence[int], choice: str, settings: ImageSettings,
              picked: Sequence[int] | None = None) -> list[int]:
    """상한을 넘을 때 구성 확인 화면의 선택을 따른다. proceed는 조직 최대까지만 허용한다."""
    valid = list(indexes)
    if choice == "first_n":
        return valid[:settings.max_images]
    if choice == "pick":
        allowed = set(valid)
        chosen: list[int] = []
        for value in picked or ():
            if value in allowed and value not in chosen:
                chosen.append(value)
        return chosen[:settings.org_max]
    return valid[:settings.org_max]


def prompt_request(slides: Sequence[Mapping[str, Any]], indexes: Sequence[int], *, style: str, custom: str) -> StudioPrompt:
    """장마다 영어 그림 설명(400자 이내)을 받는 LLM 요청. custom은 사용자 문구를 그대로 쓴다."""
    style_text = custom if style == "custom" and custom else STYLE_TEXT.get(style, STYLE_TEXT["clean"])
    lines = []
    for index in indexes:
        # 항목 이름을 함께 넘기면 모델이 항목마다 아이콘을 늘어놓은 도표를 묘사한다. 도표는 장이 이미 그리므로 주제만 넘긴다.
        lines.append(f"[{index}] {slides[index].get('headline') or ''}")
    system = (
        "You write prompts for an image generation model. For each slide, write one English prompt "
        f"(at most {PROMPT_MAX_CHARS} characters) describing a scene or object that symbolizes the slide's topic. "
        "그림 안에 글자·숫자·로고·실존 인물 금지: no text, no letters, no numbers, no logos, no real people. "
        "장의 주제를 상징하는 장면·사물 (a scene or object symbolizing the slide's topic). "
        "Never describe a diagram, chart, grid, infographic, flow, icon set, poster or user interface, and avoid things that usually "
        "carry writing (signs, books, screens, calendars, labels): the slide itself already shows the diagram and the words. "
        f"Style: {style_text}."
    )
    schema = {"type": "object", "additionalProperties": False, "required": ["illustrations"], "properties": {
        "illustrations": {"type": "array", "items": {"type": "object", "additionalProperties": False,
                                                     "required": ["index", "prompt"], "properties": {
            "index": {"type": "integer"}, "prompt": {"type": "string", "maxLength": PROMPT_MAX_CHARS}}}}}}
    return StudioPrompt(system=system, user="\n".join(lines), json_schema=schema, schema_name="studio_illustrations",
                        prompt_version="studio-illustrations-v2")


@dataclass(slots=True)
class DrawResult:
    images: dict[int, bytes] = field(default_factory=dict)
    missing: list[int] = field(default_factory=list)
    calls: int = 0
    uninspected: int = 0  # 검사를 켰는데 하지 못하고 남긴 그림 수(외부 전송 정책·호출 실패)
    last_error: str | None = None
    info: dict[str, str] = field(default_factory=dict)  # 그린 모델의 공급자·모델·연결 이름(비밀값 아님)


def _flagged(verdict: Mapping[str, Any] | None) -> bool:
    # 검사를 못 했거나 모양이 이상하면 통과로 본다.
    if not isinstance(verdict, Mapping):
        return False
    return verdict.get("has_text") is True or verdict.get("has_numbers_or_logos") is True


def inspect_copy(png: bytes) -> bytes:
    """검사 요청에만 보내는 작은 사본: 긴 변 768px 이하로 줄이고 PNG·JPEG 중 작은 쪽으로 싣는다. 읽을 수 없으면 그대로.
    조직 외부 전송 정책의 크기 상한(base64 1.33배)을 넘지 않게 하려는 것이다. 저장·표시하는 그림은 원본 그대로다."""
    try:
        from PIL import Image
        with Image.open(io.BytesIO(png)) as image:
            image.load()
            if max(image.size) <= INSPECT_MAX_SIDE:
                return png
            small = image.convert("RGB")
            small.thumbnail((INSPECT_MAX_SIDE, INSPECT_MAX_SIDE))
            best = None
            for fmt, opts in (("PNG", {"optimize": True}), ("JPEG", {"quality": 85})):
                out = io.BytesIO()
                small.save(out, format=fmt, **opts)
                if best is None or out.tell() < len(best):
                    best = out.getvalue()
            return best or png
    except Exception:  # noqa: BLE001 - 사본을 못 만들면 원본으로 검사한다
        return png


def _inspect_flagged(client: ImageClient, png: bytes) -> bool | None:
    """글자·숫자·로고가 있으면 True, 없으면 False, 검사하지 못했으면 None.
    하지 못한 그림은 통과로 본다(이미 값을 치른 그림을 버리지 않는다). 대신 장수를 세어 사용자에게 알린다."""
    try:
        verdict = client.inspect(inspect_copy(png), INSPECT_QUESTION)
    except Exception as exc:  # noqa: BLE001
        _log.warning("illustration inspect skipped: %s", type(exc).__name__)
        return None
    if not isinstance(verdict, Mapping):
        _log.warning("illustration inspect skipped: not allowed or no answer")
        return None
    return _flagged(verdict)


def _draw_one(client: ImageClient, index: int, prompt: str, inspect: bool) -> tuple[int, bytes | None, int, str | None, bool]:
    """(장 번호, 그림 또는 None, 호출 수, 실패 코드, 검사하지 못한 그림인지)."""
    calls = 0
    error: str | None = None
    try:
        for attempt in range(2):  # 검사에 걸리면 한 번만 다시 그린다
            calls += 1
            png = client.draw(f"{prompt} {NO_TEXT}", timeout_s=DRAW_TIMEOUT_S)
            if not inspect:
                return index, png, calls, None, False
            calls += 1
            flagged = _inspect_flagged(client, png)
            if not flagged:
                return index, png, calls, None, flagged is None
            error = "ILLUSTRATION_INSPECTION_FAILED"
    except ImageUnavailable as exc:
        error = exc.code
    except Exception as exc:  # noqa: BLE001 - 재시도 때 전체를 다시 사지 않도록 그 장만 그림 없음으로 둔다. 메시지는 남기지 않는다
        _log.warning("illustration draw failed: %s", type(exc).__name__)
        error = PROVIDER_ERROR
    return index, None, calls, error, False


def draw_all(client: ImageClient, items: list[tuple[int, str]], *, inspect: bool,
             progress: Callable[[int, int], None], cancel_check: Callable[[], None]) -> DrawResult:
    """동시 MAX_PARALLEL로 그린다. 취소는 cancel_check가 올리는 예외로 받아 새 작업을 더 넣지 않는다."""
    result = DrawResult()
    total = len(items)
    pending = list(items)
    running: dict[Any, int] = {}
    done_count = 0
    outcomes: dict[int, bytes | None] = {}
    pool = ThreadPoolExecutor(max_workers=MAX_PARALLEL)
    try:
        while pending or running:
            while pending and len(running) < MAX_PARALLEL:
                cancel_check()
                index, prompt = pending.pop(0)
                running[pool.submit(_draw_one, client, index, prompt, inspect)] = index
            finished, _ = wait(running, return_when=FIRST_COMPLETED)
            for future in finished:
                running.pop(future)
                index, png, calls, error, uninspected = future.result()
                result.calls += calls
                result.uninspected += uninspected
                outcomes[index] = png
                if png is None:
                    result.last_error = error
                done_count += 1
                progress(done_count, total)
                cancel_check()
    finally:
        pool.shutdown(wait=False, cancel_futures=True)
    for index, _ in items:  # 입력 순서로 정리한다
        png = outcomes.get(index)
        if png is None:
            result.missing.append(index)
        else:
            result.images[index] = png
    return result


def obtain_client(service: Any, context: Any, model: tuple[str, str] | None = None) -> tuple[Any, str | None]:
    """(클라이언트 또는 None, 실패 코드). model은 사용자가 고른 그림 모델(연결 id, 모델 id), None이면 Workspace 기본 모델.
    연결 없음·전송 거부는 예외 대신 코드로 돌려준다(그림 설명을 묻기 전에 그릴 수 있는지 먼저 본다)."""
    if service is None:
        return None, "IMAGE_MODEL_UNAVAILABLE"
    try:
        return (service.client(context) if model is None
                else service.client(context, connection_id=model[0], model_id=model[1])), None
    except ImageUnavailable as exc:
        return None, exc.code
    except Exception as exc:  # noqa: BLE001
        _log.warning("illustration client failed: %s", type(exc).__name__)
        return None, PROVIDER_ERROR


def draw_with_client(client: Any, code: str | None, items: list[tuple[int, str]], *, inspect: bool,
                     progress: Callable[[int, int], None], cancel_check: Callable[[], None]) -> DrawResult:
    """obtain_client 결과로 그린다. 클라이언트가 없으면 모든 장 missing(사유 code)."""
    if client is None:
        return DrawResult(missing=[index for index, _ in items], calls=0, last_error=code)
    result = draw_all(client, items, inspect=inspect, progress=progress, cancel_check=cancel_check)
    result.info = {key: str(value) for key, value in (getattr(client, "info", None) or {}).items()}
    return result


def draw_with_service(service: Any, context: Any, items: list[tuple[int, str]], *, inspect: bool,
                      progress: Callable[[int, int], None], cancel_check: Callable[[], None],
                      model: tuple[str, str] | None = None) -> DrawResult:
    """이미지 서비스에서 클라이언트를 얻어 그린다. 연결 없음·전송 거부는 모든 장 missing으로 돌려주고 예외를 내지 않는다."""
    client, code = obtain_client(service, context, model)
    return draw_with_client(client, code, items, inspect=inspect, progress=progress, cancel_check=cancel_check)


def apply_failure_policy(result: DrawResult, total: int, on_failure: str) -> list[dict[str, Any]]:
    """그리지 못한 장이 있으면 stop은 작업을 실패시키고(재시도 없음), skip은 경고만 남긴다."""
    if not result.missing:
        return []
    if on_failure == "stop":
        raise StudioError("ILLUSTRATION_FAILED", 502)
    return [{"code": "ILLUSTRATIONS_MISSING", "path": "", "count": len(result.missing),
             "reason": result.last_error or ""}]


def inspection_warnings(result: DrawResult) -> list[dict[str, Any]]:
    """「그림 검사 켬」인데 검사하지 못한 장수. 정책이 그림 전송을 막으면 글자가 든 그림이 걸러지지 않으므로 숨기지 않는다."""
    return [{"code": "ILLUSTRATIONS_UNINSPECTED", "path": "", "count": result.uninspected}] if result.uninspected else []


def missing_warning(warnings: Sequence[Mapping[str, Any]], count: int, reason: str) -> list[dict[str, Any]]:
    """ILLUSTRATIONS_MISSING에 count를 더한다. 이미 있으면 그 경고 하나의 수를 늘리고, 없으면 새로 붙인다(받은 목록은 그대로)."""
    out = [dict(warning) for warning in warnings]
    if count <= 0:
        return out
    for warning in out:
        if warning.get("code") == "ILLUSTRATIONS_MISSING":
            warning["count"] = int(warning.get("count") or 0) + count
            return out
    return [*out, {"code": "ILLUSTRATIONS_MISSING", "path": "", "count": count, "reason": reason}]


def _encoded(images: Mapping[int, bytes]) -> dict[str, str]:
    return {str(index): base64.b64encode(images[index]).decode("ascii") for index in sorted(images)}


def pack_illustrations(images: Mapping[int, bytes], meta: Mapping[str, Any]) -> bytes:
    """그림 묶음 자산(kind json): {"version":1,"images":{"<장 번호>": "<base64>"},"meta":meta}."""
    return json.dumps({"version": 1, "images": _encoded(images), "meta": dict(meta)}, ensure_ascii=False,
                      separators=(",", ":")).encode("utf-8")


def _load(blob: bytes | None) -> tuple[dict[int, bytes], dict[str, Any]]:
    """(그림 {묶음 때 장 번호: PNG}, meta). 모양이 다르거나 읽을 수 없으면 빈 묶음."""
    if not blob:
        return {}, {}
    try:
        data = json.loads(bytes(blob))
    except (ValueError, TypeError):
        return {}, {}
    if not isinstance(data, dict) or data.get("version") != 1 or not isinstance(data.get("images"), dict):
        return {}, {}
    images: dict[int, bytes] = {}
    for key, value in data["images"].items():
        if not (isinstance(key, str) and key.isdigit() and isinstance(value, str)):
            continue
        try:
            png = base64.b64decode(value, validate=True)
        except (binascii.Error, ValueError):
            continue
        if png:
            images[int(key)] = png
    meta = data.get("meta")
    return images, meta if isinstance(meta, dict) else {}


def unpack_illustrations(blob: bytes | None, slide_count: int) -> dict[int, bytes]:
    """그림 묶음을 {장 번호: PNG}로(묶을 때 번호 그대로). 장 수 범위 밖 번호는 버린다."""
    images, _ = _load(blob)
    return {index: png for index, png in images.items() if index < slide_count}


def bundle_meta(slides: Sequence[Mapping[str, Any]], **extra: Any) -> dict[str, Any]:
    """묶음 meta: 묶을 때 장 수와 장마다 헤드라인. 편집으로 장 구성이 바뀌면 헤드라인으로 그림을 옮긴다."""
    return {**extra, "slide_count": len(slides),
            "headlines": {str(index): str(slide.get("headline") or "") for index, slide in enumerate(slides)}}


def illustrations_for(blob: bytes | None, slides: Sequence[Mapping[str, Any]]) -> dict[int, bytes]:
    """그림 묶음을 지금 장 목록에 맞춘다(묶음 → 장 사양을 잇는 유일한 곳: 편집 미리보기·내보내기·슬라이드에서 만든 동영상).
    1) 헤드라인이 똑같은 장(아직 안 쓴 첫 장)에 먼저 놓는다. 2) 장 수가 묶을 때와 같으면 남은 그림은 같은 자리에 놓되,
    그 자리가 비었고 그 장 헤드라인이 묶을 때 어느 장의 것도 아닐 때만(제목만 고친 장). 짝이 없는 그림은 버린다.
    장 수·헤드라인 기록이 없는 묶음은 장 수가 같다고 확인될 때만 자리로 잇는다(그 밖은 버림)."""
    images, meta = _load(blob)
    if not images:
        return {}
    same_count = meta.get("slide_count") == len(slides)
    headlines = meta.get("headlines")
    if not isinstance(headlines, dict):
        return {index: png for index, png in images.items() if index < len(slides)} if same_count else {}
    current = [str(slide.get("headline") or "") for slide in slides]
    placed: dict[int, bytes] = {}
    left: list[int] = []
    for index in sorted(images):
        headline = headlines.get(str(index))
        target = next((t for t, text in enumerate(current) if isinstance(headline, str) and headline and text == headline
                       and t not in placed), None)
        if target is None:
            left.append(index)
        else:
            placed[target] = images[index]
    if same_count:
        original = {text for text in headlines.values() if isinstance(text, str)}
        for index in left:
            if index < len(slides) and index not in placed and current[index] not in original:
                placed[index] = images[index]
    return placed


def rekey_bundle(blob: bytes | None, slides: Sequence[Mapping[str, Any]]) -> tuple[dict[int, bytes], dict[str, Any] | None]:
    """편집 리비전용: 그림을 지금 장에 맞춘 뒤 지금 장 수·헤드라인으로 다시 묶는다(여러 번 편집해도 meta가 원본에 머물지 않게).
    (맞춘 그림, 새 묶음 자산 또는 None). 그림이 남지 않으면 None. 32 MiB 규칙은 bundle_asset 그대로."""
    _, old = _load(blob)
    images = illustrations_for(blob, slides)
    extra = {key: old[key] for key in ("provider", "model", "style") if key in old}
    kept, asset, _ = bundle_asset(images, bundle_meta(slides, **extra), [])
    return kept, asset


def bundle_asset(images: Mapping[int, bytes], meta: Mapping[str, Any], warnings: Sequence[Mapping[str, Any]]
                 ) -> tuple[dict[int, bytes], dict[str, Any] | None, list[dict[str, Any]]]:
    """(남긴 그림, 자산 또는 None, 경고). 자산 상한을 넘으면 뒤 장의 그림부터 빼고 뺀 수를 ILLUSTRATIONS_MISSING에 더한다.
    남긴 그림으로 PPTX·화면 그림을 그려야 내보내기(묶음에서 다시 그림)와 같다."""
    kept = dict(images)
    if not kept:
        return {}, None, [dict(warning) for warning in warnings]
    sizes = {index: len(text) + len(str(index)) + 6 for index, text in _encoded(kept).items()}
    overhead = len(pack_illustrations({}, meta))
    dropped = 0
    while kept and overhead + sum(sizes[str(index)] for index in kept) > BUNDLE_MAX_BYTES:
        kept.pop(max(kept))
        dropped += 1
    blob = pack_illustrations(kept, meta)
    while kept and len(blob) > BUNDLE_MAX_BYTES:  # 어림이 모자라면 실제 크기로 한 장씩 더 뺀다
        kept.pop(max(kept))
        dropped += 1
        blob = pack_illustrations(kept, meta)
    merged = missing_warning(warnings, dropped, "ILLUSTRATION_BUNDLE_TOO_LARGE")
    if not kept:
        return {}, None, merged
    return kept, {"kind": BUNDLE_KIND, "content_type": BUNDLE_CONTENT_TYPE, "content": blob}, merged
