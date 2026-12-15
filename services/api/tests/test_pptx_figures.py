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
from daon2_user_api.authoring.pptx_figures import _value_w, draw_figure, figure_kind, parse_value, ratio_label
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
    "donut_share": _kpi([_item("자동 처리 비율", "35%"), _item("연간 절감", "12억"), _item("만족도", "4.8")]),
    "donut_cards": _kpi([_item("처리 시간 단축", "35%"), _item("연간 절감", "12억"), _item("만족도", "4.8")]),
}


def _render(spec: dict, size: tuple[int, int] = WIDE, *, reveal: int | None = None,  # type: ignore[no-untyped-def]
            figures: bool = True):
    prs = Presentation()
    prs.slide_width, prs.slide_height = Emu(size[0]), Emu(size[1])
    slide = prs.slides.add_slide(prs.slide_layouts[6])
    kwargs = {} if reveal is None else {"reveal": reveal}
    fits = draw(slide, spec, theme=dict(DEFAULT_THEME), dark=False, size=size, figures=figures, **kwargs)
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


@pytest.mark.parametrize("titles", [
    ("전체 참여", "후원 가구"), ("전국 참여", "전략 참여"), ("오전 방문", "오후 방문"), ("전체", "후원")])
def test_figure_kind_ignores_words_that_only_contain_jeon_hu(titles) -> None:  # type: ignore[no-untyped-def]
    """「전체·후원·전국·전략·오전·오후」의 전·후는 시점이 아니다(막대가 아니다)."""
    assert figure_kind([_item(titles[0], "120가구"), _item(titles[1], "40가구")]) is None


@pytest.mark.parametrize("titles", [
    ("2024년", "2026년"), ("3월", "6월"), ("1분기", "2분기"), ("상반기", "하반기"), ("도입 전", "도입후"),
    ("사전", "사후"), ("전년", "올해"), ("작년", "올해"), ("3개월 전", "3개월 후"), ("1년차", "2년차"),
    ("전", "후"), ("시행 전", "시행 후"), ("1년 전", "2주 후"), ("이전", "이후"), ("첫해", "지난해")])
def test_figure_kind_time_words(titles) -> None:  # type: ignore[no-untyped-def]
    assert figure_kind([_item(titles[0], "120가구"), _item(titles[1], "340가구")]) == "bars"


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
    assert ratio_label((87, "%"), (75, "%")) == "\u221212%p"


@pytest.mark.parametrize("first,last,label", [
    ((7, "일"), (1, "일"), "\u221286%"),  # 줄면 줄어든 비율(U+2212)
    ((10, "가구"), (5, "가구"), "\u221250%"),
    ((100, "명"), (104, "명"), "+4%"),  # 1 ≤ r < 1.5: 늘어난 비율
    ((100, "명"), (149, "명"), "+49%"),
    ((2, "명"), (3, "명"), "×1.5"),  # r ≥ 1.5: 배수
    ((120, "가구"), (340, "가구"), "×2.8"),
    ((1, "건"), (1000, "건"), "×1000"),  # 「.0」은 뺀다
    ((100, "명"), (100, "명"), None),  # 반올림해 0이면 표식 없음
    ((1000, "명"), (1004, "명"), None),
    ((1000, "명"), (996, "명"), None),
    ((75, "%"), (75, "%"), None),
    ((75, "%"), (87.5, "%"), "+12.5%p"),
])
def test_ratio_label_rules(first, last, label) -> None:  # type: ignore[no-untyped-def]
    assert ratio_label(first, last) == label


def test_ratio_label_none_for_unit_mismatch_or_zero() -> None:
    assert ratio_label((120, "가구"), (340, "명")) is None
    assert ratio_label((0, "가구"), (340, "가구")) is None


# ---------------------------------------------------------------- 최종 검토 2·7: 비교할 수 있는 시점만, 시간 순서로

