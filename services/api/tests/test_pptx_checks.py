"""WO-N11 ③ 작업 6: 슬라이드 자동 점검(설계 §5.3-E). 코드마다 일부러 틀린 덱을 만들어 잡는지 본다."""
from __future__ import annotations

from pptx import Presentation
from pptx.dml.color import RGBColor
from pptx.enum.shapes import MSO_SHAPE
from pptx.enum.text import MSO_AUTO_SIZE
from pptx.util import Cm, Pt

from daon2_user_api.authoring.pptx_checks import check_deck
from daon2_user_api.authoring.pptx_render import render_deck
from daon2_user_api.authoring.template_maker import make_template
from test_pptx_layouts import SPECS, spec
from test_pptx_patterns import add_cards, add_kpi, save

_A = "http://schemas.openxmlformats.org/drawingml/2006/main"
_P = "http://schemas.openxmlformats.org/presentationml/2006/main"


def new_deck(slides: int = 1):  # type: ignore[no-untyped-def]
    prs = Presentation()  # 4:3, 25.4 x 19.05 cm
    return prs, [prs.slides.add_slide(prs.slide_layouts[6]) for _ in range(slides)]


def textbox(slide, x: float, y: float, w: float, h: float, text: str, pt: int = 18, color: str | None = "000000"):  # type: ignore[no-untyped-def]
    box = slide.shapes.add_textbox(Cm(x), Cm(y), Cm(w), Cm(h))
    box.text_frame.word_wrap = True
    box.text_frame.auto_size = MSO_AUTO_SIZE.NONE
    box.text_frame.text = text
    run = box.text_frame.paragraphs[0].runs[0]
    run.font.size = Pt(pt)
    if color:
        run.font.color.rgb = RGBColor.from_string(color)
    return box


def rect(slide, x: float, y: float, w: float, h: float, fill: str | None = "DDDDDD"):  # type: ignore[no-untyped-def]
    shape = slide.shapes.add_shape(MSO_SHAPE.RECTANGLE, Cm(x), Cm(y), Cm(w), Cm(h))
    shape._element.remove(shape._element.find(f"{{{_P}}}style"))
    if fill:
        shape.fill.solid()
        shape.fill.fore_color.rgb = RGBColor.from_string(fill)
    else:
        shape.fill.background()
    shape.line.fill.background()
    return shape


def codes(content: bytes, *, banned: list[str] | None = None, visuals: list[str] | None = None) -> list[tuple[int, str]]:
    return [(i["slide"], i["code"]) for i in check_deck(content, banned_texts=banned or [], visuals=visuals or [])]


def test_detects_overflow() -> None:
    prs, (slide,) = new_deck()
    textbox(slide, 2, 2, 4, 1.2, "이 문장은 작은 글 상자에 들어가지 않을 만큼 길게 이어지는 한글 문장입니다 " * 3)
    issues = check_deck(save(prs), banned_texts=[], visuals=[])
    assert [(i["slide"], i["code"]) for i in issues] == [(1, "overflow")]
    assert "깁니다" in issues[0]["detail"] and "%" in issues[0]["detail"]


def test_detects_off_slide() -> None:
    prs, (slide,) = new_deck()
    textbox(slide, 22, 2, 6, 1.5, "오른쪽으로 삐져나감", 12)  # 슬라이드 폭 25.4cm, 끝 28cm
    assert codes(save(prs)) == [(1, "off_slide")]


def test_off_slide_within_half_cm_is_allowed() -> None:
    prs, (slide,) = new_deck()
    textbox(slide, 20.1, 2, 5.7, 1.5, "조금 걸침", 12)  # 끝 25.8cm, 0.4cm 초과
    assert codes(save(prs)) == []


def test_detects_occluded() -> None:
    prs, (slide,) = new_deck()
    textbox(slide, 2, 2, 8, 2, "가려질 글")
    rect(slide, 1.5, 1.5, 9, 3, fill="DDDDDD")  # 뒤에 그린 불투명 도형이 글 상자를 덮는다
    assert codes(save(prs)) == [(1, "occluded")]


