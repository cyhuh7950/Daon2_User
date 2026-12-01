"""WO-N11 ③ 작업 5: 덱 렌더러(설계 §5.3-C·G).

템플릿은 합성 학습 PPTX를 `make_template`에 넣어 얻는다(실제 흐름과 같게 패턴 슬라이드만 남고 표지가 붙는다).
"""
from __future__ import annotations

import io
import re
import zipfile

from pptx import Presentation
from pptx.dml.color import RGBColor

from daon2_user_api.authoring.pptx_geometry import theme_colors, theme_fonts
from daon2_user_api.authoring.pptx_patterns import pattern_type_of
from daon2_user_api.authoring.pptx_render import RenderResult, render_deck
from daon2_user_api.authoring.template_maker import make_template
from test_pptx_layouts import BUILTIN, SPECS, _visuals, spec
from test_pptx_patterns import add_cards, add_kpi, add_table, save

_P = "http://schemas.openxmlformats.org/presentationml/2006/main"


def template_with(*builders) -> bytes:  # type: ignore[no-untyped-def]
    prs = Presentation()
    for build in builders:
        build(prs)
    return make_template(save(prs), "pptx").content


def opened(result: RenderResult):  # type: ignore[no-untyped-def]
    return Presentation(io.BytesIO(result.content))


THREE_CARDS = {**spec("cards"), "items": SPECS["cards"]["items"][:3]}


def test_render_prefers_pattern_then_builtin() -> None:
    template = template_with(add_cards)
    slides = [spec("cover"), THREE_CARDS, spec("steps"), spec("cards")]
    result = render_deck(template, slides, title="제안서", closing_note="")
    assert result.used == ["layout:cover", "pattern:cards", "builtin:steps", "builtin:cards"]
    prs = opened(result)
    assert len(prs.slides) == 4
    cover = prs.slides[0]
    assert cover.shapes.title.text_frame.text == SPECS["cover"]["headline"]
    assert SPECS["cover"]["items"][0]["text"] in [s.text_frame.text for s in cover.shapes if s.has_text_frame]
    texts = [s.text_frame.text for s in prs.slides[1].shapes if s.has_text_frame]
    assert {item["title"] for item in THREE_CARDS["items"]} <= set(texts)
    assert "한빛" not in "".join(texts)  # 학습 문서 옛 글자 없음


def test_render_removes_pattern_originals() -> None:
    template = template_with(add_cards, add_kpi, add_table)
    assert sum(1 for s in Presentation(io.BytesIO(template)).slides if pattern_type_of(s)) == 3
    slides = [spec("kpi"), spec("cards"), spec("text")]  # kpi 패턴 채움, 카드 4장은 패턴(3) 실패 → 내장
    result = render_deck(template, slides, title="t", closing_note="")
    assert result.used == ["pattern:kpi", "builtin:cards", "builtin:text"]
    prs = opened(result)
    assert len(prs.slides) == len(slides)
    assert all(pattern_type_of(slide) is None for slide in prs.slides)
    names = zipfile.ZipFile(io.BytesIO(result.content)).namelist()
    assert len([n for n in names if re.fullmatch(r"ppt/slides/slide\d+\.xml", n)]) == len(slides)


def test_render_without_template_uses_fixed_theme_visuals() -> None:
    slides = [spec(visual) for visual in ("cover", "agenda", "section", "cards", "icon_rows", "steps", "timeline",
                                           "compare", "grid", "kpi", "table", "chart", "requirements", "text")]
    result = render_deck(None, slides, title="고정 테마", closing_note="")
    assert result.used == [f"builtin:{s['visual']}" for s in slides]
    prs = opened(result)
    assert (prs.slide_width, prs.slide_height) == (12192000, 6858000)
    colors = theme_colors(prs)
    assert {k: colors[k] for k in ("accent1", "accent2", "accent3", "accent4", "accent5", "accent6", "dk2", "lt2")} == {
        "accent1": "3B6FD8", "accent2": "D9534F", "accent3": "3FA37A", "accent4": "8E5BD1",
        "accent5": "E0A100", "accent6": "2AA3B8", "dk2": "1F2A44", "lt2": "EEF1F6"}
    fonts = theme_fonts(prs)
    assert fonts.major_latin == fonts.minor_latin == fonts.major_ea == fonts.minor_ea == "맑은 고딕"
    for slide, item in zip(prs.slides, slides):
        if item["visual"] == "cover":  # 표지는 슬라이드 배경을 칠한다
            assert slide._element.find(f"{{{_P}}}cSld/{{{_P}}}bg") is not None
        elif item["visual"] != "text":
            assert _visuals(slide), item["visual"]
    assert len(prs.slides) == len(slides)