@pytest.mark.parametrize("first,second", [
    ("2025년 참여 가구", "2025년 대기 가구"), ("2025년 참여 가구", "2026년 대기 가구"), ("참여가구(2024년)", "대기가구(2025년)"),
    ("2025년 참여 가구", "2025년 참여 가구"), ("올해 목표", "작년 실적"), ("전년", "올해 참여 가구")])
def test_bars_need_same_label_and_different_time(first, second) -> None:  # type: ignore[no-untyped-def]
    assert figure_kind([_item(first, "340가구"), _item(second, "60가구")]) is None


@pytest.mark.parametrize("first,second", [
    ("2024년 참여 가구", "2026년  참여 가구"), ("참여 가구(2024년)", "참여 가구 (2026년)"), ("2024년 1분기 매출", "2024년 2분기 매출"),
    ("2024년의 참여", "2026년 참여"), ("전년도 매출", "올해 매출"), ("도입 전 처리 시간", "도입 후 처리 시간")])
def test_bars_ignore_spacing_and_time_particles(first, second) -> None:  # type: ignore[no-untyped-def]
    assert figure_kind([_item(first, "120가구"), _item(second, "340가구")]) == "bars"


def _badge(slide) -> str | None:  # type: ignore[no-untyped-def]
    return next((s.text_frame.text for s in slide.shapes if _prst(s) == "roundRect" and s.has_text_frame
                 and s.text_frame.text.startswith(("×", "+", "\u2212"))), None)


@pytest.mark.parametrize("newer,older", [
    ("2025년 참여", "2024년 참여"), ("2025년 1분기", "2024년 4분기"), ("2024년 하반기", "2024년 상반기"), ("도입 후", "도입 전"),
    ("사후 점수", "사전 점수"), ("올해", "전년"), ("3개월 후", "3개월 전"), ("1년 전", "3년 전"), ("2년차", "1년차"), ("이후", "이전"),
    ("1년 후", "도입 전"), ("올해", "첫해"), ("2026년", "첫해"), ("2026년 도입 후", "2024년 도입 전")])
def test_bars_are_drawn_old_to_new(newer, older) -> None:  # type: ignore[no-untyped-def]
    """최신 값이 먼저 와도 막대는 옛것 → 새것 순서이고 표식은 늘어난 배수다."""
    slide, fits = _render(_kpi([_item(newer, "340가구"), _item(older, "120가구")]))
    bars = _bars_of(slide)
    assert fits and len(bars) == 2 and bars[0].height < bars[1].height and _badge(slide) == "×2.8"


@pytest.mark.parametrize("first,second", [
    ("6월", "3월"), ("12월", "1월"), ("후", "1년 후"), ("전", "1년 전"), ("올해", "2024년"), ("작년", "지난해"), ("2024년 이전", "2024년 이후")])
def test_unknown_time_order_has_no_ratio(first, second) -> None:  # type: ignore[no-untyped-def]
    slide, fits = _render(_kpi([_item(first, "340가구"), _item(second, "120가구")]))
    bars = _bars_of(slide)
    assert fits and len(bars) == 2 and bars[0].height > bars[1].height and _badge(slide) is None  # 준 순서 그대로


def test_reversed_bars_reveal_in_item_order_without_early_badge() -> None:
    """동영상 항목 등장: 첫 항목(최신)만 보일 때 배수 표식이 먼저 나오지 않는다."""
    spec = _kpi([_item("2025년 참여", "340가구"), _item("2024년 참여", "120가구")])
    first, _ = _render(spec, reveal=1)
    assert "340가구" in _all_text(first) and "120가구" not in _all_text(first) and _badge(first) is None


@pytest.mark.parametrize("title", ["처리 시간 단축", "민원 감소율", "매출 증가율", "비용 절감", "물가 상승률", "불량 하락", "성장률", "업무 개선율",
                                   "임금 인상률", "요금 인상", "매출 신장률", "신장 폭", "전년 대비", "전년대비 이용", "할인율"])