def test_text_over_its_own_card_is_not_occluded() -> None:
    prs, (slide,) = new_deck()
    rect(slide, 1.5, 1.5, 9, 3, fill="DDDDDD")
    textbox(slide, 2, 2, 8, 2, "카드 위의 글")
    assert codes(save(prs)) == []


def test_detects_low_contrast() -> None:
    prs, (slide,) = new_deck()
    card = rect(slide, 2, 2, 10, 3, fill="101820")
    card.text_frame.text = "어두운 바탕에 어두운 글"
    card.text_frame.paragraphs[0].runs[0].font.size = Pt(18)
    card.text_frame.paragraphs[0].runs[0].font.color.rgb = RGBColor.from_string("333333")
    assert codes(save(prs)) == [(1, "low_contrast")]


def test_low_contrast_resolves_inherited_text_color_on_dark_background() -> None:
    prs, (slide,) = new_deck()
    background = slide.background.fill
    background.solid()
    background.fore_color.rgb = RGBColor.from_string("0B1020")
    textbox(slide, 2, 2, 8, 2, "글자색 없음(상속 tx1)", color=None)  # 상속은 테마 dk1(검정)
    assert codes(save(prs)) == [(1, "low_contrast")]


def test_white_text_on_dark_fill_is_fine() -> None:
    prs, (slide,) = new_deck()
    card = rect(slide, 2, 2, 10, 3, fill="101820")
    card.text_frame.text = "밝은 글"
    card.text_frame.paragraphs[0].runs[0].font.size = Pt(18)
    card.text_frame.paragraphs[0].runs[0].font.color.rgb = RGBColor.from_string("FFFFFF")
    assert codes(save(prs)) == []


def _row(slide, xs: list[float], ys: list[float] | None = None) -> None:  # type: ignore[no-untyped-def]
    for index, x in enumerate(xs):
        rect(slide, x, (ys or [5] * len(xs))[index], 5, 4)


def test_detects_uneven_gap() -> None:
    prs, (slide,) = new_deck()
    _row(slide, [1.27, 7.03, 13.8])  # 간격 0.76cm, 1.77cm
    assert codes(save(prs)) == [(1, "uneven_gap")]


def test_detects_misaligned() -> None:
    prs, (slide,) = new_deck()
    _row(slide, [1.27, 7.03, 12.79], [5, 5.3, 5])  # 간격은 같고 가운데 상자만 0.3cm 아래
    assert codes(save(prs)) == [(1, "misaligned")]


def test_even_aligned_row_is_clean_and_small_differences_pass() -> None:
    prs, (slide,) = new_deck()
    _row(slide, [1.27, 7.03, 12.79], [5, 5.05, 5])  # 0.05cm 차이는 허용(0.1cm 이하)
    assert codes(save(prs)) == []


def test_detects_placeholder_token() -> None:
    prs, (slide,) = new_deck()
    textbox(slide, 2, 2, 12, 2, "{{고객명}} 귀하")
    textbox(slide, 2, 5, 12, 2, "담당자 ()")
    assert codes(save(prs)) == [(1, "placeholder_token")] * 2


def test_detects_old_text_in_slide_and_notes() -> None:
    prs, (first, second) = new_deck(2)
    textbox(first, 2, 2, 14, 2, "한빛시  청 사업의  경험")  # 공백 여러 개는 하나로 본다
    second.notes_slide.notes_text_frame.text = "발표 때 HANBIT 컨소시엄을 말한다"
    textbox(second, 2, 2, 14, 2, "새 내용")
    items = check_deck(save(prs), banned_texts=["한빛시 청", "hanbit 컨소시엄", "시청", "abc"], visuals=[])
    assert [(i["slide"], i["code"]) for i in items] == [(1, "old_text"), (2, "old_text")]
    assert "한빛시 청" in items[0]["detail"]
    assert "노트" in items[1]["detail"]