def test_render_writes_notes_with_refs_and_closing() -> None:
    first = {**spec("cards"), "notes": "세 강점을 차례로 말합니다.", "refs": ["1", "3"]}
    last = {**spec("text"), "notes": "", "refs": ["2"]}
    result = render_deck(None, [first, last], title="t", closing_note="자동 작성 문서입니다.")
    prs = opened(result)
    assert prs.slides[0].notes_slide.notes_text_frame.text == "세 강점을 차례로 말합니다.\n근거: [1] [3]"
    assert prs.slides[1].notes_slide.notes_text_frame.text == "근거: [2]\n자동 작성 문서입니다."


def test_render_dark_master_background_uses_light_text() -> None:
    prs = Presentation()
    fill = prs.slide_masters[0].background.fill
    fill.solid()
    fill.fore_color.rgb = RGBColor(0x12, 0x18, 0x30)
    result = render_deck(save(prs), [spec("icon_rows")], title="t", closing_note="")
    slide = opened(result).slides[0]
    title = next(s for s in slide.shapes if s.has_text_frame and s.text_frame.text == SPECS["icon_rows"]["headline"])
    assert str(title.text_frame.paragraphs[0].runs[0].font.color.rgb) == "FFFFFF"
    body = next(s for s in slide.shapes if s.has_text_frame
                and s.text_frame.text == SPECS["icon_rows"]["items"][0]["text"])
    assert str(body.text_frame.paragraphs[0].runs[0].font.color.rgb) == "FFFFFF"


_FIXED = (2000, 1, 1, 0, 0, 0)


def test_render_is_deterministic() -> None:
    template = template_with(add_cards)
    slides = [spec("cover"), THREE_CARDS, spec("chart"), spec("table")]
    first = render_deck(template, slides, title="제안", closing_note="끝")
    second = render_deck(template, slides, title="제안", closing_note="끝")
    assert first.content == second.content and first.used == second.used
    fixed_first = render_deck(None, [spec(v) for v in BUILTIN], title="제안", closing_note="끝")
    assert fixed_first.content == render_deck(None, [spec(v) for v in BUILTIN], title="제안", closing_note="끝").content
    for content in (first.content, fixed_first.content):
        archive = zipfile.ZipFile(io.BytesIO(content))
        assert {info.date_time for info in archive.infolist()} == {_FIXED}
        core = archive.read("docProps/core.xml").decode()
        assert "2000-01-01T00:00:00Z" in core and "<dc:title>제안</dc:title>" in core
        embedded = [n for n in archive.namelist() if n.endswith(".xlsx")]
        assert embedded  # 차트 데이터
        for name in embedded:
            inner = zipfile.ZipFile(io.BytesIO(archive.read(name)))
            assert {info.date_time for info in inner.infolist()} == {_FIXED}
            inner_core = inner.read("docProps/core.xml").decode()
            assert re.findall(r"<dcterms:(?:created|modified)[^>]*>([^<]*)<", inner_core) == ["2000-01-01T00:00:00Z"] * 2


def test_render_reports_overflow_and_same_title_size() -> None:
    from test_pptx_layouts import LONG_ITEMS, THREE_LINE, _sizes

    overflowing = {**spec("steps"), "headline": THREE_LINE, "items": LONG_ITEMS}
    slides = [spec("cover"), spec("cards"), overflowing, spec("table"), spec("text")]
    result = render_deck(template_with(add_cards), slides, title="t", closing_note="")  # 4:3 템플릿
    assert result.overflow == [3]
    fixed = render_deck(None, [spec(v) for v in ("agenda", "cards", "steps", "kpi", "table", "chart", "text")],
                        title="t", closing_note="")
    assert fixed.overflow == []
    prs = Presentation(io.BytesIO(fixed.content))
    titles = set()
    for slide in prs.slides:
        tops = [s for s in slide.shapes if s.has_text_frame and s.top == 457200 and s.left == 457200]
        if tops and not slide.placeholders:
            titles.add(_sizes(tops[0]._element)[0])
    assert titles == {40.0}  # 고정 테마: 덱 단위 제목(16:9 40pt)
    # 틀 있는 덱: 내용 슬라이드 제목은 모두 틀 마스터 제목 모양(위치·폭·글자 크기·정렬, 긴 제목은 높이만 늘어남)
    prs = Presentation(io.BytesIO(result.content))
    looks = {_title_look(_title_shape(slide, item["headline"]))[:3] + _title_look(_title_shape(slide, item["headline"]))[4:]
             for slide, item in list(zip(prs.slides, slides))[1:]}
    assert looks == {(457200, 274638, 8229600, 44.0, "ctr")}


