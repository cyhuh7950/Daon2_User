"""작성 문서 DOCX 렌더러(WO-N11 ④ 작업 4, 설계 §5.4-C·E·F).

학습 DOCX 틀(`make_template` 결과: 본문은 패턴 블록과 마지막 w:sectPr뿐)의 스타일·패턴으로 작성 문서를 조립한다. 틀이 없으면
고정 서식(`studio_v2_ooxml.STYLES`·`NUMBERING` 빈 문서) 위에 내장 블록(`docx_layouts`)으로 만든다.

문서 구성 순서(Global Constraints):
  표지 → 목차 → 장마다 [장 제목] → 장 요약 상자 → 소목차(제목 2)·문단(본문, 근거 번호 윗첨자) → 블록(after_unit 뒤) → 부록
- 표지: cover 패턴(제목 역할이 있을 때) 복제·`fill_cover`, 없으면 내장 표지. 제목이 자리(글 상자 크기, 아니면 본문 폭 3줄)를
  넘는지 `text_fit`으로 재기만 하고 글자 크기는 유지한다(설계 §5.4 F). 넘치면 결과 `overflow`에 "cover_title"(작업 5 cover_overflow).
- 목차: 목차 제목 + `TOC \\o "1-2" \\h \\z \\u` 필드, 필드 결과 자리에 쪽 번호 없는 목차 문단(장·소목차·부록 제목)을 미리 채운다.
  `w:updateFields`는 넣지 않는다(설계 F). 작성 안내(notice)는 목차 쪽 끝에 작은 글자로.
- 장 제목: divider 패턴 → title_band 패턴 → 학습 문서 직접 서식(`info["heading_format"]`, 틀에서 제목 1 스타일을 쓰지 않았을 때)
  → 제목 1 스타일. 약관·계약서(style terms·contract)는 제목 1·2 스타일만 쓰고 요약 상자·블록을 넣지 않는다(스타일 충실형).
- 자동 번호가 걸린 제목 스타일이면 제목 글자 앞 번호를 뗀다(`strip_heading_number`).
- 목차 세션(WO-N12, 문서에 `outline`이 있음): 소목차 제목 대신 `outline_headings`로 잎의 첫 부분 앞에 2단계 상위(제목 2)·잎
  (제목 2·3)을 넣고, 목차 줄은 2단계 제목까지. 틀에 제목 3이 없으면 "Heading3"을 더한다. `outline`이 없으면 지금 그대로(같은 바이트).
- 블록: callout·kpi_row·table 패턴을 복제해 채우고, 패턴이 없거나 채우기가 False면 같은 자리에 내장 블록.
- 부록: `export.authored_appendix`(지금 내용) 요소를 틀 스타일·표 스타일로.
- 끝에 패턴 원본 블록(북마크 `daon_pattern_<유형>_<n>`으로 감싼 것)을 지운다.
- 결정적: 문서 속성 날짜·zip 시각 고정(`pptx_render._normalize_zip`), 그림 docPr id는 저장 직전 문서 전체에서 1부터 다시 매긴다.

결과 `used`·`located`는 같은 길이·순서다. 항목: 표지(`pattern:cover`·`builtin:cover`), 목차(`builtin:toc`), 장 제목
(`pattern:divider`·`pattern:title_band`·`builtin:heading`), 요약 상자·블록(`pattern:<유형>`·`builtin:<유형>`), 부록(`builtin:appendix`).
`located`는 (위치 "표지"·"목차"·"N장"·"부록", 그 블록 첫 요소의 본문 자식 인덱스)로 작업 5 점검이 위치를 찾는 데 쓴다.
"""
from __future__ import annotations

import io
import re
from dataclasses import dataclass, field
from typing import Any, Mapping

from docx import Document
from lxml import etree
from docx.oxml.ns import qn

from ..studio_v2_ooxml import build_docx
from .docx_fill import FILL_ROLE_PREFIX, clone_block, fill_band, fill_callout, fill_cover, fill_divider, fill_kpi_row, \
    fill_table
from .docx_layouts import add_builtin_callout, add_builtin_cover, add_builtin_kpi_row, add_builtin_table, body_half_points, \
    body_font, body_width, builtin_cover_title_fits, docx_theme, element, paragraph, run, spacer, text_fits
