"""도식 7종(순환·깔때기·피라미드·계층도·허브·2×2·전후): 이름표·가운데 말·축 이름, 항목 등장, 넘침 보고,
쓴 높이(_dry_run)와 실제 그린 높이의 일치, 세 쪽 크기(16:9·4:3·A4 세로)."""
from __future__ import annotations

import pytest
from pptx import Presentation
from pptx.enum.shapes import MSO_SHAPE_TYPE
from pptx.util import Emu

from daon2_user_api.authoring import pptx_diagrams, pptx_layouts
from daon2_user_api.authoring.pptx_layouts import DEFAULT_THEME, MARGIN, REVEAL_VISUALS, VISUALS, draw

WIDE = (12192000, 6858000)
NARROW = (9144000, 6858000)
A4 = (7560259, 10692079)
SIZES = [WIDE, NARROW, A4]
SIZE_IDS = ["16:9", "4:3", "A4"]
_P = "http://schemas.openxmlformats.org/presentationml/2006/main"
_A = "http://schemas.openxmlformats.org/drawingml/2006/main"

COUNTS = [("cycle", 5), ("funnel", 3), ("pyramid", 4), ("hierarchy", 4), ("hub", 5), ("matrix", 4),
          ("before_after", 2)]
RANGES = {"cycle": (3, 6), "funnel": (3, 5), "pyramid": (3, 5), "hierarchy": (3, 6), "hub": (3, 6),
          "matrix": (4, 4), "before_after": (2, 2)}


def _spec(visual: str, count: int, **extra) -> dict:  # type: ignore[no-untyped-def]
    data = {"visual": visual, "headline": "제목", "center": "1년", "axes": ["비용", "효과"],
            "items": [{"title": f"항목{i}", "text": "", "value": str(100 * (count - i)), "icon": "users"}
                      for i in range(count)]}
    data.update(extra)
    return data


def _render(spec: dict, size: tuple[int, int] = WIDE, *, reveal: int | None = None):  # type: ignore[no-untyped-def]
    prs = Presentation()
    prs.slide_width, prs.slide_height = Emu(size[0]), Emu(size[1])
    slide = prs.slides.add_slide(prs.slide_layouts[6])
    kwargs = {} if reveal is None else {"reveal": reveal}
    fits = draw(slide, spec, theme=dict(DEFAULT_THEME), dark=False, size=size, **kwargs)
    return slide, fits


def _text(slide) -> str:  # type: ignore[no-untyped-def]
    return " ".join(s.text_frame.text for s in slide.shapes if s.has_text_frame)


def _prst(shape) -> str | None:  # type: ignore[no-untyped-def]
    geom = shape._element.find(f".//{{{_A}}}prstGeom")
    return geom.get("prst") if geom is not None else None


def _is_textbox(shape) -> bool:  # type: ignore[no-untyped-def]
    return shape._element.find(f"{{{_P}}}nvSpPr/{{{_P}}}cNvSpPr[@txBox='1']") is not None


def _rect(shape) -> tuple[int, int, int, int]:  # type: ignore[no-untyped-def]
    return shape.left, shape.top, shape.left + shape.width, shape.top + shape.height


def _overlaps(a, b) -> bool:  # type: ignore[no-untyped-def]
    ax1, ay1, ax2, ay2 = _rect(a)
    bx1, by1, bx2, by2 = _rect(b)
    return min(ax2, bx2) > max(ax1, bx1) and min(ay2, by2) > max(ay1, by1)


def test_diagram_visuals_registered_without_changing_visuals() -> None:
    assert pptx_diagrams.DIAGRAM_VISUALS == ("cycle", "funnel", "pyramid", "hierarchy", "hub", "matrix",
                                             "before_after")
    assert set(pptx_diagrams.DIAGRAM_VISUALS) <= REVEAL_VISUALS
    assert not set(pptx_diagrams.DIAGRAM_VISUALS) & set(VISUALS)
    for name in pptx_diagrams.DIAGRAM_VISUALS:
        assert pptx_layouts._BLOCKS[name] is pptx_diagrams.BLOCKS[name]