def test_detects_order() -> None:
    prs, _ = new_deck(5)
    content = save(prs)
    assert codes(content, visuals=["cover", "agenda", "section", "cards", "cards"]) == []
    assert codes(content, visuals=["cards", "cover", "agenda", "section", "cards"]) == [(2, "order"), (3, "order")]
    assert codes(content, visuals=["cover", "agenda", "cards", "section", "cards"]) == []
    assert codes(content, visuals=["cover", "agenda", "section", "cards", "section"]) == [(5, "order")]
    assert codes(content, visuals=["cover", "section", "section", "cards", "cards"]) == [(2, "order")]


def test_inherited_placeholder_position_is_checked() -> None:
    prs = Presentation()
    slide = prs.slides.add_slide(prs.slide_layouts[5])  # 제목만: 제목 자리표시자는 xfrm이 없다
    slide.shapes.title.text = "아주 긴 제목 문장이 틀에서 물려받은 상자 크기를 넘도록 계속 이어지고 또 이어집니다 " * 3
    slide.shapes.title.text_frame.auto_size = MSO_AUTO_SIZE.NONE  # 마스터의 자동 줄임(normAutofit) 대신 고정 크기로
    assert slide.shapes.title._element.find(f".//{{{_A}}}xfrm") is None
    assert [c for _, c in codes(save(prs))] == ["overflow"]


def test_issues_are_sorted_by_slide_then_code() -> None:
    prs, (first, second) = new_deck(2)
    textbox(second, 22, 2, 6, 1.5, "{{밖}}", 12)  # off_slide 와 placeholder_token
    textbox(first, 2, 2, 14, 2, "한빛 사업")
    textbox(first, 22, 6, 6, 1.5, "밖", 12)
    items = check_deck(save(prs), banned_texts=["한빛 사업"], visuals=[])
    assert [(i["slide"], i["code"]) for i in items] == [
        (1, "off_slide"), (1, "old_text"), (2, "off_slide"), (2, "placeholder_token")]
    assert all(isinstance(i["detail"], str) and i["detail"] for i in items)


def test_rendered_deck_has_no_issues() -> None:
    visuals = ["cover", "agenda", "section", "cards", "icon_rows", "steps", "timeline", "compare", "grid", "kpi",
               "table", "chart", "requirements", "text"]
    result = render_deck(None, [spec(visual) for visual in visuals], title="제안서", closing_note="안내 문구")
    assert result.overflow == []
    assert check_deck(result.content, banned_texts=["한빛"], visuals=visuals) == []


def test_rendered_deck_with_template_patterns_has_no_issues() -> None:
    prs = Presentation()
    add_cards(prs)
    add_kpi(prs)
    template = make_template(save(prs), "pptx").content
    visuals = ["cover", "cards", "kpi", "steps", "text"]
    slides = [spec(visual) for visual in visuals]
    slides[1] = {**slides[1], "items": SPECS["cards"]["items"][:3]}
    result = render_deck(template, slides, title="제안서", closing_note="")
    assert result.overflow == []
    assert check_deck(result.content, banned_texts=["한빛"], visuals=visuals) == []


def test_rendered_deck_on_dark_master_has_no_issues() -> None:
    prs = Presentation()
    fill = prs.slide_masters[0].background.fill
    fill.solid()
    fill.fore_color.rgb = RGBColor(0x12, 0x18, 0x30)
    # 표지·장 구분은 틀 레이아웃의 제목 자리표시자를 쓰므로 어두운 마스터에서 글자색이 검정 그대로다(점검이 잡는다, 작업 7에서 고침).
    visuals = ["agenda", "cards", "steps", "kpi", "table", "text"]
    result = render_deck(save(prs), [spec(visual) for visual in visuals], title="제안서", closing_note="")
    assert result.overflow == []
    assert check_deck(result.content, banned_texts=[], visuals=visuals) == []