from .docx_patterns import _Styles, _paragraph_breaks, _paragraph_style, cover_roles, pattern_blocks, pattern_spans
from .docx_styles import strip_heading_number, style_map
from .export import DIFF_LABEL, authored_appendix, result_document
from .outline import ancestors as outline_ancestors
from .pptx_render import _normalize_zip
from .pptx_template_source import TEMPLATE_MISSING_NOTE

FAITHFUL_STYLES = ("terms", "contract")
_UNIT_KEY = re.compile(r"^(.+)__u\d+$")
_TOC_INSTR = ' TOC \\o "1-2" \\h \\z \\u '
_REF_COLOR = "666666"
_ALIGN = {"left": "left", "center": "center", "right": "right", "justify": "both"}
_TXBX = qn("w:txbxContent")
_WP = "{http://schemas.openxmlformats.org/drawingml/2006/wordprocessingDrawing}"
_INSET_LR, _INSET_TB = 91440, 45720
_TWIPS_EMU = 635
_TITLE_LINES = 3


@dataclass(frozen=True)
class DocxRenderResult:
    content: bytes
    used: list[str]  # 블록마다 "pattern:<유형>"·"builtin:<유형>"
    located: list[tuple[str, int]]  # (위치, 본문 자식 인덱스) — used와 같은 순서
    overflow: list[str] = field(default_factory=list)  # 자리를 넘친 것: "cover_title"(작업 5 cover_overflow)


# ---------------------------------------------------------------- 문서 장 묶기

def _chapters(sections: list[Mapping[str, Any]], titles: Mapping[str, str]) -> list[dict[str, Any]]:
    """소목차 키 "<장 키>__u<번호>"의 이웃 섹션을 한 장으로 묶는다(③ 서버 구성과 같은 규칙). 키가 소목차 모양이 아니면 섹션 하나가 장.
    장 제목은 titles(작성 계획 plan.sections), 없으면 첫 섹션 제목."""
    chapters: list[dict[str, Any]] = []
    for index, section in enumerate(sections):
        key = str(section.get("key") or f"#{index}")
        match = _UNIT_KEY.match(key)
        chapter = match.group(1) if match else key
        if match and chapters and chapters[-1]["key"] == chapter and chapters[-1]["unit"]:
            chapters[-1]["sections"].append(section)
            continue
        title = str(titles.get(chapter) or "").strip() or str(section.get("title") or "")
        chapters.append({"key": chapter, "title": title, "unit": bool(match), "sections": [section]})
    return chapters


def outline_headings(outline: list[Mapping[str, Any]], section: Mapping[str, Any],
                     previous_key: str | None) -> list[tuple[int, str]]:
    """목차 세션(WO-N12) 섹션 앞에 넣을 (단계, 제목). 잎의 첫 부분 앞에서만: 앞 섹션 잎과 다른 2단계 상위(제목 2) → 잎
    (2단계 잎은 제목 2, 3단계 잎은 제목 3). 1단계 잎은 장 제목만(빈 목록). 같은 잎의 다음 부분도 빈 목록."""
    key = section.get("outline_key")
    if not key or key == previous_key or int(section.get("part") or 1) > 1:
        return []
    leaf = next((row for row in outline if row.get("key") == key), None)
    if leaf is None or int(leaf.get("level") or 1) <= 1:
        return []
    before = {row["key"] for row in outline_ancestors(outline, previous_key)} if previous_key else set()
    headings = [(2, str(row.get("title") or "")) for row in outline_ancestors(outline, str(key))
                if row["level"] == 2 and row["key"] not in before]
    headings.append((min(int(leaf["level"]), 3), str(leaf.get("title") or "")))
    return headings


# ---------------------------------------------------------------- 조립기

