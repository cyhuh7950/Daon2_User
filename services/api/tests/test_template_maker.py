"""학습 문서로 내용 없는 템플릿 만들기(WO-N11 ③-0 작업 1)."""
from __future__ import annotations

import io
import re
import unittest
import zipfile

from docx import Document
from docx.oxml import OxmlElement
from docx.oxml.ns import qn
from docx.shared import Cm
from lxml import etree
from PIL import Image
from pptx import Presentation
from pptx.enum.shapes import PP_PLACEHOLDER
from pptx.oxml.shapes.picture import CT_Picture
from pptx.util import Inches

from daon2_user_api.authoring.docx_patterns import pattern_blocks
from daon2_user_api.authoring.template_maker import (
    TemplateResult,
    make_template,
    template_info_bytes,
)
from daon2_user_api.source_ingest import SourceRejected

PPTX_TEMPLATE_MAIN = "application/vnd.openxmlformats-officedocument.presentationml.template.main+xml"
DOCX_TEMPLATE_MAIN = "application/vnd.openxmlformats-officedocument.wordprocessingml.template.main+xml"
PPTX_MAIN = "application/vnd.openxmlformats-officedocument.presentationml.presentation.main+xml"
DOCX_MAIN = "application/vnd.openxmlformats-officedocument.wordprocessingml.document.main+xml"
TYPES_NS = "http://schemas.openxmlformats.org/package/2006/content-types"
REL_NS = "http://schemas.openxmlformats.org/package/2006/relationships"
P_NS = "http://schemas.openxmlformats.org/presentationml/2006/main"
A_NS = "http://schemas.openxmlformats.org/drawingml/2006/main"
RT = "http://schemas.openxmlformats.org/officeDocument/2006/relationships"


def png_bytes() -> bytes:
    buffer = io.BytesIO()
    Image.new("RGB", (8, 8), (200, 30, 30)).save(buffer, format="PNG")
    return buffer.getvalue()


def save_pptx(prs) -> bytes:  # type: ignore[no-untyped-def]
    buffer = io.BytesIO()
    prs.save(buffer)
    return buffer.getvalue()


def save_docx(doc) -> bytes:  # type: ignore[no-untyped-def]
    buffer = io.BytesIO()
    doc.save(buffer)
    return buffer.getvalue()


def rewrite_zip(content: bytes, *, add: dict[str, bytes | str] | None = None,
                edit: dict[str, object] | None = None) -> bytes:
    """zip 항목을 더하거나(add) 바꾼다(edit: 이름 → 원래 바이트를 받아 새 바이트를 돌려주는 함수)."""
    source = zipfile.ZipFile(io.BytesIO(content))
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as target:
        for info in source.infolist():
            data = source.read(info)
            if edit and info.filename in edit:
                data = edit[info.filename](data)  # type: ignore[operator]
            target.writestr(info.filename, data)
        for name, data in (add or {}).items():
            target.writestr(name, data)
    return buffer.getvalue()


def add_override(part_name: str, content_type: str):  # type: ignore[no-untyped-def]
    def apply(raw: bytes) -> bytes:
        root = etree.fromstring(raw)
        element = etree.SubElement(root, f"{{{TYPES_NS}}}Override")
        element.set("PartName", part_name)
        element.set("ContentType", content_type)
        return etree.tostring(root, xml_declaration=True, encoding="UTF-8", standalone=True)
    return apply


def add_rel(rel_id: str, rel_type: str, target: str):  # type: ignore[no-untyped-def]
    def apply(raw: bytes) -> bytes:
        root = etree.fromstring(raw)
        element = etree.SubElement(root, f"{{{REL_NS}}}Relationship")
        element.set("Id", rel_id)
        element.set("Type", rel_type)
        element.set("Target", target)
        return etree.tostring(root, xml_declaration=True, encoding="UTF-8", standalone=True)
    return apply


def chain(*functions):  # type: ignore[no-untyped-def]
    def apply(raw: bytes) -> bytes:
        for function in functions:
            raw = function(raw)
        return raw
    return apply


def set_main_type(content: bytes, part_name: str, content_type: str) -> bytes:
    def apply(raw: bytes) -> bytes:
        root = etree.fromstring(raw)
        for element in root:
            if element.get("PartName") == part_name:
                element.set("ContentType", content_type)
        return etree.tostring(root, xml_declaration=True, encoding="UTF-8", standalone=True)
    return rewrite_zip(content, edit={"[Content_Types].xml": apply})


def xml_parts(content: bytes) -> dict[str, str]:
    archive = zipfile.ZipFile(io.BytesIO(content))
    return {name: archive.read(name).decode("utf-8", "replace") for name in archive.namelist()
            if name.endswith(".xml") or name.endswith(".rels")}


def all_members(content: bytes) -> dict[str, bytes]:
    archive = zipfile.ZipFile(io.BytesIO(content))
    return {name: archive.read(name) for name in archive.namelist()}


def leaked(content: bytes, needle: str) -> list[str]:
    """zip 항목 이름과 모든 항목 바이트(XML이든 아니든)에서 옛 문구가 든 항목 이름."""
    forms = (needle.encode("utf-8"), needle.encode("utf-16-le"))
    return [name for name, data in all_members(content).items()
            if needle in name or any(form in data for form in forms)]


def content_type_of(content: bytes, part_name: str) -> str | None:
    root = etree.fromstring(zipfile.ZipFile(io.BytesIO(content)).read("[Content_Types].xml"))
    for element in root:
        if element.get("PartName") == part_name:
            return element.get("ContentType")
    return None


