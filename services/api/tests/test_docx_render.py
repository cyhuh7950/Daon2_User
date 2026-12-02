"""내장 블록과 DOCX 문서 렌더러(WO-N11 ④ 작업 4, 설계 §5.4-C·E·F).

학습 틀은 작업 1 합성 학습 DOCX(`learning_docx`)를 `make_template`으로 정리한 것, 패턴 없는 틀은 제목·문단만 있는 학습 DOCX.
"""
from __future__ import annotations

import io
import re
import zipfile
from functools import lru_cache

from docx import Document
from docx.oxml.ns import qn
from test_docx_patterns import learning_docx, save, text_para

from daon2_user_api.authoring.docx_layouts import add_builtin_callout, docx_theme
from daon2_user_api.authoring.docx_render import DocxRenderResult, render_document
from daon2_user_api.authoring.pptx_template_source import TEMPLATE_MISSING_NOTE
from daon2_user_api.authoring.template_maker import make_template
from daon2_user_api.studio_v2_ooxml import build_docx

NOTICE = "AI 작성 초안, 전문가 검토 필요"
TITLE = "누리 통합 플랫폼 구축 제안서"
CHAPTERS = {"c1": "1. 사업 이해", "c2": "2. 추진 전략"}
COVER = {"subtitle": "누리 통합 플랫폼 구축 사업", "author": "주식회사 다온", "date": "2026년 12월 2일"}
EVIDENCE = [{"ref_id": "1", "source_name": "제안요청서.pdf", "locator_kind": "page", "locator_value": 3},
            {"ref_id": "2", "source_name": "현황 자료.docx", "locator_kind": "part", "locator_value": "2"}]


def document(style: str = "proposal") -> dict:
    return {
        "title": TITLE, "style": style, "analysis": "rfp_requirements", "notice": NOTICE,
        "sections": [
            {"key": "c1__u1", "title": "1.1 사업 배경", "paragraphs": [
                {"text": "누리청은 2019년부터 민원 시스템을 운영했습니다.", "refs": ["1"]},
                {"text": "노후 장비 교체가 필요합니다.", "refs": ["2"]}]},
            {"key": "c1__u2", "title": "1.2 사업 목표", "paragraphs": [
                {"text": "운영 비용을 30% 줄입니다.", "refs": ["1"]}]},
            {"key": "c2__u1", "title": "2.1 단계 전환", "paragraphs": [
                {"text": "단계별로 전환해 위험을 줄입니다.", "refs": []}]},
        ],
        "coverage": [{"requirement_id": "REQ-1", "text": "민원 통합", "section_key": "c1__u1", "status": "covered"}],
        "checks": [], "assumptions": [], "open_items": [],
    }


PLAN = {"chapters": [
    {"chapter_key": "c1", "summary": ["누리청은 2019년부터 민원 시스템을 운영했습니다.", "운영 비용을 30% 줄입니다."], "refs": ["1"],
     "blocks": [
         {"after_unit": "c1__u1", "type": "table", "text": None, "items": None,
          "table": {"columns": ["구분", "현재", "개선"], "rows": [["장비", "노후", "교체"], ["비용", "100", "70"]]}, "refs": ["1"]},
         {"after_unit": "c1__u2", "type": "kpi_row", "text": None, "table": None, "refs": ["1"],
          "items": [{"value": "30%", "label": "비용 절감"}, {"value": "2019년", "label": "운영 시작"}]}]},
    {"chapter_key": "c2", "summary": ["단계별로 전환해 위험을 줄입니다."], "refs": [],
     "blocks": [{"after_unit": "c2__u1", "type": "callout", "text": "단계 전환으로 위험을 줄입니다.", "items": None, "table": None,
                 "refs": []}]},
]}


@lru_cache(maxsize=None)
def learning_template():  # type: ignore[no-untyped-def]
    return make_template(learning_docx(), "docx")


@lru_cache(maxsize=None)
def plain_template():  # type: ignore[no-untyped-def]
    """표·상자·쪽 나누기가 없는 학습 DOCX(패턴 0)."""
    doc = Document()
    for chapter in range(2):
        doc.add_paragraph(f"{chapter + 1}. 다른 회사 장 제목", style="Heading 1")
        for index in range(3):
            text_para(doc, f"다른 회사 본문 문단 {index}입니다. 설명을 길게 이어 씁니다.")
    return make_template(save(doc), "docx")


def render(template_result=None, *, style: str = "proposal", plan=PLAN, **kwargs) -> DocxRenderResult:  # type: ignore[no-untyped-def]
    content = template_result.content if template_result is not None else None
    info = template_result.info if template_result is not None else None
    return render_document(content, document(style), plan, style=style, notice=NOTICE, info=info, chapters=CHAPTERS,
                           cover=COVER, evidence=EVIDENCE, **kwargs)


