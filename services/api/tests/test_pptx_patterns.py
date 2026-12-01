"""WO-N11 ③ 작업 3: 슬라이드 구성 유형 분류와 슬롯(설계 §5.3-B1).

합성 PPTX는 시험 안에서 python-pptx로 만든다(외부 파일 없음). 글자에는 모두 TOKEN을 넣어 템플릿에 옛 글자가
남는지 찾는다.
"""
from __future__ import annotations

import io

from PIL import Image
from pptx import Presentation
from pptx.chart.data import CategoryChartData
from pptx.enum.chart import XL_CHART_TYPE
from pptx.enum.shapes import MSO_CONNECTOR, MSO_SHAPE
from pptx.util import Inches, Pt

from daon2_user_api.authoring.pptx_patterns import PATTERN_TYPES, Slot, classify_slide, slots_of

TOKEN = "한빛"


def png(width: int, height: int) -> bytes:
    buffer = io.BytesIO()
    Image.new("RGB", (width, height), (30, 90, 160)).save(buffer, format="PNG")
    return buffer.getvalue()


def _slide(prs, title: str, layout: int = 5):  # type: ignore[no-untyped-def]
    slide = prs.slides.add_slide(prs.slide_layouts[layout])
    slide.shapes.title.text = f"{TOKEN} {title}"
    slide.notes_slide.notes_text_frame.text = f"{TOKEN} 발표 노트 {title}"
    return slide


def _text(slide, x: float, y: float, w: float, h: float, text: str, size: int):  # type: ignore[no-untyped-def]
    box = slide.shapes.add_textbox(Inches(x), Inches(y), Inches(w), Inches(h))
    box.text_frame.text = text
    for run in box.text_frame.paragraphs[0].runs:
        run.font.size = Pt(size)
    return box


def _shape(slide, kind, x: float, y: float, w: float, h: float, text: str | None = None):  # type: ignore[no-untyped-def]
    shape = slide.shapes.add_shape(kind, Inches(x), Inches(y), Inches(w), Inches(h))
    if text is not None:
        shape.text_frame.text = text
    return shape


def _chart(slide, x: float, y: float, w: float, h: float) -> None:  # type: ignore[no-untyped-def]
    data = CategoryChartData()
    data.categories = [f"{TOKEN} 1분기", f"{TOKEN} 2분기"]
    data.add_series(f"{TOKEN} 매출", (3.0, 5.0))
    slide.shapes.add_chart(XL_CHART_TYPE.COLUMN_CLUSTERED, Inches(x), Inches(y), Inches(w), Inches(h), data)


def add_cards(prs):  # type: ignore[no-untyped-def]
    slide = _slide(prs, "카드")
    for index, x in enumerate((0.5, 3.6, 6.7)):
        _shape(slide, MSO_SHAPE.ROUNDED_RECTANGLE, x, 2.0, 2.8, 3.5)
        _text(slide, x + 0.2, 2.2, 2.4, 0.6, f"{TOKEN} 카드 제목 {index}", 20)
        _text(slide, x + 0.2, 3.0, 2.4, 2.0, f"{TOKEN} 카드 설명 {index}", 14)
    return slide


def add_steps(prs, *, chart: bool = False):  # type: ignore[no-untyped-def]
    slide = _slide(prs, "단계")
    for index in range(4):
        _shape(slide, MSO_SHAPE.CHEVRON, 0.5 + index * 2.3, 2.3, 2.1, 1.2, f"{TOKEN} 단계 {index}")
    if chart:
        _chart(slide, 1.0, 4.2, 5.0, 2.8)
    return slide


def add_grid(prs):  # type: ignore[no-untyped-def]
    slide = _slide(prs, "격자")
    for x, y in ((0.5, 1.8), (5.3, 1.8), (0.5, 4.4), (5.3, 4.4)):
        _shape(slide, MSO_SHAPE.RECTANGLE, x, y, 4.2, 2.2, f"{TOKEN} 칸 {x} {y}")
    return slide


def add_kpi(prs, *, pictures: bool = False):  # type: ignore[no-untyped-def]
    slide = _slide(prs, "숫자")
    for x, value in ((0.5, "120억"), (3.6, "35%"), (6.7, "4.8배")):
        _text(slide, x, 1.9, 2.8, 1.3, value, 60)
        _text(slide, x, 3.3, 2.8, 0.6, f"{TOKEN} 지표 {value}", 14)
    if pictures:
        slide.shapes.add_picture(io.BytesIO(png(64, 40)), Inches(1.0), Inches(4.2), Inches(5.0), Inches(3.0))
        slide.shapes.add_picture(io.BytesIO(png(12, 12)), Inches(8.6), Inches(6.6), Inches(0.6), Inches(0.6))
    return slide