def pptx_deck_with_notes_comments_props() -> tuple[bytes, int]:
    prs = Presentation()
    for index in range(3):
        slide = prs.slides.add_slide(prs.slide_layouts[1])
        slide.shapes.title.text = f"한빛 슬라이드 {index}"
        slide.notes_slide.notes_text_frame.text = f"한빛 발표자 노트 {index}"
    prs.core_properties.title = "한빛 제안서"
    prs.core_properties.author = "홍길동"
    prs.core_properties.keywords = "한빛, 제안"
    prs.core_properties.comments = "한빛 설명"
    prs.core_properties.last_modified_by = "홍길동"
    layout_count = len(prs.slide_layouts)
    content = save_pptx(prs)
    comment = (
        f'<p:cmLst xmlns:p="{P_NS}"><p:cm authorId="0" dt="2024-01-01T00:00:00.000" idx="1">'
        '<p:pos x="10" y="10"/><p:text>한빛 메모</p:text></p:cm></p:cmLst>'
    )
    authors = (
        f'<p:cmAuthorLst xmlns:p="{P_NS}"><p:cmAuthor id="0" name="홍길동" initials="HG" '
        'lastIdx="1" clrIdx="0"/></p:cmAuthorLst>'
    )
    custom = (
        '<Properties xmlns="http://schemas.openxmlformats.org/officeDocument/2006/custom-properties" '
        'xmlns:vt="http://schemas.openxmlformats.org/officeDocument/2006/docPropsVTypes">'
        '<property fmtid="{D5CDD505-2E9C-101B-9397-08002B2CF9AE}" pid="2" name="고객">'
        '<vt:lpwstr>한빛공사</vt:lpwstr></property></Properties>'
    )
    content = rewrite_zip(
        content,
        add={"ppt/comments/comment1.xml": comment, "ppt/commentAuthors.xml": authors,
             "docProps/custom.xml": custom},
        edit={
            "[Content_Types].xml": chain(
                add_override("/ppt/comments/comment1.xml",
                             "application/vnd.openxmlformats-officedocument.presentationml.comments+xml"),
                add_override("/ppt/commentAuthors.xml",
                             "application/vnd.openxmlformats-officedocument.presentationml.commentAuthors+xml"),
                add_override("/docProps/custom.xml",
                             "application/vnd.openxmlformats-officedocument.custom-properties+xml"),
            ),
            "ppt/slides/_rels/slide1.xml.rels": add_rel("rId90", f"{RT}/comments", "../comments/comment1.xml"),
            "ppt/_rels/presentation.xml.rels": add_rel("rId90", f"{RT}/commentAuthors", "commentAuthors.xml"),
            "_rels/.rels": add_rel("rId90", f"{RT}/custom-properties", "docProps/custom.xml"),
        },
    )
    return content, layout_count


def pptx_master_fixture() -> bytes:
    prs = Presentation()
    master = prs.slide_master
    # 마스터에 자리표시자가 아닌 글 상자(옛 사업명)를 넣는다: 슬라이드에서 만든 글 상자 XML을 옮긴다.
    scratch = prs.slides.add_slide(prs.slide_layouts[6])
    box = scratch.shapes.add_textbox(Inches(1), Inches(1), Inches(3), Inches(1))
    box.text_frame.text = "한빛공사 제안"
    from copy import deepcopy
    master.shapes._spTree.append(deepcopy(box._element))
    # 마스터 로고 그림
    _image_part, rel_id = master.part.get_or_add_image_part(io.BytesIO(png_bytes()))
    picture = CT_Picture.new_pic(900, "Logo", "", rel_id, Inches(8), Inches(0.2), Inches(1), Inches(1))
    master.shapes._spTree.append(picture)
    # 레이아웃 바닥글 자리표시자의 고정 글자
    layout = prs.slide_layouts[0]
    footer = next(shape for shape in layout.placeholders
                  if shape.placeholder_format.type == PP_PLACEHOLDER.FOOTER)
    footer.text_frame.text = "2024 한빛"
    prs.core_properties.title = "한빛 제안서"
    return save_pptx(prs)


def docx_body_fixture() -> bytes:
    doc = Document()
    section = doc.sections[0]
    for side in ("left_margin", "right_margin", "top_margin", "bottom_margin"):
        setattr(section, side, Cm(2))
    doc.add_paragraph("사업 개요", style="Heading 1")
    doc.add_paragraph("본문 문단입니다.")
    doc.add_paragraph("첫째 항목", style="List Number")
    doc.add_paragraph("둘째 항목", style="List Number")
    table = doc.add_table(rows=2, cols=2)
    table.cell(0, 0).text = "표 칸"
    return save_docx(doc)


def docx_header_fixture() -> bytes:
    doc = Document()
    doc.add_paragraph("한빛공사 본문", style="Heading 1")
    header = doc.sections[0].header
    paragraph = header.paragraphs[0]
    paragraph.add_run("한빛공사 사업")
    paragraph.add_run().add_picture(io.BytesIO(png_bytes()), width=Cm(1))
    footer_paragraph = doc.sections[0].footer.paragraphs[0]
    for kind, text in (("begin", None), (None, " PAGE "), ("separate", None), (None, "1"), ("end", None)):
        run = footer_paragraph.add_run()
        if kind:
            element = OxmlElement("w:fldChar")
            element.set(qn("w:fldCharType"), kind)
            run._r.append(element)
        elif text == " PAGE ":
            element = OxmlElement("w:instrText")
            element.set(qn("xml:space"), "preserve")
            element.text = text
            run._r.append(element)
        else:
            run.text = text
    doc.core_properties.title = "한빛 사업 계획"
    doc.core_properties.author = "홍길동"
    return save_docx(doc)


