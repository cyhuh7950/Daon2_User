"""WO-N11 ③ 작업 4: 패턴 슬라이드 채우기(설계 §5.3-C).

패턴 슬라이드는 합성 PPTX를 `make_template`에 넣어 얻는다(실제 흐름과 같게 글자를 비우고 유형 표지를 단다).
"""
from __future__ import annotations

import io

from lxml import etree
from pptx import Presentation
from pptx.dml.color import RGBColor
from pptx.enum.shapes import MSO_CONNECTOR, MSO_SHAPE
from pptx.util import Inches, Pt

from daon2_user_api.authoring.pptx_clone import clone_slide
from daon2_user_api.authoring.pptx_fill import fill_pattern
from daon2_user_api.authoring.pptx_patterns import pattern_type_of, slots_of
from daon2_user_api.authoring.template_maker import make_template
from test_pptx_patterns import TOKEN, _shape, _slide, _text, save

_A = "http://schemas.openxmlformats.org/drawingml/2006/main"
RED = RGBColor(0xC0, 0x00, 0x00)


def _cards_deck(count: int = 3) -> bytes:
    """제목 자리표시자 + 둥근 사각형 카드 count개(카드 제목 20pt 빨강, 설명 14pt)."""
    prs = Presentation()
    slide = _slide(prs, "카드")
    width = (9.0 - 0.3 * (count - 1)) / count
    for index in range(count):
        x = 0.5 + index * (width + 0.3)
        _shape(slide, MSO_SHAPE.ROUNDED_RECTANGLE, x, 2.0, width, 3.5)
        title = _text(slide, x + 0.2, 2.2, width - 0.4, 0.6, f"{TOKEN} 카드 제목 {index}", 20)
        title.text_frame.paragraphs[0].runs[0].font.color.rgb = RED
        _text(slide, x + 0.2, 3.0, width - 0.4, 2.0, f"{TOKEN} 카드 설명 {index}", 14)
    return save(prs)


def _pattern(content: bytes):  # type: ignore[no-untyped-def]
    """템플릿을 만들고 첫 패턴 슬라이드를 복제해 (prs, 복제본)을 돌려준다."""
    prs = Presentation(io.BytesIO(make_template(content, "pptx").content))
    assert pattern_type_of(prs.slides[0]) is not None
    return prs, clone_slide(prs, prs.slides[0])


def _texts(slide) -> list[str]:  # type: ignore[no-untyped-def]
    return [node.text or "" for node in slide._element.iter(f"{{{_A}}}t")]


def _boxes(slide, kind=MSO_SHAPE.ROUNDED_RECTANGLE):  # type: ignore[no-untyped-def]
    return sorted((shape for shape in slide.shapes if shape.shape_type == 1 and shape.auto_shape_type == kind),
                  key=lambda shape: shape.left)


ITEMS = [{"title": "빠른 착수", "text": "계약 뒤 2주 안에 시작합니다"},
         {"title": "검증된 인력", "text": "같은 사업 경험 5년 이상"},
         {"title": "안정 운영", "text": "무중단 전환 계획"}]


def test_fill_sets_text_keeps_format() -> None:
    prs, slide = _pattern(_cards_deck(3))
    assert fill_pattern(slide, {"headline": "세 가지 강점으로 위험을 줄입니다", "visual": "cards", "items": ITEMS})

    reopened = Presentation(io.BytesIO(save(prs)))
    filled = reopened.slides[1]
    assert filled.shapes.title.text_frame.text == "세 가지 강점으로 위험을 줄입니다"
    slots = slots_of(filled)
    by_role = {(slot.role, slot.group): slot for slot in slots}
    assert by_role[("item_title", 1)].font_pt == 20.0 and by_role[("item_text", 1)].font_pt == 14.0
    titles = [shape for shape in filled.shapes if shape.has_text_frame and shape.text_frame.text in
              {item["title"] for item in ITEMS}]
    assert sorted(shape.text_frame.text for shape in titles) == sorted(item["title"] for item in ITEMS)
    for shape in titles:
        paragraphs = shape.text_frame.paragraphs
        assert len(paragraphs) == 1 and len(paragraphs[0].runs) == 1
        run = paragraphs[0].runs[0]
        assert run.font.size == Pt(20) and run.font.color.rgb == RED  # 슬롯 서식 유지
    bodies = {shape.text_frame.text for shape in filled.shapes if shape.has_text_frame}
    assert {item["text"] for item in ITEMS} <= bodies
    assert pattern_type_of(filled) is None  # 채운 슬라이드는 패턴 원본으로 보이지 않는다
    assert pattern_type_of(reopened.slides[0]) == "cards"  # 원본 패턴은 그대로