def add_table(prs):  # type: ignore[no-untyped-def]
    slide = _slide(prs, "표")
    table = slide.shapes.add_table(4, 3, Inches(0.5), Inches(1.7), Inches(9.0), Inches(5.0)).table
    for row in range(4):
        for col in range(3):
            table.cell(row, col).text = f"{TOKEN} 칸 {row}-{col}"
    return slide


def add_text(prs):  # type: ignore[no-untyped-def]
    slide = _slide(prs, "글", layout=1)
    slide.placeholders[1].text = f"{TOKEN} 본문 문장입니다"
    return slide


def add_photo(prs):  # type: ignore[no-untyped-def]
    slide = _slide(prs, "사진")
    slide.shapes.add_picture(io.BytesIO(png(80, 50)), Inches(1.0), Inches(1.8), Inches(8.0), Inches(5.0))
    return slide


def add_chart_only(prs):  # type: ignore[no-untyped-def]
    slide = _slide(prs, "차트")
    _chart(slide, 1.0, 1.8, 8.0, 5.0)
    return slide


def add_compare(prs):  # type: ignore[no-untyped-def]
    slide = _slide(prs, "비교")
    for x in (0.4, 5.2):
        _shape(slide, MSO_SHAPE.RECTANGLE, x, 1.8, 4.4, 5.0, f"{TOKEN} 비교 {x}")
    return slide


def add_timeline(prs):  # type: ignore[no-untyped-def]
    slide = _slide(prs, "연혁")
    slide.shapes.add_connector(MSO_CONNECTOR.STRAIGHT, Inches(0.5), Inches(4.0), Inches(9.5), Inches(4.0))
    for index in range(5):
        cx = 1.0 + index * 2.0
        _shape(slide, MSO_SHAPE.OVAL, cx - 0.15, 3.85, 0.3, 0.3)
        _text(slide, cx - 0.6, 3.2, 1.2, 0.5, f"{TOKEN} 20{index}0", 14)
        _text(slide, cx - 0.6, 4.4, 1.2, 1.0, f"{TOKEN} 일 {index}", 12)
    return slide


def add_icon_rows(prs):  # type: ignore[no-untyped-def]
    slide = _slide(prs, "아이콘 행")
    for index in range(3):
        y = 1.9 + index * 1.6
        _shape(slide, MSO_SHAPE.OVAL, 0.6, y + 0.2, 0.6, 0.6)
        _text(slide, 1.5, y, 7.5, 1.0, f"{TOKEN} 행 {index}", 18)
    return slide


def save(prs) -> bytes:  # type: ignore[no-untyped-def]
    buffer = io.BytesIO()
    prs.save(buffer)
    return buffer.getvalue()


def pattern_deck() -> bytes:
    """카드·갈매기형 4단계(차트 포함)·2×2·큰 숫자 3개(큰 사진·작은 아이콘 포함)·표·제목+본문·사진만·차트만."""
    prs = Presentation()
    add_cards(prs)
    add_steps(prs, chart=True)
    add_grid(prs)
    add_kpi(prs, pictures=True)
    add_table(prs)
    add_text(prs)
    add_photo(prs)
    add_chart_only(prs)
    return save(prs)


def test_classify_each_pattern() -> None:
    prs = Presentation()
    builders = [(add_cards, "cards"), (add_steps, "steps"), (add_grid, "grid"), (add_kpi, "kpi"), (add_table, "table"),
                (add_compare, "compare"), (add_timeline, "timeline"), (add_icon_rows, "icon_rows"),
                (add_photo, None), (add_chart_only, None)]
    slides = [builder(prs) for builder, _ in builders]
    assert [classify_slide(slide) for slide in slides] == [expected for _, expected in builders]
    assert PATTERN_TYPES == ("cards", "icon_rows", "steps", "timeline", "compare", "grid", "kpi", "table")
    # 저장했다 다시 열어도 같다(상속 위치·글자 크기를 파일에서 다시 푼다).
    reopened = Presentation(io.BytesIO(save(prs)))
    assert [classify_slide(slide) for slide in reopened.slides] == [expected for _, expected in builders]


def test_text_only_slide_is_not_pattern() -> None:
    prs = Presentation()
    assert classify_slide(add_text(prs)) is None
    blank = prs.slides.add_slide(prs.slide_layouts[6])
    assert classify_slide(blank) is None
    five = _slide(prs, "카드 다섯")  # 카드는 2~4개
    for index in range(5):
        _shape(five, MSO_SHAPE.RECTANGLE, 0.3 + index * 1.9, 2.0, 1.7, 3.0, f"{TOKEN} {index}")
    assert classify_slide(five) is None