def test_change_rate_is_not_a_donut(title) -> None:  # type: ignore[no-untyped-def]
    assert figure_kind([_item(title, "35%")]) is None and figure_kind([_item("", "35%", title)]) is None
    slide, fits = _render(_kpi([_item(title, "35%")]))
    assert fits and "35%" in _all_text(slide) and not _has_chart_or_donut(slide)
    bars = [_item("2024년", "1건"), _item("2025년", "2건"), _item(title, "35%")]
    assert not _has_chart_or_donut(_render(_kpi(bars))[0])


@pytest.mark.parametrize("title", ["만족도", "응답 비율", "시장 점유율", "참여율", "달성률"])
def test_share_percent_stays_a_donut(title) -> None:  # type: ignore[no-untyped-def]
    assert figure_kind([_item(title, "35%")]) == "donut"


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
    assert "\u221286%" in text and all(v in text for v in ("7일", "3일", "1일"))


@pytest.mark.parametrize("size", SIZES, ids=SIZE_IDS)
def test_donut_draws_ring_and_value(size) -> None:  # type: ignore[no-untyped-def]
    slide, fits = _render(CASES["donut"], size)
    prsts = [_prst(s) for s in slide.shapes]
    assert fits and "donut" in prsts and "blockArc" in prsts
    assert "72%" in _all_text(slide) and "참여자 만족도" in _all_text(slide)


def test_donut_with_other_items_keeps_number_cards() -> None:
    slide, fits = _render(CASES["donut_share"])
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
    assert items[0]["value"] in text and items[1]["value"] not in text
    assert not any(mark in text for mark in ("×", "\u2212", "+"))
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
    result = render_deck(template, slides, title="숫자 그림", closing_note="", figures=True)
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
    """기준 fixture 만들기(숫자 그림 이전 코드 61599abe로 돌린다): 그림 조건 밖 kpi 3종과 % 하나 kpi(off-donut_cards)."""
    out = {f"{index}@{size[0]}x{size[1]}": [list(box) for box in _boxes(_render(spec, size, figures=False)[0])]
           for index, spec in enumerate(PLAIN_KPI) for size in SIZES}
    out.update({f"off-donut_cards@{size[0]}x{size[1]}":
                [list(box) for box in _boxes(_render(CASES["donut_cards"], size, figures=False)[0])] for size in SIZES})
    return out


@pytest.mark.parametrize("size", SIZES, ids=SIZE_IDS)
@pytest.mark.parametrize("index", range(len(PLAIN_KPI)))
def test_kpi_without_figure_is_unchanged(index: int, size) -> None:  # type: ignore[no-untyped-def]
    """그림 조건에 맞지 않는 kpi는 숫자 그림 이전(61599abe) 그리기와 도형 하나하나가 같다(기준 fixture)."""
    baseline = json.loads(KPI_BASELINE.read_text(encoding="utf-8"))
    slide, _ = _render(PLAIN_KPI[index], size, figures=not index)  # 숫자가 있는 1·2는 스튜디오에서 크기 단계가 다르다(아래 시험)
    assert [list(box) for box in _boxes(slide)] == baseline[f"{index}@{size[0]}x{size[1]}"]


@pytest.mark.parametrize("size", SIZES, ids=SIZE_IDS)
def test_studio_kpi_cards_keep_values_on_one_line(size) -> None:  # type: ignore[no-untyped-def]
    """스튜디오 숫자 카드는 「340가구」가 「340 / 가구」로 꺾이지 않게 카드 모두 같은 크기로 줄인다(2026-12-15 실제 화면)."""
    values = ["340가구", "87%", "30%"]
    slide, _ = _render(_kpi([_item("2025 참여 가구", values[0]), _item("이용자 만족도", values[1]), _item("쓰레기 감소", values[2])]), size)
    shapes = [s for s in slide.shapes if s.has_text_frame and s.text_frame.text in values]
    sizes = {run.font.size.pt for s in shapes for p in s.text_frame.paragraphs for run in p.runs}
    assert len(shapes) == 3 and len(sizes) == 1
    assert all(_value_w(s.text_frame.text, next(iter(sizes))) <= s.width for s in shapes)