def body(result: DocxRenderResult):  # type: ignore[no-untyped-def]
    return Document(io.BytesIO(result.content)).element.body


def text_of(element) -> str:  # type: ignore[no-untyped-def]
    return "".join(node.text or "" for node in element.iter(qn("w:t")))


def find(children, needle: str, start: int = 0) -> int:  # type: ignore[no-untyped-def]
    for index in range(start, len(children)):
        if needle in text_of(children[index]):
            return index
    raise AssertionError(f"없음: {needle}")


def toc_index(children) -> int:  # type: ignore[no-untyped-def]
    for index, child in enumerate(children):
        if any("TOC" in (node.text or "") for node in child.iter(qn("w:instrText"))):
            return index
    raise AssertionError("목차 필드 없음")


def toc_end(children) -> int:  # type: ignore[no-untyped-def]
    return next(index for index in range(toc_index(children), len(children))
                if any(node.get(qn("w:fldCharType")) == "end" for node in children[index].iter(qn("w:fldChar"))))


def one_cell_tables(children) -> list:  # type: ignore[no-untyped-def]
    return [child for child in children if child.tag == qn("w:tbl") and len(child.findall(qn("w:tr"))) == 1
            and len(child.find(qn("w:tr")).findall(qn("w:tc"))) == 1]


def test_render_proposal_order_with_patterns():
    result = render(learning_template())
    children = list(body(result))
    cover = find(children, TITLE)
    toc = toc_index(children)
    chapter = find(children, "사업 이해", toc + 1)
    while "운영 비용" in text_of(children[chapter]):  # 목차 미리 채운 결과 다음의 실제 장 제목
        chapter = find(children, "사업 이해", chapter + 1)
    summary = find(children, "운영했습니다. 운영 비용", chapter)
    sub = find(children, "1.1 사업 배경", summary)
    paragraph = find(children, "노후 장비 교체", sub)
    table = find(children, "교체", paragraph + 1)
    kpi = find(children, "비용 절감", find(children, "운영 비용을 30%", table))
    chapter2 = find(children, "추진 전략", kpi)
    callout = find(children, "단계 전환으로 위험", chapter2)
    appendix = find(children, "부록 A", callout)
    assert cover < toc < chapter < summary < sub < paragraph < table < kpi < chapter2 < callout < appendix
    for kind in ("pattern:cover", "pattern:callout", "pattern:table", "pattern:kpi_row", "pattern:divider"):
        assert kind in result.used
    assert len(result.located) == len(result.used)
    locations = [location for location, _ in result.located]
    assert locations[0] == "표지" and "목차" in locations and "1장" in locations and "2장" in locations
    assert locations[-1] == "부록"
    assert all(0 <= index < len(children) for _, index in result.located)
    assert dict(zip(result.used, locations))["pattern:kpi_row"] == "1장"
    # 근거 번호 윗첨자(지금처럼)
    superscripts = [text_of(run) for run in children[paragraph].iter(qn("w:r"))
                    if run.find(f"{qn('w:rPr')}/{qn('w:vertAlign')}") is not None]
    assert superscripts == [" [2]"]


def test_render_without_patterns_uses_builtin_blocks():
    result = render(plain_template())
    assert not [kind for kind in result.used if kind.startswith("pattern:")]
    for kind in ("builtin:cover", "builtin:callout", "builtin:table", "builtin:kpi_row"):
        assert kind in result.used
    children = list(body(result))
    assert len(one_cell_tables(children)) == 3  # 장 요약 2 + 강조 상자 1
    kpi = children[find(children, "비용 절감")]
    assert kpi.tag == qn("w:tbl") and len(kpi.find(qn("w:tr")).findall(qn("w:tc"))) == 2
    value_runs = [run for run in kpi.iter(qn("w:r")) if text_of(run) == "30%"]
    assert value_runs and value_runs[0].find(f"{qn('w:rPr')}/{qn('w:b')}") is not None
    assert "다른 회사" not in "".join(text_of(child) for child in children)


def test_render_without_template_uses_fixed_style_with_builtin():
    result = render(None)
    doc = Document(io.BytesIO(result.content))
    assert "맑은 고딕" in zipfile.ZipFile(io.BytesIO(result.content)).read("word/styles.xml").decode("utf-8")
    children = list(doc.element.body)
    toc = toc_index(children)
    heading = children[find(children, "1. 사업 이해", toc + 1)]
    while heading.find(f"{qn('w:pPr')}/{qn('w:pStyle')}") is None or \
            heading.find(f"{qn('w:pPr')}/{qn('w:pStyle')}").get(qn("w:val")) != "Heading1":
        heading = children[find(children, "1. 사업 이해", children.index(heading) + 1)]
    assert "builtin:cover" in result.used and "builtin:callout" in result.used and "builtin:table" in result.used
    assert not [kind for kind in result.used if kind.startswith("pattern:")]


