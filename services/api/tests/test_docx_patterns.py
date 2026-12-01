"""DOCX 패턴 찾기·보존(WO-N11 ④ 작업 1, 설계 §5.4-B·F).

합성 학습 DOCX는 시험 안에서 python-docx로 만든다(표 음영 w:shd·테두리 w:tcBorders 등은 XML로).
"""
from __future__ import annotations

import io
import zipfile

from docx import Document
from docx.enum.section import WD_SECTION
from docx.enum.text import WD_BREAK
from docx.opc.constants import RELATIONSHIP_TYPE as DRT
from docx.oxml import OxmlElement, parse_xml
from docx.oxml.ns import qn
from docx.shared import Cm
from PIL import Image

from daon2_user_api.authoring.docx_patterns import (
    DOCX_PATTERN_TYPES,
    Block,
    cover_roles,
    find_blocks,
    pattern_blocks,
)
from daon2_user_api.authoring.template_maker import make_template, template_info_bytes

W = "http://schemas.openxmlformats.org/wordprocessingml/2006/main"
NSDECL = (
    'xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main" '
    'xmlns:mc="http://schemas.openxmlformats.org/markup-compatibility/2006" '
    'xmlns:wp="http://schemas.openxmlformats.org/drawingml/2006/wordprocessingDrawing" '
    'xmlns:a="http://schemas.openxmlformats.org/drawingml/2006/main" '
    'xmlns:wps="http://schemas.microsoft.com/office/word/2010/wordprocessingShape" '
    'xmlns:wpg="http://schemas.microsoft.com/office/word/2010/wordprocessingGroup" '
    'xmlns:v="urn:schemas-microsoft-com:vml"'
)
GROUP_URI = "http://schemas.microsoft.com/office/word/2010/wordprocessingGroup"
PIC_URI = "http://schemas.openxmlformats.org/drawingml/2006/picture"


def png_bytes() -> bytes:
    buffer = io.BytesIO()
    Image.new("RGB", (8, 8), (30, 90, 160)).save(buffer, format="PNG")
    return buffer.getvalue()


def save(doc) -> bytes:  # type: ignore[no-untyped-def]
    buffer = io.BytesIO()
    doc.save(buffer)
    return buffer.getvalue()


def run_size(run, half_points: int, bold: bool = False) -> None:  # type: ignore[no-untyped-def]
    rpr = run._r.get_or_add_rPr()
    if bold:
        rpr.append(OxmlElement("w:b"))
    size = OxmlElement("w:sz")
    size.set(qn("w:val"), str(half_points))
    rpr.append(size)


def text_para(container, text: str, half_points: int | None = None, bold: bool = False, style=None):  # type: ignore[no-untyped-def]
    paragraph = container.add_paragraph(style=style) if style else container.add_paragraph()
    run = paragraph.add_run(text)
    if half_points is not None or bold:
        run_size(run, half_points or 22, bold)
    return paragraph


def shade(cell, fill: str) -> None:  # type: ignore[no-untyped-def]
    tcpr = cell._tc.get_or_add_tcPr()
    borders = parse_xml(f'<w:tcBorders {NSDECL}><w:top w:val="single" w:sz="12" w:color="1F4E79"/>'
                        f'<w:bottom w:val="single" w:sz="4" w:color="1F4E79"/></w:tcBorders>')
    tcpr.append(borders)
    shd = OxmlElement("w:shd")
    shd.set(qn("w:val"), "clear")
    shd.set(qn("w:color"), "auto")
    shd.set(qn("w:fill"), fill)
    tcpr.append(shd)


def cell_text(cell, text: str, half_points: int | None = None, bold: bool = False):  # type: ignore[no-untyped-def]
    paragraph = cell.paragraphs[0] if not cell.paragraphs[0].text and not cell.paragraphs[0].runs else cell.add_paragraph()
    run = paragraph.add_run(text)
    if half_points is not None or bold:
        run_size(run, half_points or 22, bold)
    return paragraph