def test_fill_removes_extra_groups_and_respaces() -> None:
    # 3묶음 패턴에 항목 2개 → 묶음 2개, 원래 묶음 간격을 유지한 채 원래 범위(첫 묶음 왼쪽~마지막 묶음 오른쪽)의 가운데로 모은다.
    prs, slide = _pattern(_cards_deck(3))
    before = _boxes(slide)
    left, right, width = before[0].left, before[-1].left + before[-1].width, before[0].width
    original_gap = before[1].left - (before[0].left + before[0].width)
    assert fill_pattern(slide, {"headline": "두 가지", "items": ITEMS[:2]})
    boxes = _boxes(slide)
    assert len(boxes) == 2 and all(box.width == width for box in boxes)
    assert abs(boxes[1].left - (boxes[0].left + boxes[0].width) - original_gap) <= 1  # 가운데 큰 구멍이 없다
    assert abs((boxes[0].left + boxes[-1].left + boxes[-1].width) / 2 - (left + right) / 2) <= 1  # 가운데 정렬
    assert boxes[0].left > left
    assert len({slot.group for slot in slots_of(slide) if slot.group is not None}) == 2
    # 카드 안 글 상자도 카드와 함께 옮겨진다.
    for box, item in zip(boxes, ITEMS[:2]):
        inside = [shape.text_frame.text for shape in slide.shapes if shape.has_text_frame and shape.text_frame.text
                  and box.left <= shape.left < box.left + box.width and shape.top >= box.top]
        assert inside == [item["title"], item["text"]]

    # 4묶음 패턴에 항목 3개 → 간격이 원래와 같고 가운데.
    prs, slide = _pattern(_cards_deck(4))
    before = _boxes(slide)
    original_gap = before[1].left - (before[0].left + before[0].width)
    middle = (before[0].left + before[-1].left + before[-1].width) / 2  # 채우기 전에 읽는다(도형 객체는 XML을 따라감)
    assert fill_pattern(slide, {"headline": "세 가지", "items": ITEMS})
    boxes = _boxes(slide)
    assert len(boxes) == 3
    gaps = [b.left - (a.left + a.width) for a, b in zip(boxes, boxes[1:])]
    assert all(abs(gap - original_gap) <= 1 for gap in gaps)
    assert abs((boxes[0].left + boxes[-1].left + boxes[-1].width) / 2 - middle) <= 1
    reopened = Presentation(io.BytesIO(save(prs)))
    assert len(_boxes(reopened.slides[1])) == 3


def test_fill_removes_links_with_steps() -> None:
    """단계 사이 화살표 커넥터는 지운 단계의 것만 빠지고, 남은 것은 단계 사이로 옮겨진다."""
    prs = Presentation()
    slide = _slide(prs, "단계")
    for index in range(4):
        x = 0.5 + index * 2.4
        _shape(slide, MSO_SHAPE.RECTANGLE, x, 2.5, 1.8, 1.2, f"{TOKEN} 단계 {index}")
        if index:
            slide.shapes.add_connector(MSO_CONNECTOR.STRAIGHT, Inches(x - 0.5), Inches(3.1), Inches(x - 0.1), Inches(3.1))
    prs, clone = _pattern(save(prs))
    assert pattern_type_of(clone) == "steps"
    assert fill_pattern(clone, {"headline": "세 단계", "items": [{"title": "분석"}, {"title": "설계"}, {"title": "구축"}]})
    boxes = _boxes(clone, MSO_SHAPE.RECTANGLE)
    links = sorted((shape for shape in clone.shapes if shape.shape_type == 9 or "Connector" in type(shape).__name__),
                   key=lambda shape: shape.left)
    assert [box.text_frame.text for box in boxes] == ["분석", "설계", "구축"]
    assert len(links) == 2
    for link, (a, b) in zip(links, zip(boxes, boxes[1:])):
        assert a.left + a.width <= link.left and link.left + link.width <= b.left


