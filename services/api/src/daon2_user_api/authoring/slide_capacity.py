"""내장 틀 칸 크기로 정한 장표 글자 예산(WO-N12 후속3).

③ `SLIDE_TYPES`의 제목·설명 글자 예산은 16:9 한 가지 기준이라, 4:3 틀(칸이 좁음)과 항목이 많은 장표(칸이 작음)에서는
예산 안의 글도 내장 틀(`pptx_layouts.draw`)에서 넘쳤다. 여기서는 유형·항목 수·슬라이드 크기·헤드라인 줄 수마다 내장 틀에
예시 글을 실제로 그려 보고, 본문 18pt에서 들어가는 가장 큰 비율로 제목·설명 예산을 함께 줄인다(③ 예산보다 늘리지 않음).

- 틀 있는 덱은 제목이 틀 제목 자리에 들어가 본문 영역이 조금 다를 수 있다(덱 단위 제목 기준으로 잰다).
- 값(kpi value)·항목 수·헤드라인 길이는 그대로 둔다. 표 칸은 폭 비율(`width_ratio`)로 줄인다.
"""

from __future__ import annotations

import math
from functools import lru_cache

from pptx import Presentation

from .pptx_layouts import MARGIN, _INSET_LR, deck_title_pt, draw
from .text_fit import measure_height

WIDE = (12_192_000, 6_858_000)  # 16:9(EMU). 틀 없는 덱(고정 테마)의 크기
FLOOR_PERCENT = 20  # 이 비율까지 줄여 본다
HEADROOM_PERCENT = 10  # 예산보다 이만큼 긴 예시 글이 들어가야 그 예산을 쓴다(실제 글의 줄바꿈 위치는 예시 글과 다르다)
PHASES = (0, 7, 13)  # 예시 글을 이만큼 밀어 세 번 그려 모두 들어가야 들어간 것으로 본다
TITLE_LINES_MAX = 3  # 덱 단위 제목 칸은 세 줄까지(`pptx_layouts._TITLE_LINES`)
_KOREAN_LINE = 1.32
_EMU_PT = 12700
_TITLE_FONT = "Calibri Light"  # 기본 테마 제목 글꼴(예시 덱)
_TEXT = "시스템 통합 운영 관리 방안을 수립하고 데이터 연계 품질을 확보하여 업무 처리 시간을 줄입니다 "
_TITLE = "통합 운영 관리 데이터 연계 품질 확보 방안 "
_HEADLINE = "데이터 연계 품질을 높여 업무 처리 시간을 줄이고 운영 비용을 낮춥니다 "
_VALUE = "12,345건"


def width_ratio(size: tuple[int, int]) -> float:
    """폭 / 16:9 폭(1을 넘지 않음). 표 칸 글자 상한에 쓴다."""
    return min(1.0, int(size[0]) / WIDE[0]) if int(size[0]) > 0 else 1.0


def headline_lines(headline: str, size: tuple[int, int]) -> int:
    """덱 단위 제목 크기로 헤드라인이 몇 줄이 되는가(1~3)."""
    pt = deck_title_pt(int(size[0]))
    inner = max(int(size[0]) - 2 * MARGIN - 2 * _INSET_LR, 1)
    height = measure_height(headline or " ", font_name=_TITLE_FONT, size_pt=pt, width_emu=inner)
    return min(max(1, round(height / (pt * _KOREAN_LINE * _EMU_PT))), TITLE_LINES_MAX)


@lru_cache(maxsize=8)
def _sample_headline(lines: int, width: int, height: int) -> str:
    """덱 단위 제목으로 lines줄이 되는 가장 짧은 예시 헤드라인."""
    text = _HEADLINE * 4
    for length in range(1, len(text) + 1):
        if headline_lines(text[:length].strip(), (width, height)) >= lines:
            return text[:length].strip()
    return text.strip()


def _piece(source: str, length: int, index: int, phase: int) -> str:
    text = (source * (length // len(source) + 3))[index * 3 + phase:]
    return text[:length]


def _fits(kind: str, count: int, limits: dict[str, int], value: bool, size: tuple[int, int], lines: int) -> bool:
    return all(_fits_once(kind, count, limits, value, size, lines, phase) for phase in PHASES)


def _fits_once(kind: str, count: int, limits: dict[str, int], value: bool, size: tuple[int, int], lines: int,
               phase: int) -> bool:
    prs = Presentation()
    prs.slide_width, prs.slide_height = size
    slide = prs.slides.add_slide(prs.slide_layouts[6])
    items = []
    for index in range(count):
        item = {"title": _piece(_TITLE, limits["title"], index, phase) if "title" in limits else "",
                "text": _piece(_TEXT, limits["text"], index, phase) if "text" in limits else ""}
        if value:
            item["value"] = _VALUE
        items.append(item)
    spec = {"visual": kind, "headline": _sample_headline(lines, *size), "items": items}
    return draw(slide, spec, theme={}, dark=False, size=size)


@lru_cache(maxsize=512)
def _limits(kind: str, count: int, width: int, height: int, lines: int) -> tuple[tuple[str, int], ...]:
    from .slide_plan import SLIDE_TYPES  # slide_plan이 이 모듈을 쓴다(순환 import 피함)

    spec = SLIDE_TYPES[kind]
    base = {key: spec[key] for key in ("title", "text") if spec.get(key)}

    def scaled(percent: int) -> dict[str, int]:
        return {key: max(1, math.floor(limit * percent / 100)) for key, limit in base.items()}

    def ok(percent: int) -> bool:  # 여유분만큼 긴 글도 들어가야 들어간 것으로 본다
        return _fits(kind, count, scaled(math.ceil(percent * (100 + HEADROOM_PERCENT) / 100)), bool(spec.get("value")),
                     (width, height), lines)

    if ok(100):
        return tuple(base.items())
    if not ok(FLOOR_PERCENT):
        # 글을 줄여도 안 들어가면 원인은 글자 수가 아니다(헤드라인 줄 수, kpi 값, 항목 줄 수). 헤드라인을 한 줄 낮춰
        # 다시 재고, 한 줄에서도 안 되면 ③ 예산 그대로 둔다(글을 깎아도 넘침은 그대로라 내용만 잃는다).
        return _limits(kind, count, width, height, lines - 1) if lines > 1 else tuple(base.items())
    low, high, best = FLOOR_PERCENT + 1, 99, FLOOR_PERCENT  # 들어가는 가장 큰 비율
    while low <= high:
        middle = (low + high) // 2
        if ok(middle):
            best, low = middle, middle + 1
        else:
            high = middle - 1
    return tuple(scaled(best).items())


def item_limits(kind: str, count: int, size: tuple[int, int], lines: int = 1) -> dict[str, int]:
    """유형·항목 수·슬라이드 크기·헤드라인 줄 수에 맞춘 항목 제목·설명 글자 상한. 항목 수는 유형 범위로 맞추고,
    제목·설명이 없는 유형(표·차트·요구사항 등)은 빈 dict."""
    from .slide_plan import SLIDE_TYPES

    spec = SLIDE_TYPES.get(kind) or {}
    if not spec.get("items") or not any(spec.get(key) for key in ("title", "text")):
        return {}
    low, high = spec["items"]
    count = min(max(int(count), max(low, 1)), high)
    lines = min(max(int(lines), 1), TITLE_LINES_MAX)
    return dict(_limits(kind, count, int(size[0]), int(size[1]), lines))
