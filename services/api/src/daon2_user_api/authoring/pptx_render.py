"""덱 렌더러(WO-N11 ③ 작업 5, 설계 §5.3-C·G).

`document.slides`를 PPTX로 만든다. 템플릿(`make_template` 결과)이 있으면 슬라이드마다 같은 유형의 패턴 슬라이드(표지
`daon:pattern:<유형>`, `pattern_type_of`) 중 묶음 수가 항목 수와 같은 것, 없으면 더 많은 것 중 가장 가까운 것을 복제해
채우고(`fill_pattern`), 맞는 패턴이 없거나 모두 실패하면
내장 틀(`pptx_layouts.draw`)로 그린다. 표지·장 구분은 틀의 ctrTitle·Section Header 레이아웃이 있으면 그것을 쓴다.
템플릿이 없으면 고정 Daon2 테마(`studio_v2_ooxml._THEME`과 같은 색·글꼴)의 16:9 빈 덱에 내장 틀로 그린다.

- 슬라이드 선택 키 `"render": "builtin"`(작업 7 fit_plan이 넣음)이면 패턴·틀 레이아웃을 쓰지 않고 내장 틀로 그린다.
- 발표자 노트: notes 문장 + 줄바꿈 + "근거: [1] [3]"(refs). 마지막 슬라이드 노트 끝에 closing_note.
- 끝에 패턴 원본 슬라이드를 모두 지운다(목록·관계에서 빼면 파트도 저장되지 않는다).
- 결정적: 문서 속성 날짜는 2000-01-01T00:00:00Z, zip 항목 시각도 고정(차트에 든 xlsx 안까지).
"""
from __future__ import annotations

import io
import re
import zipfile
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any, Iterable, Mapping

from lxml import etree
from pptx import Presentation
from pptx.opc.constants import RELATIONSHIP_TYPE as RT
from pptx.util import Emu

from ..studio_v2_ooxml import _THEME as DAON2_THEME_XML
from .pptx_clone import clone_slide
from .pptx_fill import fill_pattern
from pptx.dml.color import RGBColor

from .pptx_geometry import theme_colors
from .pptx_layouts import DEFAULT_THEME, draw, has_cover_title, is_section_layout, is_statement, pick_layout, \
    placeholders_fit, remove_placeholders, studio_title_pt, text_color_on
from .pptx_frames import fill_frame, frame_type_of
from .pptx_patterns import pattern_layout, pattern_type_of

WIDE = (12192000, 6858000)
BUILTIN = "builtin"  # document.slides 한 장의 선택 키 "render" 값: 패턴·틀 레이아웃 대신 내장 틀로 그린다
FIXED_TIME = datetime(2000, 1, 1, 0, 0, 0)
_ZIP_TIME = (2000, 1, 1, 0, 0, 0)
_W3C_TIME = "2000-01-01T00:00:00Z"
_A = "http://schemas.openxmlformats.org/drawingml/2006/main"
_P = "http://schemas.openxmlformats.org/presentationml/2006/main"
_R = "http://schemas.openxmlformats.org/officeDocument/2006/relationships"
_DEFAULT_CLR_MAP = {"bg1": "lt1", "tx1": "dk1", "bg2": "lt2", "tx2": "dk2"}


@dataclass(frozen=True)
class RenderResult:
    content: bytes
    used: list[str]  # i번째 슬라이드에 쓴 것: "pattern:<유형>"·"builtin:<유형>"·"layout:<유형>"
    overflow: list[int] = field(default_factory=list)  # 내장 틀이 본문 영역에 다 넣지 못한 슬라이드 번호(1부터)


