"""DOCX 블록 복제·채우기(WO-N11 ④ 작업 3, 설계 §5.4-C). 합성 템플릿은 작업 1 시험 헬퍼를 재사용한다."""
from __future__ import annotations

import io

from docx import Document
from docx.oxml import OxmlElement, parse_xml
from docx.oxml.ns import qn
from test_docx_patterns import TEXT_BOX, blocks_by_type, learning_docx, png_bytes, save

from daon2_user_api.authoring.docx_fill import (
    clone_block,
    fill_band,
    fill_callout,
    fill_cover,
    fill_divider,
    fill_kpi_row,
    fill_table,
)
from daon2_user_api.authoring.template_maker import make_template

WP = "{http://schemas.openxmlformats.org/drawingml/2006/wordprocessingDrawing}"


def template_doc():  # type: ignore[no-untyped-def]
    doc = Document(io.BytesIO(make_template(learning_docx(), "docx").content))
    return doc, doc.element.body, blocks_by_type(doc.element.body)


def anchor_of(body):  # type: ignore[no-untyped-def]
    return body.find(qn("w:sectPr"))


def texts(elements) -> list[str]:  # type: ignore[no-untyped-def]
    return [node.text or "" for element in elements for node in element.iter(qn("w:t"))]


def paragraphs(elements) -> list:  # type: ignore[no-untyped-def]
    return [p for element in elements for p in element.iter(qn("w:p"))]


def reopen(doc):  # type: ignore[no-untyped-def]
    return Document(io.BytesIO(save(doc)))


def test_clone_block_ids_unique_and_rels_valid():
    doc, body, found = template_doc()
    anchor = anchor_of(body)
    for kind in ("cover", "kpi_row", "table", "cover"):
        copies = clone_block(doc, found[kind][0], anchor)
        assert len(copies) == len(found[kind][0])
    again = reopen(doc)
    root = again.element.body
    doc_pr = [e.get("id") for e in root.iter(WP + "docPr")]
    assert len(doc_pr) > 4 and len(doc_pr) == len(set(doc_pr))
    starts = [e.get(qn("w:id")) for e in root.iter(qn("w:bookmarkStart"))]
    ends = [e.get(qn("w:id")) for e in root.iter(qn("w:bookmarkEnd"))]
    assert len(starts) == len(set(starts)) and sorted(starts) == sorted(ends)
    embeds = {e.get(qn("r:embed")) for e in root.iter(qn("a:blip"))}
    assert embeds and all(rid in again.part.rels for rid in embeds)
    # 복제본에는 패턴 북마크가 없고 원본 표지 역할 4개만 남는다
    names = [e.get(qn("w:name")) for e in root.iter(qn("w:bookmarkStart"))]
    assert sum(name.startswith("daon_pattern_cover_") and name[19:] in ("title", "subtitle", "author", "date")
               for name in names) == 4


def test_clone_restarts_numbering():
    doc = Document()
    numbering = doc.part.numbering_part.element
    first_num = numbering.findall(qn("w:num"))[0]
    num_id = first_num.get(qn("w:numId"))
    abstract = first_num.find(qn("w:abstractNumId")).get(qn("w:val"))
    paragraph = doc.add_paragraph("항목")
    properties = paragraph._p.get_or_add_pPr()
    numpr = OxmlElement("w:numPr")
    level = OxmlElement("w:ilvl")
    level.set(qn("w:val"), "0")
    ident = OxmlElement("w:numId")
    ident.set(qn("w:val"), num_id)
    numpr.append(level)
    numpr.append(ident)
    properties.append(numpr)
    anchor = anchor_of(doc.element.body)
    one = clone_block(doc, [paragraph._p], anchor)[0]
    two = clone_block(doc, [paragraph._p], anchor)[0]
    path = f"{qn('w:pPr')}/{qn('w:numPr')}/{qn('w:numId')}"
    ids = [p.find(path).get(qn("w:val")) for p in (paragraph._p, one, two)]
    assert len(set(ids)) == 3
    again = reopen(doc)
    nums = {n.get(qn("w:numId")): n for n in again.part.numbering_part.element.findall(qn("w:num"))}
    for new_id in ids[1:]:
        num = nums[new_id]
        assert num.find(qn("w:abstractNumId")).get(qn("w:val")) == abstract
        assert num.find(qn("w:lvlOverride")).find(qn("w:startOverride")).get(qn("w:val")) == "1"