class _Builder:
    def __init__(self, doc: Any, *, info: Mapping[str, Any] | None, fixed: bool, faithful: bool) -> None:
        self.doc = doc
        self.body = doc.element.body
        self.anchor = self.body[0]
        self.styles = style_map(doc, info=info)
        self.theme = docx_theme(doc)
        self.width = body_width(doc)
        self.body_size = body_half_points(doc)
        self.fixed = fixed
        self.faithful = faithful
        self.patterns: dict[str, list] = {}
        for kind, _number, elements in sorted(pattern_blocks(self.body), key=lambda item: (item[0], item[1])):
            self.patterns.setdefault(kind, elements)
        self.heading_format = self._heading_format(info)
        self.style_ids = {style.get(qn("w:styleId")) for style in doc.styles.element.iterchildren(qn("w:style"))}
        self.records: list[tuple[str, str, Any]] = []
        self.overflow: list[str] = []
        self.pending_break = False
        self.page_top = True

    # -------------------------------------------------------- 공통

    def _heading_format(self, info: Mapping[str, Any] | None) -> Mapping[str, Any] | None:
        """학습 문서 직접 서식 제목. 틀에서 제목 1 스타일을 실제로 썼다면(사용 수 > 0) 쓰지 않는다."""
        found = info.get("heading_format") if isinstance(info, Mapping) else None
        if not isinstance(found, Mapping):
            return None
        for item in info.get("styles") or []:
            if isinstance(item, Mapping) and item.get("style_id") == self.styles.h1 and (item.get("used") or 0) > 0:
                return None
        return found

    def insert(self, make: Any) -> Any:
        """make()로 anchor 앞에 요소를 넣고 처음 넣은 요소를 돌려준다(없으면 None). 쪽 나누기 대기 중이면 그 요소 앞에서 쪽을 나눈다."""
        before = self.anchor.getprevious()
        make()
        first = before.getnext() if before is not None else self.body[0]
        if first is self.anchor:
            return None
        if self.pending_break:
            if first.tag == qn("w:p"):
                first.get_or_add_pPr().get_or_add_pageBreakBefore()
            else:
                first.addprevious(paragraph(page_break=True))
                first = first.getprevious()
            self.pending_break = False
        self.page_top = False
        return first

    def add(self, node: Any) -> Any:
        return self.insert(lambda: self.anchor.addprevious(node))

    def page_break(self) -> None:
        """다음에 넣는 내용을 새 쪽에서 시작한다(이미 쪽 처음이면 그대로)."""
        if not self.page_top:
            self.pending_break = True

    def record(self, location: str, kind: str, first: Any) -> None:
        if first is not None:
            self.records.append((location, kind, first))

    def _numbered(self, style_id: str | None, text: str) -> str:
        return strip_heading_number(text) if style_id and style_id in self.styles.numbered_headings else text

    def _style(self, style_id: str | None) -> str | None:
        return style_id if style_id and style_id in self.style_ids else None

    def refs_run(self, refs: list[str]) -> Any:
        return run(" " + "".join(f"[{ref}]" for ref in refs), superscript=True, color=_REF_COLOR)

    def text_paragraph(self, text: str, refs: list[str] = ()) -> Any:
        runs = [run(text)] + ([self.refs_run(list(refs))] if refs else [])
        return paragraph(runs, style=self._style(self.styles.body))

    def heading_paragraph(self, text: str, level: int) -> Any:
        style = self._h3() if level == 3 else self._style(self.styles.h1 if level == 1 else self.styles.h2)
        return paragraph([run(self._numbered(style, text))], style=style)

    def _h3(self) -> str:
        """제목 3 스타일(목차 세션 3단계 잎). 틀에 없으면(고정 서식 포함) 제목 2 아래 크기의 "Heading3"을 이 문서에만 더한다."""
        found = self._style(self.styles.h3) or self._style("Heading3")
        if found:
            return found
        self.doc.styles.element.append(element(
            "w:style", {"w:type": "paragraph", "w:styleId": "Heading3"},
            element("w:name", {"w:val": "heading 3"}), element("w:basedOn", {"w:val": self._style(self.styles.body) or "Normal"}),
            element("w:next", {"w:val": self._style(self.styles.body) or "Normal"}), element("w:qFormat"),
            element("w:pPr", None, element("w:keepNext"), element("w:spacing", {"w:before": 200, "w:after": 60}),
                    element("w:outlineLvl", {"w:val": 2})),
            element("w:rPr", None, element("w:b"), element("w:sz", {"w:val": 24}))))
        self.style_ids.add("Heading3")
        return "Heading3"

    def heading_text(self, text: str, level: int) -> str:
        return self._numbered(self._style(self.styles.h1 if level == 1 else self.styles.h2), text)

    def bullets(self, items: list[str], refs: list[str]) -> None:
        style = self._style("ListBullet") if self.fixed else self._style(self.styles.bullet)
        for index, item in enumerate(items):
            runs = [run(str(item) if style else f"• {item}")]
            if refs and index == len(items) - 1:
                runs.append(self.refs_run(refs))
            node = paragraph(runs, style=style or self._style(self.styles.body))
            if style and self.fixed:
                numbering = node.get_or_add_pPr().get_or_add_numPr()
                numbering.get_or_add_ilvl().val = 0
                numbering.get_or_add_numId().val = 1
            self.add(node)

    def _remove(self, elements: list[Any]) -> None:
        for node in elements:
            if node.getparent() is not None:
                node.getparent().remove(node)

    def _clone(self, kind: str) -> list[Any] | None:
        source = self.patterns.get(kind)
        return clone_block(self.doc, source, self.anchor) if source else None

    def _after_table(self, elements: list[Any]) -> None:
        if elements and elements[-1].tag == qn("w:tbl"):
            self.anchor.addprevious(spacer())

    # -------------------------------------------------------- 표지

    def cover(self, title: str, subtitle: str | None, author: str | None, date: str | None) -> None:
        source = self.patterns.get("cover")
        if source and "title" in cover_roles(source):
            holder: dict[str, Any] = {}

            def make() -> None:
                copies = clone_block(self.doc, source, self.anchor)
                holder["title"] = _role_paragraph(copies, "title")
                fill_cover(copies, title=title, subtitle=subtitle or None, author=author or None, date=date or None)
                holder["copies"] = copies

            first = self.insert(make)
            if holder.get("title") is not None and not self._title_fits(holder["title"], title):
                self.overflow.append("cover_title")
            last = holder["copies"][-1] if holder.get("copies") else None
            self.page_top = last is not None and last.tag == qn("w:p") and _paragraph_breaks(last)[1]
            self.record("표지", "pattern:cover", first)
            return
        first = self.insert(lambda: add_builtin_cover(self.doc, self.anchor, title=title, subtitle=subtitle, author=author,
                                                      date=date, theme=self.theme))
        if not builtin_cover_title_fits(self.doc, title):
            self.overflow.append("cover_title")
        self.record("표지", "builtin:cover", first)

    def _title_fits(self, target: Any, title: str) -> bool:
        """채운 표지 제목이 자리(글 상자면 그 크기, 아니면 본문 폭 3줄)에 드는가. 글자 크기는 바꾸지 않는다(설계 §5.4 F)."""
        filled = next((node for node in target.iter(qn("w:r")) if "".join(t.text or "" for t in node.iter(qn("w:t")))), None)
        if filled is None:
            return True
        size = filled.find(f"{qn('w:rPr')}/{qn('w:sz')}")
        try:
            size_pt = int(size.get(qn("w:val"))) / 2 if size is not None else _Styles(self.doc.styles.element).pt(
                _paragraph_style(target))
        except (TypeError, ValueError):
            return True
        box = _text_box_extent(target)
        if box is not None:
            width, height = max(box[0] - 2 * _INSET_LR, 1) // _TWIPS_EMU, max(box[1] - 2 * _INSET_TB, 1)
        else:
            width, height = self.width, round(_TITLE_LINES * size_pt * 1.32 * 12700)
        fonts = filled.find(f"{qn('w:rPr')}/{qn('w:rFonts')}")
        font = (fonts.get(qn("w:eastAsia")) or fonts.get(qn("w:ascii"))) if fonts is not None else None
        return text_fits(title, font=font or body_font(self.doc), size_pt=size_pt, width_twips=width, height_emu=height)

    # -------------------------------------------------------- 목차

    def toc(self, entries: list[tuple[str, int]], notice: str) -> None:
        self.page_break()
        heading_style = self._style(self.styles.toc_heading)
        heading = (paragraph([run("목차")], style=heading_style) if heading_style
                   else paragraph([run("목차", bold=True, size=round(self.body_size * 1.6))], after=240))
        first = self.add(heading)
        toc_styles = {level: self._toc_style(level) for level in (1, 2)}
        nodes = []
        for text, level in entries or [("", 1)]:
            style = toc_styles[level]
            node = paragraph([run(text)], style=style or self._style(self.styles.body))
            if style is None and level == 2:
                node.get_or_add_pPr().append(element("w:ind", {"w:left": 440}))
            nodes.append(node)
        begin = [element("w:r", None, element("w:fldChar", {"w:fldCharType": "begin"})),
                 _instr_run(), element("w:r", None, element("w:fldChar", {"w:fldCharType": "separate"}))]
        properties = nodes[0].find(qn("w:pPr"))
        position = 1 if properties is not None else 0
        for offset, node in enumerate(begin):
            nodes[0].insert(position + offset, node)
        nodes[-1].append(element("w:r", None, element("w:fldChar", {"w:fldCharType": "end"})))
        for node in nodes:
            self.add(node)
        if notice:
            self.add(paragraph([run(notice, size=max(self.body_size - 2, 16), color=_REF_COLOR)], before=360))
        self.record("목차", "builtin:toc", first)

    def _toc_style(self, level: int) -> str | None:
        for style in self.doc.styles.element.iterchildren(qn("w:style")):
            name = style.find(qn("w:name"))
            key = re.sub(r"\s+", "", (name.get(qn("w:val")) if name is not None else "") or "").lower()
            if key in (f"toc{level}", f"목차{level}") or (style.get(qn("w:styleId")) or "").lower() == f"toc{level}":
                return style.get(qn("w:styleId"))
        return None

    # -------------------------------------------------------- 장 제목

    def chapter_heading(self, title: str, location: str) -> None:
        if not self.faithful:
            for kind, fill in (("divider", fill_divider), ("title_band", fill_band)):
                if kind not in self.patterns:
                    continue
                waiting = self.pending_break
                if kind == "divider":
                    self.page_break()
                holder: dict[str, Any] = {}

                def make(kind: str = kind, fill: Any = fill) -> None:
                    copies = self._clone(kind)
                    text = self._pattern_title(copies, title)
                    ok = fill(copies, text, None) if kind == "divider" else fill(copies, text)
                    if not ok:
                        self._remove(copies)
                        return
                    holder["copies"] = copies
                    self._after_table(copies)

                first = self.insert(make)
                if first is None:
                    self.pending_break = waiting  # 장 구분을 못 넣었으면 그 앞 쪽 나누기도 거둔다
                    continue
                if kind == "divider":
                    last = holder["copies"][-1]
                    if last.tag == qn("w:p") and _paragraph_breaks(last)[1]:
                        self.page_top = True
                    else:
                        self.page_break()
                self.record(location, f"pattern:{kind}", first)
                return
            if self.heading_format is not None:
                self.record(location, "builtin:heading", self.add(self._direct_heading(title)))
                return
        self.record(location, "builtin:heading", self.add(self.heading_paragraph(title, 1)))

    def chapter_title_text(self, title: str) -> str:
        """목차에 넣을 장 제목(실제로 넣는 글자와 같게)."""
        if not self.faithful and any(kind in self.patterns for kind in ("divider", "title_band")):
            kind = "divider" if "divider" in self.patterns else "title_band"
            return self._pattern_title(self.patterns[kind], title)
        if not self.faithful and self.heading_format is not None:
            return title
        return self.heading_text(title, 1)

    def _pattern_title(self, elements: list[Any], title: str) -> str:
        styles = {_paragraph_style(node) for item in elements for node in item.iter(qn("w:p"))}
        return strip_heading_number(title) if styles & set(self.styles.numbered_headings) else title

    def _direct_heading(self, title: str) -> Any:
        found = self.heading_format or {}
        size = found.get("size_pt")
        node = paragraph([run(title, bold=bool(found.get("bold")), size=round(float(size) * 2) if size else None,
                              color=found.get("color") or None, font=found.get("font") or None)],
                         style=self._style(self.styles.body), keep_next=True,
                         before=round(float(found.get("space_before_pt") or 0) * 20),
                         after=round(float(found.get("space_after_pt") or 0) * 20),
                         align=_ALIGN.get(str(found.get("align") or "")))
        node.find(qn("w:pPr")).append(element("w:outlineLvl", {"w:val": 0}))
        return node

    # -------------------------------------------------------- 요약 상자·블록

    def callout(self, text: str, refs: list[str], location: str) -> None:
        holder: dict[str, str] = {}

        def make() -> None:
            copies = self._clone("callout")
            if copies is not None and fill_callout(copies, text):
                target = next((node for item in copies for node in item.iter(qn("w:p"))
                               if "".join(t.text or "" for t in node.iter(qn("w:t")))), None)
                if refs and target is not None:
                    target.append(self.refs_run(refs))
                self._after_table(copies)
                holder["kind"] = "pattern:callout"
                return
            if copies is not None:
                self._remove(copies)
            add_builtin_callout(self.doc, self.anchor, text, theme=self.theme)
            if refs:
                box = self.anchor.getprevious().getprevious()
                box.iter(qn("w:p")).__next__().append(self.refs_run(refs))
            holder["kind"] = "builtin:callout"

        self.record(location, "", self.insert(make))
        self._retag(holder["kind"])

    def kpi_row(self, items: list[dict], location: str) -> None:
        holder: dict[str, str] = {}

        def make() -> None:
            copies = self._clone("kpi_row")
            if copies is not None and fill_kpi_row(copies, items):
                self._after_table(copies)
                holder["kind"] = "pattern:kpi_row"
                return
            if copies is not None:
                self._remove(copies)
            add_builtin_kpi_row(self.doc, self.anchor, items, theme=self.theme)
            holder["kind"] = "builtin:kpi_row"

        self.record(location, "", self.insert(make))
        self._retag(holder["kind"])

    def table(self, columns: list[str], rows: list[list[str]], location: str) -> None:
        holder: dict[str, str] = {}

        def make() -> None:
            copies = self._clone("table")
            if copies is not None and fill_table(copies, columns, rows, max_width=self.width):
                self._after_table(copies)
                holder["kind"] = "pattern:table"
                return
            if copies is not None:
                self._remove(copies)
            add_builtin_table(self.doc, self.anchor, columns, rows, style_map=self.styles)
            holder["kind"] = "builtin:table"

        self.record(location, "", self.insert(make))
        self._retag(holder["kind"])

    def _retag(self, kind: str) -> None:
        if self.records and self.records[-1][1] == "":
            location, _, first = self.records[-1]
            self.records[-1] = (location, kind, first)

    def block(self, spec: Mapping[str, Any], location: str) -> None:
        kind = spec.get("type")
        if kind == "callout" and str(spec.get("text") or "").strip():
            self.callout(str(spec["text"]), _strings(spec.get("refs")), location)
        elif kind == "kpi_row" and isinstance(spec.get("items"), list) and spec["items"]:
            self.kpi_row([dict(item) for item in spec["items"] if isinstance(item, Mapping)], location)
        elif kind == "table" and isinstance(spec.get("table"), Mapping):
            table = spec["table"]
            columns = _strings(table.get("columns"))
            rows = [_strings(row) for row in table.get("rows") or [] if isinstance(row, list)]
            if columns:
                self.table(columns, rows, location)

    # -------------------------------------------------------- 부록 요소

    def appendix(self, elements: list[tuple]) -> None:
        first_recorded = False
        for item in elements:
            kind = item[0]
            if kind == "pagebreak":
                self.page_break()
                continue
            if kind in ("h1", "h2"):
                first = self.add(self.heading_paragraph(str(item[1]), 1 if kind == "h1" else 2))
            elif kind == "p":
                first = self.add(self.text_paragraph(str(item[1]), _strings(item[2]) if len(item) > 2 else []))
            elif kind == "bullets":
                first = self.insert(lambda item=item: self.bullets([str(text) for text in item[1]],
                                                                   _strings(item[2]) if len(item) > 2 else []))
            elif kind == "table" and item[1]:
                rows = [[str(value) for value in row] for row in item[1]]
                first = self.insert(lambda rows=rows: add_builtin_table(self.doc, self.anchor, rows[0], rows[1:],
                                                                        style_map=self.styles))
            else:
                continue
            if not first_recorded and first is not None:
                self.record("부록", "builtin:appendix", first)
                first_recorded = True

    # -------------------------------------------------------- 마무리

    def remove_patterns(self) -> None:
        """패턴 원본 블록을 지운다. 북마크 시작·끝이 문단(표 칸) 안에 들어가 있어도(Word로 저장한 틀) 둘을 품은 본문 자식 범위를
        지운다. 짝 끝이 없는 시작은 북마크만 지우고 내용은 남긴다(작업 5 pattern_leftover가 잡는다)."""
        body = self.body
        children = list(body)
        doomed: dict[int, Any] = {}
        for start, _, first, last in pattern_spans(body):  # 범위 계산은 틀 읽기(pattern_blocks)와 같은 함수
            if first is None:
                if start.getparent() is not None:
                    start.getparent().remove(start)
                continue
            doomed.update((id(node), node) for node in children[first:last + 1])
        for node in doomed.values():
            if node.getparent() is body:
                body.remove(node)