@pytest.mark.parametrize("items", [
    [_item("만족도", "87%"), _item("가구", "340가구"), _item("예산", "1,200만 원")],
    [_item("가구", "340가구"), _item("방문", "1,234,567명"), _item("기간", "30일")],
    [_item("가구", "340가구"), _item("방문", "2025년 하반기 기준 누적 1,234,567명"), _item("기간", "30일")],
])
def test_studio_kpi_card_next_to_a_long_value_stays_on_one_line(items) -> None:  # type: ignore[no-untyped-def]
    """값 하나가 길어도 나머지 카드의 값은 꺾이지 않는다."""
    slide, _ = _render(_kpi(items), SIZES[0])
    shape = next(s for s in slide.shapes if s.has_text_frame and s.text_frame.text == "340가구")
    assert _value_w("340가구", shape.text_frame.paragraphs[0].runs[0].font.size.pt) <= shape.width


@pytest.mark.parametrize("size", SIZES, ids=SIZE_IDS)
def test_figures_off_by_default_draws_old_kpi(size) -> None:  # type: ignore[no-untyped-def]
    """숫자 그림 옵션이 꺼져 있으면(기본, 문서 작성 PPT) % 하나인 kpi도 이전 숫자 카드와 도형 하나하나가 같다."""
    baseline = json.loads(KPI_BASELINE.read_text(encoding="utf-8"))
    prs = Presentation()
    prs.slide_width, prs.slide_height = Emu(size[0]), Emu(size[1])
    slide = prs.slides.add_slide(prs.slide_layouts[6])
    draw(slide, CASES["donut_cards"], theme=dict(DEFAULT_THEME), dark=False, size=size)  # figures 기본값
    assert [list(box) for box in _boxes(slide)] == baseline[f"off-donut_cards@{size[0]}x{size[1]}"]
    assert not any(_prst(s) in ("donut", "blockArc") for s in slide.shapes)


def test_studio_deck_turns_figures_on() -> None:
    """스튜디오 렌더 입구(deck_pptx)는 숫자 그림을 켠다."""
    import io

    from daon2_user_api.studio_slide_render import deck_pptx
    content, overflow = deck_pptx({"title": "", "slides": [SAMPLE["slides"][0]]})
    slide = Presentation(io.BytesIO(content)).slides[0]
    assert overflow == [] and _has_chart_or_donut(slide) and "×2.8" in _all_text(slide)


# ---------------------------------------------------------------- 견본 비교 보강(Task 7 Step 3)

def _bars_of(slide) -> list:  # type: ignore[no-untyped-def]
    return sorted((s for s in slide.shapes if _prst(s) == "rect" and not _is_textbox(s)), key=lambda s: s.left)


@pytest.mark.parametrize("size", SIZES, ids=SIZE_IDS)
@pytest.mark.parametrize("values", [("120가구", "340가구"), ("7일", "1일"), ("3건", "100건")])
def test_bar_height_ratio_equals_value_ratio(values, size) -> None:  # type: ignore[no-untyped-def]
    """막대 높이는 0부터 값에 비례한다(숫자를 왜곡하지 않음): 높이 비 = 값 비(2% 안)."""
    spec = _kpi([_item("2024년 참여", values[0]), _item("2026년 참여", values[1]), _item("참여자 만족도", "87%")])
    slide, fits = _render(spec, size)
    bars = _bars_of(slide)
    assert fits and len(bars) == 2
    want = parse_value(values[1])[0] / parse_value(values[0])[0]
    assert abs(bars[1].height / bars[0].height - want) <= want * 0.02