def test_render_terms_style_faithful_no_blocks():
    result = render(learning_template(), style="terms", plan=None)
    blocked = [kind for kind in result.used
               if kind.split(":")[1] in ("callout", "kpi_row", "table", "divider", "title_band")]
    assert blocked == []
    children = list(body(result))
    assert one_cell_tables(children) == []
    styles = {}
    for child in children[toc_end(children) + 1:]:
        style = child.find(f"{qn('w:pPr')}/{qn('w:pStyle')}") if child.tag == qn("w:p") else None
        if style is not None:
            styles.setdefault(text_of(child), style.get(qn("w:val")))
    assert styles.get("1. 사업 이해") == "Heading1" and styles.get("1.1 사업 배경") == "Heading2"


def test_rendered_cover_keeps_title_page_section():
    result = render(learning_template())
    children = list(body(result))
    toc = toc_index(children)
    section_paragraphs = [index for index, child in enumerate(children)
                          if child.find(f"{qn('w:pPr')}/{qn('w:sectPr')}") is not None]
    assert section_paragraphs and section_paragraphs[0] < toc
    cover_section = children[section_paragraphs[0]].find(f"{qn('w:pPr')}/{qn('w:sectPr')}")
    assert cover_section.find(qn("w:titlePg")) is not None
    final = children[-1]
    assert final.tag == qn("w:sectPr")
    assert final.find(qn("w:pgNumType")).get(qn("w:start")) == "1"


def test_toc_field_prefilled_without_update_fields():
    result = render(learning_template())
    children = list(body(result))
    toc = toc_index(children)
    instr = "".join(node.text or "" for node in children[toc].iter(qn("w:instrText")))
    assert 'TOC \\o "1-2" \\h \\z \\u' in instr
    end = toc_end(children)
    prefilled = [text_of(children[index]) for index in range(toc, end + 1)]
    for expected in ("1. 사업 이해", "1.1 사업 배경", "1.2 사업 목표", "2. 추진 전략", "부록 A. 요구사항 대응표"):
        assert expected in prefilled
    assert any(node.get(qn("w:fldCharType")) == "separate" for node in children[toc].iter(qn("w:fldChar")))
    archive = zipfile.ZipFile(io.BytesIO(result.content))
    settings = archive.read("word/settings.xml").decode("utf-8") if "word/settings.xml" in archive.namelist() else ""
    assert "updateFields" not in settings


def test_pattern_originals_removed():
    result = render(learning_template())
    root = body(result)
    names = [node.get(qn("w:name")) or "" for node in root.iter(qn("w:bookmarkStart"))]
    assert not [name for name in names if name.startswith(("daon_pattern_", "daon_fill_"))]
    document_xml = zipfile.ZipFile(io.BytesIO(result.content)).read("word/document.xml").decode("utf-8")
    assert "한빛" not in document_xml
    assert document_xml.count(TITLE) == 1  # 표지 한 번(원본 표지 패턴은 지움)
    children = list(root)
    assert len([child for child in children if child.find(f"{qn('w:pPr')}/{qn('w:sectPr')}") is not None]) == 1


def test_render_is_deterministic():
    first, second = render(learning_template()), render(learning_template())
    assert first.content == second.content and first.used == second.used and first.located == second.located
    assert render(None).content == render(None).content
    core = zipfile.ZipFile(io.BytesIO(first.content)).read("docProps/core.xml").decode("utf-8")
    assert TITLE in core and "2000-01-01T00:00:00Z" in core


def test_missing_template_notice():
    children = list(body(render(None, missing_template=True)))
    paragraphs = [child for child in children if child.tag == qn("w:p")]
    assert text_of(paragraphs[-1]) == TEMPLATE_MISSING_NOTE
    plain = render(None)
    assert TEMPLATE_MISSING_NOTE not in "".join(text_of(child) for child in body(plain))


def _assert_no_left_stripe(tbl, theme) -> None:  # type: ignore[no-untyped-def]
    for borders in list(tbl.iter(qn("w:tblBorders"))) + list(tbl.iter(qn("w:tcBorders"))):
        left = borders.find(qn("w:left"))
        assert left is None or left.get(qn("w:val")) in ("nil", "none")
    top = tbl.find(f"{qn('w:tblPr')}/{qn('w:tblBorders')}/{qn('w:top')}")
    assert top is not None and top.get(qn("w:val")) == "single"
    assert int(top.get(qn("w:sz"))) <= 96 and top.get(qn("w:color")) == theme["accent1"]
    fill = tbl.find(f".//{qn('w:tcPr')}/{qn('w:shd')}").get(qn("w:fill"))
    assert fill == theme["lt2"]