def test_fill_cover_roles_and_drop_empty_role_line():
    doc, body, found = template_doc()
    copies = clone_block(doc, found["cover"][0], anchor_of(body))
    before = len(paragraphs(copies))
    fill_cover(copies, title="새 제안서", subtitle="새 사업", author=None, date="2026. 12. 2.")
    assert sorted(t for t in texts(copies) if t) == sorted(["새 제안서", "새 사업", "2026. 12. 2."])
    assert len(paragraphs(copies)) == before - 1  # 작성 주체 줄이 줄째 사라짐
    assert not [e for c in copies for e in c.iter(qn("w:bookmarkStart"))
                if (e.get(qn("w:name")) or "").startswith("daon_")]
    # 첫 런 서식(제목 28pt)이 그대로
    title = next(p for p in paragraphs(copies) if "새 제안서" in "".join(t.text or "" for t in p.iter(qn("w:t"))))
    assert title.find(f".//{qn('w:sz')}").get(qn("w:val")) == "56"
    # 원본 표지는 그대로 역할 북마크를 갖는다
    assert [e for c in found["cover"][0] for e in c.iter(qn("w:bookmarkStart"))]
    reopen(doc)


def test_fill_table_more_rows_and_fewer_columns_keeps_header_format():
    doc, body, found = template_doc()
    copies = clone_block(doc, found["table"][0], anchor_of(body))
    columns = ["구분", "내용"]
    rows = [[f"행{i}", f"값{i}"] for i in range(5)]
    assert fill_table(copies, columns, rows) is True
    tbl = copies[0]
    trs = tbl.findall(qn("w:tr"))
    assert len(trs) == 6
    head = trs[0].findall(qn("w:tc"))
    assert len(head) == 2
    assert head[0].find(f"{qn('w:tcPr')}/{qn('w:shd')}").get(qn("w:fill")) == "1F4E79"
    assert head[0].find(f".//{qn('w:b')}") is not None
    assert [t for t in texts([tbl]) if t] == columns + [v for row in rows for v in row]
    assert len(tbl.find(qn("w:tblGrid"))) == 2
    # 더 많은 열: 열 서식 반복, 칸 수 5
    more = clone_block(doc, found["table"][0], anchor_of(body))
    assert fill_table(more, list("ABCDE"), [list("12345")]) is True
    cells = more[0].findall(qn("w:tr"))[0].findall(qn("w:tc"))
    assert len(cells) == 5 and len(more[0].find(qn("w:tblGrid"))) == 5
    assert all(c.find(f"{qn('w:tcPr')}/{qn('w:shd')}") is not None for c in cells)
    widths = [int(c.find(f"{qn('w:tcPr')}/{qn('w:tcW')}").get(qn("w:w"))) for c in cells]
    assert all(w > 0 for w in widths)
    reopen(doc)


def test_fill_table_widths_follow_text_length():
    doc, body, found = template_doc()
    copies = clone_block(doc, found["table"][0], anchor_of(body))
    fill_table(copies, ["번호", "아주 긴 설명이 들어가는 열입니다 길게 길게"], [["1", "설명 설명 설명 설명 설명 설명"]])
    grid = [int(g.get(qn("w:w"))) for g in copies[0].find(qn("w:tblGrid"))]
    assert grid[1] > grid[0] > 0