def _badge_and_arrow(slide):  # type: ignore[no-untyped-def]
    badge = next(s for s in slide.shapes if _prst(s) == "roundRect" and s.has_text_frame
                 and s.text_frame.text.startswith(("×", "+", "\u2212")))
    from pptx.shapes.connector import Connector
    arrows = [s for s in slide.shapes if isinstance(s, Connector)]
    return badge, arrows


FALL = _kpi([_item("도입 전", "7일"), _item("도입 후", "2일"), _item("참여자 만족도", "87%")])


@pytest.mark.parametrize("size", SIZES, ids=SIZE_IDS)
@pytest.mark.parametrize("case", ["rise", "fall"])
def test_ratio_badge_sits_on_diagonal_arrow_between_two_bars(case: str, size) -> None:  # type: ignore[no-untyped-def]
    """막대 둘: 배수 표식은 낮은 막대에서 높은 막대 쪽으로 가는 대각 화살표 곁에 둔다. 막대·글과 겹치지 않는다."""
    spec = SAMPLE["slides"][0] if case == "rise" else FALL
    slide, fits = _render(spec, size)
    bars = _bars_of(slide)
    badge, arrows = _badge_and_arrow(slide)
    assert fits and len(bars) == 2 and len(arrows) == 1
    arrow = arrows[0]
    x1, y1, x2, y2 = arrow.begin_x, arrow.begin_y, arrow.end_x, arrow.end_y
    assert x1 < x2 and ((y2 < y1) if case == "rise" else (y2 > y1))  # 왼쪽 → 오른쪽, 늘면 오르고 줄면 내린다
    assert x1 >= bars[0].left + bars[0].width // 2 and x2 <= bars[1].left + bars[1].width // 2  # 두 막대 사이
    others = [s for s in slide.shapes if s is not badge and (_is_textbox(s) or s in bars)]
    assert not any(_overlaps(badge, s) for s in others)
    # 좁힌 값 글 상자도 큰 굵은 숫자 어림 폭(_value_w) 이상(다른 글꼴에서 화살표 쪽으로 줄꺾임 방지)
    from daon2_user_api.authoring.pptx_figures import _value_w
    wanted = {item["value"] for item in spec["items"][:2]}
    values = [s for s in slide.shapes if _is_textbox(s) and s.text_frame.text in wanted]
    assert len(values) == 2
    for box in values:
        pt = box.text_frame.paragraphs[0].runs[0].font.size.pt
        assert box.width >= _value_w(box.text_frame.text, pt)


@pytest.mark.parametrize("size", SIZES, ids=SIZE_IDS)
def test_donut_center_value_is_large(size) -> None:  # type: ignore[no-untyped-def]
    """도넛 가운데 값은 구멍 지름의 55% 넘게 차지한다(견본 비율 약 64%). 폭은 큰 굵은 숫자 어림(숫자·기호 0.7자)."""
    slide, fits = _render(CASES["donut"], size)
    hole = max((s for s in slide.shapes if _prst(s) == "ellipse"), key=lambda s: s.width)
    value = next(s for s in slide.shapes if _is_textbox(s) and s.text_frame.text == "72%")
    pt = value.text_frame.paragraphs[0].runs[0].font.size.pt
    assert fits and 3 * 0.7 * pt * 12700 >= hole.width * 0.55


def test_막대_위_값은_서버_글꼴이_조금_넓어도_한_줄에_든다():
    """서버 변환은 숫자와 한글 사이에 틈을 넣어 「340가구」가 두 줄로 꺾이고 제목과 겹쳤다(2026-12-14 실제 화면)."""
    from types import SimpleNamespace
    from daon2_user_api.authoring import pptx_figures as figures
    pt = 40.0
    tight = int(4.0 * pt * 12700) + 2 * figures._INSET_LR  # 어림 폭(4.51자)보다 좁고 측정 폭(3.65자)보다 넓은 칸
    ctx = SimpleNamespace(measure=lambda text, size, width, major=False: 1)
    assert figures._fit_pt(ctx, "340가구", tight, [pt, 24.0]) == 24.0
    assert figures._fit_pt(ctx, "340가구", tight * 2, [pt, 24.0]) == pt