def test_no_left_stripe_in_builtin_callout():
    doc = Document(io.BytesIO(build_docx([], "x")))
    theme = docx_theme(doc)
    anchor = doc.element.body.find(qn("w:sectPr"))
    add_builtin_callout(doc, anchor, "요약 문장입니다.", theme=theme)
    _assert_no_left_stripe(anchor.getprevious() if anchor.getprevious().tag == qn("w:tbl")
                           else anchor.getprevious().getprevious(), theme)
    result = render(plain_template())
    rendered = Document(io.BytesIO(result.content))
    for tbl in one_cell_tables(list(rendered.element.body)):
        _assert_no_left_stripe(tbl, docx_theme(rendered))


LONG_TITLE = ("누리청 차세대 민원 통합 플랫폼과 지능형 상담 서비스 구축 및 운영 고도화 사업 제안서 " * 2).strip()


def title_sizes(result, needle: str) -> list[int]:  # type: ignore[no-untyped-def]
    children = list(body(result))
    title = children[find(children, needle)]
    return [int(node.get(qn("w:val"))) for node in title.iter(qn("w:sz"))]


def test_long_cover_title_keeps_size_and_reports_overflow():
    """설계 §5.4 F: 표지 제목은 text_fit으로 재기만 하고 글자 크기는 유지, 넘치면 결과 overflow로 알린다(작업 5 cover_overflow)."""
    long_doc = {**document(), "title": LONG_TITLE}
    builtin = render_document(None, long_doc, PLAN, style="proposal", notice=NOTICE, chapters=CHAPTERS, cover=COVER)
    assert max(title_sizes(builtin, LONG_TITLE[:20])) == 60  # 내장 표지 30pt 그대로
    assert builtin.overflow == ["cover_title"]
    template = learning_template()
    pattern = render_document(template.content, long_doc, PLAN, style="proposal", notice=NOTICE, info=template.info,
                              chapters=CHAPTERS, cover=COVER)
    assert "pattern:cover" in pattern.used
    assert max(title_sizes(pattern, LONG_TITLE[:20])) == 56  # 학습 표지 제목 28pt 그대로
    assert pattern.overflow == ["cover_title"]
    assert render(None).overflow == [] and render(learning_template()).overflow == []


def cover_texts(result) -> list[str]:  # type: ignore[no-untyped-def]
    children = list(body(result))
    return [text_of(p) for child in children[:toc_index(children)] for p in child.iter(qn("w:p"))]


def test_cover_without_date_drops_line():
    template = learning_template()
    full = cover_texts(render(template))
    result = render_document(template.content, document(), PLAN, style="proposal", notice=NOTICE, info=template.info,
                             chapters=CHAPTERS, cover={"subtitle": COVER["subtitle"], "author": COVER["author"]})
    dated = [text for text in full if text]
    assert COVER["date"] in dated
    without = cover_texts(result)
    assert COVER["date"] not in without
    assert len(without) == len(full) - 1  # 날짜 줄을 빈 줄로 남기지 않고 줄째 지움


def bookmarks_inside_paragraphs(content: bytes) -> bytes:
    """Word로 저장하면 흔한 모양: 본문 단계 패턴 북마크 시작·끝을 블록 첫·끝 문단 안으로 옮긴다."""
    doc = Document(io.BytesIO(content))
    root = doc.element.body
    for start in [node for node in root if node.tag == qn("w:bookmarkStart")
                  and (node.get(qn("w:name")) or "").startswith("daon_pattern_")]:
        end = next(node for node in root if node.tag == qn("w:bookmarkEnd") and node.get(qn("w:id")) == start.get(qn("w:id")))
        first, last = start.getnext(), end.getprevious()
        first_p = first if first.tag == qn("w:p") else next(first.iter(qn("w:p")))
        last_p = last if last.tag == qn("w:p") else list(last.iter(qn("w:p")))[-1]
        root.remove(start)
        root.remove(end)
        first_p.insert(1 if first_p.find(qn("w:pPr")) is not None else 0, start)
        last_p.append(end)
    return save(doc)