def _deck_on(rgb: str, *, title_slide: bool = True) -> bytes:
    prs = Presentation()
    fill = prs.slide_masters[0].background.fill
    fill.solid()
    fill.fore_color.rgb = RGBColor.from_string(rgb)
    if not title_slide:
        prs.slide_layouts.remove(prs.slide_layouts.get_by_name("Title Slide"))
    return save(prs)


def _title_color(slide, headline: str) -> str | None:  # type: ignore[no-untyped-def]
    shape = next(s for s in slide.shapes if s.has_text_frame and s.text_frame.text == headline)
    color = shape.text_frame.paragraphs[0].runs[0].font.color
    return str(color.rgb) if color.type is not None else None


def test_title_text_color_follows_background_contrast() -> None:
    for background, white in (("3A5A8C", True), ("EEF1F6", False)):
        result = render_deck(_deck_on(background), [spec("cover"), spec("cards")], title="t", closing_note="")
        assert result.used == ["layout:cover", "builtin:cards"]
        prs = opened(result)
        cover = _title_color(prs.slides[0], SPECS["cover"]["headline"])
        cards = _title_color(prs.slides[1], SPECS["cards"]["headline"])
        if white:
            assert cover == "FFFFFF" and cards == "FFFFFF", background
        else:
            assert cover != "FFFFFF" and cards == "000000", background
        builtin = render_deck(_deck_on(background, title_slide=False), [spec("cover")], title="t", closing_note="")
        assert builtin.used == ["builtin:cover"]
        assert _title_color(opened(builtin).slides[0], SPECS["cover"]["headline"]) == "FFFFFF"  # dk2 슬라이드 배경 위


def _cards_of(count: int):  # type: ignore[no-untyped-def]
    """카드 count개 패턴 슬라이드를 덧붙이는 빌더(카드 폭은 개수에 따라 다르다)."""
    from pptx.enum.shapes import MSO_SHAPE
    from test_pptx_patterns import TOKEN, _shape, _slide, _text

    def build(prs):  # type: ignore[no-untyped-def]
        slide = _slide(prs, f"카드 {count}")
        width = (9.0 - 0.3 * (count - 1)) / count
        for index in range(count):
            x = 0.5 + index * (width + 0.3)
            _shape(slide, MSO_SHAPE.ROUNDED_RECTANGLE, x, 2.0, width, 3.5)
            _text(slide, x + 0.2, 2.2, width - 0.4, 0.6, f"{TOKEN} 카드 제목 {index}", 20)
            _text(slide, x + 0.2, 3.0, width - 0.4, 2.0, f"{TOKEN} 카드 설명 {index}", 14)
    return build


def _card_widths(slide) -> list[int]:  # type: ignore[no-untyped-def]
    from pptx.enum.shapes import MSO_SHAPE

    return [s.width for s in slide.shapes if s.shape_type == 1 and s.auto_shape_type == MSO_SHAPE.ROUNDED_RECTANGLE]


def test_render_picks_pattern_with_matching_group_count() -> None:
    """같은 유형 패턴이 여럿이면 항목 수와 묶음 수가 같은 것 → 묶음이 더 많은 것 중 가장 가까운 것 → 내장 틀."""
    from pptx.util import Inches

    template = template_with(_cards_of(4), _cards_of(3))  # 앞에 4묶음, 뒤에 3묶음
    items = SPECS["cards"]["items"]
    three = {**spec("cards"), "items": items[:3]}
    two = {**spec("cards"), "items": items[:2]}
    four = {**spec("cards"), "items": items[:4]}
    result = render_deck(template, [three, two, four], title="t", closing_note="")
    assert result.used == ["pattern:cards"] * 3
    prs = opened(result)
    width3 = Inches((9.0 - 0.6) / 3)
    width4 = Inches((9.0 - 0.9) / 4)
    assert _card_widths(prs.slides[0]) == [width3] * 3  # 정확히 같은 3묶음(앞의 4묶음이 아님)
    assert _card_widths(prs.slides[1]) == [width3] * 2  # 더 많은 것 중 가장 가까운 3묶음
    assert _card_widths(prs.slides[2]) == [width4] * 4
    five = {**spec("cards"), "items": (items * 2)[:5]}
    assert render_deck(template, [five], title="t", closing_note="").used == ["builtin:cards"]


