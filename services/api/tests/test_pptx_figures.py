"""kpi 숫자 그림(막대·배수·도넛): 값 읽기, 그림 종류 판정, 배수·차이 이름표, 세 쪽 크기(16:9·4:3·A4 세로)에서
여백 안·겹침 없음, 쓴 높이(_dry_run)와 실제 그린 높이의 일치, 가로 넘침 보고, 항목 등장, 기존 kpi 카드 불변."""
from __future__ import annotations

import json
from pathlib import Path

import pytest
from pptx import Presentation
from pptx.util import Emu

from daon2_user_api.authoring import pptx_layouts
from daon2_user_api.authoring.pptx_checks import check_deck
from daon2_user_api.authoring.pptx_render import render_deck
from daon2_user_api.authoring.pptx_figures import draw_figure, figure_kind, parse_value, ratio_label
from daon2_user_api.authoring.pptx_layouts import DEFAULT_THEME, MARGIN, draw

WIDE = (12192000, 6858000)
NARROW = (9144000, 6858000)
A4 = (7560259, 10692079)
SIZES = [WIDE, NARROW, A4]
SIZE_IDS = ["16:9", "4:3", "A4"]
_P = "http://schemas.openxmlformats.org/presentationml/2006/main"
_A = "http://schemas.openxmlformats.org/drawingml/2006/main"
SAMPLE = json.loads((Path(__file__).parent / "fixtures" / "slides_basic_visuals_sample.json").read_text(encoding="utf-8"))


def _item(title: str, value: str, text: str = "") -> dict:
    return {"title": title, "text": text, "value": value}


def _kpi(items: list[dict], headline: str = "숫자로 본 변화") -> dict:
    return {"visual": "kpi", "headline": headline, "items": items, "table": None, "chart": None}


CASES = {
    "bars": _kpi([_item("도입 전", "7일"), _item("1년 후", "3일"), _item("2년 후", "1일")]),
    "donut": _kpi([_item("참여자 만족도", "72%")]),
    "mix": _kpi([_item("2024년 참여 가구", "120가구"), _item("2026년 참여 가구", "340가구"),
                 _item("참여자 만족도", "87%")]),
    "donut_cards": _kpi([_item("처리 시간 단축", "35%"), _item("연간 절감", "12억"), _item("만족도", "4.8")]),
}


def _render(spec: dict, size: tuple[int, int] = WIDE, *, reveal: int | None = None):  # type: ignore[no-untyped-def]
    prs = Presentation()
    prs.slide_width, prs.slide_height = Emu(size[0]), Emu(size[1])
    slide = prs.slides.add_slide(prs.slide_layouts[6])
    kwargs = {} if reveal is None else {"reveal": reveal}
    fits = draw(slide, spec, theme=dict(DEFAULT_THEME), dark=False, size=size, **kwargs)
    return slide, fits


def _all_text(slide) -> str:  # type: ignore[no-untyped-def]
    return " ".join(s.text_frame.text for s in slide.shapes if s.has_text_frame)


def _prst(shape) -> str | None:  # type: ignore[no-untyped-def]
    geom = shape._element.find(f".//{{{_A}}}prstGeom")
    return geom.get("prst") if geom is not None else None


def _has_chart_or_donut(slide) -> bool:  # type: ignore[no-untyped-def]
    return any(getattr(s, "has_chart", False) or _prst(s) in ("donut", "blockArc") for s in slide.shapes)


def _is_textbox(shape) -> bool:  # type: ignore[no-untyped-def]
    return shape._element.find(f"{{{_P}}}nvSpPr/{{{_P}}}cNvSpPr[@txBox='1']") is not None


def _rect(shape) -> tuple[int, int, int, int]:  # type: ignore[no-untyped-def]
    return shape.left, shape.top, shape.left + shape.width, shape.top + shape.height


def _overlaps(a, b) -> bool:  # type: ignore[no-untyped-def]
    ax1, ay1, ax2, ay2 = _rect(a)
    bx1, by1, bx2, by2 = _rect(b)
    return min(ax2, bx2) > max(ax1, bx1) and min(ay2, by2) > max(ay1, by1)


# ---------------------------------------------------------------- 값 읽기·판정·이름표

def test_parse_value() -> None:
    assert parse_value("120가구") == (120.0, "가구") and parse_value("87%") == (87.0, "%")
    assert parse_value("1,200명") == (1200.0, "명") and parse_value("많음") is None
    assert parse_value("4.8") == (4.8, "") and parse_value("3억원") == (3.0, "억원")
    assert parse_value("") is None and parse_value("120~150가구") is None and parse_value("약 120가구") is None


def test_figure_kind() -> None:
    bars = [{"title": "2024년 참여 가구", "value": "120가구"}, {"title": "2026년 참여 가구", "value": "340가구"}]
    assert figure_kind(bars) == "bars"
    assert figure_kind([{"title": "만족도", "value": "87%"}]) == "donut"
    assert figure_kind([{"title": "참여", "value": "120가구"}, {"title": "예산", "value": "3억원"}]) is None