def render_deck(template: bytes | None, slides: list[dict], *, title: str, closing_note: str,
                shrink_title: bool = False, figures: bool = False,
                title_pt: float | None = None, canvas: tuple[int, int] | None = None) -> RenderResult:
    """shrink_title(스튜디오)이면 제목은 덱 전체가 한 크기를 쓴다: title_pt, 없으면 이 덱의 제목들로 정한다.
    canvas(동영상)는 고정 테마 덱의 장 크기(EMU)다. 작은 판에 같은 글자 크기로 그리면 화면에서는 글과 그림이 커진다."""
    prs = Presentation(io.BytesIO(template)) if template else _fixed_theme_deck()
    if canvas is not None and not template:
        prs.slide_width, prs.slide_height = Emu(canvas[0]), Emu(canvas[1])
    patterns = [slide for slide in prs.slides if pattern_type_of(slide)]
    frames = {}
    for original in prs.slides:
        frames.setdefault(frame_type_of(original), original)
    frames.pop(None, None)
    theme = {**DEFAULT_THEME, **theme_colors(prs)}
    size = (int(prs.slide_width or WIDE[0]), int(prs.slide_height or WIDE[1]))
    if shrink_title and title_pt is None:
        title_pt = deck_title(slides, size[0])
    used: list[str] = []
    overflow: list[int] = []
    section = 0
    for index, spec in enumerate(slides):
        visual = str(spec.get("visual") or "")
        if visual == "section":
            section += 1
        builtin = spec.get("render") == BUILTIN  # 패턴·틀 레이아웃 헤드라인이 넘쳐 내장 틀로 그리라는 표시(작업 7)
        slide, kind = (None, "") if builtin else _from_pattern(prs, patterns, spec, visual)
        if slide is None and not builtin and visual in frames:
            clone = clone_slide(prs, frames[visual])
            if fill_frame(clone, spec, f"{section:02d}"):
                slide, kind = clone, "frame"
            else:
                _delete_slide(prs, clone)
        if slide is None:
            layout = pick_layout(prs, visual)
            slide = prs.slides.add_slide(layout)
            if builtin:
                fits = draw(slide, {**spec, "number": f"{section:02d}"} if visual == "section" else spec,
                            theme=theme, dark=_background_dark(slide, theme), size=size,
                            template_title=template is not None, shrink_title=shrink_title,
                            reveal=_reveal(spec), figures=figures, title_pt=title_pt)
                if not fits:
                    overflow.append(index + 1)
                kind = "builtin"
            elif visual == "cover" and has_cover_title(layout) and placeholders_fit(slide):
                _fill_layout(slide, spec, "subTitle", dark=_background_dark(slide, theme))
                kind = "layout"
            elif visual == "section" and is_section_layout(layout) and placeholders_fit(slide):
                _fill_layout(slide, spec, "body", dark=_background_dark(slide, theme))
                kind = "layout"
            else:
                fits = draw(slide, {**spec, "number": f"{section:02d}"} if visual == "section" else spec,
                            theme=theme, dark=_background_dark(slide, theme), size=size,
                            template_title=template is not None, shrink_title=shrink_title,
                            reveal=_reveal(spec), figures=figures, title_pt=title_pt)
                if not fits:
                    overflow.append(index + 1)
                kind = "builtin"
        used.append(f"{kind}:{visual}")
        _write_notes(slide, spec, closing_note if index == len(slides) - 1 else "")
    for original in [*patterns, *frames.values()]:
        _delete_slide(prs, original)
    core = prs.core_properties
    core.title = title
    core.author = core.last_modified_by = ""
    core.created = core.modified = FIXED_TIME
    core.revision = 1
    buffer = io.BytesIO()
    prs.save(buffer)
    return RenderResult(_normalize_zip(buffer.getvalue()), used, overflow)


def deck_title(slides: Iterable[Mapping[str, Any]], width: int = WIDE[0]) -> int:
    """스튜디오 덱 내용 장들이 함께 쓰는 제목 크기(제목을 따로 정한 크기로 그리는 표지·장 구분·핵심 메시지 제외)."""
    return studio_title_pt([str(slide.get("headline") or "") for slide in slides
                            if slide.get("visual") not in ("cover", "section") and not is_statement(dict(slide))], width)


def _reveal(spec: dict) -> int | None:
    """내부 키 `reveal`(동영상 항목 등장용 보일 항목 수). 정수가 아니면 없는 것으로 본다."""
    value = spec.get("reveal")
    return value if isinstance(value, int) and not isinstance(value, bool) else None