def test_pattern_originals_removed_when_bookmarks_inside_paragraphs():
    template = learning_template()
    moved = bookmarks_inside_paragraphs(template.content)
    before = Document(io.BytesIO(moved)).element.body
    assert [node for node in before.iter(qn("w:bookmarkStart")) if node.getparent() is not before]
    result = render_document(moved, document(), PLAN, style="proposal", notice=NOTICE, info=template.info,
                             chapters=CHAPTERS, cover=COVER)
    root = body(result)
    names = [node.get(qn("w:name")) or "" for node in root.iter(qn("w:bookmarkStart"))]
    assert not [name for name in names if name.startswith("daon_pattern_")]
    children = list(root)
    last_block = max(index for _, index in result.located)
    tail = children[last_block:-1]
    # 마지막 부록 블록 뒤에 남은 빈 원본 패턴(빈 표·표지 구역 문단)이 없다
    assert not [child for child in tail if child.tag == qn("w:tbl") and not text_of(child).strip()]
    assert not [child for child in tail if child.find(f"{qn('w:pPr')}/{qn('w:sectPr')}") is not None]


def test_unpaired_pattern_bookmark_start_only_removed():
    template = learning_template()
    doc = Document(io.BytesIO(template.content))
    root = doc.element.body
    ends = [node for node in root if node.tag == qn("w:bookmarkEnd")]
    root.remove(ends[-1])  # 마지막 패턴의 짝 끝을 없앤다
    result = render_document(save(doc), document(), PLAN, style="proposal", notice=NOTICE, info=template.info,
                             chapters=CHAPTERS, cover=COVER)
    names = [node.get(qn("w:name")) or "" for node in body(result).iter(qn("w:bookmarkStart"))]
    assert not [name for name in names if name.startswith("daon_pattern_")]


def test_failed_divider_leaves_no_pending_page_break(monkeypatch):
    import daon2_user_api.authoring.docx_render as module
    monkeypatch.setattr(module, "fill_divider", lambda *args, **kwargs: False)
    result = render(learning_template())
    children = list(body(result))
    chapter2 = find(children, "2. 추진 전략", toc_end(children) + 1)
    assert "pattern:title_band" in result.used and "pattern:divider" not in result.used
    breaks = [child for child in children[chapter2 - 1:chapter2 + 1]
              if child.find(f"{qn('w:pPr')}/{qn('w:pageBreakBefore')}") is not None]
    assert breaks == []  # 장 구분 실패 뒤 제목 띠 앞에서 쪽을 나누지 않는다


# ---------------------------------------------------------------- 최종 검토 수정

_BOUND = ('<w:sdt {ns}><w:sdtPr><w:alias w:val="한빛 {name}"/><w:id w:val="{id}"/><w:placeholder><w:docPart w:val="DP{id}"/>'
          '</w:placeholder><w:showingPlcHdr/><w:dataBinding w:prefixMappings="xmlns:ns0=\'http://purl.org/dc/elements/1.1/\'" '
          'w:xpath="/ns1:coreProperties[1]/ns0:{field}[1]" w:storeItemID="{{6C3C8BC8-F283-45AE-878A-BAB7291924A1}}"/>'
          '<w:text/></w:sdtPr><w:sdtContent><w:r><w:rPr><w:rStyle w:val="PlaceholderText"/>{size}</w:rPr>'
          '<w:t>{text}</w:t></w:r></w:sdtContent></w:sdt>')


def _bound_paragraph(doc, text: str, field: str, half_points: int, number: int):  # type: ignore[no-untyped-def]
    from docx.oxml import parse_xml
    from test_docx_patterns import NSDECL
    paragraph = doc.add_paragraph()
    size = f'<w:b/><w:sz w:val="{half_points}"/>' if half_points >= 40 else f'<w:sz w:val="{half_points}"/>'
    paragraph._p.append(parse_xml(_BOUND.format(ns=NSDECL, name=field, id=number, field=field, size=size, text=text)))
    return paragraph


def bound_cover_docx() -> bytes:
    """Word 기본 표지(삽입 › 표지): 제목·부제·작성자를 문서 속성에 데이터 바인딩한 sdt + 자리표시자 상태."""
    from docx.enum.text import WD_BREAK
    from test_docx_patterns import wrap_in_sdt
    doc = Document()
    title = _bound_paragraph(doc, "한빛 차세대 제안서", "title", 56, 11)
    subtitle = _bound_paragraph(doc, "한빛 통합 사업", "subject", 36, 12)
    author = _bound_paragraph(doc, "한빛 담당자", "creator", 24, 13)
    date = text_para(doc, "2024. 5. 3.", 24)
    end = doc.add_paragraph()
    end.add_run().add_break(WD_BREAK.PAGE)
    wrap_in_sdt(doc, [title, subtitle, author, date, end], "Cover Pages")
    doc.add_paragraph("Ⅰ. 개요", style="Heading 1")
    for index in range(3):
        text_para(doc, f"본문 {index} 한빛 설명")
    return save(doc)