def test_fill_kpi_row_count_change():
    doc, body, found = template_doc()
    anchor = anchor_of(body)

    def run(items):  # type: ignore[no-untyped-def]
        copies = clone_block(doc, found["kpi_row"][0], anchor)
        return copies, fill_kpi_row(copies, items)

    copies, ok = run([{"value": "10억", "label": "예산"}, {"value": "5%", "label": "절감"}])
    assert ok is True
    cells = copies[0].find(qn("w:tr")).findall(qn("w:tc"))
    assert len(cells) == 2 and len(copies[0].find(qn("w:tblGrid"))) == 2
    assert [t for t in texts(copies) if t] == ["10억", "예산", "5%", "절감"]
    copies, ok = run([{"value": str(i), "label": f"항목{i}"} for i in range(4)])
    assert ok is True and len(copies[0].find(qn("w:tr")).findall(qn("w:tc"))) == 4
    assert [t for t in texts(copies) if t][::2] == ["0", "1", "2", "3"]
    last = copies[0].find(qn("w:tr")).findall(qn("w:tc"))[3]
    assert last.find(f".//{qn('w:sz')}").get(qn("w:val")) == "48"  # 늘린 칸도 같은 서식
    assert run([{"value": "1", "label": "a"}])[1] is False
    over, ok = run([{"value": str(i), "label": "x"} for i in range(5)])
    assert ok is False and not [t for t in texts(over) if t]
    reopen(doc)


def test_fill_clears_unfilled_runs():
    doc, body, found = template_doc()
    anchor = anchor_of(body)
    callout = clone_block(doc, found["callout"][0], anchor)
    assert fill_callout(callout, "요약 문장입니다.") is True
    assert [t for t in texts(callout) if t] == ["요약 문장입니다."]
    if callout[0].tag == qn("w:tbl"):
        cell = callout[0].find(f"{qn('w:tr')}/{qn('w:tc')}")
        assert len(cell.findall(qn("w:p"))) == 1
    band = clone_block(doc, found["title_band"][0], anchor)
    assert fill_band(band, "1. 사업 이해") is True
    assert [t for t in texts(band) if t] == ["1. 사업 이해"]
    assert band[0].find(f".//{qn('w:sz')}").get(qn("w:val")) == "32"  # 첫 런 서식 유지
    divider = clone_block(doc, found["divider"][0], anchor)
    fill_divider(divider, "Ⅰ. 개요", None)
    assert [t for t in texts(divider) if t] == ["Ⅰ. 개요"]
    divider = clone_block(doc, found["divider"][0], anchor)
    fill_divider(divider, "Ⅱ. 추진", "부제")
    assert [t for t in texts(divider) if t] == ["Ⅱ. 추진", "부제"]
    reopen(doc)


def test_fill_unexpected_shape_returns_false_and_clears():
    doc, body, found = template_doc()
    copies = clone_block(doc, found["kpi_row"][0], anchor_of(body))
    assert fill_table(copies, ["a"], [["b"]]) is False  # 표 모양이지만 머리 행·본문 행 없음
    assert not [t for t in texts(copies) if t]
    para = clone_block(doc, found["cover"][0][:1], anchor_of(body))
    assert fill_kpi_row(para, [{"value": "1", "label": "a"}, {"value": "2", "label": "b"}]) is False


# ---------------------------------------------------------------- 수정 1회차

def test_clone_ids_unique_with_header_logo():
    doc, body, found = template_doc()
    header = doc.sections[0].header
    header.is_linked_to_previous = False
    header.paragraphs[0].add_run().add_picture(io.BytesIO(png_bytes()))
    ids = list(header._element.iter(WP + "docPr"))
    assert ids
    ids[0].set("id", "63")  # 본문 최댓값 바로 뒤 번호와 겹치게 한다
    holder = header.paragraphs[0]._p
    start = OxmlElement("w:bookmarkStart")
    start.set(qn("w:id"), "70")
    start.set(qn("w:name"), "head_mark")
    end = OxmlElement("w:bookmarkEnd")
    end.set(qn("w:id"), "70")
    holder.append(start)
    holder.append(end)
    anchor = anchor_of(body)
    for _ in range(3):
        clone_block(doc, found["cover"][0], anchor)
        clone_block(doc, found["kpi_row"][0], anchor)
    again = reopen(doc)
    ids_all = [e.get("id") for e in again.element.body.iter(WP + "docPr")]
    ids_all += [e.get("id") for e in again.sections[0].header._element.iter(WP + "docPr")]
    assert len(ids_all) == len(set(ids_all))
    mark_ids = [e.get(qn("w:id")) for e in again.element.body.iter(qn("w:bookmarkStart"))]
    mark_ids += [e.get(qn("w:id")) for e in again.sections[0].header._element.iter(qn("w:bookmarkStart"))]
    assert len(mark_ids) == len(set(mark_ids))


