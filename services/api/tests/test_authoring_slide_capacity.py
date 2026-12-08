"""WO-N12 후속3: 내장 틀 칸 크기로 정한 장표 글자 예산(`slide_capacity`)."""

from __future__ import annotations

import pytest
from pptx import Presentation

from daon2_user_api.authoring.pptx_layouts import draw
from daon2_user_api.authoring.slide_capacity import WIDE, headline_lines, item_limits, width_ratio
from daon2_user_api.authoring.slide_plan import SLIDE_TYPES

FOUR_THREE = (9_144_000, 6_858_000)
TEXT = "시스템 통합 운영 관리 방안을 수립하고 데이터 연계 품질을 확보하여 업무 처리 시간을 줄입니다 " * 8
HEADLINE = "데이터 연계 품질을 높여 업무 처리 시간을 줄입니다"
KINDS = ("agenda", "cards", "icon_rows", "steps", "timeline", "compare", "grid", "kpi", "text")


def _draw(kind: str, count: int, limits: dict[str, int], size: tuple[int, int], headline: str = HEADLINE) -> bool:
    prs = Presentation()
    prs.slide_width, prs.slide_height = size
    slide = prs.slides.add_slide(prs.slide_layouts[6])
    items = []
    for index in range(count):
        item = {}
        for key in ("title", "text"):
            if key in limits:
                item[key] = TEXT[index * 5:][:limits[key]]
        if SLIDE_TYPES[kind].get("value"):
            item["value"] = "12,345건"
        items.append(item)
    return draw(slide, {"visual": kind, "headline": headline, "items": items}, theme={}, dark=False, size=size)


@pytest.mark.parametrize("size", [FOUR_THREE, WIDE])
@pytest.mark.parametrize("kind", KINDS)
def test_text_at_the_limit_fits_the_builtin_layout(kind, size):
    """예산까지 쓴 글이 들어가거나, 한 글자로 줄여도 안 들어가는 경우(글자 수로 풀 수 없음)뿐이다."""
    low, high = SLIDE_TYPES[kind]["items"]
    for count in range(low, high + 1):
        for headline in (HEADLINE, "업무 시간을 줄입니다"):
            limits = item_limits(kind, count, size, headline_lines(headline, size))
            fits = _draw(kind, count, limits, size, headline)
            assert fits or not _draw(kind, count, {key: 1 for key in limits}, size, headline), (kind, count, size, limits)


def test_layout_overflow_text_cannot_fix_does_not_starve_the_budget(monkeypatch):
    """글을 바닥 비율로 줄여도 안 들어가면 헤드라인을 한 줄 낮춰 재고, 한 줄에서도 안 되면 ③ 예산 그대로.
    (실제 넘침 여부는 설치된 글꼴에 따라 달라 그리기 판정을 바꿔 끼워 확인한다.)"""
    import daon2_user_api.authoring.slide_capacity as capacity

    capacity._limits.cache_clear()
    try:
        # 두 줄 헤드라인이면 무엇이든 넘치고, 한 줄이면 60%까지 들어가는 배치
        monkeypatch.setattr(capacity, "_fits", lambda kind, count, limits, value, size, lines:
                            lines == 1 and limits["text"] <= 60 * 0.6 * 1.1 + 1)
        assert item_limits("icon_rows", 4, (1_000_000, 750_000), 2) == item_limits("icon_rows", 4, (1_000_000, 750_000), 1)
        assert 30 <= item_limits("icon_rows", 4, (1_000_000, 750_000), 1)["text"] <= 36
        # 어떤 줄 수로도 넘치는 배치(예: kpi 큰 값) → ③ 예산 그대로(내용만 잃지 않게)
        monkeypatch.setattr(capacity, "_fits", lambda *args: False)
        assert item_limits("kpi", 4, (1_000_001, 750_000), 3) == {"title": 20}
    finally:
        capacity._limits.cache_clear()


@pytest.mark.parametrize("size", [FOUR_THREE, WIDE])
@pytest.mark.parametrize("kind", KINDS)
def test_limits_never_exceed_the_type_budget(kind, size):
    spec = SLIDE_TYPES[kind]
    low, high = spec["items"]
    for count in range(low, high + 1):
        limits = item_limits(kind, count, size, 1)
        assert set(limits) == {key for key in ("title", "text") if spec.get(key)}
        assert all(1 <= limits[key] <= spec[key] for key in limits)


def test_type_budget_stays_when_it_already_fits():
    # 16:9 카드 2장은 ③ 예산(제목 20·설명 80자) 그대로 들어간다
    assert item_limits("cards", 2, WIDE, 1) == {"title": 20, "text": 80}


def test_four_by_three_is_tighter_where_the_columns_are_narrow():
    wide = item_limits("cards", 4, WIDE, 1)
    narrow = item_limits("cards", 4, FOUR_THREE, 1)
    assert narrow["text"] < wide["text"] <= 80
    # 항목이 많을수록 예산이 작다(같은 크기)
    assert item_limits("steps", 6, FOUR_THREE, 1)["text"] <= item_limits("steps", 3, FOUR_THREE, 1)["text"]


def test_a_taller_headline_leaves_less_room():
    assert item_limits("cards", 4, FOUR_THREE, 3)["text"] <= item_limits("cards", 4, FOUR_THREE, 1)["text"]


