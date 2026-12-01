"""WO-N11 ③ 작업 4: 같은 파일 안 슬라이드 복제(설계 §5.3-C, OfficeCLI CloneSlide 옮김).

합성 PPTX는 시험 안에서 python-pptx로 만든다(외부 파일 없음).
"""
from __future__ import annotations

import io

from lxml import etree
from pptx import Presentation
from pptx.enum.shapes import MSO_CONNECTOR, MSO_SHAPE
from pptx.util import Inches

from daon2_user_api.authoring.pptx_clone import clone_slide
from test_pptx_patterns import _chart, _slide, png, save

_P = "http://schemas.openxmlformats.org/presentationml/2006/main"
_A = "http://schemas.openxmlformats.org/drawingml/2006/main"
_R = "http://schemas.openxmlformats.org/officeDocument/2006/relationships"
_NOTES = "http://schemas.openxmlformats.org/officeDocument/2006/relationships/notesSlide"


def _ids(slide) -> list[int]:  # type: ignore[no-untyped-def]
    tree = slide._element.find(f"{{{_P}}}cSld/{{{_P}}}spTree")
    root = tree.find(f"{{{_P}}}nvGrpSpPr/{{{_P}}}cNvPr")
    return [int(node.get("id")) for node in tree.iter(f"{{{_P}}}cNvPr") if node is not root]


def _rel_refs(slide) -> list[str]:  # type: ignore[no-untyped-def]
    return [value for node in slide._element.iter() for key, value in node.attrib.items()
            if etree.QName(key).namespace == _R]


def _connected_deck() -> bytes:
    """그림(r:embed)·외부 링크(r:id)·묶음·양 끝이 도형에 붙은 커넥터·노트가 있는 슬라이드 하나."""
    prs = Presentation()
    slide = _slide(prs, "복제 원본")
    left = slide.shapes.add_shape(MSO_SHAPE.RECTANGLE, Inches(0.5), Inches(2.0), Inches(2.0), Inches(1.0))
    right = slide.shapes.add_shape(MSO_SHAPE.RECTANGLE, Inches(6.0), Inches(2.0), Inches(2.0), Inches(1.0))
    connector = slide.shapes.add_connector(MSO_CONNECTOR.STRAIGHT, 0, 0, 0, 0)
    connector.begin_connect(left, 3)
    connector.end_connect(right, 1)
    slide.shapes.add_picture(io.BytesIO(png(12, 12)), Inches(8.6), Inches(6.6), Inches(0.6), Inches(0.6))
    group = slide.shapes.add_group_shape()
    group.shapes.add_shape(MSO_SHAPE.OVAL, Inches(1.0), Inches(4.5), Inches(0.5), Inches(0.5))
    group.shapes.add_shape(MSO_SHAPE.OVAL, Inches(2.0), Inches(4.5), Inches(0.5), Inches(0.5))
    link = slide.shapes.add_textbox(Inches(3.0), Inches(5.5), Inches(3.0), Inches(0.5))
    link.text_frame.text = "링크"
    link.text_frame.paragraphs[0].runs[0].hyperlink.address = "https://example.com/"
    return save(prs)


def test_clone_slide_ids_unique_and_rels_valid() -> None:
    prs = Presentation(io.BytesIO(_connected_deck()))
    source = prs.slides[0]
    clone = clone_slide(prs, source)
    assert len(prs.slides) == 2 and prs.slides[1] == clone

    reopened = Presentation(io.BytesIO(save(prs)))
    original, copied = reopened.slides
    for slide in (original, copied):
        ids = _ids(slide)
        assert len(ids) == len(set(ids))  # 슬라이드 안 cNvPr id 중복 없음
        refs = _rel_refs(slide)
        assert refs and all(ref in slide.part.rels for ref in refs)  # 모든 r:embed·r:id가 관계에 있음
    assert not set(_ids(original)) & set(_ids(copied))  # 원본과 겹치지 않게 새로 매김
    assert copied.slide_layout.part is original.slide_layout.part  # 레이아웃 관계 유지
    assert not any(rel.reltype == _NOTES for rel in copied.part.rels.values())  # 노트는 만들지 않음

    # 커넥터 양 끝은 복제본 안의 같은 자리 도형을 가리킨다.
    def ends(slide):  # type: ignore[no-untyped-def]
        by_id = {int(node.get("id")): index for index, node in enumerate(slide._element.iter(f"{{{_P}}}cNvPr"))}
        found = [int(node.get("id")) for name in ("stCxn", "endCxn") for node in slide._element.iter(f"{{{_A}}}{name}")]
        return [by_id[value] for value in found]

    assert ends(copied) == ends(original) and len(ends(copied)) == 2
    # 그림은 같은 파트를 함께 쓴다.
    images = [{rel.target_part.partname for rel in slide.part.rels.values() if rel.reltype.endswith("/image")}
              for slide in (original, copied)]
    assert images[0] == images[1] and len(images[0]) == 1
    links = [rel.target_ref for rel in copied.part.rels.values() if rel.is_external]
    assert links == ["https://example.com/"]


def test_clone_deep_copies_chart_part() -> None:
    prs = Presentation()
    slide = _slide(prs, "차트")
    _chart(slide, 1.0, 1.8, 8.0, 5.0)
    prs = Presentation(io.BytesIO(save(prs)))
    clone_slide(prs, prs.slides[0])

    reopened = Presentation(io.BytesIO(save(prs)))
    original, copied = reopened.slides
    charts = [[shape.chart for shape in slide.shapes if shape.has_chart][0] for slide in (original, copied)]
    assert charts[0].part.partname != charts[1].part.partname  # 차트 파트는 깊은 복사
    workbooks = [chart.part.chart_workbook.xlsx_part for chart in charts]
    assert workbooks[0].partname != workbooks[1].partname  # 포함 통합 문서도 따로
    assert workbooks[0].blob == workbooks[1].blob
    assert list(charts[1].plots[0].categories) == list(charts[0].plots[0].categories)
    assert all(ref in copied.part.rels for ref in _rel_refs(copied))

    # 복제본 차트를 바꿔도 원본은 그대로다.
    from pptx.chart.data import CategoryChartData

    data = CategoryChartData()
    data.categories = ["가", "나"]
    data.add_series("새 계열", (1.0, 2.0))
    charts[1].replace_data(data)
    again = Presentation(io.BytesIO(save(reopened)))
    first = [shape.chart for shape in again.slides[0].shapes if shape.has_chart][0]
    assert first.plots[0].series[0].name != "새 계열"