@pytest.mark.parametrize("size", SIZES, ids=SIZE_IDS)
@pytest.mark.parametrize("visual,count", COUNTS)
def test_diagram_draws_every_label(visual: str, count: int, size) -> None:  # type: ignore[no-untyped-def]
    slide, fits = _render(_spec(visual, count), size)
    text = _text(slide)
    assert fits and all(f"항목{i}" in text for i in range(count))


@pytest.mark.parametrize("size", SIZES, ids=SIZE_IDS)
@pytest.mark.parametrize("visual", list(RANGES))
def test_supported_counts_fit_inside_margins_without_overlap(visual: str, size) -> None:  # type: ignore[no-untyped-def]
    low, high = RANGES[visual]
    for count in range(low, high + 1):
        slide, fits = _render(_spec(visual, count), size)
        assert fits, (visual, count)
        for shape in slide.shapes:
            assert shape.left >= MARGIN and shape.top >= MARGIN, (visual, count, shape.name)
            assert shape.left + shape.width <= size[0] - MARGIN, (visual, count, shape.name)
            assert shape.top + shape.height <= size[1] - MARGIN, (visual, count, shape.name)
        parts = [s for s in slide.shapes if _is_textbox(s) or _prst(s) == "ellipse"]
        for index, a in enumerate(parts):
            for b in parts[index + 1:]:
                assert not _overlaps(a, b), (visual, count, a.name, _rect(a), b.name, _rect(b))


@pytest.mark.parametrize("visual", ["cycle", "hub"])
def test_cycle_and_hub_show_center(visual: str) -> None:
    slide, _ = _render(_spec(visual, 4))
    assert any(s.has_text_frame and s.text_frame.text == "1년" for s in slide.shapes)


def test_cycle_without_center_leaves_middle_empty() -> None:
    spec = _spec("cycle", 4)
    del spec["center"]
    slide, fits = _render(spec)
    assert fits and "1년" not in _text(slide)


def test_hub_without_center_draws_no_center_circle() -> None:
    """가운데 말이 없으면 가운데 원을 그리지 않는다(빈 원 금지): 원은 둘레 마디 수만큼만."""
    spec = _spec("hub", 4)
    spec["center"] = ""
    slide, fits = _render(spec)
    ovals = [s for s in slide.shapes if _prst(s) == "ellipse"]
    assert fits and len(ovals) == 4
    for oval in ovals:  # 모든 원에 글 또는 아이콘 그림이 얹혀 있다
        has_picture = any(p.shape_type == MSO_SHAPE_TYPE.PICTURE and _overlaps(p, oval) for p in slide.shapes)
        assert oval.text_frame.text.strip() or has_picture


def test_nodes_without_icon_use_number_circles() -> None:
    spec = _spec("cycle", 4)
    for item in spec["items"]:
        item["icon"] = None
    slide, _ = _render(spec)
    numbers = {s.text_frame.text for s in slide.shapes if _prst(s) == "ellipse"}
    assert numbers == {"1", "2", "3", "4"}
    assert not [s for s in slide.shapes if s.shape_type == MSO_SHAPE_TYPE.PICTURE]


def test_matrix_shows_axes() -> None:
    slide, _ = _render(_spec("matrix", 4))
    text = _text(slide)
    assert "비용" in text and "효과" in text


def test_matrix_without_axes_draws_no_axis_labels() -> None:
    spec = _spec("matrix", 4)
    del spec["axes"]
    slide, fits = _render(spec)
    assert fits and "비용" not in _text(slide)


def test_funnel_layers_are_trapezoids_wide_on_top() -> None:
    slide, _ = _render(_spec("funnel", 3))
    layers = [s for s in slide.shapes if _prst(s) == "trapezoid"]
    assert len(layers) == 3 and all(s.rotation == 180 for s in layers)
    widths = [s.width for s in sorted(layers, key=lambda s: s.top)]
    assert widths == sorted(widths, reverse=True)
    text = _text(slide)
    assert all(value in text for value in ("300", "200", "100"))