def _from_pattern(prs: Any, patterns: list[Any], spec: dict, visual: str) -> tuple[Any | None, str]:
    """같은 유형 패턴 중 묶음 수가 항목 수와 같은 것 → 묶음이 더 많은 것 중 가장 가까운 것 순으로 복제해 채운다.
    둘 다 없으면 내장 틀(None). 실패한 복제본은 지운다."""
    for original in _pattern_candidates(patterns, spec, visual):
        clone = clone_slide(prs, original)
        if fill_pattern(clone, spec):
            return clone, "pattern"
        _delete_slide(prs, clone)
    return None, ""


def _pattern_candidates(patterns: list[Any], spec: dict, visual: str) -> list[Any]:
    """항목 수 n에 대해 묶음 수 == n인 패턴(덱 순서), 그다음 묶음 수 > n인 패턴(묶음 수 오름차순)."""
    wanted = len(spec.get("items") or [])
    ranked: list[tuple[int, int, Any]] = []
    for position, original in enumerate(patterns):
        if pattern_type_of(original) != visual:
            continue
        try:
            groups = len(pattern_layout(original).members)
        except Exception:  # noqa: BLE001 — 해석할 수 없는 패턴은 고르지 않는다(내장 틀로 그린다)
            continue
        if groups >= wanted:
            ranked.append((groups - wanted, position, original))
    return [original for _, _, original in sorted(ranked, key=lambda row: (row[0], row[1]))]


def _fill_layout(slide: Any, spec: dict, sub_type: str, *, dark: bool) -> None:
    """틀 레이아웃의 제목에 headline, 부제(표지 subTitle·장 구분 body)에 items[0].text. 쓰지 않은 자리표시자는 지운다.
    바탕에서 흰색 대비가 더 크면(dark) 넣은 글자 색을 흰색(FFFFFF)으로 명시한다(틀 글자 색이 검정이면 저대비)."""
    items = [item for item in spec.get("items") or [] if isinstance(item, dict)]
    sub = str(items[0].get("text") or "").strip() if items else ""
    keep: list[Any] = []
    sub_done = False
    for shape in slide.placeholders:
        kind = _ph_kind(shape)
        if kind in ("title", "ctrTitle"):
            shape.text_frame.text = str(spec.get("headline") or "")
            keep.append(shape)
        elif kind == sub_type and sub and not sub_done:
            shape.text_frame.text = sub
            keep.append(shape)
            sub_done = True
    remove_placeholders(slide, tuple(keep))
    if dark:
        for shape in keep:
            for paragraph in shape.text_frame.paragraphs:
                for run in paragraph.runs:
                    run.font.color.rgb = RGBColor(0xFF, 0xFF, 0xFF)


def _ph_kind(shape: Any) -> str:
    ph = shape._element.find(f".//{{{_P}}}ph")
    return (ph.get("type") or "body") if ph is not None else ""


def _write_notes(slide: Any, spec: dict, closing_note: str) -> None:
    lines = []
    notes = str(spec.get("notes") or "").strip()
    if notes:
        lines.append(notes)
    refs = [str(ref).strip() for ref in spec.get("refs") or [] if str(ref).strip()]
    if refs:
        lines.append("근거: " + " ".join(ref if ref.startswith("[") else f"[{ref}]" for ref in refs))
    elif spec.get("basis") == "overview":
        lines.append("사업 개요와 수치 일치·내용 미검증")
    elif spec.get("basis") == "overview_checked":
        lines.append("근거: 사업 개요")
    if closing_note.strip():
        lines.append(closing_note.strip())
    if lines:
        slide.notes_slide.notes_text_frame.text = "\n".join(lines)


def _delete_slide(prs: Any, slide: Any) -> None:
    """슬라이드 목록과 관계에서 뺀다. 관계가 없어진 파트(노트 포함)는 저장되지 않는다."""
    presentation = prs.part
    slide_list = presentation._element.find(f"{{{_P}}}sldIdLst")
    for slide_id in list(slide_list):
        rel_id = slide_id.get(f"{{{_R}}}id")
        if presentation.related_part(rel_id) is slide.part:
            slide_list.remove(slide_id)
            presentation.drop_rel(rel_id)
            return


# ---------------------------------------------------------------- 배경 밝기