CHART_XML = (
    '<c:chartSpace xmlns:c="http://schemas.openxmlformats.org/drawingml/2006/chart">'
    '<c:chart><c:title><c:tx><c:v>한빛 사업 금액 5억</c:v></c:tx></c:title></c:chart></c:chartSpace>'
)
CHART_TYPE = "application/vnd.openxmlformats-officedocument.drawingml.chart+xml"
SECRET_URL = "https://www.hanbit-client.co.kr/secret"


def docx_body_parts_fixture() -> bytes:
    """본문 그림·외부 하이퍼링크·차트 파트·서식 파일 경로·옛 날짜가 든 문서(머리말 그림은 남아야 함)."""
    import datetime

    from docx.opc.constants import RELATIONSHIP_TYPE as DRT

    doc = Document()
    doc.core_properties.created = datetime.datetime(2019, 3, 4, 5, 6, 7)
    doc.core_properties.last_printed = datetime.datetime(2019, 3, 5)
    doc.core_properties.revision = 7
    doc.add_paragraph("본문 한빛공사")
    doc.add_picture(io.BytesIO(png_bytes()))
    paragraph = doc.add_paragraph()
    link_id = doc.part.relate_to(SECRET_URL, DRT.HYPERLINK, is_external=True)
    link = OxmlElement("w:hyperlink")
    link.set(qn("r:id"), link_id)
    run = OxmlElement("w:r")
    text = OxmlElement("w:t")
    text.text = "고객 누리집"
    run.append(text)
    link.append(run)
    paragraph._p.append(link)
    chart = etree.SubElement(doc.add_paragraph().add_run()._r,
                             "{http://schemas.openxmlformats.org/drawingml/2006/chart}chart")
    chart.set(qn("r:id"), "rId99")
    settings = doc.part._settings_part
    template_id = settings.relate_to(
        "file:///C:/Users/홍길동/Documents/한빛공사_제안양식.dotx", f"{RT}/attachedTemplate", is_external=True)
    attached = OxmlElement("w:attachedTemplate")
    attached.set(qn("r:id"), template_id)
    doc.settings.element.append(attached)
    header = doc.sections[0].header
    header.paragraphs[0].add_run().add_picture(io.BytesIO(png_bytes()))
    content = save_docx(doc)
    header_name = next(name for name in all_members(content)
                       if name.startswith("word/header") and name.endswith(".xml"))

    def rename(raw: bytes) -> bytes:
        return re.sub(rb'(<pic:cNvPr [^>]*name=")[^"]*"', lambda m: m.group(1) + "한빛공사_로고.png\"".encode(), raw)

    return rewrite_zip(
        content,
        add={"word/charts/chart1.xml": CHART_XML},
        edit={
            header_name: rename,
            "[Content_Types].xml": add_override("/word/charts/chart1.xml", CHART_TYPE),
            "word/_rels/document.xml.rels": add_rel("rId99", f"{RT}/chart", "charts/chart1.xml"),
        },
    )


def pptx_view_props_fixture() -> bytes:
    """개요 보기 슬라이드 목록(viewProps)과 마스터의 슬라이드 이동 하이퍼링크가 슬라이드를 가리키는 덱."""
    from pptx.opc.constants import RELATIONSHIP_TYPE as PRT

    prs = Presentation()
    slides = []
    for index in range(2):
        slide = prs.slides.add_slide(prs.slide_layouts[1])
        slide.shapes.title.text = f"한빛공사 슬라이드 {index}"
        slide.notes_slide.notes_text_frame.text = "노트 한빛 금액 5억"
        slides.append(slide)
    master = prs.slide_master
    _image_part, image_id = master.part.get_or_add_image_part(io.BytesIO(png_bytes()))
    picture = CT_Picture.new_pic(901, "한빛 로고", "한빛", image_id, Inches(8), Inches(0.2), Inches(1), Inches(1))
    jump_id = master.part.relate_to(slides[1].part, PRT.SLIDE)
    c_nv_pr = picture.find(f".//{{{P_NS}}}cNvPr")
    jump = etree.SubElement(c_nv_pr, f"{{{A_NS}}}hlinkClick")
    jump.set(f"{{{RT}}}id", jump_id)
    jump.set("action", "ppaction://hlinksldjump")
    master.shapes._spTree.append(picture)
    content = save_pptx(prs)
    outline = (
        '<p:outlineViewPr><p:cViewPr><p:scale><a:sx n="33" d="100"/><a:sy n="33" d="100"/></p:scale>'
        '<p:origin x="0" y="0"/></p:cViewPr><p:sldLst><p:sld r:id="rId1" collapse="1"/></p:sldLst>'
        '</p:outlineViewPr></p:viewPr>'
    )
    rels = (
        f'<?xml version="1.0" encoding="UTF-8" standalone="yes"?><Relationships xmlns="{REL_NS}">'
        f'<Relationship Id="rId1" Type="{RT}/slide" Target="slides/slide1.xml"/></Relationships>'
    )
    return rewrite_zip(
        content,
        add={"ppt/_rels/viewProps.xml.rels": rels},
        edit={"ppt/viewProps.xml": lambda raw: raw.decode("utf-8").replace("</p:viewPr>", outline).encode("utf-8")},
    )