TEXT_BOX = (
    f'<w:r {NSDECL}><mc:AlternateContent><mc:Choice Requires="wps"><w:drawing>'
    '<wp:anchor distT="0" distB="0" distL="0" distR="0" simplePos="0" relativeHeight="2" behindDoc="0" locked="0" '
    'layoutInCell="1" allowOverlap="1"><wp:simplePos x="0" y="0"/>'
    '<wp:positionH relativeFrom="page"><wp:posOffset>720000</wp:posOffset></wp:positionH>'
    '<wp:positionV relativeFrom="page"><wp:posOffset>7200000</wp:posOffset></wp:positionV>'
    '<wp:extent cx="5400000" cy="720000"/><wp:effectExtent l="0" t="0" r="0" b="0"/><wp:wrapNone/>'
    '<wp:docPr id="50" name="한빛 글상자"/><wp:cNvGraphicFramePr/>'
    '<a:graphic><a:graphicData uri="http://schemas.microsoft.com/office/word/2010/wordprocessingShape">'
    '<wps:wsp><wps:cNvSpPr txBox="1"/><wps:spPr><a:xfrm><a:off x="0" y="0"/><a:ext cx="5400000" cy="720000"/></a:xfrm>'
    '<a:prstGeom prst="rect"><a:avLst/></a:prstGeom></wps:spPr>'
    '<wps:txbx><w:txbxContent><w:p><w:r><w:t>한빛공사 사업부 글상자</w:t></w:r></w:p></w:txbxContent></wps:txbx>'
    '<wps:bodyPr/></wps:wsp></a:graphicData></a:graphic></wp:anchor></w:drawing></mc:Choice>'
    '<mc:Fallback><w:pict><v:shape><v:textbox><w:txbxContent><w:p><w:r><w:t>한빛공사 사업부 글상자</w:t></w:r></w:p>'
    '</w:txbxContent></v:textbox></v:shape></w:pict></mc:Fallback></mc:AlternateContent></w:r>'
)

STEP_GROUP = (
    f'<w:r {NSDECL}><w:drawing><wp:inline distT="0" distB="0" distL="0" distR="0">'
    '<wp:extent cx="5000000" cy="1200000"/><wp:docPr id="60" name="한빛 단계도"/>'
    f'<a:graphic><a:graphicData uri="{GROUP_URI}"><wpg:wgp><wpg:cNvGrpSpPr/><wpg:grpSpPr/>'
    '<wps:wsp><wps:cNvSpPr/><wps:spPr><a:prstGeom prst="chevron"><a:avLst/></a:prstGeom></wps:spPr>'
    '<wps:txbx><w:txbxContent><w:p><w:r><w:t>1단계 한빛 분석</w:t></w:r></w:p></w:txbxContent></wps:txbx>'
    '<wps:bodyPr/></wps:wsp></wpg:wgp></a:graphicData></a:graphic></wp:inline></w:drawing></w:r>'
)


def header_table(doc, *, photo: bool):  # type: ignore[no-untyped-def]
    table = doc.add_table(rows=3, cols=3)
    for column, title in enumerate(("구분", "한빛 현황", "개선")):
        cell = table.cell(0, column)
        shade(cell, "1F4E79")
        cell_text(cell, title, 22, bold=True)
    for row in (1, 2):
        for column in range(3):
            cell_text(table.cell(row, column), f"한빛 값 {row}-{column}")
    if photo:
        table.cell(1, 2).paragraphs[0].add_run().add_picture(io.BytesIO(png_bytes()), width=Cm(8))
    return table