def test_pyramid_layers_are_wide_at_bottom() -> None:
    slide, _ = _render(_spec("pyramid", 4))
    layers = sorted((s for s in slide.shapes if _prst(s) == "trapezoid"), key=lambda s: s.top)
    assert len(layers) == 4 and all(s.rotation == 0 for s in layers)
    assert [s.width for s in layers] == sorted(s.width for s in layers)


def test_before_after_has_arrow_between_panels() -> None:
    slide, _ = _render(_spec("before_after", 2))
    arrows = [s for s in slide.shapes if _prst(s) == "rightArrow"]
    panels = sorted((s for s in slide.shapes if _prst(s) == "roundRect"), key=lambda s: s.left)
    assert len(arrows) == 1 and len(panels) == 2
    assert panels[0].left + panels[0].width <= arrows[0].left
    assert arrows[0].left + arrows[0].width <= panels[1].left


def test_reveal_hides_later_nodes() -> None:
    slide, _ = _render(_spec("cycle", 5), reveal=2)
    text = _text(slide)
    assert "항목0" in text and "항목1" in text and "항목2" not in text
    assert "1년" in text  # 가운데 말은 처음부터 보인다


@pytest.mark.parametrize("visual,count", COUNTS)
def test_reveal_keeps_positions(visual: str, count: int) -> None:
    full, _ = _render(_spec(visual, count))
    part, _ = _render(_spec(visual, count), reveal=1)
    boxes = {(s.left, s.top, s.width, s.height) for s in full.shapes}
    assert {(s.left, s.top, s.width, s.height) for s in part.shapes} <= boxes
    assert len(part.shapes) < len(full.shapes)


def test_diagram_overflow_reported() -> None:
    spec = {"visual": "hierarchy", "headline": "h", "items": [{"title": "가" * 60, "text": "", "value": ""}] * 6}
    _, fits = _render(spec)
    assert fits is False


@pytest.mark.parametrize("visual,count", [("cycle", 1), ("cycle", 9), ("funnel", 1), ("funnel", 8),
                                          ("pyramid", 1), ("hierarchy", 1), ("hierarchy", 9), ("hub", 1),
                                          ("hub", 9), ("matrix", 3), ("matrix", 6), ("before_after", 1),
                                          ("before_after", 3), ("cycle", 0), ("before_after", 0)])
def test_out_of_range_counts_do_not_crash(visual: str, count: int) -> None:
    _, fits = _render(_spec(visual, count))
    assert isinstance(fits, bool)


@pytest.mark.parametrize("size", SIZES, ids=SIZE_IDS)
@pytest.mark.parametrize("visual,count", COUNTS)
def test_dry_run_height_matches_drawn_height(visual: str, count: int, size) -> None:  # type: ignore[no-untyped-def]
    """블록이 돌려준 높이 = 실제로 그린 도형의 세로 범위(위쪽 y부터)."""
    prs = Presentation()
    prs.slide_width, prs.slide_height = Emu(size[0]), Emu(size[1])
    slide = prs.slides.add_slide(prs.slide_layouts[6])
    ctx = pptx_layouts._Ctx(slide, size[0], size[1], dict(DEFAULT_THEME), False, ("Arial", None), ("Arial", None))
    x, y, w, h = MARGIN, 1600000, size[0] - 2 * MARGIN, size[1] - MARGIN - 1600000
    block = pptx_diagrams.BLOCKS[visual]
    spec = _spec(visual, count)
    need = pptx_layouts._dry_run(ctx, lambda: block(ctx, spec, x, y, w, h))
    assert len(slide.shapes) == 0
    drawn = block(ctx, spec, x, y, w, h)
    assert drawn == need
    top = min(s.top for s in slide.shapes)
    bottom = max(s.top + s.height for s in slide.shapes)
    assert top >= y and bottom - y <= need and bottom - y >= need - 2