def _field_runs(target, instruction: str, result: str, form_default: str | None = None) -> None:  # type: ignore[no-untyped-def]
    begin = OxmlElement("w:r")
    mark = OxmlElement("w:fldChar")
    mark.set(qn("w:fldCharType"), "begin")
    if form_default is not None:
        data = OxmlElement("w:ffData")
        text_input = OxmlElement("w:textInput")
        default = OxmlElement("w:default")
        default.set(qn("w:val"), form_default)
        text_input.append(default)
        data.append(text_input)
        mark.append(data)
    begin.append(mark)
    target.append(begin)
    instr_run = OxmlElement("w:r")
    instr = OxmlElement("w:instrText")
    instr.set(qn("xml:space"), "preserve")
    instr.text = instruction
    instr_run.append(instr)
    target.append(instr_run)
    for kind, text in (("separate", None), (None, result), ("end", None)):
        run = OxmlElement("w:r")
        if kind:
            element = OxmlElement("w:fldChar")
            element.set(qn("w:fldCharType"), kind)
        else:
            element = OxmlElement("w:t")
            element.text = text
        run.append(element)
        target.append(run)


def docx_header_fields_fixture() -> bytes:
    """머리말에 HYPERLINK 복합 필드·QUOTE 단순 필드·양식 글자 필드, 꼬리말에 PAGE·NUMPAGES 필드."""
    doc = Document()
    paragraph = doc.sections[0].header.paragraphs[0]
    _field_runs(paragraph._p, ' HYPERLINK "https://www.hanbit-client.co.kr/" ', "고객 누리집")
    _field_runs(paragraph._p, " FORMTEXT ", "기본 글", form_default="한빛 기본값")
    simple = OxmlElement("w:fldSimple")
    simple.set(qn("w:instr"), ' QUOTE "한빛" ')
    run = OxmlElement("w:r")
    text = OxmlElement("w:t")
    text.text = "한빛"
    run.append(text)
    simple.append(run)
    paragraph._p.append(simple)
    footer = doc.sections[0].footer.paragraphs[0]
    _field_runs(footer._p, " PAGE ", "1")
    pages = OxmlElement("w:fldSimple")
    pages.set(qn("w:instr"), " NUMPAGES ")
    footer._p.append(pages)
    return save_docx(doc)


def margins(content: bytes) -> tuple[int, int, int, int]:
    section = Document(io.BytesIO(content)).sections[0]
    return (section.left_margin, section.right_margin, section.top_margin, section.bottom_margin)


class PptxTemplateTests(unittest.TestCase):
    def test_pptx_template_drops_slides_notes_comments_and_props(self) -> None:
        content, layout_count = pptx_deck_with_notes_comments_props()
        result = make_template(content, "pptx")
        self.assertIsInstance(result, TemplateResult)
        self.assertEqual(result.format, "pptx")
        prs = Presentation(io.BytesIO(result.content))
        self.assertEqual(len(prs.slides), 0)  # 패턴이 아닌 슬라이드(제목+본문)는 0장(③ 개정)
        self.assertEqual(result.info["patterns"], [])
        self.assertEqual(prs.core_properties.title, "")
        self.assertEqual(prs.core_properties.author, "")
        self.assertEqual(prs.core_properties.keywords, "")
        self.assertEqual(prs.core_properties.comments, "")
        self.assertEqual(prs.core_properties.last_modified_by, "")
        self.assertEqual(len(prs.slide_layouts), layout_count)
        names = zipfile.ZipFile(io.BytesIO(result.content)).namelist()
        self.assertFalse([name for name in names if name.startswith("ppt/notesSlides/")])
        self.assertFalse([name for name in names if name.startswith("ppt/slides/")])
        self.assertFalse([name for name in names if name.startswith("ppt/comments")])
        self.assertNotIn("ppt/commentAuthors.xml", names)
        self.assertNotIn("docProps/custom.xml", names)

    def test_pptx_master_fixed_text_removed_pictures_kept(self) -> None:
        content = pptx_master_fixture()
        before = xml_parts(content)
        result = make_template(content, "pptx")
        after = xml_parts(result.content)
        design = {name: text for name, text in after.items()
                  if name.startswith(("ppt/slideMasters/", "ppt/slideLayouts/"))}
        joined = "".join(design.values())
        self.assertNotIn("한빛공사 제안", joined)
        self.assertNotIn("2024 한빛", joined)

        def picture_count(parts: dict[str, str]) -> int:
            return sum(len(re.findall(r"<p:pic\b", text)) for name, text in parts.items()
                       if name.startswith(("ppt/slideMasters/", "ppt/slideLayouts/")) and name.endswith(".xml"))

        self.assertEqual(picture_count(after), picture_count(before))
        self.assertIn("한빛공사 제안", result.info["removed_texts"])
        self.assertIn("2024 한빛", result.info["removed_texts"])
        self.assertGreaterEqual(result.info["kept_pictures"], 1)

    def test_pptx_layout_usage_recorded(self) -> None:
        prs = Presentation()
        layout_a, layout_b = prs.slide_layouts[0], prs.slide_layouts[1]
        prs.slides.add_slide(layout_a)
        prs.slides.add_slide(layout_b)
        prs.slides.add_slide(layout_a)
        result = make_template(save_pptx(prs), "pptx")
        layouts = result.info["layouts"]
        self.assertIn({"name": layout_a.name, "used": 2}, layouts)
        self.assertIn({"name": layout_b.name, "used": 1}, layouts)
        self.assertEqual(len(layouts), len(prs.slide_layouts))


def _slide_parts(content: bytes) -> dict[str, str]:
    return {name: text for name, text in xml_parts(content).items()
            if name.startswith("ppt/slides/slide") and name.endswith(".xml")}