def learning_docx() -> bytes:
    """표지 별도 구역 + 장 구분 페이지 + 1칸 제목 띠 + 1칸 요약 상자 + 3칸 숫자 행 + 머리 행 표(2개) + 도형 단계도
    + 큰 표지 그림 + 표 안 큰 사진 + 옛 회사명(한빛)."""
    doc = Document()
    # 표지
    text_para(doc, "문서번호 HB-2024-001 대외비", 18)
    doc.add_paragraph().add_run().add_picture(io.BytesIO(png_bytes()), width=Cm(10))
    text_para(doc, "한빛공사 차세대 시스템 구축 제안서", 56, bold=True)
    text_para(doc, "한빛 차세대 통합 플랫폼 사업", 36)
    doc.add_paragraph()._p.append(parse_xml(TEXT_BOX))
    text_para(doc, "2024. 5. 3.", 24)
    text_para(doc, "주식회사 한빛솔루션", 24)
    doc.add_section(WD_SECTION.NEW_PAGE)  # 표지 끝 문단에 표지 구역 w:sectPr
    cover = doc.sections[0]
    cover.different_first_page_header_footer = True
    cover.first_page_header.paragraphs[0].add_run("한빛 표지 머리말")
    cover.header.paragraphs[0].add_run("한빛 머리말")
    body_section = doc.sections[1]
    body_section.header.is_linked_to_previous = False
    body_section.header.paragraphs[0].add_run("한빛 본문 머리말")
    page_numbers = OxmlElement("w:pgNumType")
    page_numbers.set(qn("w:start"), "1")
    body_section._sectPr.append(page_numbers)
    # 장 구분 페이지
    doc.add_paragraph("Ⅰ. 한빛 사업 개요", style="Heading 1")
    text_para(doc, "사업의 배경과 목표")
    doc.add_paragraph().add_run().add_break(WD_BREAK.PAGE)
    # 본문
    band = doc.add_table(rows=1, cols=1)
    shade(band.cell(0, 0), "1F4E79")
    cell_text(band.cell(0, 0), "1. 한빛 사업 이해", 32, bold=True)
    for index in range(4):
        text_para(doc, f"한빛공사 고객의 본문 문단 {index}입니다. 사업 배경을 길게 설명합니다.")
    callout = doc.add_table(rows=1, cols=1)
    shade(callout.cell(0, 0), "F2F2F2")
    first = cell_text(callout.cell(0, 0), "한빛공사는 지난 5년간 시스템을 운영했습니다. ")
    cell_text(callout.cell(0, 0), "이번 사업은 노후 장비를 바꾸고 서비스를 통합합니다.")
    cell_text(callout.cell(0, 0), "그 결과 운영 비용을 줄이고 고객 만족을 높입니다.")
    doc.add_comment(first.runs[0], text="한빛 검토 메모", author="홍길동")
    link_id = doc.part.relate_to("https://www.hanbit-client.co.kr/a", DRT.HYPERLINK, is_external=True)
    link = OxmlElement("w:hyperlink")
    link.set(qn("r:id"), link_id)
    link.append(parse_xml(f'<w:r {NSDECL}><w:t>한빛 누리집</w:t></w:r>'))
    first._p.append(link)
    callout.cell(0, 0).add_paragraph()._p.append(parse_xml(STEP_GROUP))
    kpi = doc.add_table(rows=1, cols=3)
    for column, (value, label) in enumerate((("120억", "한빛 사업 예산"), ("35%", "비용 절감"), ("24개월", "사업 기간"))):
        cell = kpi.cell(0, column)
        cell_text(cell, value, 48, bold=True)
        cell_text(cell, label, 20)
    kpi.cell(0, 0).paragraphs[1].add_run().add_picture(io.BytesIO(png_bytes()), width=Cm(1))
    text_para(doc, "표 앞 본문 한빛 설명입니다.")
    header_table(doc, photo=True)
    text_para(doc, "다음 표 본문 한빛 설명입니다.")
    header_table(doc, photo=False)
    text_para(doc, "마지막 한빛 본문입니다.")
    return save(doc)


def body_of(content: bytes):  # type: ignore[no-untyped-def]
    doc = Document(io.BytesIO(content))
    return doc, doc.element.body


def leaked(content: bytes, needle: str) -> list[str]:
    archive = zipfile.ZipFile(io.BytesIO(content))
    forms = (needle.encode("utf-8"), needle.encode("utf-16-le"))
    return [name for name in archive.namelist()
            if needle in name or any(form in archive.read(name) for form in forms)]


def blocks_by_type(body) -> dict[str, list[list]]:  # type: ignore[no-untyped-def]
    found: dict[str, list[list]] = {}
    for kind, _, elements in pattern_blocks(body):
        found.setdefault(kind, []).append(elements)
    return found


def extents(elements) -> list[tuple[int, int]]:  # type: ignore[no-untyped-def]
    sizes = []
    for element in elements:
        for drawing in element.iter(qn("w:drawing")):
            data = drawing.find(".//" + qn("a:graphicData"))
            if data is not None and data.get("uri") == PIC_URI:
                extent = drawing[0].find(qn("wp:extent"))
                sizes.append((int(extent.get("cx")), int(extent.get("cy"))))
    return sizes