def test_unknown_or_out_of_range_input_is_safe():
    assert item_limits("table", 3, FOUR_THREE, 1) == {}  # 표·차트는 칸 상한을 따로 쓴다
    assert item_limits("cards", 9, FOUR_THREE, 1) == item_limits("cards", 4, FOUR_THREE, 1)  # 범위 밖 항목 수는 끝값
    assert item_limits("cards", 0, FOUR_THREE, 1) == item_limits("cards", 2, FOUR_THREE, 1)


def test_headline_lines_and_width_ratio():
    assert headline_lines("", FOUR_THREE) == 1
    assert headline_lines("가" * 40, FOUR_THREE) >= headline_lines("가" * 40, WIDE) >= 2
    assert headline_lines("가" * 400, FOUR_THREE) == 3  # 제목 칸은 세 줄까지
    assert width_ratio(FOUR_THREE) == 0.75 and width_ratio(WIDE) == 1.0 and width_ratio((14_000_000, 6_858_000)) == 1.0


# ---------------------------------------------------------------- 미리 계산(작업 서버 시작 때)

SMALL = (10_000_003, 6_858_000)  # 다른 시험과 캐시가 겹치지 않는 크기(16:9와 4:3 사이)


def test_warm_fills_the_cache_for_every_count_and_headline_line():
    import daon2_user_api.authoring.slide_capacity as capacity

    before = capacity._limits.cache_info().currsize
    done = capacity.warm(sizes=(SMALL,), kinds=("compare", "kpi"))
    # compare 1가지 항목 수 + kpi 4가지 항목 수, 헤드라인 1~3줄
    assert done == (1 + 4) * capacity.TITLE_LINES_MAX
    assert capacity._limits.cache_info().currsize >= before + 1
    hits = capacity._limits.cache_info().hits
    item_limits("kpi", 3, SMALL, 2)
    assert capacity._limits.cache_info().hits == hits + 1  # 미리 계산한 값을 그대로 쓴다


def test_warm_stops_when_asked_and_survives_errors(monkeypatch):
    import threading

    import daon2_user_api.authoring.slide_capacity as capacity

    stop = threading.Event()
    stop.set()
    assert capacity.warm(sizes=(SMALL,), kinds=("cards",), stop=stop) == 0
    calls = []

    def boom(kind, count, size, lines):
        calls.append(kind)
        raise RuntimeError("draw failed")

    monkeypatch.setattr(capacity, "item_limits", boom)
    assert capacity.warm(sizes=(SMALL,), kinds=("compare",)) == 0  # 실패한 조합은 건너뛴다(생성 때 다시 잰다)
    assert len(calls) == capacity.TITLE_LINES_MAX


def test_start_warm_runs_in_a_daemon_thread(monkeypatch):
    import daon2_user_api.authoring.slide_capacity as capacity

    seen = []
    monkeypatch.setattr(capacity, "warm", lambda sizes=capacity.COMMON_SIZES, kinds=None, stop=None: seen.append(sizes) or 0)
    thread = capacity.start_warm()
    thread.join(5)
    assert thread.daemon and not thread.is_alive() and seen == [capacity.COMMON_SIZES]
    assert capacity.COMMON_SIZES == (WIDE, FOUR_THREE)


def test_warm_measures_common_combinations_first(monkeypatch):
    import daon2_user_api.authoring.slide_capacity as capacity

    calls = []
    monkeypatch.setattr(capacity, "item_limits", lambda kind, count, size, lines: calls.append((lines, size)) or {})
    capacity.warm(sizes=(WIDE, FOUR_THREE), kinds=("cards",))
    # 한 줄 헤드라인을 두 크기 모두 먼저, 그다음 두 줄, 세 줄
    assert [lines for lines, _ in calls] == sorted(lines for lines, _ in calls)
    assert calls[:6] == [(1, WIDE)] * 3 + [(1, FOUR_THREE)] * 3


def test_warm_gives_up_after_repeated_failures(monkeypatch):
    import daon2_user_api.authoring.slide_capacity as capacity

    calls = []

    def boom(kind, count, size, lines):
        calls.append(kind)
        raise RuntimeError("font broken")

    monkeypatch.setattr(capacity, "item_limits", boom)
    assert capacity.warm(sizes=(SMALL,), kinds=("kpi",)) == 0
    assert len(calls) == capacity.WARM_FAILURES_MAX  # 같은 원인으로 계속 실패하면 멈춘다(로그가 쏟아지지 않게)


def test_start_warm_survives_an_exception_and_passes_the_stop_signal(monkeypatch):
    import threading

    import daon2_user_api.authoring.slide_capacity as capacity

    seen = []

    def broken(sizes=capacity.COMMON_SIZES, kinds=None, stop=None):
        seen.append(stop)
        raise ImportError("boom")

    monkeypatch.setattr(capacity, "warm", broken)
    stop = threading.Event()
    thread = capacity.start_warm(stop)
    thread.join(5)
    assert not thread.is_alive() and seen == [stop]


def test_search_steps_are_coarse_and_never_above_the_type_budget():
    import daon2_user_api.authoring.slide_capacity as capacity

    assert capacity.SEARCH_STEP == 5
    for size in (WIDE, FOUR_THREE):
        limits = item_limits("steps", 6, size, 2)
        assert limits["text"] <= 50 and limits["title"] <= 16