def _pattern_deck_with_comment() -> bytes:
    """패턴 덱의 첫 슬라이드(카드)에 메모를 단다(남기는 슬라이드의 메모가 지워지는지 본다)."""
    from test_pptx_patterns import pattern_deck

    comment = (
        f'<p:cmLst xmlns:p="{P_NS}"><p:cm authorId="0" dt="2024-01-01T00:00:00.000" idx="1">'
        '<p:pos x="10" y="10"/><p:text>한빛 메모</p:text></p:cm></p:cmLst>'
    )
    return rewrite_zip(
        pattern_deck(),
        add={"ppt/comments/comment1.xml": comment},
        edit={
            "[Content_Types].xml": add_override(
                "/ppt/comments/comment1.xml", "application/vnd.openxmlformats-officedocument.presentationml.comments+xml"),
            "ppt/slides/_rels/slide1.xml.rels": add_rel("rId90", f"{RT}/comments", "../comments/comment1.xml"),
        },
    )


class PptxPatternTemplateTests(unittest.TestCase):
    def test_make_template_keeps_patterns_without_text(self) -> None:
        from daon2_user_api.authoring.pptx_patterns import pattern_type_of, slots_of

        result = make_template(_pattern_deck_with_comment(), "pptx")
        prs = Presentation(io.BytesIO(result.content))
        # 카드·단계·격자·숫자·표 5유형마다 1장. 제목+본문·사진만·차트만은 남지 않는다.
        self.assertEqual(len(prs.slides), 5)
        self.assertEqual([pattern_type_of(slide) for slide in prs.slides], ["cards", "steps", "grid", "kpi", "table"])
        # 비운 숫자 슬라이드도 이름의 유형으로 슬롯을 다시 계산한다(빈 큰 글 상자 = 숫자 자리).
        kpi_slots = slots_of(prs.slides[3])
        self.assertEqual([slot.role for slot in kpi_slots if slot.group == 0], ["value", "label"])
        slides = _slide_parts(result.content)
        self.assertEqual(len(slides), 5)
        for name, text in slides.items():
            self.assertEqual(re.findall(r"<a:t>([^<]+)</a:t>", text), [], name)
        self.assertGreater(sum(text.count("<a:r>") for text in slides.values()), 0)  # 런(서식)은 남긴다
        members = all_members(result.content)
        self.assertFalse([name for name in members if name.startswith(("ppt/notesSlides/", "ppt/comments"))])
        self.assertFalse([name for name in members if "chart" in name.lower() or "embeddings" in name])
        self.assertNotIn("chart", members["[Content_Types].xml"].decode())
        self.assertNotIn("notesSlide", "".join(members[name].decode() for name in members if name.endswith(".rels")))
        # 큰 그림(5in×3in)은 빼고 작은 그림(0.6in)은 남긴다.
        pictures = [shape for slide in prs.slides for shape in slide.shapes if shape.shape_type == 13]
        self.assertEqual([(p.width, p.height) for p in pictures], [(Inches(0.6), Inches(0.6))])
        self.assertEqual(len([name for name in members if name.startswith("ppt/media/")]), 1)
        self.assertEqual(result.info["removed_pictures"], 1)
        self.assertEqual(result.info["kept_small_pictures"], 1)
        self.assertEqual(result.info["kept_pictures"], 0)  # 마스터·레이아웃 그림 수(원래 뜻)
        self.assertEqual(leaked(result.content, "한빛"), [])
        self.assertIn("한빛 카드 제목 0", result.info["removed_texts"])

    def test_info_has_pattern_version_and_types(self) -> None:
        result = make_template(_pattern_deck_with_comment(), "pptx")
        self.assertEqual(result.info["pattern_version"], 1)
        self.assertEqual(result.info["patterns"], [
            {"slide": 1, "type": "cards", "count": 1}, {"slide": 2, "type": "steps", "count": 1},
            {"slide": 3, "type": "grid", "count": 1}, {"slide": 4, "type": "kpi", "count": 1},
            {"slide": 5, "type": "table", "count": 1}])
        self.assertLessEqual(template_info_bytes(result.info), 8192)

    def test_pattern_representative_by_layout_usage_then_order(self) -> None:
        from test_pptx_patterns import add_cards, save

        prs = Presentation()
        add_cards(prs)  # 제목만 레이아웃(5): 카드 4장 중 1장
        for _ in range(3):
            slide = prs.slides.add_slide(prs.slide_layouts[6])  # 빈 레이아웃: 카드 3장 + 글 슬라이드 2장
            for x in (0.5, 3.6, 6.7):
                slide.shapes.add_textbox(Inches(x), Inches(2), Inches(2.8), Inches(3)).text_frame.text = "한빛"
        for _ in range(2):
            prs.slides.add_slide(prs.slide_layouts[6])
        result = make_template(save(prs), "pptx")
        kept = Presentation(io.BytesIO(result.content))
        self.assertEqual(len(kept.slides), 1)  # 같은 모양(항목 3개)이면 대표 1장
        self.assertEqual(kept.slides[0].slide_layout.name, prs.slide_layouts[6].name)
        self.assertEqual(result.info["patterns"], [{"slide": 1, "type": "cards", "count": 4}])

    def test_common_card_variants_stay_cards(self) -> None:
        """카드 제목 28pt+본문 14pt, 제목 자리표시자 대신 32pt 글 상자, 9pt 출처 각주 — 모두 cards로 남는다."""
        from daon2_user_api.authoring.pptx_patterns import classify_slide, pattern_type_of
        from test_pptx_patterns import _shape, _text, save
        from pptx.enum.shapes import MSO_SHAPE

        def cards(prs, title_pt, placeholder_title=True, footnote=False):  # type: ignore[no-untyped-def]
            slide = prs.slides.add_slide(prs.slide_layouts[5 if placeholder_title else 6])
            if placeholder_title:
                slide.shapes.title.text = "한빛 제목"
            else:
                _text(slide, 0.5, 0.3, 9.0, 0.9, "한빛 사업 개요", 32)
            for index, x in enumerate((0.5, 3.6, 6.7)):
                _shape(slide, MSO_SHAPE.ROUNDED_RECTANGLE, x, 2.0, 2.8, 3.5)
                _text(slide, x + 0.2, 2.2, 2.4, 0.6, f"한빛 전략 {index}", title_pt)
                _text(slide, x + 0.2, 3.0, 2.4, 2.0, f"한빛 설명 {index}", 14)
            if footnote:
                _text(slide, 0.5, 6.9, 6.0, 0.4, "출처: 한빛", 9)
            return slide

        for label, options in (("28pt", {"title_pt": 28}), ("글 상자 제목", {"title_pt": 20, "placeholder_title": False}),
                               ("각주", {"title_pt": 20, "footnote": True})):
            with self.subTest(label):
                prs = Presentation()
                self.assertEqual(classify_slide(cards(prs, **options)), "cards")
                result = make_template(save(prs), "pptx")
                self.assertEqual(result.info["patterns"], [{"slide": 1, "type": "cards", "count": 1}])
                kept = Presentation(io.BytesIO(result.content))
                self.assertEqual(pattern_type_of(kept.slides[0]), "cards")

    def test_large_picture_fills_and_slide_background_removed(self) -> None:
        """묶음·표 칸·슬라이드 배경의 큰 그림 채우기를 지운다(작은 묶음 채우기는 남김)."""
        from test_pptx_patterns import add_cards, add_table, png, save

        prs = Presentation()
        slide = add_cards(prs)
        image = slide.part.get_or_add_image_part(io.BytesIO(png(40, 30)))[1]

        def blip(rel_id: str):  # type: ignore[no-untyped-def]
            return etree.fromstring(f'<a:blipFill xmlns:a="{A_NS}" xmlns:r="{RT}"><a:blip r:embed="{rel_id}"/>'
                                    '<a:stretch><a:fillRect/></a:stretch></a:blipFill>')

        for size, x in ((Inches(3), 0.2), (Inches(0.5), 9.2)):  # 큰 묶음, 작은 묶음
            group = slide.shapes.add_group_shape()
            group.shapes.add_shape(1, Inches(x), Inches(6.5), size, Inches(0.5) if size < Inches(1) else size)
            group._element.grpSpPr.append(blip(image))
        background = etree.fromstring(f'<p:bg xmlns:p="{P_NS}"><p:bgPr/></p:bg>')
        background[0].append(blip(image))
        background[0].append(etree.Element(f"{{{A_NS}}}effectLst"))
        slide._element.find(f"{{{P_NS}}}cSld").insert(0, background)
        table_slide = add_table(prs)
        table_image = table_slide.part.get_or_add_image_part(io.BytesIO(png(41, 30)))[1]
        table_slide.shapes[1].table.cell(0, 0)._tc.get_or_add_tcPr().append(blip(table_image))
        result = make_template(save(prs), "pptx")
        slides = _slide_parts(result.content)
        joined = "".join(slides.values())
        self.assertEqual(joined.count("<a:blipFill"), 1)  # 작은 묶음 채우기만
        self.assertNotIn("<p:bg>", joined)
        self.assertEqual(result.info["removed_pictures"], 3)
        self.assertEqual(len([n for n in all_members(result.content) if n.startswith("ppt/media/")]), 1)

    def test_hidden_slide_kept_visible(self) -> None:
        from test_pptx_patterns import add_cards, save

        prs = Presentation()
        add_cards(prs)._element.set("show", "0")
        result = make_template(save(prs), "pptx")
        self.assertEqual(result.info["patterns"], [{"slide": 1, "type": "cards", "count": 1}])
        self.assertNotIn('show="0"', "".join(_slide_parts(result.content).values()))

    def test_info_keeps_patterns_when_shrinking(self) -> None:
        from daon2_user_api.authoring.template_maker import _fit_info

        info = {"layouts": [{"name": "레" * 100, "used": 1}] * 60, "removed_texts": ["가" * 120] * 50,
                "patterns": [{"slide": 1, "type": "cards", "count": 3}], "pattern_version": 1}
        fitted = _fit_info(info)
        self.assertLessEqual(template_info_bytes(fitted), 8192)
        self.assertEqual(fitted["patterns"], [{"slide": 1, "type": "cards", "count": 3}])
        self.assertEqual(fitted["removed_texts"], [])


