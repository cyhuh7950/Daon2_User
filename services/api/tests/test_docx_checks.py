"""DOCX 자동 점검(WO-N11 ④ 작업 5, 설계 §5.4-D)."""
from __future__ import annotations

import io

from docx import Document
from docx.oxml import OxmlElement
from docx.oxml.ns import qn
from docx.shared import Pt
from test_docx_render import PLAN, document, learning_template, render

from daon2_user_api.authoring.docx_checks import check_docx, docx_check
from daon2_user_api.authoring.slide_plan import cleanup_check, old_text_banned


def save(doc) -> bytes:  # type: ignore[no-untyped-def]
    buffer = io.BytesIO()
    doc.save(buffer)
    return buffer.getvalue()


def codes(issues: list[dict]) -> list[tuple[str, str]]:
    return [(i["location"], i["code"]) for i in issues]


def check(doc, banned=(), located=(), overflow=()):  # type: ignore[no-untyped-def]
    return check_docx(save(doc), banned_texts=list(banned), located=list(located), overflow=list(overflow))


def test_detects_old_text_in_body_header_and_properties():
    doc = Document()
    doc.add_paragraph("이 문서는 구구 주식회사를 위한 것입니다.")
    doc.sections[0].header.paragraphs[0].text = "구구 주식회사 제안서"
    doc.core_properties.author = "구구 주식회사 담당"
    issues = check(doc, banned=["구구 주식회사"], located=[("표지", 0)])
    assert ("표지", "old_text") in codes(issues)
    assert ("머리말·꼬리말", "old_text") in codes(issues)
    assert ("문서 속성", "old_text") in codes(issues)


def test_detects_placeholder_token():
    doc = Document()
    doc.add_paragraph("고객: {{고객명}}")
    doc.add_paragraph("금액 [작성 필요] 또는 xxxx 와 Lorem ipsum")
    issues = check(doc, located=[("1장", 0)])
    assert [i["detail"] for i in issues if i["code"] == "placeholder_token"] == [
        "자리 표시 글자 '{{'가 남아 있습니다", "자리 표시 글자 '[작성 필요]'가 남아 있습니다",
        "자리 표시 글자 'xxxx'가 남아 있습니다", "자리 표시 글자 'Lorem'가 남아 있습니다"]
    assert {i["location"] for i in issues} == {"1장"}


def test_detects_pattern_leftover():
    doc = Document()
    paragraph = doc.add_paragraph("본문")
    start = OxmlElement("w:bookmarkStart")
    start.set(qn("w:id"), "7")
    start.set(qn("w:name"), "daon_pattern_callout_1")
    paragraph._p.insert(0, start)
    issues = check(doc, located=[("1장", 0)])
    assert codes(issues) == [("1장", "pattern_leftover")]


def test_detects_empty_block():
    doc = Document()
    doc.add_paragraph("앞 문단")
    doc.add_table(rows=1, cols=2)
    filled = doc.add_table(rows=1, cols=1)
    filled.cell(0, 0).text = "내용"
    issues = check(doc, located=[("표지", 0), ("1장", 1)])
    assert codes(issues) == [("1장", "empty_block")]


def test_detects_table_too_wide():
    doc = Document()
    section = doc.sections[0]
    text_width = section.page_width - section.left_margin - section.right_margin
    table = doc.add_table(rows=1, cols=2)
    table.cell(0, 0).text = "가"
    table.cell(0, 1).text = "나"
    for column in table.columns:
        column.width = int(text_width * 0.8)  # 합 160%
    issues = check(doc, located=[("1장", 0)])
    assert codes(issues) == [("1장", "table_too_wide")]
    for column in table.columns:
        column.width = int(text_width * 0.5)
    assert check(doc, located=[("1장", 0)]) == []


def test_detects_cover_overflow():
    issues = check(Document(), overflow=["cover_title"])
    assert codes(issues) == [("표지", "cover_overflow")]


def test_detects_direct_format_over_thirty_percent():
    doc = Document()
    for index in range(10):
        run = doc.add_paragraph().add_run(f"문단 {index}")
        if index < 4:
            run.font.size = Pt(15)
    assert codes(check(doc)) == [("본문", "direct_format")]
    ok = Document()
    for index in range(10):
        run = ok.add_paragraph().add_run(f"문단 {index}")
        if index < 3:
            run.font.size = Pt(15)
    assert check(ok) == []


def test_docx_check_result_shape():
    issues = [{"location": "표지", "code": "cover_overflow", "detail": "x"}]
    assert docx_check(issues, 7) == {"id": "docx_check", "title": "문서 점검", "status": "done",
                                     "summary": {"blocks": 7, "issues": 1}, "items": issues}


def test_cleanup_check_counts_kept_cover_pictures():
    summary = cleanup_check({"removed_texts": ["a"], "kept_cover_pictures": 2})["summary"]
    assert summary["kept_cover_pictures"] == 2
    assert "kept_cover_pictures" not in cleanup_check({"removed_texts": []})["summary"]


def test_rendered_document_has_no_issues():
    template = learning_template()
    body = [p["text"] for s in document()["sections"] for p in s["paragraphs"]]
    for chapter in PLAN["chapters"]:  # 계획의 요약·블록 글도 이번 작성의 본문 글자
        body += chapter["summary"] + [b["text"] or "" for b in chapter["blocks"]]
        body += [i["label"] for b in chapter["blocks"] for i in b["items"] or []]
    banned = old_text_banned(template.info["removed_texts"], body, [])
    for result in (render(template), render(None)):
        issues = check_docx(result.content, banned_texts=banned, located=result.located, overflow=result.overflow)
        assert issues == []