def test_fill_cover_role_in_text_box_not_removed():
    doc = Document()
    paragraph = doc.add_paragraph()
    paragraph._p.append(parse_xml(TEXT_BOX))
    boxes = list(paragraph._p.iter(qn("w:txbxContent")))
    assert len(boxes) == 2
    inner = boxes[0].find(qn("w:p"))
    start = OxmlElement("w:bookmarkStart")
    start.set(qn("w:id"), "5")
    start.set(qn("w:name"), "daon_pattern_cover_author")
    end = OxmlElement("w:bookmarkEnd")
    end.set(qn("w:id"), "5")
    inner.insert(0, start)
    inner.append(end)
    elements = [paragraph._p]
    fill_cover(elements, title="t", subtitle=None, author=None, date="d")
    assert all(box.find(qn("w:p")) is not None for box in paragraph._p.iter(qn("w:txbxContent")))
    assert not [t for t in texts(elements) if t]
    again = reopen(doc)
    assert all(box.find(qn("w:p")) is not None for box in again.element.body.iter(qn("w:txbxContent")))


def test_fill_kpi_single_paragraph_cell_keeps_label():
    doc, body, found = template_doc()
    copies = clone_block(doc, found["kpi_row"][0], anchor_of(body))
    for cell in copies[0].iter(qn("w:tc")):
        for extra in cell.findall(qn("w:p"))[1:]:
            cell.remove(extra)
    assert fill_kpi_row(copies, [{"value": "10억", "label": "예산"}, {"value": "5%", "label": "절감"}]) is True
    assert [t for t in texts(copies) if t] == ["10억", "예산", "5%", "절감"]
    cell = copies[0].find(qn("w:tr")).find(qn("w:tc"))
    paragraph = cell.find(qn("w:p"))
    assert len(cell.findall(qn("w:p"))) == 1
    runs = [r for r in paragraph.findall(qn("w:r")) if r.find(qn("w:t")) is not None and r.find(qn("w:t")).text]
    assert len(runs) == 2
    assert runs[0].find(f"{qn('w:rPr')}/{qn('w:sz')}").get(qn("w:val")) == "48"
    assert runs[1].find(f"{qn('w:rPr')}/{qn('w:sz')}") is None  # 설명은 본문 크기
    assert list(paragraph.iter(qn("w:br")))
    reopen(doc)


def test_fill_table_max_width():
    doc, body, found = template_doc()
    copies = clone_block(doc, found["table"][0], anchor_of(body))
    assert fill_table(copies, ["가", "나", "다"], [["1", "2", "3"]], max_width=4000) is True
    grid = [int(g.get(qn("w:w"))) for g in copies[0].find(qn("w:tblGrid"))]
    assert 0 < sum(grid) <= 4000
    cells = copies[0].find(qn("w:tr")).findall(qn("w:tc"))
    assert sum(int(c.find(f"{qn('w:tcPr')}/{qn('w:tcW')}").get(qn("w:w"))) for c in cells) <= 4000


def test_fill_title_prefers_heading_paragraph():
    doc = Document()
    blank = doc.add_paragraph()
    blank.add_run("")
    heading = doc.add_paragraph("", style="Heading 1")
    heading.add_run("")
    sub = doc.add_paragraph()
    sub.add_run("")
    elements = [blank._p, heading._p, sub._p]
    assert fill_divider(elements, "제목", "부제") is True
    assert "".join(t.text or "" for t in heading._p.iter(qn("w:t"))) == "제목"
    assert "".join(t.text or "" for t in blank._p.iter(qn("w:t"))) == "부제"