def _binding_left(content: bytes) -> dict[str, int]:
    xml = zipfile.ZipFile(io.BytesIO(content)).read("word/document.xml").decode("utf-8")
    return {name: xml.count(name) for name in ("dataBinding", "showingPlcHdr", "w:placeholder", "PlaceholderText")}


def test_data_bound_cover_controls_cleared():
    template = make_template(bound_cover_docx(), "docx")
    assert set(_binding_left(template.content).values()) == {0}
    result = render(template)
    assert set(_binding_left(result.content).values()) == {0}
    texts = cover_texts(result)
    assert TITLE in texts and COVER["subtitle"] in texts  # Word가 바인딩 값으로 덮어쓰지 않아 채운 줄이 남는다


def _icon_every_kpi_cell(template_result):  # type: ignore[no-untyped-def]
    """학습 틀의 숫자 강조 행 패턴에서 첫 칸 아이콘을 모든 칸에 복사한다(칸마다 아이콘이 있는 디자인)."""
    import copy

    from daon2_user_api.authoring.docx_patterns import pattern_blocks
    doc = Document(io.BytesIO(template_result.content))
    tbl = next(elements for kind, _, elements in pattern_blocks(doc.element.body) if kind == "kpi_row")[0]
    cells = tbl.find(qn("w:tr")).findall(qn("w:tc"))
    icon = next(r for r in cells[0].iter(qn("w:r")) if r.find(qn("w:drawing")) is not None)
    for number, cell in enumerate(cells[1:], 2):
        clone = copy.deepcopy(icon)
        clone.find(f".//{{http://schemas.openxmlformats.org/drawingml/2006/wordprocessingDrawing}}docPr").set("id", str(900 + number))
        cell.findall(qn("w:p"))[-1].append(clone)
    return save(doc)


def test_docpr_ids_unique_when_kpi_cells_grow():
    template = learning_template()
    content = _icon_every_kpi_cell(template)
    plan = {"chapters": [{"chapter_key": "c1", "summary": [], "refs": [], "blocks": [
        {"after_unit": "c1__u1", "type": "kpi_row", "text": None, "table": None, "refs": [],
         "items": [{"value": f"{n}0%", "label": f"항목 {n}"} for n in range(4)]}]}]}
    first = render_document(content, document(), plan, style="proposal", notice=NOTICE, info=template.info,
                            chapters=CHAPTERS, cover=COVER, evidence=EVIDENCE)
    assert "pattern:kpi_row" in first.used
    archive = zipfile.ZipFile(io.BytesIO(first.content))
    ids = []
    for name in archive.namelist():
        if name.startswith("word/") and name.endswith(".xml"):
            ids += re.findall(r'<wp:docPr [^>]*?\bid="(\d+)"', archive.read(name).decode("utf-8"))
    assert len(ids) >= 4 and len(ids) == len(set(ids))
    again = render_document(content, document(), plan, style="proposal", notice=NOTICE, info=template.info,
                            chapters=CHAPTERS, cover=COVER, evidence=EVIDENCE)
    assert again.content == first.content


# ---------------------------------------------------------------- ④ 품질 4: Word로 다시 저장한 틀(문단 안 북마크)

def _pattern_shape(content: bytes) -> list[tuple[str, int, int]]:
    from daon2_user_api.authoring.docx_patterns import pattern_blocks
    return [(kind, n, len(elements)) for kind, n, elements in pattern_blocks(Document(io.BytesIO(content)).element.body)]


def test_pattern_blocks_read_bookmarks_inside_paragraphs():
    """북마크 시작·끝이 첫·마지막 문단(표 칸) 안에 있어도 그것을 품은 본문 자식 범위를 같은 패턴으로 읽는다."""
    template = learning_template()
    moved = bookmarks_inside_paragraphs(template.content)
    assert _pattern_shape(moved) == _pattern_shape(template.content) and _pattern_shape(moved)


def test_render_word_saved_template_uses_patterns():
    template = learning_template()
    moved = bookmarks_inside_paragraphs(template.content)
    result = render_document(moved, document(), PLAN, style="proposal", notice=NOTICE, info=template.info,
                             chapters=CHAPTERS, cover=COVER, evidence=EVIDENCE)
    expected = render(template)
    patterns = [kind for kind in expected.used if kind.startswith("pattern:")]
    assert {"pattern:cover", "pattern:callout", "pattern:table", "pattern:kpi_row"} <= set(patterns)
    assert [kind for kind in result.used if kind.startswith("pattern:")] == patterns
    assert "builtin:cover" not in result.used and "builtin:callout" not in result.used
    root = body(result)
    starts = {node.get(qn("w:id")): node.get(qn("w:name")) or "" for node in root.iter(qn("w:bookmarkStart"))}
    assert not [name for name in starts.values() if name.startswith("daon_pattern_")]  # 원본·복제본의 패턴 표시 0
    assert all(node.get(qn("w:id")) in starts for node in root.iter(qn("w:bookmarkEnd")))  # 짝 없는 끝 없음
    assert len(list(root)) == len(list(body(expected)))  # 남은 원본 블록 0(본문 단계 북마크 판과 같은 수)