def _title_shape(slide, headline: str):  # type: ignore[no-untyped-def]
    return next(s for s in slide.shapes if s.has_text_frame and s.text_frame.text == headline)


def _title_look(shape) -> tuple[int, int, int, int, float, str]:  # type: ignore[no-untyped-def]
    """(x, y, w, h, 글자 pt, 정렬) — 자리표시자는 레이아웃·마스터에서 물려받은 값까지 푼다."""
    from daon2_user_api.authoring.pptx_geometry import resolve_font_pt, resolve_frame

    frame = resolve_frame(shape)
    paragraph = shape.text_frame.paragraphs[0]._p
    ppr = paragraph.find(f"{{{_A}}}pPr")
    align = ppr.get("algn") if ppr is not None else None
    if align is None and shape.is_placeholder:
        master = shape.part.slide.slide_layout.slide_master._element
        style = master.find(f"{{{_P}}}txStyles/{{{_P}}}titleStyle/{{{_A}}}lvl1pPr")
        align = style.get("algn") if style is not None else None
    return frame.x, frame.y, frame.w, frame.h, resolve_font_pt(shape), align or "l"


_A = "http://schemas.openxmlformats.org/drawingml/2006/main"


def test_builtin_title_matches_template_title_in_mixed_deck() -> None:
    """틀 있는 덱: 패턴 슬라이드(틀 제목 자리표시자)와 내장 틀 슬라이드의 제목 위치·크기·정렬·글자 크기가 같다."""
    template = template_with(add_cards)
    slides = [{**THREE_CARDS, "headline": "세 가지 강점"}, {**spec("steps"), "headline": "여섯 단계 전환"},
              {**spec("kpi"), "headline": "숫자로 본 성과"}]  # 한 줄 헤드라인(긴 헤드라인은 내장 틀만 높이를 늘린다)
    result = render_deck(template, slides, title="t", closing_note="")
    assert result.used == ["pattern:cards", "builtin:steps", "builtin:kpi"]
    prs = opened(result)
    looks = [_title_look(_title_shape(slide, item["headline"])) for slide, item in zip(prs.slides, slides)]
    assert looks[0] == looks[1] == looks[2]
    assert looks[0][4] == 44.0 and looks[0][5] == "ctr"  # python-pptx 기본 마스터 제목(44pt 가운데)
    # 본문 도형은 제목 아래에서 시작한다.
    x, y, w, h, _, _ = looks[1]
    title = _title_shape(prs.slides[1], slides[1]["headline"])
    others = [s for s in prs.slides[1].shapes if s is not title and s.shape_id != title.shape_id]
    assert others and min(s.top for s in others) >= y + h


def test_builtin_keeps_layout_title_placeholder() -> None:
    """고른 레이아웃에 제목 자리표시자가 있으면 그것을 남겨 헤드라인을 넣는다(위치·크기·글꼴은 틀)."""
    prs = Presentation()
    prs.slide_layouts.remove(prs.slide_layouts.get_by_name("Blank"))  # 제목만 레이아웃이 골린다
    result = render_deck(save(prs), [spec("cards")], title="t", closing_note="")
    assert result.used == ["builtin:cards"]
    slide = opened(result).slides[0]
    title = slide.shapes.title
    assert title is not None and title.text_frame.text == SPECS["cards"]["headline"]
    assert len(slide.placeholders) == 1
    _, y, _, h, pt, _ = _title_look(title)
    assert pt == 44.0
    body = [s for s in slide.shapes if not s.is_placeholder]
    assert body and min(s.top for s in body) >= y + h