def test_figure_kind_rules() -> None:
    # 시점 항목 2개 + % 1개 → 막대(남은 %는 막대 옆 도넛)
    assert figure_kind(CASES["mix"]["items"]) == "bars"
    # 시점 낱말이 있어도 단위가 다르면 막대가 아니다
    assert figure_kind([_item("2024년", "120가구"), _item("2026년", "340명")]) is None
    # % 둘 이상(시점 없음)은 도넛이 아니다. 100 넘는 %도 아니다.
    assert figure_kind([_item("가", "30%"), _item("나", "40%")]) is None
    assert figure_kind([_item("성장률", "140%")]) is None
    # 숫자를 못 읽으면 그림이 아니다(빈 막대 금지)
    assert figure_kind([_item("2024년", "많음"), _item("2026년", "더 많음")]) is None
    assert figure_kind([_item("2024년", "0가구"), _item("2026년", "0가구")]) is None
    assert figure_kind([]) is None


def test_ratio_label() -> None:
    assert ratio_label((120, "가구"), (340, "가구")) == "×2.8"
    assert ratio_label((75, "%"), (87, "%")) == "+12%p"
    assert ratio_label((10, "가구"), (5, "가구")) == "×0.5"
    assert ratio_label((87, "%"), (75, "%")) == "-12%p"


def test_ratio_label_none_for_unit_mismatch_or_zero() -> None:
    assert ratio_label((120, "가구"), (340, "명")) is None
    assert ratio_label((0, "가구"), (340, "가구")) is None


# ---------------------------------------------------------------- 그리기

def test_kpi_sample_slide_draws_bars_and_donut() -> None:
    slide, fits = _render(SAMPLE["slides"][0])
    assert fits and "×2.8" in _all_text(slide) and _has_chart_or_donut(slide)
    text = _all_text(slide)
    assert all(word in text for word in ("120가구", "340가구", "87%", "2024년", "2026년"))


@pytest.mark.parametrize("size", SIZES, ids=SIZE_IDS)
@pytest.mark.parametrize("case", list(CASES))
def test_figure_inside_margins_without_overlap(case: str, size) -> None:  # type: ignore[no-untyped-def]
    slide, fits = _render(CASES[case], size)
    assert fits
    for shape in slide.shapes:
        assert shape.left >= MARGIN and shape.top >= MARGIN, (case, shape.name)
        assert shape.left + shape.width <= size[0] - MARGIN, (case, shape.name)
        assert shape.top + shape.height <= size[1] - MARGIN, (case, shape.name)
    boxes = [s for s in slide.shapes if _is_textbox(s)]
    for i, a in enumerate(boxes):
        for b in boxes[i + 1:]:
            assert not _overlaps(a, b), (case, a.text_frame.text, b.text_frame.text)


@pytest.mark.parametrize("size", SIZES, ids=SIZE_IDS)
def test_bars_heights_follow_values_and_show_ratio(size) -> None:  # type: ignore[no-untyped-def]
    slide, fits = _render(CASES["bars"], size)
    bars = sorted((s for s in slide.shapes if _prst(s) == "rect" and not _is_textbox(s)), key=lambda s: s.left)
    assert fits and len(bars) == 3
    assert bars[0].height > bars[1].height > bars[2].height
    assert abs(bars[0].height / bars[2].height - 7) < 0.1
    assert len({s.top + s.height for s in bars}) == 1  # 같은 바닥선
    text = _all_text(slide)
    assert "×0.1" in text and all(v in text for v in ("7일", "3일", "1일"))


@pytest.mark.parametrize("size", SIZES, ids=SIZE_IDS)
def test_donut_draws_ring_and_value(size) -> None:  # type: ignore[no-untyped-def]
    slide, fits = _render(CASES["donut"], size)
    prsts = [_prst(s) for s in slide.shapes]
    assert fits and "donut" in prsts and "blockArc" in prsts
    assert "72%" in _all_text(slide) and "참여자 만족도" in _all_text(slide)


def test_donut_with_other_items_keeps_number_cards() -> None:
    slide, fits = _render(CASES["donut_cards"])
    cards = [s for s in slide.shapes if _prst(s) == "roundRect"]
    assert fits and len(cards) == 2 and "donut" in [_prst(s) for s in slide.shapes]
    assert all(v in _all_text(slide) for v in ("35%", "12억", "4.8"))


@pytest.mark.parametrize("size", SIZES, ids=SIZE_IDS)
@pytest.mark.parametrize("case", list(CASES))
def test_dry_run_height_matches_drawn_height(case: str, size) -> None:  # type: ignore[no-untyped-def]
    prs = Presentation()
    prs.slide_width, prs.slide_height = Emu(size[0]), Emu(size[1])
    slide = prs.slides.add_slide(prs.slide_layouts[6])
    ctx = pptx_layouts._Ctx(slide, size[0], size[1], dict(DEFAULT_THEME), False, ("Arial", None), ("Arial", None))
    x, y, w, h = MARGIN, 1600000, size[0] - 2 * MARGIN, size[1] - MARGIN - 1600000
    items = pptx_layouts._items(CASES[case])
    kind = figure_kind(items)
    need = pptx_layouts._dry_run(ctx, lambda: draw_figure(ctx, items, kind, x, y, w, h))
    assert len(slide.shapes) == 0
    drawn = draw_figure(ctx, items, kind, x, y, w, h)
    assert drawn == need <= h
    top = min(s.top for s in slide.shapes)
    bottom = max(s.top + s.height for s in slide.shapes)
    assert top >= y and bottom - y <= need and bottom - y >= need - 2
    assert all(s.left >= x and s.left + s.width <= x + w for s in slide.shapes)


