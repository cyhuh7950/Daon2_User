"""항목 아이콘(icon_rows·cards·steps): 아이콘 그림, 알 수 없는 이름의 번호 원 대체, icon 없는 사양의 불변."""
from __future__ import annotations

import json
from pathlib import Path

import pytest
from pptx import Presentation
from pptx.enum.shapes import MSO_SHAPE_TYPE
from pptx.util import Emu

from daon2_user_api.authoring.pptx_layouts import DEFAULT_THEME, draw

WIDE = (12192000, 6858000)
NARROW = (9144000, 6858000)
A4 = (7560259, 10692079)
SIZES = [WIDE, NARROW, A4]
BASELINE = Path(__file__).parent / "fixtures" / "pptx_layout_baseline.json"


def _spec(visual: str, items: list[dict]) -> dict:
    return {"visual": visual, "headline": "세 가지", "items": items, "table": None, "chart": None, "notes": "",
            "refs": [], "continued": False}


def _render(spec: dict, size: tuple[int, int] = WIDE, *, reveal: int | None = None):  # type: ignore[no-untyped-def]
    prs = Presentation()
    prs.slide_width, prs.slide_height = Emu(size[0]), Emu(size[1])
    slide = prs.slides.add_slide(prs.slide_layouts[6])
    kwargs = {} if reveal is None else {"reveal": reveal}
    draw(slide, spec, theme=dict(DEFAULT_THEME), dark=False, size=size, **kwargs)
    return slide


def _shape_boxes(slide) -> list[list]:  # type: ignore[no-untyped-def]
    """이름과 무관한 도형 상자: 종류·좌표·크기·글."""
    return [[str(shape.shape_type), shape.left, shape.top, shape.width, shape.height,
             shape.text_frame.text if shape.has_text_frame else ""] for shape in slide.shapes]


def _pictures(slide) -> list:  # type: ignore[no-untyped-def]
    return [s for s in slide.shapes if s.shape_type == MSO_SHAPE_TYPE.PICTURE]


def _plain(title: str, text: str = "") -> dict:
    return {"title": title, "text": text, "value": ""}


BASELINE_SPECS = {
    "icon_rows": _spec("icon_rows", [_plain("상주 지원", "현장 담당자가 바로 응대합니다"),
                                     _plain("원격 지원", "장애를 30분 안에 살핍니다"),
                                     _plain("정기 점검", "매월 한 번 점검합니다")]),
    "cards": _spec("cards", [_plain("빠른 착수", "계약 뒤 2주 안에 시작합니다"),
                             _plain("검증된 인력", "5년 이상 수행한 인력이 맡습니다"),
                             _plain("안정 운영", "무중단 전환 계획을 씁니다")]),
    "steps": _spec("steps", [_plain(f"{n}단계 준비", "현황을 조사합니다") for n in range(1, 5)]),
}


def make_baseline() -> dict:
    return {f"{name}@{size[0]}x{size[1]}": _shape_boxes(_render(spec, size))
            for name, spec in BASELINE_SPECS.items() for size in SIZES}


def _icons(visual: str, names: list) -> dict:
    return _spec(visual, [{"title": f"항목{i}", "text": "", "value": "", "icon": name} for i, name in enumerate(names)])


@pytest.mark.parametrize("size", SIZES)
def test_icon_rows_draw_icon_pictures(size) -> None:  # type: ignore[no-untyped-def]
    slide = _render(_icons("icon_rows", ["users", "graduation-cap", "wallet"]), size)
    assert len(_pictures(slide)) == 3


@pytest.mark.parametrize("size", SIZES)
def test_unknown_icon_falls_back_to_number_circle(size) -> None:  # type: ignore[no-untyped-def]
    slide = _render(_icons("icon_rows", ["Users ", "사람", None]), size)
    numbers = [s for s in slide.shapes if s.has_text_frame and s.text_frame.text in {"2", "3"}]
    assert len(_pictures(slide)) == 1 and len(numbers) == 2
    assert not any(s.has_text_frame and s.text_frame.text == "1" for s in slide.shapes)


def test_cards_draw_icons_only_when_known() -> None:
    slide = _render(_icons("cards", ["users", "없는이름", "wallet"]))
    assert len(_pictures(slide)) == 2


def test_steps_icon_with_number_badge() -> None:
    slide = _render(_icons("steps", ["users", "wallet", "x", None]))
    assert len(_pictures(slide)) == 2
    numbers = {s.text_frame.text for s in slide.shapes if s.has_text_frame}
    assert {"1", "2", "3", "4"} <= numbers  # 아이콘 항목도 작은 번호 원을 가진다