def _strings(values: Any) -> list[str]:
    return [str(value) for value in values or [] if str(value).strip()] if isinstance(values, (list, tuple)) else []


def _instr_run() -> Any:
    node = element("w:instrText")
    node.text = _TOC_INSTR
    node.set("{http://www.w3.org/XML/1998/namespace}space", "preserve")
    return element("w:r", None, node)


def _role_paragraph(elements: list[Any], role: str) -> Any:
    for item in elements:
        for mark in item.iter(qn("w:bookmarkStart")):
            if mark.get(qn("w:name")) == FILL_ROLE_PREFIX + role:
                parent = mark.getparent()
                while parent is not None and parent.tag != qn("w:p"):
                    parent = parent.getparent()
                return parent
    return None


def _text_box_extent(target: Any) -> tuple[int, int] | None:
    """문단이 글 상자 안이면 그 도형 크기(EMU)."""
    parent = target.getparent()
    inside = False
    while parent is not None:
        if parent.tag == _TXBX:
            inside = True
        if inside and parent.tag in (_WP + "anchor", _WP + "inline"):
            extent = parent.find(_WP + "extent")
            try:
                return int(extent.get("cx")), int(extent.get("cy"))
            except (AttributeError, TypeError, ValueError):
                return None
        parent = parent.getparent()
    return None