class DocxTemplateTests(unittest.TestCase):
    def test_docx_template_keeps_section_styles_numbering(self) -> None:
        content = docx_body_fixture()
        result = make_template(content, "docx")
        self.assertEqual(result.format, "docx")
        doc = Document(io.BytesIO(result.content))
        body = doc.element.body
        # 패턴 블록 외 본문 0(④ 설계 개정): 머리 행 없는 2×2 표는 패턴이 아니라 본문 전체가 지워진다
        inside = {id(element) for _, _, elements in pattern_blocks(body) for element in elements}
        rest = [child for child in body if id(child) not in inside
                and child.tag not in (qn("w:bookmarkStart"), qn("w:bookmarkEnd"))]
        self.assertEqual([child.tag for child in rest], [qn("w:sectPr")])
        self.assertEqual(pattern_blocks(body), [])
        self.assertIn("Heading1", [style.style_id for style in doc.styles])
        names = zipfile.ZipFile(io.BytesIO(result.content)).namelist()
        self.assertIn("word/numbering.xml", names)
        self.assertEqual(margins(result.content), margins(content))
        heading = [style for style in result.info["styles"] if style["style_id"] == "Heading1"]
        self.assertEqual(len(heading), 1)
        self.assertGreaterEqual(heading[0]["used"], 1)
        self.assertEqual(set(heading[0]), {"style_id", "name", "used"})

    def test_docx_header_text_removed_logo_and_page_field_kept(self) -> None:
        result = make_template(docx_header_fixture(), "docx")
        doc = Document(io.BytesIO(result.content))
        header = doc.sections[0].header._element
        texts = [node.text for node in header.iter(qn("w:t")) if node.text]
        self.assertEqual(texts, [])
        self.assertTrue(list(header.iter(qn("w:drawing"))))
        footer = doc.sections[0].footer._element
        instructions = "".join(node.text or "" for node in footer.iter(qn("w:instrText")))
        self.assertIn("PAGE", instructions)
        self.assertIn("한빛공사 사업", result.info["removed_texts"])
        self.assertGreaterEqual(result.info["kept_pictures"], 1)
        self.assertEqual(doc.core_properties.title, "")
        self.assertEqual(doc.core_properties.author, "")


