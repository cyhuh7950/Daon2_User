"""DOCX 스타일 매핑·번호·직접 서식 제목(WO-N11 ④ 작업 2, 설계 §5.4-C2·F)."""
from __future__ import annotations

import io

from docx import Document
from docx.enum.style import WD_STYLE_TYPE
from docx.oxml import OxmlElement
from docx.oxml.ns import qn
from docx.shared import Pt, RGBColor

from daon2_user_api.authoring.docx_styles import StyleMap, direct_heading_format, strip_heading_number, style_map
from daon2_user_api.authoring.template_maker import make_template


def reload(doc: Document) -> Document:
    buffer = io.BytesIO()
    doc.save(buffer)
    return Document(io.BytesIO(buffer.getvalue()))


def add_style(doc: Document, name: str, based_on: str | None = None, kind=WD_STYLE_TYPE.PARAGRAPH):
    style = doc.styles.add_style(name, kind)
    if based_on:
        style.base_style = doc.styles[based_on]
    return style


def outline(style, level: int) -> None:
    pr = style.element.get_or_add_pPr()
    element = OxmlElement("w:outlineLvl")
    element.set(qn("w:val"), str(level))
    pr.append(element)


def numbered(style, num_id: int = 1) -> None:
    pr = style.element.get_or_add_pPr()
    num_pr = OxmlElement("w:numPr")
    ilvl = OxmlElement("w:ilvl")
    ilvl.set(qn("w:val"), "0")
    ident = OxmlElement("w:numId")
    ident.set(qn("w:val"), str(num_id))
    num_pr.append(ilvl)
    num_pr.append(ident)
    pr.append(num_pr)


def test_style_map_korean_and_english_names() -> None:
    # 한글 스타일만 있는 틀: 영어 기본 스타일을 지운다
    only = Document()
    styles = only.styles.element
    for style in list(styles.iterchildren(qn("w:style"))):
        if style.get(qn("w:styleId")) != "Normal":
            styles.remove(style)
    only = reload(only)
    for name in ("제목 1", "제목 2", "제목 3", "본문", "글머리 기호", "번호 목록", "목차 제목", "캡션", "부제"):
        add_style(only, name)
    ids = {style.name: style.style_id for style in only.styles}
    for _ in range(3):
        only.add_paragraph("본문 문장", style="본문")  # 본문은 실제 쓰인 스타일(기본 Normal보다 많이)
    mapped = style_map(reload(only))
    assert (mapped.h1, mapped.h2, mapped.h3) == (ids["제목 1"], ids["제목 2"], ids["제목 3"])
    assert mapped.body == ids["본문"] and mapped.bullet == ids["글머리 기호"] and mapped.number == ids["번호 목록"]
    assert mapped.toc_heading == ids["목차 제목"] and mapped.caption == ids["캡션"] and mapped.subtitle == ids["부제"]
    # 영어 기본 틀: python-docx 기본 서식의 이름·styleId
    english = style_map(Document())
    assert english.h1 == "Heading1" and english.h2 == "Heading2" and english.h3 == "Heading3"
    assert english.title == "Title" and english.bullet == "ListBullet" and english.number == "ListNumber"
    assert english.caption == "Caption" and english.body == "Normal"


def test_style_map_uses_template_usage_and_outline_levels() -> None:
    doc = Document()
    chapter = add_style(doc, "장 제목", based_on="Normal")
    outline(chapter, 0)
    for _ in range(3):
        doc.add_paragraph("장", style=chapter)
    doc.add_paragraph("보통 제목", style="Heading 1")
    mapped = style_map(reload(doc))
    assert mapped.h1 == chapter.style_id  # 실제로 더 많이 쓰인 outline 수준 0 스타일
    # 정보의 styles 사용 수가 있으면 본문 수 대신 그것을 쓴다(템플릿 본문은 비어 있다)
    info = {"styles": [{"style_id": "Heading1", "name": "heading 1", "used": 40},
                       {"style_id": chapter.style_id, "name": "장 제목", "used": 2}]}
    assert style_map(reload(doc), info=info).h1 == "Heading1"


def test_style_map_falls_back_to_defaults() -> None:
    doc = Document()
    styles = doc.styles.element
    for style in list(styles.iterchildren(qn("w:style"))):
        if style.get(qn("w:styleId")) != "Normal":
            styles.remove(style)
    mapped = style_map(reload(doc))
    assert (mapped.h1, mapped.h2, mapped.body) == ("Heading1", "Heading2", "Normal")
    assert mapped.title is None and mapped.h3 is None and mapped.bullet is None and mapped.table is None
    assert mapped.numbered_headings == frozenset()