def test_steps_vertical_layout_icons() -> None:
    names = ["users", "wallet", "users", "wallet", "users", "wallet"]
    slide = _render(_icons("steps", names), A4)
    assert len(_pictures(slide)) == 6


def test_icon_pictures_are_hidden_with_reveal() -> None:
    slide = _render(_icons("icon_rows", ["users", "wallet", "users"]), reveal=1)
    assert len(_pictures(slide)) == 1


@pytest.mark.parametrize("visual", ["icon_rows", "cards", "steps"])
@pytest.mark.parametrize("size", SIZES)
def test_icon_shapes_stay_inside_slide(visual, size) -> None:  # type: ignore[no-untyped-def]
    slide = _render(_icons(visual, ["users", "wallet", "graduation-cap", "users"]), size)
    for shape in slide.shapes:
        assert shape.left >= 0 and shape.top >= 0
        assert shape.left + shape.width <= size[0] and shape.top + shape.height <= size[1]


@pytest.mark.parametrize("name", list(BASELINE_SPECS))
@pytest.mark.parametrize("size", SIZES)
def test_items_without_icon_render_exactly_as_before(name, size) -> None:  # type: ignore[no-untyped-def]
    baseline = json.loads(BASELINE.read_text(encoding="utf-8"))
    assert _shape_boxes(_render(BASELINE_SPECS[name], size)) == baseline[f"{name}@{size[0]}x{size[1]}"]


@pytest.mark.parametrize("accent", ["accent1", "accent3", "accent5"])
def test_icon_circle_contrast_with_white(accent) -> None:  # type: ignore[no-untyped-def]
    from daon2_user_api.authoring.pptx_layouts import contrast, icon_fill
    assert contrast("FFFFFF", icon_fill(DEFAULT_THEME[accent])) >= 3.0


def test_icons_are_recolored_white_and_cards_circles_dark_enough(monkeypatch) -> None:  # type: ignore[no-untyped-def]
    from daon2_user_api.authoring import icons as icons_module
    from daon2_user_api.authoring.pptx_layouts import contrast
    colors: list[str] = []
    real = icons_module.icon_png
    monkeypatch.setattr(icons_module, "icon_png", lambda name, color, px=256: colors.append(color) or real(name, color, px))
    slide = _render(_icons("cards", ["users", "wallet", "graduation-cap"]))
    assert colors and set(colors) == {"FFFFFF"}
    ovals = [s for s in slide.shapes if s.shape_type == MSO_SHAPE_TYPE.AUTO_SHAPE and s.auto_shape_type == 9]
    fills = [str(s.fill.fore_color.rgb) for s in ovals]
    assert len(fills) == 3 and all(contrast("FFFFFF", f) >= 3.0 for f in fills)


@pytest.mark.parametrize("visual", ["timeline", "grid"])
@pytest.mark.parametrize("size", SIZES)
def test_icons_only_in_icon_visuals(visual, size) -> None:  # type: ignore[no-untyped-def]
    with_icons = _icons(visual, ["users", "wallet", "graduation-cap", "users"])
    without = _spec(visual, [{k: v for k, v in i.items() if k != "icon"} for i in with_icons["items"]])
    slide = _render(with_icons, size)
    assert not _pictures(slide)
    assert _shape_boxes(slide) == _shape_boxes(_render(without, size))


# ---------------------------------------------------------------- 이름표만 있는 icon_rows(스튜디오, 견본 2번)

def _studio_render(spec: dict, size: tuple[int, int] = WIDE, *, reveal: int | None = None):  # type: ignore[no-untyped-def]
    """스튜디오 그리기(figures=True: 설명은 노트로 빠지고 장에는 이름표만)."""
    prs = Presentation()
    prs.slide_width, prs.slide_height = Emu(size[0]), Emu(size[1])
    slide = prs.slides.add_slide(prs.slide_layouts[6])
    kwargs = {} if reveal is None else {"reveal": reveal}
    fits = draw(slide, spec, theme=dict(DEFAULT_THEME), dark=False, size=size, figures=True, **kwargs)
    return slide, fits


def _ovals(slide) -> list:  # type: ignore[no-untyped-def]
    return [s for s in slide.shapes if s.shape_type == MSO_SHAPE_TYPE.AUTO_SHAPE and s.auto_shape_type == 9]


@pytest.mark.parametrize("names", [["users", "graduation-cap", "wallet"], [None, None, None], ["users", "wallet"],
                                   ["users", "wallet", "users", None]])