def test_figure_too_wide_reports_overflow() -> None:
    """막대 칸이 값 한 줄도 못 담으면 영역 높이보다 큰 값을 돌려준다(가로 넘침을 들어감으로 보고하지 않음)."""
    prs = Presentation()
    slide = prs.slides.add_slide(prs.slide_layouts[6])
    ctx = pptx_layouts._Ctx(slide, *WIDE, dict(DEFAULT_THEME), False, ("Arial", None), ("Arial", None))
    items = [_item(f"{2000 + i}년", "123,456,789가구") for i in range(12)]
    w, h = 3000000, 3000000
    assert figure_kind(items) == "bars"
    need = draw_figure(ctx, items, "bars", MARGIN, MARGIN, w, h)
    inside = all(s.left >= MARGIN and s.left + s.width <= MARGIN + w for s in slide.shapes)
    assert need > h or inside


def test_kpi_falls_back_to_cards_when_figure_cannot_fit() -> None:
    items = [_item(f"{2000 + i}년", "123,456,789가구") for i in range(12)]
    slide, _ = _render(_kpi(items), NARROW)
    assert not any(_prst(s) in ("donut", "blockArc") for s in slide.shapes)
    assert len([s for s in slide.shapes if _prst(s) == "roundRect"]) == 12


@pytest.mark.parametrize("case", ["bars", "mix"])
def test_reveal_hides_later_items_and_keeps_positions(case: str) -> None:
    full, _ = _render(CASES[case])
    first, _ = _render(CASES[case], reveal=1)
    boxes = {(s.left, s.top, s.width, s.height) for s in full.shapes}
    assert all((s.left, s.top, s.width, s.height) in boxes for s in first.shapes)
    text = _all_text(first)
    items = CASES[case]["items"]
    assert items[0]["value"] in text and items[1]["value"] not in text and "×" not in text
    assert len(list(first.shapes)) < len(list(full.shapes))


@pytest.mark.parametrize("dark", [False, True], ids=["light", "dark"])
def test_rendered_figures_pass_deck_checks(dark: bool) -> None:
    """넘침·가림·대비 점검(pptx_checks)이 숫자 그림 장에서 문제를 찾지 않는다(어두운 마스터 포함)."""
    from pptx.dml.color import RGBColor
    from test_pptx_patterns import save
    template = None
    if dark:
        prs = Presentation()
        fill = prs.slide_masters[0].background.fill
        fill.solid()
        fill.fore_color.rgb = RGBColor(0x12, 0x18, 0x30)
        template = save(prs)
    slides = [CASES[case] for case in CASES] + [SAMPLE["slides"][0]]
    result = render_deck(template, slides, title="숫자 그림", closing_note="")
    assert result.overflow == []
    assert check_deck(result.content, banned_texts=[], visuals=["kpi"] * len(slides)) == []


# ---------------------------------------------------------------- 기존 kpi 불변

def _boxes(slide) -> list:  # type: ignore[no-untyped-def]
    return [(str(s.shape_type), s.left, s.top, s.width, s.height, s.text_frame.text if s.has_text_frame else "")
            for s in slide.shapes]


PLAIN_KPI = [
    _kpi([_item("처리 시간", "", "업무 처리 시간이 줄었습니다"), _item("만족도", "", "이용자 만족이 높아졌습니다")]),
    _kpi([_item("참여", "120가구"), _item("예산", "3억원"), _item("만족도", "4.8")]),
    _kpi([_item("가", "30%"), _item("나", "40%")]),
]


KPI_BASELINE = Path(__file__).parent / "fixtures" / "pptx_kpi_baseline.json"


def make_kpi_baseline() -> dict:
    return {f"{index}@{size[0]}x{size[1]}": [list(box) for box in _boxes(_render(spec, size)[0])]
            for index, spec in enumerate(PLAIN_KPI) for size in SIZES}


@pytest.mark.parametrize("size", SIZES, ids=SIZE_IDS)
@pytest.mark.parametrize("index", range(len(PLAIN_KPI)))
def test_kpi_without_figure_is_unchanged(index: int, size) -> None:  # type: ignore[no-untyped-def]
    """그림 조건에 맞지 않는 kpi는 숫자 그림 이전(61599abe) 그리기와 도형 하나하나가 같다(기준 fixture)."""
    baseline = json.loads(KPI_BASELINE.read_text(encoding="utf-8"))
    slide, _ = _render(PLAIN_KPI[index], size)
    assert [list(box) for box in _boxes(slide)] == baseline[f"{index}@{size[0]}x{size[1]}"]