# ---------------------------------------------------------------- 렌더

def render_document(template: bytes | None, document: Mapping[str, Any], plan: Mapping[str, Any] | None, *, style: str,
                    notice: str, missing_template: bool = False, info: Mapping[str, Any] | None = None,
                    chapters: Mapping[str, str] | None = None, cover: Mapping[str, Any] | None = None,
                    evidence: list[Mapping[str, Any]] | None = None) -> DocxRenderResult:
    """작성 문서를 DOCX로 만든다.

    template: 정리된 학습 DOCX 틀(없으면 고정 서식). plan: `document.docx_plan`({"chapters": [...]}, 없으면 요약·블록 없음).
    info: 템플릿 정보(스타일 사용 수·`heading_format`), chapters: 장 키 → 장 제목(작성 계획 plan.sections),
    cover: 표지 {"title", "subtitle", "author", "date"}(title 없으면 문서 제목, 값 없는 줄은 뺌), evidence: 근거 목록(부록 B)."""
    doc_data = result_document(document)
    title = str(doc_data.get("title") or "")
    fixed = not template
    doc = Document(io.BytesIO(template if template else build_docx([], title)))
    faithful = style in FAITHFUL_STYLES
    builder = _Builder(doc, info=info, fixed=fixed, faithful=faithful)
    cover = cover or {}
    # 표지 제목: 저장한 표지 값(`docx_cover.title`, ④ 품질 1), 예전에 저장된 값(title 없음)은 문서 제목.
    builder.cover(_text(cover.get("title")) or title, _text(cover.get("subtitle")), _text(cover.get("author")), _text(cover.get("date")))

    grouped = _chapters(list(doc_data.get("sections") or []), chapters or {})
    appendix = authored_appendix(doc_data, list(evidence or []))
    outline = [row for row in doc_data.get("outline") or [] if isinstance(row, Mapping)]  # 목차 세션만(WO-N12)
    leading: dict[int, list[tuple[int, str]]] = {}  # 섹션 id → 그 앞에 넣을 목차 제목(목차 세션)
    previous: str | None = None
    for chapter in grouped:
        for section in chapter["sections"]:
            if outline and section.get("outline_key"):
                leading[id(section)] = outline_headings(outline, section, previous)
                previous = str(section["outline_key"])
    entries: list[tuple[str, int]] = []
    for chapter in grouped:
        entries.append((builder.chapter_title_text(chapter["title"]), 1))
        if chapter["unit"]:
            for section in chapter["sections"]:
                if id(section) in leading:  # 목차 세션: 목차 줄은 2단계 제목까지
                    entries += [(builder.heading_text(text, 2), 2) for level, text in leading[id(section)] if level == 2]
                else:
                    entries.append((builder.heading_text(str(section.get("title") or ""), 2), 2))
    entries += [(builder.heading_text(str(item[1]), 1), 1) for item in appendix if item[0] == "h1"]
    builder.toc(entries, notice)
    builder.page_break()

    planned = {str(item.get("chapter_key")): item for item in (plan or {}).get("chapters") or []
               if isinstance(item, Mapping)} if isinstance(plan, Mapping) and not faithful else {}
    for number, chapter in enumerate(grouped, 1):
        location = f"{number}장"
        builder.chapter_heading(chapter["title"], location)
        spec = planned.get(chapter["key"]) or {}
        summary = " ".join(_strings(spec.get("summary")))
        if summary:
            builder.callout(summary, _strings(spec.get("refs")), location)
        blocks = [block for block in spec.get("blocks") or [] if isinstance(block, Mapping)]
        placed: set[int] = set()
        for section in chapter["sections"]:
            if id(section) in leading:
                for level, text in leading[id(section)]:
                    builder.add(builder.heading_paragraph(text, level))
            elif chapter["unit"]:
                builder.add(builder.heading_paragraph(str(section.get("title") or ""), 2))
            for item in section.get("paragraphs") or []:
                text = str(item.get("text") or "")
                tag = (item.get("diff") or {}).get("tag") if isinstance(item.get("diff"), Mapping) else None
                if tag in ("modified", "new"):  # 약관: 기준 대비 수정·신규 문장 표시(지금처럼)
                    text = f"[{DIFF_LABEL[tag]}] {text}"
                builder.add(builder.text_paragraph(text, _strings(item.get("refs"))))
            if section.get("delete_suggested"):
                builder.add(builder.heading_paragraph(f"{section.get('title')} — 삭제 제안(기준 약관에만 있는 문장)", 2))
                builder.bullets([str(text) for text in section["delete_suggested"]], [])
            for position, block in enumerate(blocks):
                if position not in placed and str(block.get("after_unit") or "") == str(section.get("key") or ""):
                    placed.add(position)
                    builder.block(block, location)
        for position, block in enumerate(blocks):  # after_unit이 이 장 소목차가 아니면 장 끝에
            if position not in placed:
                builder.block(block, location)

    builder.appendix(appendix)
    if missing_template:
        builder.add(builder.text_paragraph(TEMPLATE_MISSING_NOTE))
    builder.remove_patterns()

    children = list(builder.body)
    positions = {id(child): index for index, child in enumerate(children)}
    used = [kind for _, kind, _ in builder.records]
    located = [(location, positions.get(id(first), -1)) for location, _, first in builder.records]

    core = doc.core_properties
    core.title = title
    core.author = ""
    core.last_modified_by = ""
    _renumber_drawings(doc)
    buffer = io.BytesIO()
    doc.save(buffer)
    return DocxRenderResult(content=_normalize_zip(buffer.getvalue()), used=used, located=located,
                            overflow=list(builder.overflow))