def test_slots_of_cards_in_reading_order() -> None:
    prs = Presentation()
    slots = slots_of(add_cards(prs))
    assert all(isinstance(slot, Slot) for slot in slots)
    assert slots[0].role == "title" and slots[0].group is None
    assert [slot.order for slot in slots] == list(range(len(slots)))
    items = [slot for slot in slots if slot.group is not None]
    assert sorted({slot.group for slot in items}) == [0, 1, 2]
    for group in (0, 1, 2):
        roles = [slot.role for slot in items if slot.group == group]
        assert roles == ["item_title", "item_text"]
    titles = [slot for slot in items if slot.role == "item_title"]
    assert [slot.frame.x for slot in titles] == sorted(slot.frame.x for slot in titles)  # 왼→오른
    assert titles[0].font_pt == 20.0 and titles[0].frame.w == Inches(2.4)
    assert slots[0].frame.y < titles[0].frame.y  # 제목(레이아웃에서 물려받은 위치)이 위
    assert all(slot.font_name for slot in slots)


def test_slots_of_kpi_value_and_label() -> None:
    prs = Presentation()
    slots = slots_of(add_kpi(prs))
    items = [slot for slot in slots if slot.group is not None]
    assert sorted({slot.group for slot in items}) == [0, 1, 2]
    assert [slot.role for slot in items if slot.group == 1] == ["value", "label"]
    assert [slot.font_pt for slot in items if slot.role == "value"] == [60.0, 60.0, 60.0]


def test_kpi_numbers_in_cards_but_big_text_cards_are_cards() -> None:
    """반복 상자마다 큰 숫자가 하나씩이면 kpi, 반복 구조 안 큰 글자가 숫자가 아니면 cards."""
    prs = Presentation()
    numbers = _slide(prs, "숫자 카드")
    for x, value in ((0.5, "12%"), (3.6, "3배"), (6.7, "40건")):
        _shape(numbers, MSO_SHAPE.ROUNDED_RECTANGLE, x, 2.0, 2.8, 3.5)
        _text(numbers, x + 0.2, 2.3, 2.4, 1.2, value, 54)
        _text(numbers, x + 0.2, 3.8, 2.4, 0.8, f"{TOKEN} 설명", 14)
    assert classify_slide(numbers) == "kpi"
    big = _slide(prs, "큰 글자 카드")
    for x in (0.5, 3.6, 6.7):
        _shape(big, MSO_SHAPE.ROUNDED_RECTANGLE, x, 2.0, 2.8, 3.5)
        _text(big, x + 0.2, 2.3, 2.4, 1.2, f"{TOKEN} 전략", 40)
        _text(big, x + 0.2, 3.8, 2.4, 0.8, f"{TOKEN} 설명", 14)
    assert classify_slide(big) == "cards"


def test_slots_of_headline_textbox_is_title() -> None:
    """제목 자리표시자 없이 제목 줄 글 상자(위쪽·폭 넓은 큰 글 상자)를 쓰면 그 글 상자가 title이다.
    그 위에 작은 글자의 넓은 머리 글 상자(사업명 띠 등)가 있어도 그것은 label로 남는다."""
    prs = Presentation()
    slide = prs.slides.add_slide(prs.slide_layouts[6])
    _text(slide, 0.5, 0.1, 5.5, 0.3, f"{TOKEN} 2026 사업 제안", 12)
    _text(slide, 0.5, 0.6, 9.0, 0.9, f"{TOKEN} 사업 개요", 32)
    for index, x in enumerate((0.5, 3.6, 6.7)):
        _shape(slide, MSO_SHAPE.ROUNDED_RECTANGLE, x, 2.0, 2.8, 3.5)
        _text(slide, x + 0.2, 2.2, 2.4, 0.6, f"{TOKEN} 카드 제목 {index}", 20)
        _text(slide, x + 0.2, 3.0, 2.4, 2.0, f"{TOKEN} 카드 설명 {index}", 14)
    assert classify_slide(slide) == "cards"
    slots = slots_of(slide)
    titles = [slot for slot in slots if slot.role == "title"]
    assert len(titles) == 1 and titles[0].group is None and titles[0].font_pt == 32.0
    tag = [slot for slot in slots if slot.font_pt == 12.0]
    assert [(slot.role, slot.group) for slot in tag] == [("label", None)]


def test_slots_of_tag_and_footnote_not_in_groups() -> None:
    """카드 열 위 좁은 꼬리표와 아래 좁은 각주는 묶음 슬롯이 아니다(교차 방향으로 묶음 띠 밖)."""
    prs = Presentation()
    slide = add_cards(prs)
    _text(slide, 0.5, 0.05, 2.0, 0.3, f"{TOKEN} 01 개요", 10)
    _text(slide, 0.5, 6.9, 2.0, 0.3, f"{TOKEN} 출처", 9)
    slots = slots_of(slide)
    loose = [(slot.role, slot.group) for slot in slots if slot.font_pt in (9.0, 10.0)]
    assert loose == [("label", None), ("label", None)]
    texts = [slot for slot in slots if slot.role == "item_text"]
    assert sorted(slot.group for slot in texts) == [0, 1, 2]
    assert all(slot.frame.y == Inches(3.0) for slot in texts)  # 카드 설명 상자가 제자리 슬롯