def test_reclean_word_saved_template_keeps_patterns():
    from daon2_user_api.authoring.template_maker import make_template

    template = learning_template()
    moved = bookmarks_inside_paragraphs(template.content)
    again = make_template(moved, "docx")
    assert _pattern_shape(again.content) == _pattern_shape(template.content)
    plain = make_template(template.content, "docx")  # 본문 단계 북마크 판을 다시 정리한 결과와 같다(다시 정리는 남긴 블록 수를 센다)
    assert again.info["patterns"] == plain.info["patterns"]
    assert [p["type"] for p in again.info["patterns"]] == [p["type"] for p in template.info["patterns"]]
    from daon2_user_api.authoring.docx_patterns import cover_roles, pattern_blocks
    cover = [elements for kind, _, elements in pattern_blocks(Document(io.BytesIO(again.content)).element.body) if kind == "cover"][0]
    assert set(cover_roles(cover)) == {"title", "subtitle", "author", "date"}


def bookmarks_at_neighbor_edges(content: bytes, *, ends: bool) -> bytes:
    """Word 모양 변형: ends면 패턴 끝 북마크를 다음 블록 첫 문단 맨 앞(문단 속성 뒤, 내용 run 앞)에, 아니면 시작 북마크를
    앞 블록 마지막 문단 맨 끝(모든 run 뒤)에 둔다. 옮길 이웃이 없으면 블록 안(첫·마지막 문단)으로 옮긴다."""
    doc = Document(io.BytesIO(content))
    root = doc.element.body
    for start in [node for node in root if node.tag == qn("w:bookmarkStart")
                  and (node.get(qn("w:name")) or "").startswith("daon_pattern_")]:
        end = next(node for node in root if node.tag == qn("w:bookmarkEnd") and node.get(qn("w:id")) == start.get(qn("w:id")))
        first, last = start.getnext(), end.getprevious()
        before, after = start.getprevious(), end.getnext()
        while before is not None and before.tag not in (qn("w:p"), qn("w:tbl")):
            before = before.getprevious()
        while after is not None and after.tag not in (qn("w:p"), qn("w:tbl")):
            after = after.getnext()
        first_p = first if first.tag == qn("w:p") else next(first.iter(qn("w:p")))
        last_p = last if last.tag == qn("w:p") else list(last.iter(qn("w:p")))[-1]
        root.remove(start)
        root.remove(end)
        if ends and after is not None:
            target = after if after.tag == qn("w:p") else next(after.iter(qn("w:p")))
            target.insert(1 if target.find(qn("w:pPr")) is not None else 0, end)
        else:
            last_p.append(end)
        if not ends and before is not None:
            (before if before.tag == qn("w:p") else list(before.iter(qn("w:p")))[-1]).append(start)
        else:
            first_p.insert(1 if first_p.find(qn("w:pPr")) is not None else 0, start)
    return save(doc)


def test_pattern_bookmarks_at_neighbor_edges_keep_blocks():
    """검토 수정 1: 끝 북마크가 다음 블록 첫 문단 맨 앞, 시작 북마크가 앞 블록 마지막 문단 맨 끝에 있어도 앞 블록이 다음 블록을
    삼키지 않고 유형·요소가 원래대로. 렌더도 같은 패턴을 쓰고 원본 블록이 남지 않는다."""
    template = learning_template()
    expected = render(template)
    for ends in (True, False):
        moved = bookmarks_at_neighbor_edges(template.content, ends=ends)
        assert _pattern_shape(moved) == _pattern_shape(template.content), ends
        result = render_document(moved, document(), PLAN, style="proposal", notice=NOTICE, info=template.info,
                                 chapters=CHAPTERS, cover=COVER, evidence=EVIDENCE)
        assert [k for k in result.used if k.startswith("pattern:")] == [k for k in expected.used if k.startswith("pattern:")]
        assert len(list(body(result))) == len(list(body(expected))), ends


# ---------------------------------------------------------------- WO-N12 작업 5: 목차 세션 제목 1·2·3

OUTLINE_DOC = [{"key": "o1", "level": 1, "title": "사업 이해"}, {"key": "o2", "level": 2, "title": "사업 배경"},
               {"key": "o3", "level": 1, "title": "기술 부문"}, {"key": "o4", "level": 2, "title": "시스템 구성"},
               {"key": "o5", "level": 3, "title": "서버 구성"}, {"key": "o6", "level": 3, "title": "네트워크 구성"},
               {"key": "o7", "level": 1, "title": "사업 관리"}]