def test_fill_falls_back_when_items_exceed_pattern() -> None:
    prs, slide = _pattern(_cards_deck(3))
    before = etree.tostring(slide._element)
    items = [{"title": f"항목 {index}", "text": "설명"} for index in range(5)]
    assert fill_pattern(slide, {"headline": "다섯 가지", "items": items}) is False
    assert etree.tostring(slide._element) == before  # 실패하면 슬라이드 XML을 건드리지 않는다(저장 시각과 무관)


def test_fill_clears_unfilled_runs() -> None:
    """옛 글자가 남은 슬라이드(템플릿을 거치지 않음)에서도 채우지 않은 런은 모두 빈 글자가 된다."""
    prs = Presentation(io.BytesIO(_cards_deck(3)))
    slide = prs.slides[0]
    _text(slide, 0.5, 6.9, 6.0, 0.4, f"{TOKEN} 출처 각주", 9)  # 묶음 밖 라벨
    table = slide.shapes.add_table(1, 2, Inches(7.0), Inches(6.8), Inches(2.5), Inches(0.5)).table
    table.cell(0, 0).text = f"{TOKEN} 칸"
    two = slide.shapes.add_textbox(Inches(0.5), Inches(5.8), Inches(1.0), Inches(0.4)).text_frame
    two.text = f"{TOKEN} 첫 문단"
    two.add_paragraph().text = f"{TOKEN} 둘째 문단"
    assert fill_pattern(slide, {"headline": "새 제목", "items": [{"title": "하나", "text": "설명 하나"}]})
    texts = _texts(slide)
    assert not any(TOKEN in text for text in texts)
    assert {"새 제목", "하나", "설명 하나"} <= set(texts)
    assert len(_boxes(slide)) == 1


def test_fill_kpi_value_and_label() -> None:
    """kpi: value는 숫자 자리, 항목 title은 value와 짝인 label 자리에 들어간다. 남은 묶음은 원래 간격으로 가운데에 모은다."""
    from test_pptx_patterns import add_kpi

    prs = Presentation()
    add_kpi(prs)
    prs, slide = _pattern(save(prs))
    assert pattern_type_of(slide) == "kpi"
    assert fill_pattern(slide, {"headline": "숫자로 본 성과", "items": [{"value": "120억", "title": "매출"},
                                                                    {"value": "35%", "title": "비용 절감"}]})
    shapes = [shape for shape in slide.shapes if shape.has_text_frame and not shape.is_placeholder]
    pairs = sorted((shape.left, shape.top, shape.text_frame.text) for shape in shapes)
    assert [text for _, _, text in pairs] == ["120억", "매출", "35%", "비용 절감"]
    # 원래 간격(0.3in)을 유지한 채 0.5~9.5in 범위의 가운데로: 2.05in·5.15in
    assert abs(pairs[0][0] - Inches(2.05)) <= 1 and abs(pairs[2][0] - Inches(5.15)) <= 1


def test_fill_keeps_tag_footnote_and_logo() -> None:
    """꼬리표·각주는 묶음 밖이라 비워지기만 하고 남는다. 카드 설명은 제 상자에, 오른쪽 아래 작은 로고는 지우지 않는다."""
    from test_pptx_patterns import png

    prs = Presentation(io.BytesIO(_cards_deck(3)))
    slide = prs.slides[0]
    _text(slide, 0.5, 0.05, 2.0, 0.3, f"{TOKEN} 01 개요", 10)
    _text(slide, 0.5, 6.9, 2.0, 0.3, f"{TOKEN} 출처", 9)
    slide.shapes.add_picture(io.BytesIO(png(12, 12)), Inches(8.6), Inches(6.7), Inches(0.6), Inches(0.6))
    prs, clone = _pattern(save(prs))
    assert fill_pattern(clone, {"headline": "두 가지", "items": ITEMS[:2]})
    by_top = {round(shape.top / 914400, 2): shape for shape in clone.shapes if shape.has_text_frame}
    assert by_top[0.05].text_frame.text == "" and by_top[6.9].text_frame.text == ""  # 남고 비워짐
    descriptions = sorted((shape.left, shape.text_frame.text) for shape in clone.shapes
                          if shape.has_text_frame and shape.top == Inches(3.0))
    assert [text for _, text in descriptions] == [item["text"] for item in ITEMS[:2]]
    assert sum(1 for shape in clone.shapes if shape.shape_type == 13) == 1  # 로고 남음