def test_find_blocks_each_type():
    doc, body = body_of(learning_docx())
    blocks = find_blocks(body, styles=doc.styles.element)
    assert all(isinstance(block, Block) for block in blocks)
    kinds = [block.kind for block in blocks]
    assert set(kinds) == set(DOCX_PATTERN_TYPES)
    assert kinds.count("table") == 2
    assert kinds.count("cover") == 1 and kinds.count("divider") == 1
    cover = next(block for block in blocks if block.kind == "cover")
    children = list(body)
    assert cover.start == 0
    assert children[cover.end - 1].find(qn("w:pPr") + "/" + qn("w:sectPr")) is not None  # 표지 구역 끝 문단까지
    divider = next(block for block in blocks if block.kind == "divider")
    assert divider.start == cover.end and divider.end - divider.start == 3
    assert [block.start for block in blocks] == sorted(block.start for block in blocks)


def test_hwp_style_title_band_not_callout():
    doc = Document()
    band = doc.add_table(rows=1, cols=1)  # 스타일 없이 직접 서식(굵게)한 1칸 제목 띠
    shade(band.cell(0, 0), "DCE6F2")
    cell_text(band.cell(0, 0), "Ⅱ. 추진 전략", bold=True)
    two = doc.add_table(rows=1, cols=1)  # 큰 글꼴 두 줄 제목 띠
    shade(two.cell(0, 0), "1F4E79")
    cell_text(two.cell(0, 0), "2. 사업 수행 방안", 32)
    cell_text(two.cell(0, 0), "세부 추진 계획", 28)
    box = doc.add_table(rows=1, cols=1)  # 같은 음영이지만 문장이 든 상자
    shade(box.cell(0, 0), "DCE6F2")
    cell_text(box.cell(0, 0), "이 사업은 기존 시스템의 한계를 넘어 통합 운영 체계를 만드는 것을 목표로 하며 단계별로 추진합니다.")
    for index in range(3):
        doc.add_paragraph(f"본문 {index}")
    doc2, body = body_of(save(doc))
    kinds = [block.kind for block in find_blocks(body, styles=doc2.styles.element)]
    assert kinds == ["title_band", "title_band", "callout"]


def test_make_template_keeps_patterns_without_text():
    content = learning_docx()
    result = make_template(content, "docx")
    doc, body = body_of(result.content)
    found = blocks_by_type(body)
    assert list(found) == list(DOCX_PATTERN_TYPES)
    assert len(found["table"]) == 1  # 같은 모양 표 두 개 → 대표 1개
    # 패턴 블록 외 본문 0: 북마크 표시·패턴 요소·마지막 w:sectPr만
    inside = {id(element) for _, _, elements in pattern_blocks(body) for element in elements}
    rest = [child for child in body if id(child) not in inside
            and child.tag not in (qn("w:bookmarkStart"), qn("w:bookmarkEnd"))]
    assert [child.tag for child in rest] == [qn("w:sectPr")]
    assert all(not node.text for node in body.iter(qn("w:t")))
    assert list(body.iter(qn("w:txbxContent")))  # 표지 글 상자는 남고 글자만 비움
    for tag in ("w:commentRangeStart", "w:commentRangeEnd", "w:commentReference", "w:hyperlink"):
        assert not list(body.iter(qn(tag))), tag
    assert not [data for data in body.iter(qn("a:graphicData")) if data.get("uri") == GROUP_URI]
    assert leaked(result.content, "한빛") == []
    assert leaked(result.content, "홍길동") == []
    # 장 구분 패턴은 새 쪽에서 시작한다
    divider = found["divider"][0]
    assert divider[0].find(qn("w:pPr") + "/" + qn("w:pageBreakBefore")) is not None


def test_cover_big_picture_kept_and_counted():
    result = make_template(learning_docx(), "docx")
    _, body = body_of(result.content)
    cover = blocks_by_type(body)["cover"][0]
    assert any(cx > 900000 for cx, _ in extents(cover))
    assert result.info["kept_cover_pictures"] == 1


def test_non_cover_big_picture_removed():
    result = make_template(learning_docx(), "docx")
    _, body = body_of(result.content)
    found = blocks_by_type(body)
    for kind in ("table", "kpi_row", "callout"):
        for elements in found[kind]:
            assert all(cx <= 900000 and cy <= 900000 for cx, cy in extents(elements)), kind
    assert extents(found["kpi_row"][0])  # 작은 아이콘은 남김
    assert result.info["removed_pictures"] >= 1
    assert result.info["kept_small_pictures"] >= 1