def outline_document() -> dict:
    def section(key: str, leaf: str, part: int, title: str, text: str) -> dict:
        return {"key": key, "outline_key": leaf, "part": part, "title": title, "paragraphs": [{"text": text, "refs": []}]}

    return {**document(), "outline": OUTLINE_DOC, "coverage": [], "sections": [
        section("o1__u201", "o2", 1, "사업 배경", "배경 첫 부분입니다."),
        section("o1__u202", "o2", 2, "사업 배경", "배경 둘째 부분입니다."),
        section("o3__u501", "o5", 1, "서버 구성", "서버 첫 부분입니다."),
        section("o3__u502", "o5", 2, "서버 구성", "서버 둘째 부분입니다."),
        section("o3__u601", "o6", 1, "네트워크 구성", "네트워크 본문입니다."),
        section("o7__u701", "o7", 1, "사업 관리", "관리 본문입니다.")]}


def _style_of(paragraph) -> str | None:  # type: ignore[no-untyped-def]
    found = paragraph.find(f"{qn('w:pPr')}/{qn('w:pStyle')}")
    return found.get(qn("w:val")) if found is not None else None


def test_render_outline_headings_levels():
    from daon2_user_api.authoring.docx_render import outline_headings

    sections = outline_document()["sections"]
    assert outline_headings(OUTLINE_DOC, sections[0], None) == [(2, "사업 배경")]
    assert outline_headings(OUTLINE_DOC, sections[1], "o2") == []  # 부분 2에는 제목 없음
    assert outline_headings(OUTLINE_DOC, sections[2], "o2") == [(2, "시스템 구성"), (3, "서버 구성")]
    assert outline_headings(OUTLINE_DOC, sections[4], "o5") == [(3, "네트워크 구성")]  # 같은 2단계 상위는 다시 쓰지 않음
    assert outline_headings(OUTLINE_DOC, sections[5], "o6") == []  # 1단계 잎은 장 제목만

    chapters = {"o1": "사업 이해", "o3": "기술 부문", "o7": "사업 관리"}
    result = render_document(None, outline_document(), None, style="proposal", notice=NOTICE, chapters=chapters, cover=COVER,
                             evidence=[])
    children = list(body(result))
    start = toc_end(children) + 1
    headings = [(_style_of(child), text_of(child)) for child in children[start:]
                if child.tag == qn("w:p") and (_style_of(child) or "").startswith("Heading")]
    assert headings[:7] == [("Heading1", "사업 이해"), ("Heading2", "사업 배경"), ("Heading1", "기술 부문"),
                            ("Heading2", "시스템 구성"), ("Heading3", "서버 구성"), ("Heading3", "네트워크 구성"),
                            ("Heading1", "사업 관리")]
    body_texts = [text_of(child) for child in children[start:]]
    assert body_texts.count("사업 배경") == 1 and body_texts.count("서버 구성") == 1
    assert body_texts.index("서버 구성") < body_texts.index("서버 첫 부분입니다.") < body_texts.index("서버 둘째 부분입니다.")
    toc = [text_of(child) for child in children[toc_index(children):toc_end(children) + 1]]
    assert toc[:5] == ["사업 이해", "사업 배경", "기술 부문", "시스템 구성", "사업 관리"]  # 목차 줄은 2단계까지
    styles = Document(io.BytesIO(result.content)).styles.element
    assert any(style.get(qn("w:styleId")) == "Heading3" for style in styles.iterchildren(qn("w:style")))
    again = render_document(None, outline_document(), None, style="proposal", notice=NOTICE, chapters=chapters, cover=COVER,
                            evidence=[])
    assert again.content == result.content  # 결정적


def test_render_without_outline_same_bytes():
    for template in (None, learning_template(), plain_template()):
        base = render(template)
        content = template.content if template is not None else None
        info = template.info if template is not None else None
        for empty in (None, []):
            same = render_document(content, {**document(), "outline": empty}, PLAN, style="proposal", notice=NOTICE, info=info,
                                   chapters=CHAPTERS, cover=COVER, evidence=EVIDENCE)
            assert same.content == base.content and same.used == base.used and same.located == base.located
    styles = Document(io.BytesIO(render(None).content)).styles.element
    assert not any(style.get(qn("w:styleId")) == "Heading3" for style in styles.iterchildren(qn("w:style")))
    children = list(body(render(None)))
    toc = [text_of(child) for child in children[toc_index(children):toc_end(children) + 1]]
    assert toc[:3] == ["1. 사업 이해", "1.1 사업 배경", "1.2 사업 목표"]  # 목차 세션이 아니면 소목차 제목 그대로