class CommonTemplateTests(unittest.TestCase):
    def test_generated_templates_contain_no_old_text(self) -> None:
        for content, fmt in ((pptx_master_fixture(), "pptx"), (docx_header_fixture(), "docx"),
                             (pptx_deck_with_notes_comments_props()[0], "pptx"),
                             (docx_body_parts_fixture(), "docx"), (pptx_view_props_fixture(), "pptx"),
                             (docx_header_fields_fixture(), "docx")):
            with self.subTest(fmt=fmt):
                result = make_template(content, fmt)
                self.assertEqual(leaked(result.content, "한빛"), [])

    def test_potx_dotx_input_accepted(self) -> None:
        potx = set_main_type(pptx_master_fixture(), "/ppt/presentation.xml", PPTX_TEMPLATE_MAIN)
        result = make_template(potx, "pptx")
        self.assertEqual(content_type_of(result.content, "/ppt/presentation.xml"), PPTX_MAIN)
        Presentation(io.BytesIO(result.content))
        dotx = set_main_type(docx_header_fixture(), "/word/document.xml", DOCX_TEMPLATE_MAIN)
        result = make_template(dotx, "docx")
        self.assertEqual(content_type_of(result.content, "/word/document.xml"), DOCX_MAIN)
        Document(io.BytesIO(result.content))

    def test_macro_input_rejected(self) -> None:
        for content, fmt, name in ((save_pptx(Presentation()), "pptx", "ppt/vbaProject.bin"),
                                   (save_docx(Document()), "docx", "word/vbaProject.bin")):
            with self.subTest(fmt=fmt):
                with self.assertRaises(SourceRejected) as ctx:
                    make_template(rewrite_zip(content, add={name: b"\x00macro"}), fmt)
                self.assertEqual(str(ctx.exception), "MACRO_NOT_ALLOWED")

    def test_info_size_capped(self) -> None:
        doc = Document()
        header = doc.sections[0].header
        header.add_paragraph("가" * 300)
        for index in range(200):
            header.add_paragraph(f"옛 문구 {index}")
        result = make_template(save_docx(doc), "docx")
        removed = result.info["removed_texts"]
        self.assertEqual(len(removed), 50)
        self.assertEqual(len(set(removed)), 50)
        self.assertTrue(all(len(text) <= 120 for text in removed))
        self.assertIn("가" * 120, removed)
        self.assertLessEqual(template_info_bytes(result.info), 8192)

    def test_unknown_format_rejected(self) -> None:
        with self.assertRaises(SourceRejected) as ctx:
            make_template(save_docx(Document()), "pdf")
        self.assertEqual(str(ctx.exception), "UNSUPPORTED_FORMAT")