def test_cover_roles_bookmarked():
    content = learning_docx()
    original = Document(io.BytesIO(content)).element.body
    cover_block = next(block for block in find_blocks(original) if block.kind == "cover")
    before = cover_block.end - cover_block.start
    result = make_template(content, "docx")
    _, body = body_of(result.content)
    cover = blocks_by_type(body)["cover"][0]
    roles = cover_roles(cover)
    assert set(roles) == {"title", "subtitle", "author", "date"}
    assert all(paragraph.tag == qn("w:p") for paragraph in roles.values())
    sizes = {role: paragraph.find(".//" + qn("w:sz")).get(qn("w:val")) for role, paragraph in roles.items()}
    assert sizes["title"] == "56" and sizes["subtitle"] == "36"
    names = [mark.get(qn("w:name")) for element in cover for mark in element.iter(qn("w:bookmarkStart"))]
    assert sorted(names) == sorted(f"daon_pattern_cover_{role}" for role in ("title", "subtitle", "author", "date"))
    # 역할 없는 줄(문서번호)은 줄째 지움
    assert len([element for element in cover if element.tag == qn("w:p")]) == before - 1


def test_cover_section_properties_kept():
    result = make_template(learning_docx(), "docx")
    doc, body = body_of(result.content)
    cover = blocks_by_type(body)["cover"][0]
    section = cover[-1].find(qn("w:pPr") + "/" + qn("w:sectPr"))
    assert section is not None
    assert section.find(qn("w:titlePg")) is not None
    references = section.findall(qn("w:headerReference"))
    assert {reference.get(qn("w:type")) for reference in references} >= {"first", "default"}
    for reference in references:
        part = doc.part.related_parts[reference.get(qn("r:id"))]
        assert not [node.text for node in part.element.iter(qn("w:t")) if node.text]
    assert len(doc.sections) == 2
    assert doc.sections[0].different_first_page_header_footer
    assert doc.sections[1]._sectPr.find(qn("w:pgNumType")).get(qn("w:start")) == "1"


def test_info_has_docx_pattern_version():
    result = make_template(learning_docx(), "docx")
    info = result.info
    assert info["docx_pattern_version"] == 1
    assert [pattern["type"] for pattern in info["patterns"]] == list(DOCX_PATTERN_TYPES)
    assert {pattern["type"]: pattern["count"] for pattern in info["patterns"]}["table"] == 2
    assert all(set(pattern) == {"type", "count"} for pattern in info["patterns"])
    for key in ("styles", "removed_texts", "kept_pictures", "removed_pictures", "kept_small_pictures", "kept_cover_pictures"):
        assert key in info
    assert template_info_bytes(info) <= 8192


def test_reclean_keeps_bookmarked_patterns():
    first = make_template(learning_docx(), "docx")
    second = make_template(first.content, "docx")
    _, body1 = body_of(first.content)
    _, body2 = body_of(second.content)
    assert [(kind, n, len(elements)) for kind, n, elements in pattern_blocks(body2)] == \
        [(kind, n, len(elements)) for kind, n, elements in pattern_blocks(body1)]
    assert len(body2) == len(body1)
    cover = blocks_by_type(body2)["cover"][0]
    assert set(cover_roles(cover)) == {"title", "subtitle", "author", "date"}
    assert second.info["docx_pattern_version"] == 1
    assert second.info["kept_cover_pictures"] == 1
    assert [pattern["type"] for pattern in second.info["patterns"]] == list(DOCX_PATTERN_TYPES)


# ---------------------------------------------------------------- 검토 수정(1차)

def body_kinds(content: bytes) -> list[str]:
    doc, body = body_of(content)
    return [block.kind for block in find_blocks(body, styles=doc.styles.element)]


def wrap_in_sdt(doc, paragraphs, gallery: str):  # type: ignore[no-untyped-def]
    """본문 단계 내용 컨트롤(docPartGallery)로 문단들을 감싸 그 자리에 둔다."""
    sdt = parse_xml(f'<w:sdt {NSDECL}><w:sdtPr><w:alias w:val="한빛 표지"/><w:docPartObj>'
                    f'<w:docPartGallery w:val="{gallery}"/><w:docPartUnique/></w:docPartObj></w:sdtPr>'
                    '<w:sdtContent/></w:sdt>')
    paragraphs[0]._p.addprevious(sdt)
    content = sdt.find(qn("w:sdtContent"))
    for paragraph in paragraphs:
        content.append(paragraph._p)
    return sdt