# ---------------------------------------------------------------- 최종 검토 수정

def _mark(paragraph, name: str, number: int) -> None:  # type: ignore[no-untyped-def]
    start = OxmlElement("w:bookmarkStart")
    start.set(qn("w:id"), str(number))
    start.set(qn("w:name"), name)
    end = OxmlElement("w:bookmarkEnd")
    end.set(qn("w:id"), str(number))
    paragraph._p.insert(0, start)
    paragraph._p.append(end)


def _ends_with_paragraph(root) -> bool:  # type: ignore[no-untyped-def]
    return all(len(container) and container[-1].tag == qn("w:p")
               for container in root.iter(qn("w:tc"), qn("w:txbxContent")))


def _nest(cell):  # type: ignore[no-untyped-def]
    """칸을 [제목 문단, 중첩 표, 작성자 문단]으로 만든다(python-docx가 표 뒤에 붙이는 빈 문단은 뺌)."""
    title = cell.paragraphs[0]
    title.add_run("옛 제목")
    nested = cell.add_table(rows=1, cols=1)
    nested.cell(0, 0).paragraphs[0].add_run("x")
    cell._tc.remove(nested._tbl.getnext())
    author = cell.add_paragraph()
    author.add_run("옛 작성자")
    assert [child.tag for child in cell._tc][-3:] == [qn("w:p"), qn("w:tbl"), qn("w:p")]
    return title, author


def test_cell_keeps_last_paragraph_after_removal():
    doc = Document()
    table = doc.add_table(rows=1, cols=1)
    title, author = _nest(table.cell(0, 0))
    _mark(title, "daon_fill_cover_title", 1)
    _mark(author, "daon_fill_cover_author", 2)
    fill_cover([table._tbl], title="새 제목", subtitle=None, author=None, date="d")
    assert _ends_with_paragraph(table._tbl)
    assert "옛 작성자" not in texts([table._tbl]) and "새 제목" in texts([table._tbl])
    # 표 칸 채우기(_fill_cell)도 같은 규칙
    grid = doc.add_table(rows=2, cols=1)
    for row in grid.rows:
        _nest(row.cells[0])
    assert fill_table([grid._tbl], ["가"], [["1"]]) is True
    assert _ends_with_paragraph(grid._tbl)
    reopen(doc)


def test_text_box_keeps_last_paragraph_after_removal():
    doc = Document()
    holder = doc.add_paragraph()
    holder._p.append(parse_xml(TEXT_BOX))
    box = next(holder._p.iter(qn("w:txbxContent")))
    box.append(doc.add_table(rows=1, cols=1)._tbl)
    tail = OxmlElement("w:p")
    run = OxmlElement("w:r")
    text = OxmlElement("w:t")
    text.text = "옛 날짜"
    run.append(text)
    tail.append(run)
    box.append(tail)
    start = OxmlElement("w:bookmarkStart")
    start.set(qn("w:id"), "7")
    start.set(qn("w:name"), "daon_fill_cover_date")
    tail.insert(0, start)
    fill_cover([holder._p], title="t", subtitle=None, author=None, date="")
    assert "옛 날짜" not in texts([holder._p])
    assert box[-1].tag == qn("w:p")


def test_fill_table_max_width_updates_table_width():
    doc, body, found = template_doc()
    copies = clone_block(doc, found["table"][0], anchor_of(body))
    properties = copies[0].find(qn("w:tblPr"))
    width = properties.find(qn("w:tblW"))
    if width is None:
        width = OxmlElement("w:tblW")
        properties.append(width)
    width.set(qn("w:w"), "9000")
    width.set(qn("w:type"), "dxa")
    assert fill_table(copies, ["가", "나", "다"], [["1", "2", "3"]], max_width=4000) is True
    grid = [int(g.get(qn("w:w"))) for g in copies[0].find(qn("w:tblGrid"))]
    table_width = copies[0].find(f"{qn('w:tblPr')}/{qn('w:tblW')}")
    assert table_width.get(qn("w:type")) == "dxa" and int(table_width.get(qn("w:w"))) == sum(grid)
