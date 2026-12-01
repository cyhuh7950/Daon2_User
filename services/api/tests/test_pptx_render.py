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
        if item["visual"] != "text":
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
    for content, expected in ((result.content, 36.0), (fixed.content, 40.0)):
        prs = Presentation(io.BytesIO(content))
        titles = set()
        for slide in prs.slides:
            tops = [s for s in slide.shapes if s.has_text_frame and s.top == 457200 and s.left == 457200]
            if tops and not slide.placeholders:
                titles.add(_sizes(tops[0]._element)[0])
        assert titles == {expected}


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
        assert _title_color(opened(builtin).slides[0], SPECS["cover"]["headline"]) == "FFFFFF"  # dk2 배경판 위