def test_word_cover_page_sdt_found():
    doc = Document()
    title = text_para(doc, "한빛 차세대 제안서", 56, bold=True)
    date = text_para(doc, "2024. 5. 3.", 24)
    end = doc.add_paragraph()
    end.add_run().add_break(WD_BREAK.PAGE)
    wrap_in_sdt(doc, [title, date, end], "Cover Pages")
    toc_title = text_para(doc, "목차")
    toc_end = doc.add_paragraph()
    toc_end.add_run().add_break(WD_BREAK.PAGE)
    wrap_in_sdt(doc, [toc_title, toc_end], "Table of Contents")
    doc.add_paragraph("Ⅰ. 개요", style="Heading 1")
    text_para(doc, "개요 설명")
    doc.add_paragraph().add_run().add_break(WD_BREAK.PAGE)
    for index in range(3):
        text_para(doc, f"본문 {index} 한빛 설명")
    content = save(doc)
    doc2, body = body_of(content)
    blocks = find_blocks(body, styles=doc2.styles.element)
    # 표지 = sdt 하나, 목차 sdt 뒤 쪽 나누기도 경계 → 장 구분이 그 뒤에서 잡힌다
    assert [(block.kind, block.start, block.end) for block in blocks][:2] == [("cover", 0, 1), ("divider", 2, 5)]
    result = make_template(content, "docx")
    _, body = body_of(result.content)
    cover = blocks_by_type(body)["cover"][0]
    assert [element.tag for element in cover] == [qn("w:sdt")]
    assert set(cover_roles(cover)) == {"title", "date"}
    assert leaked(result.content, "한빛") == []


def test_bold_heading_with_plain_sentence_is_callout():
    doc = Document()
    for index in range(3):
        text_para(doc, f"본문 문단 {index}입니다. 길게 설명합니다.")
    box = doc.add_table(rows=1, cols=1)
    shade(box.cell(0, 0), "F2F2F2")
    cell_text(box.cell(0, 0), "핵심 요약", bold=True)
    cell_text(box.cell(0, 0), "운영 비용 30% 절감")
    assert body_kinds(save(doc)) == ["callout"]


def test_large_frame_table_not_callout():
    doc = Document()
    for index in range(3):
        text_para(doc, f"본문 문단 {index}입니다.")
    frame = doc.add_table(rows=1, cols=1)  # 한글 변환 문서의 본문 전체 틀 표
    for index in range(10):
        cell_text(frame.cell(0, 0), f"틀 안 긴 본문 문단 {index} 입니다. 설명을 이어 갑니다.")
    frame.cell(0, 0).add_table(rows=3, cols=3)
    long_box = doc.add_table(rows=1, cols=1)  # 중첩 표는 없지만 글자 줄이 너무 많음
    for index in range(7):
        cell_text(long_box.cell(0, 0), f"문장 {index}")
    big_text = doc.add_table(rows=1, cols=1)  # 줄은 적지만 글자가 300자 넘음
    cell_text(big_text.cell(0, 0), "가" * 310)
    assert body_kinds(save(doc)) == []


HLINK = ('<a:{tag} {ns} xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships" '
         'r:id="{rid}"/>')