def test_fill_table_pattern() -> None:
    """표 패턴: 열 수가 같고 행 수가 표 이하면 칸을 채우고 남는 행을 지운다. 아니면 False(슬라이드 그대로)."""
    from test_pptx_patterns import add_table

    prs = Presentation()
    add_table(prs)  # 4행 3열
    prs, slide = _pattern(save(prs))
    assert pattern_type_of(slide) == "table"
    before = save(prs)
    assert fill_pattern(slide, {"headline": "표", "table": {"columns": ["가", "나"], "rows": [["1", "2"]]}}) is False
    assert fill_pattern(slide, {"headline": "표", "table": {"columns": ["가", "나", "다"],
                                                            "rows": [["1", "2", "3"]] * 4}}) is False
    assert fill_pattern(slide, {"headline": "표"}) is False
    assert save(prs) == before
    spec = {"columns": ["구분", "현재", "개선"], "rows": [["속도", "3일", "1일"], ["비용", "100", "70"]]}
    assert fill_pattern(slide, {"headline": "개선 효과", "table": spec})
    frame = [shape for shape in slide.shapes if shape.has_table][0]
    table = frame.table
    assert len(table.rows) == 3
    assert [[cell.text for cell in row.cells] for row in table.rows] == [spec["columns"], *spec["rows"]]
    assert frame.height == sum(row.height for row in table.rows)
    assert slide.shapes.title.text_frame.text == "개선 효과"
    assert not any(TOKEN in text for text in _texts(slide))


def test_fill_title_only_groups_keep_description_as_second_paragraph() -> None:
    """실서버 1차 D3: 2×2 패턴은 칸마다 글 상자 하나(item_text)뿐이다. 제목 문단(슬롯 서식)과 설명 문단(같은 글꼴·크기)
    두 문단으로 넣고 설명을 버리지 않는다."""
    from test_pptx_patterns import add_grid

    prs = Presentation()
    add_grid(prs)
    prs, slide = _pattern(save(prs))
    assert pattern_type_of(slide) == "grid"
    items = [{"title": f"강점 {i}", "text": f"설명 문장 {i}입니다"} for i in range(4)]
    assert fill_pattern(slide, {"headline": "네 가지 강점", "items": items})
    boxes = [shape for shape in slide.shapes if shape.has_text_frame and shape.text_frame.text.startswith("강점")]
    assert len(boxes) == 4
    for box in boxes:
        paragraphs = box.text_frame.paragraphs
        assert len(paragraphs) == 2
        index = int(paragraphs[0].text.split()[-1])
        assert paragraphs[0].text == f"강점 {index}" and paragraphs[1].text == f"설명 문장 {index}입니다"
        title_run, text_run = paragraphs[0].runs[0]._r, paragraphs[1].runs[0]._r
        title_rpr, text_rpr = title_run.find(f"{{{_A}}}rPr"), text_run.find(f"{{{_A}}}rPr")
        assert (title_rpr is None) == (text_rpr is None)
        if title_rpr is not None:  # 같은 글꼴·크기(설명은 굵게 아님)
            assert title_rpr.get("sz") == text_rpr.get("sz")
            assert text_rpr.get("b") in (None, "0")
    assert not any(TOKEN in text for text in _texts(slide))
    # 제목만 있거나 설명만 있으면 문단 하나
    prs2 = Presentation()
    add_grid(prs2)
    prs2, slide2 = _pattern(save(prs2))
    only = [{"title": "", "text": f"설명만 {i}"} for i in range(4)]
    assert fill_pattern(slide2, {"headline": "h", "items": only})
    texts = [shape.text_frame.text for shape in slide2.shapes if shape.has_text_frame and "설명만" in shape.text_frame.text]
    assert sorted(texts) == [f"설명만 {i}" for i in range(4)]