class PrunePackageTests(unittest.TestCase):
    def test_docx_body_media_hyperlink_and_chart_pruned(self) -> None:
        result = make_template(docx_body_parts_fixture(), "docx")
        members = all_members(result.content)
        self.assertEqual(len([name for name in members if name.startswith("word/media/")]), 1)
        self.assertFalse([name for name in members if "chart" in name.lower()])
        self.assertNotIn("relationships/image", members["word/_rels/document.xml.rels"].decode())
        self.assertEqual(leaked(result.content, "hanbit-client"), [])
        self.assertEqual(leaked(result.content, "한빛"), [])
        self.assertNotIn("/word/charts/", members["[Content_Types].xml"].decode())
        Document(io.BytesIO(result.content))

    def test_pptx_view_props_and_master_slide_jump_pruned(self) -> None:
        result = make_template(pptx_view_props_fixture(), "pptx")
        members = all_members(result.content)
        self.assertFalse([name for name in members
                          if name.startswith(("ppt/slides/", "ppt/notesSlides/", "ppt/comments"))])
        self.assertNotIn(b"sldLst", members["ppt/viewProps.xml"])
        self.assertNotIn(b"hlinksldjump", b"".join(members.values()))
        self.assertEqual(leaked(result.content, "한빛"), [])
        self.assertNotIn("/ppt/slides/", members["[Content_Types].xml"].decode())
        self.assertEqual(len(Presentation(io.BytesIO(result.content)).slides), 0)

    def test_docx_attached_template_removed(self) -> None:
        result = make_template(docx_body_parts_fixture(), "docx")
        members = all_members(result.content)
        self.assertNotIn(b"attachedTemplate", members["word/settings.xml"])
        self.assertEqual(leaked(result.content, "홍길동"), [])
        self.assertFalse([name for name, data in members.items() if b"attachedTemplate" in data])

    def test_core_dates_and_revision_reset(self) -> None:
        import datetime

        before = datetime.datetime.now(datetime.timezone.utc).replace(tzinfo=None, microsecond=0)
        before -= datetime.timedelta(seconds=2)
        prs = Presentation()
        prs.core_properties.created = datetime.datetime(2019, 3, 4)
        prs.core_properties.last_printed = datetime.datetime(2019, 3, 5)
        prs.core_properties.revision = 9
        for content, fmt in ((docx_body_parts_fixture(), "docx"), (save_pptx(prs), "pptx")):
            with self.subTest(fmt=fmt):
                result = make_template(content, fmt)
                if fmt == "docx":
                    core = Document(io.BytesIO(result.content)).core_properties
                else:
                    core = Presentation(io.BytesIO(result.content)).core_properties
                self.assertEqual(core.created, core.modified)
                self.assertGreaterEqual(core.created.replace(tzinfo=None), before)
                self.assertIsNone(core.last_printed)
                self.assertEqual(core.revision, 1)
                self.assertNotIn(b"2019", all_members(result.content)["docProps/core.xml"])

    def test_picture_names_neutral(self) -> None:
        docx_result = make_template(docx_body_parts_fixture(), "docx")
        header = next(data for name, data in all_members(docx_result.content).items()
                      if name.startswith("word/header") and name.endswith(".xml")).decode("utf-8")
        self.assertNotIn("한빛공사_로고", header)
        names = re.findall(r'<(?:pic:cNvPr|wp:docPr) [^>]*name="([^"]*)"', header)
        self.assertTrue(names)
        self.assertTrue(all(re.fullmatch(r"그림 \d+", name) for name in names), names)
        pptx_result = make_template(pptx_view_props_fixture(), "pptx")
        master = all_members(pptx_result.content)["ppt/slideMasters/slideMaster1.xml"].decode("utf-8")
        picture_names = re.findall(r'<p:pic>.*?<p:cNvPr [^>]*name="([^"]*)"', master, re.S)
        self.assertTrue(picture_names)
        self.assertTrue(all(re.fullmatch(r"그림 \d+", name) for name in picture_names), picture_names)

    def test_date_field_cache_empty(self) -> None:
        prs = Presentation()
        for shape in prs.slide_master.placeholders:
            if shape.placeholder_format.type == PP_PLACEHOLDER.DATE:
                paragraph = shape._element.txBody.find(f"{{{A_NS}}}p")
                field = etree.SubElement(paragraph, f"{{{A_NS}}}fld")
                field.set("id", "{11111111-1111-1111-1111-111111111111}")
                field.set("type", "datetime1")
                etree.SubElement(field, f"{{{A_NS}}}t").text = "2019-03-04 한빛"
        result = make_template(save_pptx(prs), "pptx")
        self.assertEqual(leaked(result.content, "2019-03-04"), [])
        master = all_members(result.content)["ppt/slideMasters/slideMaster1.xml"].decode("utf-8")
        self.assertIn('type="datetime1"', master)
        self.assertIn('type="slidenum"', master)

    def test_header_fields_other_than_page_removed(self) -> None:
        result = make_template(docx_header_fields_fixture(), "docx")
        self.assertEqual(leaked(result.content, "hanbit-client"), [])
        self.assertEqual(leaked(result.content, "한빛"), [])
        members = all_members(result.content)
        header = b"".join(data for name, data in members.items() if name.startswith("word/header"))
        footer = b"".join(data for name, data in members.items() if name.startswith("word/footer"))
        for word in (b"QUOTE", b"HYPERLINK", b"FORMTEXT", b"ffData", b"fldChar"):
            self.assertNotIn(word, header)
        self.assertIn(b" PAGE ", footer)
        self.assertIn(b"NUMPAGES", footer)
        self.assertEqual(footer.count(b'w:fldCharType="begin"'), footer.count(b'w:fldCharType="end"'))


if __name__ == "__main__":
    unittest.main()


def test_roleless_cover_line_keeps_cell_ending_with_paragraph():
    """표지 칸 [제목, 중첩 표, 역할 없는 줄]에서 역할 없는 줄을 지워도 칸이 문단으로 끝난다(Word 규칙)."""
    from docx import Document
    from docx.oxml.ns import qn

    from daon2_user_api.authoring.template_maker import _drop_roleless_lines, _Removed

    doc = Document()
    table = doc.add_table(rows=1, cols=1)
    cell = table.cell(0, 0)
    cell.paragraphs[0].add_run("한빛 제목")
    nested = cell.add_table(rows=1, cols=1)
    cell._tc.remove(nested._tbl.getnext())  # python-docx가 표 뒤에 붙이는 빈 문단은 뺀다
    cell.add_paragraph().add_run("한빛 문서번호")
    _drop_roleless_lines([table._tbl], {"title": cell.paragraphs[0]._p}, _Removed())
    assert all(tc[-1].tag == qn("w:p") for tc in table._tbl.iter(qn("w:tc")))