def test_긴_값도_막대로_그리고_값은_꺾이지_않는다():
    """여유 어림에 맞는 크기가 없어도 가장 작은 크기로 막대를 그린다. 값 글 상자는 줄을 바꾸지 않아 제목으로 올라가지 않는다."""
    items = [_item(f"{year}년 이용", value) for year, value in ((2023, "1,200,000원"), (2024, "2,400,000원"), (2025, "3,600,000원"))]
    slide, fits = _render(_kpi([*items, _item("만족도", "87%")]))
    assert fits
    boxes = [s for s in slide.shapes if s.has_text_frame and s.text_frame.text.endswith("원")]
    assert len(boxes) == 3 and all(s.text_frame.word_wrap is False for s in boxes)
    assert sum(_prst(s) == "rect" and not _is_textbox(s) for s in slide.shapes) >= 3


def test_도넛_가운데_값은_꺾이지_않는다():
    """막대 옆 작은 도넛의 「87%」가 서버 글꼴(「%」가 숫자보다 넓다)에서 두 줄로 꺾여 이름표를 덮었다."""
    from daon2_user_api.authoring import pptx_figures as figures
    items = [_item(f"{year}년 이용", value) for year, value in ((2023, "120건"), (2024, "240건"), (2025, "360건"))]
    slide, fits = _render(_kpi([*items, _item("만족도", "87%")]))
    box = next(s for s in slide.shapes if s.has_text_frame and s.text_frame.text == "87%")
    assert fits and box.text_frame.word_wrap is False
    assert figures._value_units("%") > figures._value_units("8")


# ---------------------------------------------------------------- 다섯·일곱 개 카드(2026-12-15 실제 동영상에서 글자가 겹침)

@pytest.mark.parametrize("size", SIZES, ids=SIZE_IDS)
@pytest.mark.parametrize("count", [5, 7])
@pytest.mark.parametrize("visual", ["kpi", "cards"])
def test_studio_cards_of_five_or_seven_use_several_columns(visual: str, count: int, size) -> None:  # type: ignore[no-untyped-def]
    if (visual, count, size) == ("kpi", 7, NARROW):
        pytest.skip("4:3 화면에는 숫자 카드 일곱 개가 다 들어가지 않는다(스튜디오 발표 자료·동영상은 16:9)")
    items = [_item(f"항목 {i}", f"{i * 300}명" if visual == "kpi" else None) for i in range(1, count + 1)]
    spec = {**_kpi(items), "visual": visual}
    slide, fits = _render(spec, size)
    cards = [s for s in slide.shapes if _prst(s) == "roundRect"]
    assert fits and len(cards) == count
    for i, a in enumerate(cards):
        assert a.left >= MARGIN and a.left + a.width <= size[0] - MARGIN + 2 and a.top + a.height <= size[1]
        assert not any(a.left < b.left + b.width and b.left < a.left + a.width and a.top < b.top + b.height and b.top < a.top + a.height
                       for b in cards[i + 1:])
    rows = sorted({c.top for c in cards})
    last = [c for c in cards if c.top == rows[-1]]
    assert len(rows) > 1 and abs(min(c.left for c in last) - (size[0] - max(c.left + c.width for c in last))) < 20000  # 마지막 줄은 가운데


@pytest.mark.parametrize("visual", ["kpi", "cards"])
def test_document_cards_of_five_stay_one_column(visual: str) -> None:
    """문서 작성 PPT(figures 꺼짐)의 카드 배치는 그대로다."""
    items = [_item(f"항목 {i}", f"{i * 300}명" if visual == "kpi" else None) for i in range(1, 6)]
    slide, _ = _render({**_kpi(items), "visual": visual}, SIZES[0], figures=False)
    assert len({s.left for s in slide.shapes if _prst(s) == "roundRect"}) == 1