def test_heading_number_text_stripped_when_style_numbered() -> None:
    doc = Document()
    numbered(doc.styles["Heading 1"])
    child = add_style(doc, "장 제목", based_on="Heading 1")
    plain = add_style(doc, "번호 없는 제목", based_on="Heading 2")
    removed = OxmlElement("w:numPr")
    off = OxmlElement("w:numId")
    off.set(qn("w:val"), "0")
    removed.append(off)
    doc.styles["Heading 3"].element.get_or_add_pPr().append(removed)
    outline(child, 0)
    outline(plain, 1)
    mapped = style_map(reload(doc))
    assert "Heading1" in mapped.numbered_headings and child.style_id in mapped.numbered_headings  # basedOn까지
    assert "Heading2" not in mapped.numbered_headings and plain.style_id not in mapped.numbered_headings
    assert "Heading3" not in mapped.numbered_headings  # numId 0은 번호 끔
    assert strip_heading_number("1.1 사업 개요") == "사업 개요"
    assert strip_heading_number("제2장 추진 전략") == "추진 전략"
    assert strip_heading_number("Ⅲ. 기대 효과") == "기대 효과"
    assert strip_heading_number("가. 세부 항목") == "세부 항목"
    assert strip_heading_number("(3) 점검") == "점검"
    assert strip_heading_number("2.개요") == "개요"
    assert strip_heading_number("2024년 계획") == "2024년 계획"  # 번호가 아니라 글자의 일부
    assert strip_heading_number("1.") == "1." and strip_heading_number("사업 개요") == "사업 개요"


def test_numbering_part_style_link_marks_numbered() -> None:
    doc = Document()
    numbering = doc.part.numbering_part.element
    abstract = OxmlElement("w:abstractNum")
    abstract.set(qn("w:abstractNumId"), "77")
    level = OxmlElement("w:lvl")
    level.set(qn("w:ilvl"), "0")
    link = OxmlElement("w:pStyle")
    link.set(qn("w:val"), "Heading2")
    level.append(link)
    abstract.append(level)
    numbering.insert(0, abstract)
    num = OxmlElement("w:num")
    num.set(qn("w:numId"), "77")
    ref = OxmlElement("w:abstractNumId")
    ref.set(qn("w:val"), "77")
    num.append(ref)
    numbering.append(num)
    assert "Heading2" in style_map(reload(doc)).numbered_headings


def styled_run(paragraph, text: str, *, size: float, bold: bool = False, color: str | None = None, font: str | None = None):
    run = paragraph.add_run(text)
    run.font.size = Pt(size)
    run.bold = bold
    if color:
        run.font.color.rgb = RGBColor.from_string(color)
    if font:
        run.font.name = font
    return run


def direct_format_docx(repeat: int = 3) -> Document:
    doc = Document()
    for index in range(repeat):
        heading = doc.add_paragraph()  # 스타일 없이(Normal) 직접 서식으로 만든 장 제목
        heading.alignment = 1
        heading.paragraph_format.space_before = Pt(18)
        heading.paragraph_format.space_after = Pt(6)
        styled_run(heading, f"{index + 1}. 사업 이해", size=18, bold=True, color="1F4E79", font="맑은 고딕")
        for _ in range(2):
            styled_run(doc.add_paragraph(), "본문 문장입니다. " * 8, size=10.5)
    return doc


def test_direct_format_heading_is_imitated() -> None:
    found = direct_heading_format(reload(direct_format_docx()))
    assert found == {"size_pt": 18.0, "bold": True, "color": "1F4E79", "align": "center", "space_before_pt": 18.0,
                     "space_after_pt": 6.0, "font": "맑은 고딕"}
    assert direct_heading_format(reload(direct_format_docx(repeat=1))) is None  # 한 번뿐이면 제목 서식으로 보지 않는다
    plain = Document()
    for _ in range(4):
        plain.add_paragraph("본문 문장입니다. " * 8)
    assert direct_heading_format(reload(plain)) is None
    styled = Document()  # 제목 스타일을 쓰는 문서는 직접 서식 제목이 아니다
    for index in range(3):
        styled.add_paragraph(f"장 {index}", style="Heading 1")
        styled.add_paragraph("본문 문장입니다. " * 8)
    assert direct_heading_format(reload(styled)) is None


def test_template_info_keeps_direct_heading_format() -> None:
    buffer = io.BytesIO()
    direct_format_docx().save(buffer)
    result = make_template(buffer.getvalue(), "docx")
    assert result.info["heading_format"]["size_pt"] == 18.0 and result.info["heading_format"]["bold"] is True
    buffer = io.BytesIO()
    Document().save(buffer)
    assert "heading_format" not in make_template(buffer.getvalue(), "docx").info