def _renumber_drawings(doc: Any) -> None:
    """그림 wp:docPr id를 문서 전체(본문 → 나머지 word/ XML 파트를 파트 이름 순)에서 1부터 다시 매긴다.
    채우기 단계에서 칸·행을 다시 깊은 복사하면 id가 겹치는데(겹치면 Word가 복구를 요구), 저장 직전 한 번에 매겨 결정성도 지킨다.
    python-docx가 XML로 읽지 않은 파트(각주·미주·메모 등)는 바이트를 읽어 고쳐 쓴다."""
    number = 0

    def renumber(root: Any) -> None:
        nonlocal number
        for node in root.iter(_WP + "docPr"):
            number += 1
            node.set("id", str(number))

    renumber(doc.element)
    parts = sorted((part for part in doc.part.package.iter_parts()
                    if part is not doc.part and str(part.partname).startswith("/word/")
                    and str(part.partname).endswith(".xml") and "/glossary/" not in str(part.partname)),
                   key=lambda part: str(part.partname))
    for part in parts:
        element = getattr(part, "element", None)
        if element is not None:
            renumber(element)
        elif b"docPr" in part.blob:
            root = etree.fromstring(part.blob)
            before = number
            renumber(root)
            if number != before:
                part._blob = etree.tostring(root, xml_declaration=True, encoding="UTF-8", standalone=True)


def _text(value: Any) -> str | None:
    text = str(value).strip() if value is not None else ""
    return text or None