def _resolve(color: Any, theme: dict[str, str], clr_map: dict[str, str]) -> str | None:
    name = etree.QName(color).localname
    if name == "srgbClr":
        return color.get("val")
    if name == "sysClr":
        return color.get("lastClr")
    if name == "schemeClr":
        key = color.get("val") or ""
        return theme.get(clr_map.get(key, key))
    return None


def _background_dark(slide: Any, theme: dict[str, str]) -> bool:
    """슬라이드·레이아웃·마스터 순으로 처음 만나는 배경(단색·그라데이션 첫 색·bgRef 색) 위 글자 색으로
    `text_color_on`이 흰색을 고르는가(흰색의 WCAG 대비가 어두운 글자색보다 큼).
    그림 배경처럼 색을 알 수 없으면 밝은 배경으로 본다."""
    master = slide.slide_layout.slide_master
    clr_map = dict(_DEFAULT_CLR_MAP)
    mapping = master._element.find(f"{{{_P}}}clrMap")
    if mapping is not None:
        clr_map.update(mapping.attrib)
    for owner in (slide, slide.slide_layout, master):
        background = owner._element.find(f"{{{_P}}}cSld/{{{_P}}}bg")
        if background is None:
            continue
        colors = [node for node in background.iter() if etree.QName(node).localname in ("srgbClr", "sysClr",
                                                                                        "schemeClr")]
        if not colors or background.find(f".//{{{_A}}}blipFill") is not None:
            return False
        rgb = _resolve(colors[0], theme, clr_map)
        return bool(rgb and re.fullmatch(r"[0-9A-Fa-f]{6}", rgb) and text_color_on(rgb, theme) == "FFFFFF")
    return False


# ---------------------------------------------------------------- 고정 Daon2 테마

def _fixed_theme_deck() -> Any:
    """python-pptx 기본 덱을 16:9로 바꾸고(마스터·레이아웃 가로 좌표를 같은 비율로 늘림) 빈 레이아웃만 남긴 뒤
    테마 파트를 Daon2 테마(studio_v2_ooxml._THEME)로 바꾼다. 표지·장 구분도 내장 틀로 그린다."""
    prs = Presentation()
    ratio = WIDE[0] / int(prs.slide_width)
    prs.slide_width, prs.slide_height = Emu(WIDE[0]), Emu(WIDE[1])
    master = prs.slide_masters[0]
    for layout in list(master.slide_layouts):
        if layout._element.get("type") != "blank":
            master.slide_layouts.remove(layout)
    for part in [master.part] + [layout.part for layout in master.slide_layouts]:
        for node in part._element.iter(f"{{{_A}}}off", f"{{{_A}}}ext"):
            attr = "x" if node.get("x") is not None else "cx"
            if node.get(attr) is not None:
                node.set(attr, str(round(int(node.get(attr)) * ratio)))
    theme_part = master.part.part_related_by(RT.THEME)
    theme_part._blob = DAON2_THEME_XML.encode("utf-8")
    return prs


# ---------------------------------------------------------------- 결정적 저장

def _fixed_core(xml: bytes) -> bytes:
    return re.sub(rb"(<dcterms:(created|modified)\b[^>]*>)[^<]*(</dcterms:\2>)",
                  lambda m: m.group(1) + _W3C_TIME.encode() + m.group(3), xml)


def _normalize_zip(content: bytes) -> bytes:
    """zip 항목 시각을 고정하고 차트에 든 xlsx도 같은 방식으로(문서 속성 날짜 포함) 다시 쓴다."""
    out = io.BytesIO()
    with zipfile.ZipFile(io.BytesIO(content)) as source, zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as target:
        for info in source.infolist():
            data = source.read(info.filename)
            if info.filename.endswith(".xlsx"):
                data = _normalize_zip(data)
            elif info.filename == "docProps/core.xml":
                data = _fixed_core(data)
            entry = zipfile.ZipInfo(info.filename, date_time=_ZIP_TIME)
            entry.compress_type = zipfile.ZIP_DEFLATED
            entry.external_attr = 0o600 << 16
            target.writestr(entry, data)
    return out.getvalue()