@pytest.mark.parametrize("size", SIZES)
def test_icon_rows_labels_only_draw_big_circles_in_one_row(names, size) -> None:  # type: ignore[no-untyped-def]
    """설명 없는 2~4개: 큰 원(아이콘, 없으면 번호)을 가로 한 줄에 두고 이름표를 원 아래 가운데에."""
    slide, fits = _studio_render(_icons("icon_rows", names), size)
    ovals = sorted(_ovals(slide), key=lambda s: s.left)
    assert fits and len(ovals) == len(names)
    assert len({s.top + s.height // 2 for s in ovals}) == 1  # 가운데가 한 가로줄
    assert all(s.width > 548640 * 14 // 10 for s in ovals)  # 목록 아이콘 원보다 크다
    labels = [s for s in slide.shapes if s.has_text_frame and s.text_frame.text.startswith("항목")]
    assert len(labels) == len(names)
    for oval, label in zip(ovals, sorted(labels, key=lambda s: s.left)):
        assert label.top >= oval.top + oval.height
        assert abs((label.left + label.width // 2) - (oval.left + oval.width // 2)) <= 2
    assert len(_pictures(slide)) == sum(1 for n in names if n)
    numbers = {s.text_frame.text for s in ovals if s.text_frame.text}
    assert numbers == {str(i + 1) for i, n in enumerate(names) if not n}


@pytest.mark.parametrize("size", SIZES)
def test_icon_rows_with_text_or_many_items_stay_vertical(size) -> None:  # type: ignore[no-untyped-def]
    with_text = _spec("icon_rows", [{"title": f"항목{i}", "text": "설명", "value": "", "icon": "users"} for i in range(3)])
    five = _icons("icon_rows", ["users"] * 5)
    for spec in (with_text, five):  # 5개는 icon_rows 범위(3~4) 밖이라 넘침일 수 있다: 배치만 본다
        slide, fits = _studio_render(spec, size)
        ovals = _ovals(slide)
        assert (fits or spec is five) and len({s.left for s in ovals}) == 1  # 세로 목록(같은 왼쪽)


def test_icon_rows_labels_only_reveal_keeps_positions() -> None:
    spec = _icons("icon_rows", ["users", "graduation-cap", "wallet"])
    full, _ = _studio_render(spec)
    part, _ = _studio_render(spec, reveal=1)
    boxes = {(s.left, s.top, s.width, s.height) for s in full.shapes}
    assert {(s.left, s.top, s.width, s.height) for s in part.shapes} <= boxes
    assert len(_pictures(part)) == 1


@pytest.mark.parametrize("names", [["users", "graduation-cap", "wallet"], [None, None, None], ["users", "wallet"],
                                   ["users", "wallet", "users", None]])
@pytest.mark.parametrize("size", SIZES)
def test_icon_rows_labels_only_without_figures_stay_vertical(names, size, monkeypatch) -> None:  # type: ignore[no-untyped-def]
    """문서 작성 PPT(figures 꺼짐)는 이름표만 있어도 예전 세로 목록: 원이 모두 같은 왼쪽, 위에서 아래로, 가로 칸
    그리기(_icon_columns)를 한 번도 부르지 않고(부르면 실패), 결과는 그 그리기가 없을 때와 도형 하나하나가 같다."""
    from daon2_user_api.authoring import pptx_layouts as L
    spec = _icons("icon_rows", names)
    before = _shape_boxes(_render(spec, size))

    def forbidden(*args, **kwargs):  # type: ignore[no-untyped-def]
        raise AssertionError("figures 꺼짐에서 가로 칸을 그리면 안 된다")

    monkeypatch.setattr(L, "_icon_columns", forbidden)
    slide = _render(spec, size)
    assert _shape_boxes(slide) == before
    ovals = sorted(_ovals(slide), key=lambda s: s.top)
    assert len(ovals) == len(names) and len({s.left for s in ovals}) == 1
    assert all(a.top + a.height <= b.top for a, b in zip(ovals, ovals[1:]))


def test_icon_columns_need_column_as_wide_as_circle() -> None:
    """칸 폭이 목록 아이콘 원보다 좁으면 가로 칸을 쓰지 않고 세로 목록으로 돌아간다."""
    from daon2_user_api.authoring import pptx_layouts as L
    prs = Presentation()
    slide = prs.slides.add_slide(prs.slide_layouts[6])
    ctx = L._Ctx(slide, *WIDE, dict(DEFAULT_THEME), False, ("Arial", None), ("Arial", None))
    ctx.figures = True
    spec = _icons("icon_rows", ["users", "wallet", "users", "wallet"])
    narrow = L._icon_size(ctx) * 4 + 3 * L.GAP - 4  # 칸 폭 = 원 지름 - 1
    L._icon_rows(ctx, spec, L.MARGIN, L.MARGIN, narrow, 5000000)
    assert len({s.left for s in _ovals(slide)}) == 1