def test_fixed_theme_title_unchanged() -> None:
    """고정 Daon2 테마(틀 없음)는 왼쪽 위 덱 제목 글 상자(16:9 40pt)를 그대로 쓴다."""
    from test_pptx_layouts import _sizes

    slide = opened(render_deck(None, [spec("cards")], title="t", closing_note="")).slides[0]
    title = _title_shape(slide, SPECS["cards"]["headline"])
    assert (title.left, title.top) == (457200, 457200) and _sizes(title._element)[0] == 40.0
    assert not slide.placeholders


def test_builtin_cover_and_section_fill_background_and_keep_master_logo() -> None:
    """내장 표지·장 구분은 슬라이드 전체 상자 대신 슬라이드 배경을 칠한다(마스터 로고가 위에 보인다)."""
    from pptx.enum.shapes import MSO_SHAPE
    from pptx.util import Inches

    import copy

    prs = Presentation()
    scratch = prs.slides.add_slide(prs.slide_layouts[6])
    logo = scratch.shapes.add_shape(MSO_SHAPE.OVAL, Inches(9.0), Inches(6.9), Inches(0.5), Inches(0.5))  # 로고 자리
    logo.name = "회사 로고"
    prs.slide_masters[0].shapes._spTree.append(copy.deepcopy(logo._element))  # 마스터 도형으로 옮긴다
    prs.part.drop_rel(prs.slides._sldIdLst[0].rId)
    prs.slides._sldIdLst.remove(prs.slides._sldIdLst[0])
    for name in ("Title Slide", "Section Header"):  # 틀 레이아웃이 없어 내장 틀로 그린다
        prs.slide_layouts.remove(prs.slide_layouts.get_by_name(name))
    result = render_deck(save(prs), [spec("cover"), spec("section"), spec("cards")], title="t", closing_note="")
    assert result.used[:2] == ["builtin:cover", "builtin:section"]
    deck = opened(result)
    width, height = deck.slide_width, deck.slide_height
    for slide in list(deck.slides)[:2]:
        assert not [s for s in slide.shapes if s.width >= width and s.height >= height]  # 전체 상자 없음
        fill = slide._element.find(f"{{{_P}}}cSld/{{{_P}}}bg/{{{_P}}}bgPr/{{{_A}}}solidFill/{{{_A}}}srgbClr")
        assert fill is not None and fill.get("val") == theme_colors(deck)["dk2"].upper()
        assert slide.slide_layout.slide_master.shapes[-1].name == "회사 로고"
        assert slide._element.get("showMasterSp") in (None, "1", "true")
        assert slide.slide_layout._element.get("showMasterSp") in (None, "1", "true")
    fixed = opened(render_deck(None, [spec("cover")], title="t", closing_note="")).slides[0]
    assert not [s for s in fixed.shapes if s.width >= 12192000]
    assert fixed._element.find(f"{{{_P}}}cSld/{{{_P}}}bg") is not None


def _card_rows(slide) -> list[int]:  # type: ignore[no-untyped-def]
    """둥근 사각형 카드의 줄별 개수(위에서부터)."""
    from pptx.enum.shapes import MSO_SHAPE

    rows: dict[int, int] = {}
    for s in slide.shapes:
        if s.shape_type == 1 and s.auto_shape_type == MSO_SHAPE.ROUNDED_RECTANGLE:
            rows[s.top] = rows.get(s.top, 0) + 1
    return [rows[top] for top in sorted(rows)]


def test_template_deck_builtin_cards_fill_rows_and_body_size_follows_deck() -> None:
    """4:3 틀 덱(틀 제목 44pt): 본문 크기 상한은 덱 단위 제목/2(18pt)라 cards 3항목은 한 줄 3열, 4항목은 빈 칸 없는 배치."""
    from test_pptx_layouts import _sizes

    items = SPECS["cards"]["items"]
    slides = [{**spec("cards"), "headline": "세 가지 강점", "items": items[:3]},
              {**spec("cards"), "headline": "네 가지 강점", "items": items[:4]}]
    prs = opened(render_deck(template_with(add_kpi), slides, title="t", closing_note=""))  # cards 패턴 없음 → 내장
    assert _card_rows(prs.slides[0]) == [3]
    assert _card_rows(prs.slides[1]) in ([2, 2], [4])
    body = [_sizes(s._element)[0] for s in prs.slides[0].shapes
            if s.has_text_frame and s.text_frame.text == items[0]["text"]]
    assert body == [18.0]  # 4:3 덱 제목 36pt의 절반(틀 제목 44pt를 따르지 않음)
