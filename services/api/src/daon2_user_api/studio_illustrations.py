"""Studio 삽화 만들기: 장 고르기·그림 설명·동시 그리기·검사·실패 처리. 디자인 3단계.

- 이미지 클라이언트(작업 2)와 설정(작업 3)을 받아 쓰는 자기완결 모듈이다. 생성기(작업 6)가 이어 붙인다.
- 그림 하나가 실패해도 그 장만 missing으로 두고 나머지는 계속 그린다. 외부 전송 거부 등은 코드만 기록한다(비밀값 금지).
"""

from __future__ import annotations

from concurrent.futures import FIRST_COMPLETED, ThreadPoolExecutor, wait
from dataclasses import dataclass, field
from typing import Any, Callable, Mapping, Sequence

from .studio_image_generation import ImageClient, ImageUnavailable
from .studio_image_settings import ImageSettings
from .studio_text_generation import StudioPrompt
from .studio_workspace import StudioError

MAX_PARALLEL = 4
DRAW_TIMEOUT_S = 120
PROMPT_MAX_CHARS = 400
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
        slide = slides[index]
        items = "; ".join(str(item.get("title") or "") for item in (slide.get("items") or ()) if isinstance(item, Mapping))
        lines.append(f"[{index}] {slide.get('headline') or ''}" + (f" ({items})" if items else ""))
    system = (
        "You write prompts for an image generation model. For each slide, write one English prompt "
        f"(at most {PROMPT_MAX_CHARS} characters) describing a scene or object that symbolizes the slide's topic. "
        "그림 안에 글자·숫자·로고·실존 인물 금지: no text, no letters, no numbers, no logos, no real people. "
        "장의 주제를 상징하는 장면·사물 (a scene or object symbolizing the slide's topic). "
        f"Style: {style_text}."
    )
    schema = {"type": "object", "additionalProperties": False, "required": ["illustrations"], "properties": {
        "illustrations": {"type": "array", "items": {"type": "object", "additionalProperties": False,
                                                     "required": ["index", "prompt"], "properties": {
            "index": {"type": "integer"}, "prompt": {"type": "string", "maxLength": PROMPT_MAX_CHARS}}}}}}
    return StudioPrompt(system=system, user="\n".join(lines), json_schema=schema, schema_name="studio_illustrations",
                        prompt_version="studio-illustrations-v1")


@dataclass(slots=True)
class DrawResult:
    images: dict[int, bytes] = field(default_factory=dict)
    missing: list[int] = field(default_factory=list)
    calls: int = 0
    last_error: str | None = None


def _flagged(verdict: Mapping[str, Any] | None) -> bool:
    # 검사를 못 했거나 모양이 이상하면 통과로 본다.
    if not isinstance(verdict, Mapping):
        return False
    return verdict.get("has_text") is True or verdict.get("has_numbers_or_logos") is True


def _draw_one(client: ImageClient, index: int, prompt: str, inspect: bool) -> tuple[int, bytes | None, int, str | None]:
    calls = 0
    error: str | None = None
    try:
        for attempt in range(2):  # 검사에 걸리면 한 번만 다시 그린다
            calls += 1
            png = client.draw(prompt, timeout_s=DRAW_TIMEOUT_S)
            if not inspect:
                return index, png, calls, None
            calls += 1
            if not _flagged(client.inspect(png, INSPECT_QUESTION)):
                return index, png, calls, None
            error = "ILLUSTRATION_INSPECTION_FAILED"
    except ImageUnavailable as exc:
        error = exc.code
    return index, None, calls, error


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
                index, png, calls, error = future.result()
                result.calls += calls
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


def draw_with_service(service: Any, context: Any, items: list[tuple[int, str]], *, inspect: bool,
                      progress: Callable[[int, int], None], cancel_check: Callable[[], None]) -> DrawResult:
    """이미지 서비스에서 클라이언트를 얻어 그린다. 연결 없음·전송 거부는 모든 장 missing으로 돌려주고 예외를 내지 않는다."""
    code: str | None = None
    client = None
    if service is None:
        code = "IMAGE_MODEL_UNAVAILABLE"
    else:
        try:
            client = service.client(context)
        except ImageUnavailable as exc:
            code = exc.code
    if client is None:
        return DrawResult(missing=[index for index, _ in items], calls=0, last_error=code)
    return draw_all(client, items, inspect=inspect, progress=progress, cancel_check=cancel_check)


def apply_failure_policy(result: DrawResult, total: int, on_failure: str) -> list[dict[str, Any]]:
    """그리지 못한 장이 있으면 stop은 작업을 실패시키고(재시도 없음), skip은 경고만 남긴다."""
    if not result.missing:
        return []
    if on_failure == "stop":
        raise StudioError("ILLUSTRATION_FAILED", 502)
    return [{"code": "ILLUSTRATIONS_MISSING", "path": "", "count": len(result.missing),
             "reason": result.last_error or ""}]