def test_old_text_in_list_items_picture_links_and_smart_tags_removed():
    doc = Document()
    text_para(doc, "표지 제목", 56, bold=True)
    picture = doc.add_paragraph().add_run().add_picture(io.BytesIO(png_bytes()), width=Cm(10))
    link_id = doc.part.relate_to("https://www.old-hanbit.example/", DRT.HYPERLINK, is_external=True)
    doc_pr = picture._inline.find(qn("wp:docPr"))
    for tag in ("hlinkClick", "hlinkHover"):
        doc_pr.append(parse_xml(HLINK.format(tag=tag, ns=NSDECL, rid=link_id)))
    doc.add_paragraph().add_run().add_break(WD_BREAK.PAGE)
    for index in range(3):
        text_para(doc, f"본문 {index}")
    box = doc.add_table(rows=1, cols=1)
    shade(box.cell(0, 0), "F2F2F2")
    cell_text(box.cell(0, 0), "이 사업은 요약 상자 문장을 길게 설명합니다. 마흔 자를 넘도록 더 길게 씁니다.")
    paragraph = box.cell(0, 0).paragraphs[0]._p
    paragraph.append(parse_xml(
        f'<w:sdt {NSDECL}><w:sdtPr><w:dropDownList w:lastValue="한빛값"><w:listItem w:displayText="한빛드롭" '
        'w:value="한빛값"/></w:dropDownList></w:sdtPr><w:sdtContent><w:r><w:t>선택</w:t></w:r></w:sdtContent></w:sdt>'))
    paragraph.append(parse_xml(
        f'<w:sdt {NSDECL}><w:sdtPr><w:comboBox><w:listItem w:displayText="한빛콤보" w:value="한빛콤보값"/>'
        '</w:comboBox></w:sdtPr><w:sdtContent><w:r><w:t>고름</w:t></w:r></w:sdtContent></w:sdt>'))
    paragraph.append(parse_xml(
        f'<w:smartTag {NSDECL} w:uri="urn:x" w:element="place"><w:smartTagPr><w:attr w:name="n" w:val="한빛태그"/>'
        '</w:smartTagPr><w:r><w:t>장소</w:t></w:r></w:smartTag>'))
    result = make_template(save(doc), "docx")
    _, body = body_of(result.content)
    assert set(blocks_by_type(body)) == {"cover", "callout"}
    assert not list(body.iter(qn("w:smartTag")))
    assert list(body.iter(qn("w:sdt")))  # 내용 컨트롤 자체는 남기고 목록 항목만 지움
    assert not list(body.iter(qn("w:listItem")))
    assert not list(body.iter(qn("a:hlinkClick"))) and not list(body.iter(qn("a:hlinkHover")))
    assert result.info["kept_cover_pictures"] == 1
    assert leaked(result.content, "한빛") == []
    assert leaked(result.content, "hanbit") == []


def vml_picture(doc, style: str):  # type: ignore[no-untyped-def]
    """VML 그림(w:pict/v:shape/v:imagedata) 런. 크기는 v:shape style로."""
    image_id, _ = doc.part.get_or_add_image(io.BytesIO(png_bytes()))
    return parse_xml(
        f'<w:r {NSDECL} xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships"><w:pict>'
        f'<v:shape style="{style}"><v:imagedata r:id="{image_id}"/></v:shape></w:pict></w:r>')


def test_vml_picture_follows_size_rule():
    doc = Document()
    for index in range(3):
        text_para(doc, f"본문 문단 {index}입니다.")
    box = doc.add_table(rows=1, cols=1)
    shade(box.cell(0, 0), "F2F2F2")
    cell_text(box.cell(0, 0), "요약 상자 문장이 들어 있는 상자로 마흔 자를 넘는 긴 문장을 둡니다. 더 깁니다.")
    paragraph = box.cell(0, 0).add_paragraph()._p
    paragraph.append(vml_picture(doc, "width:20pt;height:20pt"))   # 작은 아이콘 → 남김
    paragraph.append(vml_picture(doc, "width:300pt;height:200pt"))  # 큰 그림 → 뺌
    paragraph.append(vml_picture(doc, "position:absolute"))          # 크기 모름 → 뺌
    result = make_template(save(doc), "docx")
    _, body = body_of(result.content)
    callout = blocks_by_type(body)["callout"][0]
    styles = [shape.get("style") for element in callout
              for shape in element.iter("{urn:schemas-microsoft-com:vml}shape")]
    assert styles == ["width:20pt;height:20pt"]
    assert result.info["kept_small_pictures"] == 1
    assert result.info["removed_pictures"] == 2


def test_find_failure_logged(monkeypatch, caplog):
    import logging

    from daon2_user_api.authoring import template_maker

    def broken(*args, **kwargs):  # type: ignore[no-untyped-def]
        raise ValueError("bad body")

    monkeypatch.setattr(template_maker, "find_blocks", broken)
    with caplog.at_level(logging.WARNING):
        result = make_template(learning_docx(), "docx")
    assert "AUTHORING_DOCX_PATTERN_FIND_FAILED" in caplog.text
    assert result.info["patterns"] == []
