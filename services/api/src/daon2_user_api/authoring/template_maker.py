"""학습 문서(PPTX·DOCX)로 내용 없는 템플릿 만들기(WO-N11 ③-0 §5.3·§5.4). 순수 함수, DB 없음.

먼저 `check_office_package`로 안전 검사를 하고(거부는 `SourceRejected` 그대로), .potx·.dotx 본 파트
콘텐츠 형식은 메모리에서 일반 형식으로 바꿔 연다. 지우기 규칙(Global Constraints):
- PPTX: 슬라이드·발표자 노트·메모·사용자 지정 속성 지우기, 문서 속성 빈 값. 마스터·레이아웃(노트·유인물
  마스터 포함)의 자리표시자가 아닌 글 상자 글자와 바닥글·날짜·슬라이드 번호(·머리글) 자리표시자의 고정 글자
  지우기. 그림·도형·배경·테마 유지
- PPTX 패턴 슬라이드(③ 개정, §5.3-B1): 지우기 전에 슬라이드를 구성 유형으로 나눠 유형마다 대표 1~2장을 남긴다.
  남긴 슬라이드는 글자 런을 비우고(런·서식은 남김) 노트·메모·차트·SmartArt·OLE·잉크·큰 그림(2.5cm 초과, 도형·묶음·
  표 칸 그림 채우기와 슬라이드 자체 배경 사진 포함)·하이퍼링크·애니메이션·숨김 표시를 지운다. 도형·선·묶음·
  배경(레이아웃에서 물려받는 것)·작은 그림·표(글자만 비움)는 남긴다. 슬라이드 이름에 `daon:pattern:<유형>`을 적는다
- DOCX: 본문을 지우고 패턴 블록과 마지막 `w:sectPr`만 남김. 머리말·꼬리말은 그림·필드가 든 런은 남기고 글자 런은 지움.
  메모·변경 내용 추적·사용자 지정 XML·사용자 지정 속성 지우기, 문서 속성 빈 값. 스타일·번호·쪽 설정 유지
- DOCX 패턴 블록(④ 개정, §5.4-B·F): 지우기 전에 `docx_patterns.find_blocks`로 표지·장 구분·제목 띠·요약 상자·숫자
  강조 행·표를 찾아 유형마다 대표 1개(cover·divider·title_band) 또는 모양이 다르면 2개까지(callout·kpi_row·table)
  남긴다. 표지는 비우기 전에 칸 역할(title·subtitle·author·date)을 정해 역할 북마크를 달고 역할 없는 줄은 줄째 지운다.
  남긴 블록은 글자(표 칸·글 상자 포함)를 비우고 메모·변경 추적·하이퍼링크·각주 참조·대체 내용(mc:Fallback)과
  차트·SmartArt·OLE·도형 묶음(단계도)을 지우며, 2.5cm 초과 그림은 뺀다(표지의 큰 그림은 남기고 센다).
  표지·장 구분 끝 문단의 구역 설정(`w:sectPr`)은 블록과 함께 남는다. 블록은 본문 단계 북마크
  `daon_pattern_<유형>_<n>`으로 감싼다. 이미 북마크가 있는 본문(다시 정리)은 그 블록을 다시 분류하지 않고 정리만 다시 한다
돌려주는 파일은 언제나 .pptx·.docx(일반 본 파트 형식)다.
"""
from __future__ import annotations

import datetime
import io
import json
import math
import logging
import posixpath
import re
import zipfile
from urllib.parse import unquote
from dataclasses import dataclass, field
from typing import Any

from lxml import etree

from ..office_package import check_office_package
from ..source_ingest import SourceRejected
from .docx_patterns import (
    BOOKMARK_PREFIX,
    DOCX_PATTERN_TYPES,
    assign_cover_roles,
    block_name,
    find_blocks,
    end_with_paragraph,
    own_text,
    pattern_blocks,
    shape_key,
)
from .docx_styles import direct_heading_format, style_usage
from .pptx_frames import FRAME_TYPES, frame_kind, frame_type_of
from .pptx_patterns import PATTERN_NAME_PREFIX, PATTERN_TYPES, classify_slide, item_count, pattern_type_of

_LOG = logging.getLogger(__name__)

INFO_MAX_BYTES = 8192
REMOVED_TEXTS_MAX = 50
REMOVED_TEXT_CHARS = 120
# 패턴 슬라이드를 남기는 템플릿의 판 번호. 이 값이 없는 PPTX 템플릿(③-0)은 다음 작성 때 다시 만든다.
PATTERN_VERSION = 1
PATTERNS_PER_TYPE = 2
# 패턴 블록을 남기는 DOCX 템플릿의 판 번호. 이 값이 없는 DOCX 템플릿(③-0)은 다음 작성 때 다시 만든다.
DOCX_PATTERN_VERSION = 1
_SINGLE_PATTERNS = frozenset(("cover", "divider", "title_band"))
ICON_MAX_EMU = 900000  # 2.5cm. 이보다 큰 그림(사진·화면 캡처·고객 로고 후보)은 패턴 슬라이드에서 뺀다.
_TABLE_URI = "http://schemas.openxmlformats.org/drawingml/2006/table"

_MAIN_PARTS = {"pptx": "ppt/presentation.xml", "docx": "word/document.xml"}
_TEMPLATE_TO_MAIN = {
    "application/vnd.openxmlformats-officedocument.presentationml.template.main+xml":
        "application/vnd.openxmlformats-officedocument.presentationml.presentation.main+xml",
    "application/vnd.openxmlformats-officedocument.wordprocessingml.template.main+xml":
        "application/vnd.openxmlformats-officedocument.wordprocessingml.document.main+xml",
}
_TYPES_NS = "http://schemas.openxmlformats.org/package/2006/content-types"
_A = "http://schemas.openxmlformats.org/drawingml/2006/main"
_P = "http://schemas.openxmlformats.org/presentationml/2006/main"
_W = "http://schemas.openxmlformats.org/wordprocessingml/2006/main"
_V = "urn:schemas-microsoft-com:vml"
_WP = "http://schemas.openxmlformats.org/drawingml/2006/wordprocessingDrawing"
_R = "http://schemas.openxmlformats.org/officeDocument/2006/relationships"

# 관계 형식 이름(마지막 경로 조각)으로 지우는 관계. Transitional·Strict·Microsoft 확장 주소를 함께 다룬다.
_DROP_PACKAGE_RELS = frozenset(("custom-properties", "thumbnail"))
_DROP_PPTX_RELS = frozenset(("commentAuthors", "authors", "customXml"))
_DROP_DOCX_RELS = frozenset((
    "comments", "commentsExtended", "commentsIds", "commentsExtensible", "people",
    "customXml", "glossaryDocument",
))
# 고정 글자를 지우는 자리표시자 형식: 바닥글·날짜·슬라이드 번호·머리글(노트·유인물 마스터).
_FIXED_TEXT_PLACEHOLDERS = frozenset(("ftr", "dt", "sldNum", "hdr"))
_CORE_TEXT_FIELDS = ("title", "author", "keywords", "comments", "last_modified_by",
                     "subject", "category", "content_status", "identifier", "version")
# 변경 내용 추적: 내용째 지우는 요소, 감싼 것만 벗기는 요소.
_REVISION_DROP = frozenset((
    "del", "moveFrom", "moveFromRangeStart", "moveFromRangeEnd", "moveToRangeStart", "moveToRangeEnd",
    "rPrChange", "pPrChange", "sectPrChange", "tblPrChange", "tblPrExChange", "tblGridChange",
    "tcPrChange", "trPrChange", "numberingChange",
    "commentRangeStart", "commentRangeEnd",
))
_REVISION_UNWRAP = frozenset(("ins", "moveTo"))
_O = "urn:schemas-microsoft-com:office:office"
# 관계 Id를 담는 속성의 이름공간(관계 r:·Strict 관계·VML o:relid 등).
_REL_ID_NAMESPACES = (f"{{{_R}}}", "{http://purl.oclc.org/ooxml/officeDocument/relationships}", f"{{{_O}}}")
# 속성으로 가리키지 않아도 쓰이는 구조 관계(정리 단계에서 남김).
_IMPLICIT_RELS = frozenset((
    "officeDocument", "core-properties", "extended-properties",
    "styles", "stylesWithEffects", "numbering", "settings", "webSettings", "fontTable", "theme",
    "footnotes", "endnotes",
    "slideMaster", "slideLayout", "notesMaster", "handoutMaster", "presProps", "viewProps", "tableStyles",
))
# 가리켜도 지우는 관계: 노트·메모, 사용자 지정 XML·속성, 미리보기, 서식 파일·편지 병합 원본.
# 슬라이드는 남긴 패턴 슬라이드(presentation의 sldId가 가리킴)만 닿는다(지운 슬라이드는 가리키는 곳이 없다).
_ALWAYS_DROP_RELS = frozenset((
    "notesSlide", "comments", "commentAuthors", "authors", "customXml", "custom-properties",
    "thumbnail", "attachedTemplate", "mailMergeSource", "recipientData", "glossaryDocument",
    "commentsExtended", "commentsIds", "commentsExtensible", "people",
))
_PACKAGE_RELS_KEPT = frozenset(("officeDocument", "core-properties", "extended-properties"))
# 머리말·꼬리말에 남기는 필드 명령(첫 낱말).
_KEPT_FIELDS = frozenset(("PAGE", "NUMPAGES", "SECTIONPAGES"))
_KEEP_RUN_CHILDREN = frozenset((f"{{{_W}}}drawing", f"{{{_W}}}pict", f"{{{_W}}}fldChar",
                                f"{{{_W}}}instrText", f"{{{_W}}}object"))


@dataclass(frozen=True)
class TemplateResult:
    content: bytes
    format: str
    info: dict


def template_info_bytes(info: dict) -> int:
    """템플릿 정보를 저장할 때의 직렬화 크기(UTF-8 바이트)."""
    return len(json.dumps(info, ensure_ascii=False, separators=(",", ":")).encode("utf-8"))


def make_template(content: bytes, fmt: str) -> TemplateResult:
    """학습 문서로 옛 글자가 없는 템플릿을 만든다. 안전 검사 거부는 `SourceRejected` 그대로 올린다."""
    main_part = _MAIN_PARTS.get(fmt)
    if main_part is None:
        raise SourceRejected("UNSUPPORTED_FORMAT")
    archive = check_office_package(content, fmt)
    try:
        normalized = _normalize_main_type(archive, content, main_part)
    finally:
        archive.close()
    if fmt == "pptx":
        output, info = _make_pptx(normalized)
    else:
        output, info = _make_docx(normalized)
    return TemplateResult(content=_prune_package(output), format=fmt, info=_fit_info(info))


def clean_sheets(content: bytes, *, pictures: bool) -> tuple[bytes, list[str], int]:
    """제안서 장표로 쓸 원본: 장과 장 안의 글은 그대로 두고(칸을 읽어야 한다) 바탕 글·링크·문서 속성을 지운다.
    `pictures`가 거짓이면 실제 제안서라서 큰 그림·차트·도형 이름도 지운다(옛 고객의 사진·자료).
    (파일, 바탕에서 지운 글, 지운 그림 수)를 돌려준다."""
    from pptx import Presentation

    archive = check_office_package(content, "pptx")
    try:
        normalized = _normalize_main_type(archive, content, _MAIN_PARTS["pptx"])
    finally:
        archive.close()
    prs = Presentation(io.BytesIO(normalized))
    lost_pictures = 0
    for slide in prs.slides:
        _drop_rels(slide.part, frozenset(("notesSlide", "comments")))
        slide._element.attrib.pop("show", None)  # 숨긴 장을 골라도 새 제안서에서는 보인다
        _drop_footers(slide._element, every=not pictures)
        _lift_tables(slide._element)
        if pictures:
            _drop_graphics(slide._element)  # 예시 숫자가 든 차트를 새 제안서에 옮기지 않는다
            _remove_all(slide._element, {"timing", "custDataLst", "hlinkClick", "hlinkMouseOver", "hlinkHover"})
            continue
        groups = [(group, _members(group)) for group in slide._element.iter(f"{{{_P}}}grpSp")]
        lost_pictures += _strip_slide(slide._element)[1]
        for group, before in reversed(groups):  # 안쪽 묶음부터
            if _members(group) != before:
                _fit_group(group)
        for number, element in enumerate(slide._element.iter(f"{{{_P}}}cNvPr"), 1):
            element.set("name", f"도형 {number}")
            element.attrib.pop("descr", None)
            element.attrib.pop("title", None)
    removed, _ = _clean_design(prs)
    _drop_rels(prs.part, _DROP_PPTX_RELS)
    _drop_rels(prs.part.package, _DROP_PACKAGE_RELS)
    _clear_core(prs.core_properties)
    _clean_app_properties(prs.part.package)
    buffer = io.BytesIO()
    prs.save(buffer)
    return _prune_package(buffer.getvalue()), removed.items, lost_pictures


_SHAPE_TAGS = tuple(f"{{{_P}}}{name}" for name in ("sp", "pic", "graphicFrame", "cxnSp", "grpSp"))


def _members(group: Any) -> int:
    """묶음 안의 도형 수(안쪽 묶음 포함)."""
    return sum(1 for node in group.iterdescendants(*_SHAPE_TAGS))


def _fit_group(group: Any) -> None:
    """그림을 뺀 묶음의 자리를 남은 도형에 맞춘다. 그대로 두면 그림이 있던 빈자리도 채워진 곳으로 보인다. 남은 것이 없으면 묶음도 뺀다."""
    children = [node for node in group if node.tag in _SHAPE_TAGS]
    if not children:
        group.getparent().remove(group)
        return

    def numbers(xfrm: Any, name: str) -> tuple[int, int] | None:
        node = xfrm.find(f"{{{_A}}}{name}")
        return None if node is None else tuple(int(value) for value in (node.get("x", node.get("cx")), node.get("y", node.get("cy"))))
    place = group.find(f"{{{_P}}}grpSpPr/{{{_A}}}xfrm")
    parts = [numbers(place, name) for name in ("off", "ext", "chOff", "chExt")] if place is not None else [None]
    frames = []
    for child in children:
        xfrm = next((node for node in (child.find(f"{{{_P}}}spPr/{{{_A}}}xfrm"), child.find(f"{{{_P}}}grpSpPr/{{{_A}}}xfrm"),
                                       child.find(f"{{{_P}}}xfrm")) if node is not None), None)
        off, ext = (numbers(xfrm, "off"), numbers(xfrm, "ext")) if xfrm is not None else (None, None)
        if off is None or ext is None:
            return
        frames.append((off, ext))
    if None in parts or not parts[3][0] or not parts[3][1]:
        return
    values: dict[str, list[int]] = {"off": [], "ext": [], "chOff": [], "chExt": []}
    moved, sizes = [], []  # 묶음 중심에서 남은 도형의 중심까지, 남은 도형의 크기
    for axis in (0, 1):
        low = min(off[axis] for off, _ in frames)
        size = max(off[axis] + ext[axis] for off, ext in frames) - low or 1
        scale = parts[1][axis] / parts[3][axis]
        moved.append((low + size / 2 - parts[2][axis]) * scale - parts[1][axis] / 2)
        sizes.append(size * scale)
        for name, value in (("ext", size * scale), ("chOff", low), ("chExt", size)):
            values[name].append(round(value))
    # 뒤집기와 회전은 묶음의 중심이 기준이라, 중심이 옮겨 간 만큼을 화면 좌표로 바꿔 놓는다
    x, y = (-value if place.get(flip) in ("1", "true") else value for value, flip in zip(moved, ("flipH", "flipV")))
    turn = math.radians(int(place.get("rot") or 0) / 60_000)
    shift = (x * math.cos(turn) - y * math.sin(turn), x * math.sin(turn) + y * math.cos(turn))
    values["off"] = [round(parts[0][axis] + parts[1][axis] / 2 + shift[axis] - sizes[axis] / 2) for axis in (0, 1)]
    for name, (first, second) in values.items():
        node = place.find(f"{{{_A}}}{name}")
        for key, value in zip(("x", "y") if name.endswith("ff") else ("cx", "cy"), (first, second)):
            node.set(key, str(value))


def _drop_footers(root: Any, *, every: bool) -> None:
    """바닥글·날짜·머리글 자리표시자. 칸으로 읽지 않으므로 옛 글이 남지 않게 지운다(안내용 양식은 안내 문구가 든 것만)."""
    from .pptx_sheets import GUIDE

    for shape in list(root.iter(f"{{{_P}}}sp")):
        kind = shape.find(f"{{{_P}}}nvSpPr/{{{_P}}}nvPr/{{{_P}}}ph")
        if kind is not None and kind.get("type") in ("ftr", "dt", "hdr") \
                and (every or GUIDE.search("".join(node.text or "" for node in shape.iter(f"{{{_A}}}t")))):
            shape.getparent().remove(shape)


def _lift_tables(root: Any) -> None:
    """그룹 안의 표는 칸으로 읽지 못한다. 그룹이 크기를 바꾸지 않으면 밖으로 꺼내고, 아니면 지운다."""
    for frame in list(root.iter(f"{{{_P}}}graphicFrame")):
        groups = [node for node in frame.iterancestors(f"{{{_P}}}grpSp")]
        if not groups or frame.find(f".//{{{_A}}}tbl") is None:
            continue
        same = True
        for group in groups:
            place = group.find(f"{{{_P}}}grpSpPr/{{{_A}}}xfrm")
            values = [tuple(node.attrib.values()) for node in place] if place is not None else []
            same = same and (not values or (len(values) == 4 and values[:2] == values[2:]))
        frame.getparent().remove(frame)
        if same:
            groups[-1].addnext(frame)


# ---------------------------------------------------------------- 공통

def _parser() -> etree.XMLParser:
    return etree.XMLParser(resolve_entities=False, no_network=True, load_dtd=False, huge_tree=False)


def _normalize_main_type(archive: zipfile.ZipFile, content: bytes, main_part: str) -> bytes:
    """본 파트가 .potx·.dotx 콘텐츠 형식이면 일반 형식으로 바꾼 패키지 바이트를 만든다(라이브러리가 템플릿 형식을 열지 않음)."""
    raw = archive.read("[Content_Types].xml")
    root = etree.fromstring(raw, _parser())
    changed = False
    for element in root.iter(f"{{{_TYPES_NS}}}Override"):
        if (element.get("PartName") or "").lstrip("/").lower() != main_part:
            continue
        replacement = _TEMPLATE_TO_MAIN.get(element.get("ContentType") or "")
        if replacement:
            element.set("ContentType", replacement)
            changed = True
    if not changed:
        return content
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as target:
        for info in archive.infolist():
            if info.filename.endswith("/"):
                continue
            data = archive.read(info)
            if info.filename == "[Content_Types].xml":
                data = etree.tostring(root, xml_declaration=True, encoding="UTF-8", standalone=True)
            target.writestr(info, data)  # 항목의 압축 방식을 그대로 쓴다.
    return buffer.getvalue()


def _local(tag: object) -> str:
    return etree.QName(tag).localname if isinstance(tag, str) else ""


def _rel_kind(reltype: str) -> str:
    return reltype.rstrip("/").rsplit("/", 1)[-1]


def _part_root(part: Any) -> Any:
    """XML 파트면 해석된 요소를, 일반 파트면 바이트를 안전 파서로 해석한 요소를 돌려준다."""
    element = getattr(part, "_element", None)
    if element is not None:
        return element
    try:
        return etree.fromstring(part.blob, _parser())
    except etree.XMLSyntaxError:
        return None


def _store_root(part: Any, root: Any) -> None:
    if getattr(part, "_element", None) is None:
        part._blob = etree.tostring(root, xml_declaration=True, encoding="UTF-8", standalone=True)


def _drop_rels(source: Any, kinds: frozenset[str]) -> None:
    """관계 형식 이름이 kinds에 든 관계를 지운다. 닿지 않는 파트는 라이브러리가 저장하지 않는다."""
    rels = source.rels if hasattr(source, "rels") else source._rels
    for rel_id in [rel_id for rel_id, rel in list(rels.items()) if _rel_kind(rel.reltype) in kinds]:
        _pop_rel(source, rel_id)


def _pop_rel(source: Any, rel_id: str) -> None:
    rels = source._rels if hasattr(source, "_rels") else source.rels
    if hasattr(rels, "pop"):
        rels.pop(rel_id)
    else:  # pragma: no cover - 라이브러리 내부 표 모양이 다를 때
        del rels[rel_id]


def _related_parts(source: Any, kind: str) -> list[Any]:
    rels = source.rels
    return [rel.target_part for rel in rels.values()
            if not rel.is_external and _rel_kind(rel.reltype) == kind]


def _clear_core(core: Any) -> None:
    """글자 속성은 빈 값, 만든·고친 날짜는 만든 때(UTC, 같은 값), 마지막 인쇄는 지우고 수정 번호는 1."""
    for field in _CORE_TEXT_FIELDS:
        try:
            setattr(core, field, "")
        except (AttributeError, ValueError, TypeError):
            continue
    now = datetime.datetime.now(datetime.timezone.utc).replace(tzinfo=None, microsecond=0)
    core.created = now
    core.modified = now
    core.revision = 1
    element = getattr(core, "_element", None)
    if element is not None:
        for child in list(element):
            if _local(child.tag) == "lastPrinted":
                element.remove(child)


def _remove_all(root: Any, names: set[str]) -> None:
    for element in [element for element in root.iter() if _local(element.tag) in names]:
        parent = element.getparent()
        if parent is not None:
            parent.remove(element)


def _neutral_picture_names(root: Any) -> None:
    """남긴 그림의 이름은 "그림 N"으로, 대체 글(설명·제목, VML o:title·alt)은 비운다(파일 이름에 옛 글자)."""
    number = 0
    for element in root.iter(tag=etree.Element):
        name = _local(element.tag)
        if name == "docPr" or (name == "cNvPr" and _local(element.getparent().tag) == "nvPicPr"):
            number += 1
            element.set("name", f"그림 {number}")
        if name in {"docPr", "cNvPr"}:
            for attribute in ("descr", "title"):
                if element.get(attribute):
                    element.set(attribute, "")
        if element.tag.startswith(f"{{{_V}}}"):
            if element.get(f"{{{_O}}}title") is not None:
                element.set(f"{{{_O}}}title", "")
            if element.get("alt") is not None:
                element.set("alt", "")


def _prune_package(content: bytes) -> bytes:
    """남은 파트에서 가리키지 않는 관계를 지우고, `_rels/.rels`에서 닿는 파트만 저장한다(Override도 같이)."""
    source = zipfile.ZipFile(io.BytesIO(content))
    names = {info.filename: info for info in source.infolist() if not info.filename.endswith("/")}
    by_lower = {name.lower(): name for name in names}
    output: dict[str, bytes] = {}

    def resolve(owner: str, target: str) -> str | None:
        target = unquote(target)
        path = target.lstrip("/") if target.startswith("/") else posixpath.join(posixpath.dirname(owner), target)
        return by_lower.get(posixpath.normpath(path).lower())

    def prune_rels(owner: str, rels_name: str, keep: Any) -> list[str]:
        if rels_name not in names:
            return []
        root = etree.fromstring(source.read(rels_name), _parser())
        targets: list[str] = []
        for rel in list(root):
            kind = _rel_kind(rel.get("Type") or "")
            if not keep(rel.get("Id"), kind):
                root.remove(rel)
                continue
            if (rel.get("TargetMode") or "").lower() != "external":
                found = resolve(owner, rel.get("Target") or "")
                if found:
                    targets.append(found)
        if len(root):
            output[rels_name] = etree.tostring(root, xml_declaration=True, encoding="UTF-8", standalone=True)
        return targets

    queue = prune_rels("", "_rels/.rels", lambda _rid, kind: kind in _PACKAGE_RELS_KEPT)
    reachable: set[str] = set()
    while queue:
        part = queue.pop()
        if part in reachable:
            continue
        reachable.add(part)
        data = source.read(part)
        output[part] = data
        referenced: set[str] = set()
        try:
            root = etree.fromstring(data, _parser()) if data.lstrip()[:1] == b"<" else None
        except etree.XMLSyntaxError:
            root = None
        if root is not None:
            for element in root.iter(tag=etree.Element):
                for attribute, value in element.attrib.items():
                    if attribute.startswith(_REL_ID_NAMESPACES):
                        referenced.add(value)
        folder, _, base = part.rpartition("/")
        rels_name = f"{folder}/_rels/{base}.rels" if folder else f"_rels/{base}.rels"
        queue.extend(prune_rels(part, rels_name, lambda rid, kind: kind not in _ALWAYS_DROP_RELS
                                and (rid in referenced or kind in _IMPLICIT_RELS)))

    types = etree.fromstring(source.read("[Content_Types].xml"), _parser())
    kept_lower = {name.lower() for name in output}
    for element in list(types):
        if _local(element.tag) == "Override" and (element.get("PartName") or "").lstrip("/").lower() not in kept_lower:
            types.remove(element)
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as target:
        target.writestr("[Content_Types].xml",
                        etree.tostring(types, xml_declaration=True, encoding="UTF-8", standalone=True))
        for name, data in output.items():
            target.writestr(names[name], data)
    source.close()
    return buffer.getvalue()


def _clean_app_properties(package: Any) -> None:
    """docProps/app.xml의 회사·관리자·서식 파일 이름을 비우고 제목 목록(슬라이드·문서 제목)을 지운다."""
    for part in package.iter_parts():
        if str(part.partname) != "/docProps/app.xml":
            continue
        root = _part_root(part)
        if root is None:
            return
        for child in list(root):
            name = _local(child.tag)
            if name in {"HeadingPairs", "TitlesOfParts", "HLinks"}:
                root.remove(child)
            elif name in {"Company", "Manager", "Template", "HyperlinkBase"}:
                child.text = ""
        _store_root(part, root)
        return


class _Removed:
    """지운 글자(문단 단위, 순서 유지·중복 제거)."""

    def __init__(self) -> None:
        self.items: list[str] = []
        self._seen: set[str] = set()

    def add(self, text: str) -> None:
        text = " ".join(text.split())
        if not text:
            return
        text = text[:REMOVED_TEXT_CHARS]
        if text in self._seen or len(self.items) >= REMOVED_TEXTS_MAX:
            return
        self._seen.add(text)
        self.items.append(text)


def _fit_info(info: dict) -> dict:
    """직렬화 8KiB 이하로 줄인다: 지운 글자 목록을 먼저, 다음으로 레이아웃·스타일 목록 뒤쪽을, 패턴 목록은 마지막에 줄인다."""
    for key in ("removed_texts", "styles", "layouts", "patterns"):
        items = info.get(key)
        while isinstance(items, list) and items and template_info_bytes(info) > INFO_MAX_BYTES:
            items.pop()
    return info


# ---------------------------------------------------------------- PPTX

def _clean_design(prs: Any) -> tuple["_Removed", int]:
    """마스터·레이아웃(노트·유인물 포함)의 옛 글을 지운다. (지운 글, 남은 그림 수)."""
    presentation = prs.part
    removed = _Removed()
    pictures = 0
    design_parts: list[Any] = []
    for master in prs.slide_masters:
        design_parts.append(master.part)
        design_parts.extend(layout.part for layout in master.slide_layouts)
    for kind in ("notesMaster", "handoutMaster"):
        design_parts.extend(_related_parts(presentation, kind))
    for part in design_parts:
        root = _part_root(part)
        if root is None:
            continue
        _clean_pptx_design(root, removed)
        pictures += sum(1 for _ in root.iter(f"{{{_P}}}pic"))
        _store_root(part, root)
    return removed, pictures


def _make_pptx(content: bytes) -> tuple[bytes, dict]:
    from pptx import Presentation

    try:
        prs = Presentation(io.BytesIO(content))
    except Exception:  # 라이브러리가 여러 종류의 예외로 실패한다.
        raise SourceRejected("CORRUPTED_SOURCE") from None

    usage: dict[int, int] = {}
    for slide in prs.slides:
        key = id(slide.slide_layout.part)
        usage[key] = usage.get(key, 0) + 1
    layouts = [{"name": layout.name, "used": usage.get(id(layout.part), 0)}
               for master in prs.slide_masters for layout in master.slide_layouts]
    kept = _keep_patterns(prs, usage)
    kept_parts = {id(slide.part) for slide in kept.slides}

    presentation = prs.part
    slide_list = presentation._element.find(f"{{{_P}}}sldIdLst")
    if slide_list is not None:
        for slide_id in list(slide_list):
            rel_id = slide_id.get(f"{{{_R}}}id")
            if rel_id and rel_id in presentation.rels and id(presentation.rels[rel_id].target_part) in kept_parts:
                continue
            slide_list.remove(slide_id)
            if rel_id and rel_id in presentation.rels:
                _pop_rel(presentation, rel_id)
    for slide in kept.slides:
        _drop_rels(slide.part, frozenset(("notesSlide", "comments")))
    # 슬라이드를 가리키는 맞춤 쇼·구역 목록(구역 이름도 옛 글자)을 지운다.
    for element in list(presentation._element.iter()):
        if _local(element.tag) in {"custShowLst", "sectionLst"} and element.getparent() is not None:
            parent = element.getparent()
            parent.remove(element)
            if _local(parent.tag) == "ext" and len(parent) == 0 and parent.getparent() is not None:
                parent.getparent().remove(parent)
    _drop_rels(presentation, _DROP_PPTX_RELS)
    _drop_rels(presentation.package, _DROP_PACKAGE_RELS)
    # 개요 보기 슬라이드 목록(viewProps의 p:sldLst)도 슬라이드를 가리킨다.
    for part in _related_parts(presentation, "viewProps"):
        root = _part_root(part)
        if root is not None:
            _remove_all(root, {"sldLst"})
            _store_root(part, root)

    removed, pictures = _clean_design(prs)
    for text in kept.texts:
        removed.add(text)

    _clear_core(prs.core_properties)
    _clean_app_properties(presentation.package)
    buffer = io.BytesIO()
    prs.save(buffer)
    return buffer.getvalue(), {"layouts": layouts, "removed_texts": removed.items,
                               "kept_pictures": pictures, "kept_small_pictures": kept.kept_pictures,
                               "removed_pictures": kept.removed_pictures,
                               "pattern_version": PATTERN_VERSION, "patterns": kept.patterns,
                               "frames": kept.frames}


@dataclass
class _Kept:
    slides: list[Any]
    patterns: list[dict]
    texts: list[str]
    kept_pictures: int
    removed_pictures: int
    frames: list[dict] = field(default_factory=list)


def _classify(slide: Any) -> str | None:
    """이미 비운 패턴 슬라이드(표지 `daon:pattern:<유형>`)는 다시 분류하지 않고 표지의 유형을 쓴다(쓸 때마다 다시 정리)."""
    try:
        return pattern_type_of(slide) or classify_slide(slide)
    except Exception:  # noqa: BLE001 — 해석할 수 없는 슬라이드는 패턴으로 쓰지 않는다(템플릿 만들기는 계속)
        return None


def _keep_patterns(prs: Any, usage: dict[int, int]) -> _Kept:
    """유형마다 대표 1~2장을 골라 비운다. 같은 유형 안에서는 레이아웃 사용 빈도가 높은 것 → 앞 번호 순으로 보고,
    둘째 장은 항목 수가 첫째와 다를 때만 남긴다. 비운 슬라이드는 다시 분류하지 않고 이름에 유형을 적는다."""
    candidates: dict[str, list[tuple[int, int, Any]]] = {}
    for index, slide in enumerate(prs.slides):
        kind = _classify(slide)
        if kind is not None:
            candidates.setdefault(kind, []).append((-usage.get(id(slide.slide_layout.part), 0), index, slide))
    chosen: dict[int, tuple[Any, str, list[str], int, int]] = {}
    frames_kept: set[str] = set()
    for kind in PATTERN_TYPES:
        sizes: list[int] = []
        for _, index, slide in sorted(candidates.get(kind, []), key=lambda c: (c[0], c[1])):
            if len(sizes) >= PATTERNS_PER_TYPE:
                break
            size = item_count(slide)
            if size in sizes:
                continue
            texts, kept_pictures, removed_pictures = _clean_pattern_slide(slide, kind)
            sizes.append(size)
            chosen[index] = (slide, kind, texts, kept_pictures, removed_pictures)
    # 표지·장 구분 틀 장(유형마다 하나, 패턴이 아닌 장 중 앞 번호 순): `pptx_frames`
    for index, slide in enumerate(prs.slides):
        if index in chosen:
            continue
        try:
            kind = frame_type_of(slide) or (None if _classify(slide) else frame_kind(slide, index))
        except Exception:  # noqa: BLE001 — 해석할 수 없는 장은 틀 장으로 쓰지 않는다
            kind = None
        if kind is None or kind in frames_kept:
            continue
        texts, kept_pictures, removed_pictures = _clean_pattern_slide(slide, kind)
        frames_kept.add(kind)
        chosen[index] = (slide, kind, texts, kept_pictures, removed_pictures)
    result = _Kept([], [], [], 0, 0)
    for position, index in enumerate(sorted(chosen), start=1):
        slide, kind, texts, kept_pictures, removed_pictures = chosen[index]
        result.slides.append(slide)
        if kind in FRAME_TYPES:
            result.frames.append({"slide": position, "type": kind})
        else:
            result.patterns.append({"slide": position, "type": kind, "count": len(candidates[kind])})
        result.texts.extend(texts)
        result.kept_pictures += kept_pictures
        result.removed_pictures += removed_pictures
    return result


def _scale(element: Any) -> tuple[float, float]:
    """바깥 묶음들의 크기 비율(ext/chExt)을 곱한 값."""
    sx = sy = 1.0
    parent = element.getparent()
    while parent is not None:
        if _local(parent.tag) == "grpSp":
            xfrm = parent.find(f"{{{_P}}}grpSpPr/{{{_A}}}xfrm")
            ext = xfrm.find(f"{{{_A}}}ext") if xfrm is not None else None
            ch_ext = xfrm.find(f"{{{_A}}}chExt") if xfrm is not None else None
            try:
                if ext is not None and ch_ext is not None and int(ch_ext.get("cx")) and int(ch_ext.get("cy")):
                    sx *= int(ext.get("cx")) / int(ch_ext.get("cx"))
                    sy *= int(ext.get("cy")) / int(ch_ext.get("cy"))
            except (TypeError, ValueError):
                pass
        parent = parent.getparent()
    return sx, sy


def _is_large(element: Any) -> bool:
    """도형·그림·묶음의 실제 크기가 아이콘(2.5cm × 2.5cm)보다 큰지. 크기를 모르면 크다고 본다(빼는 쪽)."""
    ext = element.find(f"{{{_P}}}spPr/{{{_A}}}xfrm/{{{_A}}}ext")
    if ext is None:
        ext = element.find(f"{{{_P}}}grpSpPr/{{{_A}}}xfrm/{{{_A}}}ext")
    if ext is None:
        return True
    try:
        sx, sy = _scale(element)
        return int(ext.get("cx")) * sx > ICON_MAX_EMU or int(ext.get("cy")) * sy > ICON_MAX_EMU
    except (TypeError, ValueError):
        return True


def _large_cell_fills(table: Any) -> list[Any]:
    """표 칸의 그림 채우기 중 칸(열 폭 × 행 높이)이 아이콘보다 큰 것. 크기를 모르면 큰 것으로 본다."""
    widths: list[int] = []
    for column in table.iter(f"{{{_A}}}gridCol"):
        try:
            widths.append(int(column.get("w")))
        except (TypeError, ValueError):
            widths.append(ICON_MAX_EMU + 1)
    found: list[Any] = []
    for row in table.iterchildren(f"{{{_A}}}tr"):
        try:
            height = int(row.get("h"))
        except (TypeError, ValueError):
            height = ICON_MAX_EMU + 1
        for column, cell in enumerate(row.iterchildren(f"{{{_A}}}tc")):
            fill = cell.find(f"{{{_A}}}tcPr/{{{_A}}}blipFill")
            width = widths[column] if column < len(widths) else ICON_MAX_EMU + 1
            if fill is not None and (width > ICON_MAX_EMU or height > ICON_MAX_EMU):
                found.append(fill)
    return found


def _strip_slide(root: Any) -> tuple[int, int]:
    """슬라이드에서 사진·차트·동영상·움직임·링크를 뺀다(글은 둔다). (남긴 작은 그림 수, 뺀 그림 수)."""
    # 애니메이션(지운 도형을 가리킬 수 있음)·태그·하이퍼링크, 대체 내용(수식·잉크 등 글자가 든 대체본)·잉크.
    _remove_all(root, {"timing", "custDataLst", "AlternateContent", "contentPart",
                       "hlinkClick", "hlinkMouseOver", "hlinkHover"})
    _drop_graphics(root)
    kept_pictures = removed_pictures = 0
    for picture in list(root.iter(f"{{{_P}}}pic")):
        media = any(_local(node.tag) in {"videoFile", "audioFile", "quickTimeFile", "media"} for node in picture.iter())
        if media or _is_large(picture):
            picture.getparent().remove(picture)
            removed_pictures += 1
        else:
            kept_pictures += 1
    # 큰 그림 채우기(사진): 도형·묶음, 표 칸, 슬라이드 자체 배경(배경은 지워 레이아웃 배경을 물려받게 한다).
    fills = [shape.find(f"{{{_P}}}spPr/{{{_A}}}blipFill") for shape in root.iter(f"{{{_P}}}sp") if _is_large(shape)]
    fills += [group.find(f"{{{_P}}}grpSpPr/{{{_A}}}blipFill") for group in root.iter(f"{{{_P}}}grpSp")
              if _is_large(group)]
    for table in root.iter(f"{{{_A}}}tbl"):
        fills += _large_cell_fills(table)
    for fill in fills:
        if fill is not None and fill.getparent() is not None:
            fill.getparent().remove(fill)
            removed_pictures += 1
    for background in list(root.iter(f"{{{_P}}}bg")):
        if background.find(f".//{{{_A}}}blipFill") is not None:
            background.getparent().remove(background)
            removed_pictures += 1
    return kept_pictures, removed_pictures


def _drop_graphics(root: Any) -> None:
    """표가 아닌 그래픽 틀(차트·SmartArt·OLE)은 뺀다. 관계와 파트(차트의 포함 통합 문서 포함)는 정리 단계에서 빠진다."""
    for frame in list(root.iter(f"{{{_P}}}graphicFrame")):
        data = frame.find(f".//{{{_A}}}graphicData")
        if (data is None or data.get("uri") != _TABLE_URI) and frame.getparent() is not None:
            frame.getparent().remove(frame)


def _clean_pattern_slide(slide: Any, kind: str) -> tuple[list[str], int, int]:
    """남길 패턴 슬라이드를 비운다. (지운 글자, 남긴 작은 그림 수, 뺀 그림 수)."""
    root = slide._element
    if root.get("show") is not None:  # 숨김 슬라이드였어도 패턴은 보이게 남긴다
        del root.attrib["show"]
    kept_pictures, removed_pictures = _strip_slide(root)
    texts: list[str] = []
    for body in [element for element in root.iter() if _local(element.tag) == "txBody"]:
        for paragraph in body.iter(f"{{{_A}}}p"):
            nodes = [node for child in paragraph if _local(child.tag) in {"r", "fld"}
                     for node in child.iter(f"{{{_A}}}t")]
            texts.append("".join(node.text or "" for node in nodes))
            for node in nodes:
                node.text = ""
    # 도형 이름·대체 글·슬라이드 이름에도 옛 글자가 있을 수 있다.
    number = 0
    for element in root.iter(f"{{{_P}}}cNvPr"):
        if _local(element.getparent().tag) != "nvPicPr":
            number += 1
            element.set("name", f"도형 {number}")
    _neutral_picture_names(root)
    common = root.find(f"{{{_P}}}cSld")
    if common is not None:  # 옛 슬라이드 이름 대신 패턴 유형(뒤 작업이 pattern_type_of로 읽는다)
        common.set("name", PATTERN_NAME_PREFIX + kind)
    return texts, kept_pictures, removed_pictures


def _placeholder_type(shape: Any) -> str | None:
    """p:sp의 자리표시자 형식. 자리표시자가 아니면 None, 형식이 없으면 'body'(OOXML 기본값)."""
    for nv in shape:
        if _local(nv.tag) != "nvSpPr":
            continue
        for child in nv:
            if _local(child.tag) != "nvPr":
                continue
            ph = child.find(f"{{{_P}}}ph")
            if ph is not None:
                return ph.get("type") or "body"
    return None


def _clean_pptx_design(root: Any, removed: _Removed) -> None:
    for body in [element for element in root.iter() if _local(element.tag) == "txBody"]:
        shape = body.getparent()
        while shape is not None and shape.tag != f"{{{_P}}}sp":
            shape = shape.getparent()
        if shape is not None:
            kind = _placeholder_type(shape)
            if kind is not None and kind not in _FIXED_TEXT_PLACEHOLDERS:
                continue  # 제목·본문 자리표시자의 안내 글은 서식 견본이라 둔다.
        for paragraph in body.iter(f"{{{_A}}}p"):
            texts: list[str] = []
            for run in list(paragraph.iterchildren(f"{{{_A}}}r")):
                texts.append("".join(node.text or "" for node in run.iter(f"{{{_A}}}t")))
                paragraph.remove(run)
            removed.add("".join(texts))
    # 날짜 필드의 캐시 글자(옛 날짜)는 비운다. 필드 요소는 남겨 열 때 다시 계산한다.
    for field in root.iter(f"{{{_A}}}fld"):
        if (field.get("type") or "").startswith("datetime"):
            for node in field.iter(f"{{{_A}}}t"):
                node.text = ""
    # 하이퍼링크 동작(슬라이드 이동·외부 주소)은 지운다. 관계는 정리 단계에서 빠진다.
    _remove_all(root, {"hlinkClick", "hlinkMouseOver", "hlinkHover"})
    _neutral_picture_names(root)


# ---------------------------------------------------------------- DOCX

def _make_docx(content: bytes) -> tuple[bytes, dict]:
    from docx import Document

    try:
        doc = Document(io.BytesIO(content))
    except Exception:  # 라이브러리가 여러 종류의 예외로 실패한다.
        raise SourceRejected("CORRUPTED_SOURCE") from None

    document_part = doc.part
    body = doc.element.body
    usage = _docx_style_usage(body, doc)
    styles = _docx_styles(doc, usage)
    heading_format = direct_heading_format(doc)  # 본문을 지우기 전에: 스타일 없이 직접 서식으로 쓴 장 제목(§5.4-C2)
    removed = _Removed()

    # 본문: 패턴 블록(북마크로 감쌈)과 마지막 w:sectPr만 남긴다.
    stats, patterns, kept_elements = _keep_docx_patterns(doc, removed)
    kept = {id(element) for element in kept_elements}  # kept_elements가 살아 있는 동안 id가 유일하다
    children = list(body)
    last = children[-1] if children and children[-1].tag == f"{{{_W}}}sectPr" else None
    for child in children:
        if child is not last and id(child) not in kept:
            body.remove(child)
    if last is not None:
        _strip_revisions(last)

    pictures = 0
    for kind in ("header", "footer"):
        for part in _related_parts(document_part, kind):
            root = _part_root(part)
            if root is None:
                continue
            _strip_revisions(root)
            _prune_fields(root)
            pictures += _clean_story(root, removed)
            _neutral_picture_names(root)
            _store_root(part, root)
    for kind, item in (("footnotes", "footnote"), ("endnotes", "endnote")):
        for part in _related_parts(document_part, kind):
            root = _part_root(part)
            if root is None:
                continue
            for note in list(root.iterchildren(f"{{{_W}}}{item}")):
                if note.get(f"{{{_W}}}type") in (None, "normal"):
                    root.remove(note)
            _store_root(part, root)
    for kind in ("styles", "numbering", "stylesWithEffects"):
        for part in _related_parts(document_part, kind):
            root = _part_root(part)
            if root is not None:
                _strip_revisions(root)
                _store_root(part, root)
    for part in _related_parts(document_part, "settings"):
        root = _part_root(part)
        if root is not None:
            for tag in ("docVars", "attachedTemplate", "mailMerge"):
                for element in list(root.iterchildren(f"{{{_W}}}{tag}")):
                    root.remove(element)
            _store_root(part, root)

    _drop_rels(document_part, _DROP_DOCX_RELS)
    _drop_rels(document_part.package, _DROP_PACKAGE_RELS)
    _clear_core(doc.core_properties)
    _clean_app_properties(document_part.package)
    buffer = io.BytesIO()
    doc.save(buffer)
    info = {"styles": styles, "removed_texts": removed.items, "kept_pictures": pictures,
            "removed_pictures": stats.removed_pictures, "kept_small_pictures": stats.kept_small,
            "kept_cover_pictures": stats.kept_cover,
            "docx_pattern_version": DOCX_PATTERN_VERSION, "patterns": patterns}
    if heading_format is not None:
        info["heading_format"] = heading_format
    return buffer.getvalue(), info


@dataclass
class _DocxStats:
    removed_pictures: int = 0
    kept_small: int = 0
    kept_cover: int = 0


# 패턴 블록에서 빼는 그래픽: 차트·SmartArt·도형 묶음(단계도)·그리기 캔버스.
_DROP_GRAPHICS = frozenset((
    "http://schemas.openxmlformats.org/drawingml/2006/chart",
    "http://schemas.microsoft.com/office/drawing/2014/chartex",
    "http://schemas.openxmlformats.org/drawingml/2006/diagram",
    "http://schemas.microsoft.com/office/word/2010/wordprocessingGroup",
    "http://schemas.microsoft.com/office/word/2010/wordprocessingCanvas",
    "http://schemas.openxmlformats.org/drawingml/2006/lockedCanvas",
))
_PICTURE_URI = "http://schemas.openxmlformats.org/drawingml/2006/picture"
_MC_FALLBACK = "{http://schemas.openxmlformats.org/markup-compatibility/2006}Fallback"


def _w(name: str) -> str:
    return f"{{{_W}}}{name}"


def _keep_docx_patterns(doc: Any, removed: _Removed) -> tuple[_DocxStats, list[dict], list[Any]]:
    """패턴 블록을 골라 비우고 북마크로 감싼다. (그림 수, info 패턴 목록, 남길 본문 자식 요소)."""
    body = doc.element.body
    stats = _DocxStats()
    existing = pattern_blocks(body)
    if existing:
        # 다시 정리: 북마크로 감싼 블록은 분류하지 않고 그대로 두고 정리만 다시 한다.
        counts: dict[str, int] = {}
        kept: list[Any] = []
        for kind, _, elements in existing:
            if elements:
                _clean_docx_pattern(elements, kind, removed, stats)
                kept.extend(elements)
            counts[kind] = counts.get(kind, 0) + 1
        marks = {child.get(_w("id")) for child in body if child.tag == _w("bookmarkStart")
                 and (child.get(_w("name")) or "").startswith(BOOKMARK_PREFIX)}
        kept.extend(child for child in body if child.tag in (_w("bookmarkStart"), _w("bookmarkEnd"))
                    and child.get(_w("id")) in marks)
        return stats, [{"type": kind, "count": counts[kind]} for kind in DOCX_PATTERN_TYPES if kind in counts], kept

    styles = doc.styles.element
    try:
        blocks = find_blocks(body, styles=styles)
    except Exception:  # noqa: BLE001 — 해석할 수 없는 본문은 패턴 없이 템플릿을 만든다(템플릿 만들기는 계속)
        _LOG.warning("AUTHORING_DOCX_PATTERN_FIND_FAILED")
        blocks = []
    children = list(body)
    found: dict[str, int] = {}
    chosen: list[tuple[int, str, int, list]] = []
    for kind in DOCX_PATTERN_TYPES:
        candidates = [block for block in blocks if block.kind == kind]
        found[kind] = len(candidates)
        if kind in _SINGLE_PATTERNS:
            picks = candidates[:1]
        else:  # 가장 많이 쓰인 모양부터, 모양이 다르면 2개까지
            groups: dict[tuple, list] = {}
            for block in candidates:
                groups.setdefault(shape_key(children[block.start:block.end], kind), []).append(block)
            ordered = sorted(groups.values(), key=lambda group: (-len(group), group[0].start))
            picks = [group[0] for group in ordered[:PATTERNS_PER_TYPE]]
        for number, block in enumerate(sorted(picks, key=lambda block: block.start), start=1):
            chosen.append((block.start, kind, number, children[block.start:block.end]))
    chosen.sort(key=lambda item: item[0])

    next_id = 1 + max((int(mark.get(_w("id"))) for mark in body.iter(_w("bookmarkStart"))
                       if (mark.get(_w("id")) or "").isdigit()), default=0)
    kept = []
    kept_kinds: set[str] = set()
    for _, kind, number, elements in chosen:
        roles: dict[str, Any] = {}
        if kind == "cover":
            # 역할은 글자를 비우기 전에 정하고, 역할 없는 줄(문서번호·보안 등급 등)은 줄째 지운다.
            _remove_fallbacks(elements)
            roles = assign_cover_roles(elements, styles=styles)
            _drop_roleless_lines(elements, roles, removed)
            elements = [element for element in elements if element.getparent() is body]
            if not elements:
                continue
        _clean_docx_pattern(elements, kind, removed, stats)
        for role, paragraph in roles.items():
            if not _attached(paragraph, body):
                continue
            start, end = _bookmark(f"{BOOKMARK_PREFIX}cover_{role}", next_id)
            next_id += 1
            properties = paragraph.find(_w("pPr"))
            paragraph.insert(paragraph.index(properties) + 1 if properties is not None else 0, start)
            paragraph.append(end)
        if kind == "divider":
            _start_new_page(elements[0])
        start, end = _bookmark(block_name(kind, number), next_id)
        next_id += 1
        elements[0].addprevious(start)
        elements[-1].addnext(end)
        kept.extend((start, end, *elements))
        kept_kinds.add(kind)
    return stats, [{"type": kind, "count": found[kind]} for kind in DOCX_PATTERN_TYPES if kind in kept_kinds], kept


def _bookmark(name: str, mark_id: int) -> tuple[Any, Any]:
    from docx.oxml import OxmlElement

    start = OxmlElement("w:bookmarkStart")
    start.set(_w("id"), str(mark_id))
    start.set(_w("name"), name)
    end = OxmlElement("w:bookmarkEnd")
    end.set(_w("id"), str(mark_id))
    return start, end


def _attached(node: Any, root: Any) -> bool:
    while node is not None:
        if node is root:
            return True
        node = node.getparent()
    return False


def _owner(node: Any, tag: str) -> Any:
    parent = node.getparent()
    while parent is not None and parent.tag != tag:
        parent = parent.getparent()
    return parent


def _remove_fallbacks(elements: list[Any]) -> None:
    """대체 내용(mc:Fallback, 글 상자 VML 사본 등)은 지우고 mc:Choice만 남긴다(옛 글자 사본)."""
    for element in elements:
        _remove_all(element, {"Fallback"})


def _drop_run(node: Any) -> None:
    """그래픽이 든 런째 지운다(런이 없으면 그 요소만)."""
    target = node if node.tag == _w("r") else _owner(node, _w("r"))
    target = node if target is None else target
    if target.getparent() is not None:
        target.getparent().remove(target)


def _drop_roleless_lines(elements: list[Any], roles: dict[str, Any], removed: _Removed) -> None:
    """표지에서 역할 없는 글자 줄을 지운다. 그림·구역 설정이 든 문단, 칸·글 상자의 마지막 문단은 글자만 비운다."""
    role_ids = {id(paragraph) for paragraph in roles.values()}
    for element in elements:
        for paragraph in list(element.iter(_w("p"))):
            text = own_text(paragraph).strip()
            if id(paragraph) in role_ids or not text or paragraph.getparent() is None:
                continue
            removed.add(text)
            parent = paragraph.getparent()
            graphic = any(_owner(node, _w("p")) is paragraph
                          for node in paragraph.iter(_w("drawing"), _w("pict"), _w("object")))
            section = paragraph.find(f"{_w('pPr')}/{_w('sectPr')}") is not None
            last_in_cell = parent.tag != _w("body") and len(parent.findall(_w("p"))) <= 1
            if graphic or section or last_in_cell:
                for node in paragraph.iter(_w("t")):
                    if _owner(node, _w("p")) is paragraph:
                        node.text = ""
            else:
                parent.remove(paragraph)
                end_with_paragraph(parent)


_BOUND_CONTROL = {"dataBinding", "showingPlcHdr", "placeholder"}


def _unbind_controls(root: Any) -> None:
    """내용 컨트롤의 데이터 바인딩·자리표시자 상태를 푼다(Word 기본 표지). 남기면 Word가 열 때 문서 속성 값으로 다시 채워
    채운 줄이 사라지거나, 채운 글이 회색 자리표시자(런 스타일 PlaceholderText)로 보인다."""
    for node in [node for node in root.iter(tag=etree.Element)
                 if (_local(node.tag) in _BOUND_CONTROL and _local(node.getparent().tag) == "sdtPr")
                 or (node.tag == _w("rStyle") and node.get(_w("val")) == "PlaceholderText")]:
        node.getparent().remove(node)


def _picture_large(drawing: Any) -> bool:
    """w:drawing의 표시 크기(wp:extent)가 2.5cm × 2.5cm보다 큰지. 크기를 모르면 크다고 본다."""
    extent = drawing.find(f"*/{{{_WP}}}extent")
    if extent is None:
        return True
    try:
        return int(extent.get("cx")) > ICON_MAX_EMU or int(extent.get("cy")) > ICON_MAX_EMU
    except (TypeError, ValueError):
        return True


def _clean_docx_pattern(elements: list[Any], kind: str, removed: _Removed, stats: _DocxStats) -> None:
    """남길 패턴 블록을 비운다(글자·메모·변경 추적·하이퍼링크·각주 참조·옛 북마크·차트·SmartArt·OLE·도형 묶음·큰 그림)."""
    cover = kind == "cover"
    _remove_fallbacks(elements)
    for element in elements:
        _strip_revisions(element)
    _prune_fields(*elements)
    ours = {mark.get(_w("id")) for element in elements for mark in element.iter(_w("bookmarkStart"))
            if (mark.get(_w("name")) or "").startswith(BOOKMARK_PREFIX)}
    for element in elements:
        for paragraph in element.iter(_w("p")):
            removed.add(own_text(paragraph))
        for run in list(element.iter(_w("r"))):
            if run.find(_w("footnoteReference")) is not None or run.find(_w("endnoteReference")) is not None:
                _drop_run(run)  # 본문 각주·미주는 지우므로 참조도 지운다
        for mark in list(element.iter(_w("bookmarkStart"), _w("bookmarkEnd"))):
            if mark.get(_w("id")) not in ours and mark.getparent() is not None:
                mark.getparent().remove(mark)  # 옛 북마크(이름에 옛 글자)
        # 표 제목·설명, 내용 컨트롤 이름·태그에도 옛 글자가 있을 수 있다.
        # 내용 컨트롤 목록 항목(표시 글·값)과 마지막 값, 그림 하이퍼링크(지우면 외부 주소 관계도 정리 단계에서 빠짐).
        _remove_all(element, {"tblCaption", "tblDescription", "alias", "tag", "permStart", "permEnd",
                              "listItem", "hlinkClick", "hlinkHover", "hlinkMouseOver"})
        for control in element.iter(_w("dropDownList"), _w("comboBox")):
            control.attrib.pop(_w("lastValue"), None)
        _unbind_controls(element)
        _unwrap_smart_tags(element)
        for drawing in list(element.iter(_w("drawing"))):
            if not _attached(drawing, element):
                continue
            data = drawing.find(f".//{{{_A}}}graphicData")
            uri = data.get("uri") if data is not None else None
            if uri == _PICTURE_URI:
                if not _picture_large(drawing):
                    stats.kept_small += 1
                elif cover:
                    stats.kept_cover += 1  # 표지의 큰 그림은 남긴다(신산님 결정, 점검 탭에 보임)
                else:
                    _drop_run(drawing)
                    stats.removed_pictures += 1
            elif uri is None or uri in _DROP_GRAPHICS:
                _drop_run(drawing)
            elif not cover and _picture_large(drawing):
                # 글 상자 등 도형의 큰 그림 채우기(사진)는 뺀다.
                for fill in list(drawing.iter(f"{{{_A}}}blipFill")):
                    if _owner(fill, _w("drawing")) is drawing:
                        fill.getparent().remove(fill)
                        stats.removed_pictures += 1
        for node in list(element.iter(_w("object"), _w("pict"))):
            if not _attached(node, element):
                continue
            if node.tag == _w("object") or any(_local(child.tag) == "group" for child in node.iter()):
                _drop_run(node)  # OLE 개체, VML 도형 묶음
            elif any(_local(child.tag) == "imagedata" for child in node.iter()):
                # VML 그림도 DrawingML과 같은 2.5cm 규칙(크기를 모르면 큰 것으로 본다)
                if not _vml_large(node):
                    stats.kept_small += 1
                elif cover:
                    stats.kept_cover += 1
                else:
                    _drop_run(node)
                    stats.removed_pictures += 1
        for node in element.iter(_w("t")):
            node.text = ""
        for node in element.iter(f"{{{_V}}}textpath"):
            if node.get("string"):
                removed.add(node.get("string"))
                node.set("string", "")
        _neutral_picture_names(element)


_CSS_EMU = {"pt": 12700, "in": 914400, "cm": 360000, "mm": 36000, "px": 9525, "pc": 152400}
_CSS_LENGTH = re.compile(r"^\s*(width|height)\s*:\s*([0-9.]+)\s*(pt|in|cm|mm|px|pc)\s*$", re.IGNORECASE)


def _vml_large(pict: Any) -> bool:
    """VML 그림(v:imagedata를 가진 도형 style의 width·height)이 2.5cm × 2.5cm보다 큰지. 크기를 모르면 크다고 본다."""
    for image in pict.iter(f"{{{_V}}}imagedata"):
        shape = image.getparent()
        sizes: dict[str, float] = {}
        for item in (shape.get("style") or "").split(";"):
            match = _CSS_LENGTH.match(item)
            if match:
                try:
                    sizes[match.group(1).lower()] = float(match.group(2)) * _CSS_EMU[match.group(3).lower()]
                except ValueError:
                    continue
        if len(sizes) < 2 or sizes["width"] > ICON_MAX_EMU or sizes["height"] > ICON_MAX_EMU:
            return True
    return False


def _unwrap_smart_tags(root: Any) -> None:
    """스마트 태그(w:smartTag, 속성 w:smartTagPr에 옛 글자)는 속성을 지우고 감싼 것만 벗겨 내용을 남긴다."""
    for tag in list(root.iter(_w("smartTag"))):
        parent = tag.getparent()
        if parent is None:
            continue
        index = parent.index(tag)
        for child in list(tag):
            if child.tag == _w("smartTagPr"):
                continue
            parent.insert(index, child)
            index += 1
        parent.remove(tag)


def _start_new_page(paragraph: Any) -> None:
    """장 구분 패턴은 새 쪽에서 시작하도록 첫 문단에 쪽 앞 나누기를 둔다."""
    if paragraph.tag == _w("p") and hasattr(paragraph, "get_or_add_pPr"):
        paragraph.get_or_add_pPr().pageBreakBefore_val = True


def _docx_style_usage(body: Any, doc: Any) -> dict[str, int]:
    default_paragraph = None
    for style in doc.styles.element.iterchildren(f"{{{_W}}}style"):
        if style.get(f"{{{_W}}}type") == "paragraph" and style.get(f"{{{_W}}}default") in ("1", "true", "on"):
            default_paragraph = style.get(f"{{{_W}}}styleId")
    return style_usage(body, default_paragraph)


def _docx_styles(doc: Any, usage: dict[str, int]) -> list[dict]:
    """쓰인 스타일과 빠른 스타일(qFormat) 목록. 쓰인 것이 앞에 온다(크기 줄일 때 뒤부터 뺀다)."""
    used: list[dict] = []
    quick: list[dict] = []
    for style in doc.styles.element.iterchildren(f"{{{_W}}}style"):
        style_id = style.get(f"{{{_W}}}styleId")
        if not style_id or style.get(f"{{{_W}}}type") == "numbering":
            continue
        name_element = style.find(f"{{{_W}}}name")
        name = (name_element.get(f"{{{_W}}}val") if name_element is not None else None) or style_id
        count = usage.get(style_id, 0)
        entry = {"style_id": style_id, "name": name, "used": count}
        if count:
            used.append(entry)
        elif style.find(f"{{{_W}}}qFormat") is not None:
            quick.append(entry)
    used.sort(key=lambda entry: -entry["used"])
    return used + quick


def _strip_revisions(root: Any) -> None:
    """변경 내용 추적·메모 표시를 지운다: 지운 내용·서식 변경 기록은 통째로, 넣은 내용은 감싼 것만 벗긴다."""
    for element in list(root.iter()):
        name = _local(element.tag)
        parent = element.getparent()
        if parent is None or not element.tag.startswith(f"{{{_W}}}"):
            continue
        if name in _REVISION_DROP:
            parent.remove(element)
        elif name == "r" and element.find(f"{{{_W}}}commentReference") is not None:
            parent.remove(element)
    for element in list(root.iter()):
        if _local(element.tag) in _REVISION_UNWRAP and element.tag.startswith(f"{{{_W}}}"):
            parent = element.getparent()
            if parent is None:
                continue
            index = parent.index(element)
            for child in list(element):
                parent.insert(index, child)
                index += 1
            parent.remove(element)


def _field_kept(instruction: str) -> bool:
    words = instruction.split()
    return bool(words) and words[0].upper() in _KEPT_FIELDS


def _prune_fields(*roots: Any) -> None:
    """머리말·꼬리말(또는 패턴 블록 요소들)에서 PAGE·NUMPAGES·SECTIONPAGES 밖의 필드(명령·결과 런째)와 하이퍼링크를
    지운다. 요소 여럿을 넘기면 요소를 건너는 필드도 한 번에 다룬다."""
    simples = [simple for root in roots for simple in root.iter(f"{{{_W}}}fldSimple")]
    for simple in simples:
        if not _field_kept(simple.get(f"{{{_W}}}instr") or "") and simple.getparent() is not None:
            simple.getparent().remove(simple)
    stack: list[dict] = []
    doomed: list[Any] = []

    def close(field: dict) -> None:
        if not _field_kept("".join(field["instr"])):
            doomed.extend(field["runs"])

    for run in [run for root in roots for run in root.iter(f"{{{_W}}}r")]:
        for field in stack:
            field["runs"].append(run)
        for node in run:
            if node.tag == f"{{{_W}}}fldChar":
                kind = node.get(f"{{{_W}}}fldCharType")
                if kind == "begin":
                    stack.append({"runs": [run], "instr": [], "separated": False})
                elif kind == "separate" and stack:
                    stack[-1]["separated"] = True
                elif kind == "end" and stack:
                    close(stack.pop())
            elif node.tag == f"{{{_W}}}instrText" and stack and not stack[-1]["separated"]:
                stack[-1]["instr"].append(node.text or "")
    while stack:
        close(stack.pop())
    for run in doomed:
        if run.getparent() is not None:
            run.getparent().remove(run)
    # 양식 필드 기본 글자, 머리말 하이퍼링크(외부 주소 관계)는 감싼 것만 벗긴다.
    for root in roots:
        _remove_all(root, {"ffData"})
    for link in [link for root in roots for link in root.iter(f"{{{_W}}}hyperlink")]:
        parent = link.getparent()
        if parent is None:
            continue
        index = parent.index(link)
        for child in list(link):
            parent.insert(index, child)
            index += 1
        parent.remove(link)


def _clean_story(root: Any, removed: _Removed) -> int:
    """머리말·꼬리말: 그림·필드 런은 남기고(그 안의 w:t만 지움) 글자 런은 지운다. 남은 그림 수를 돌려준다."""
    texts: dict[Any, list[str]] = {}
    order: list[Any] = []
    field_depth = 0
    for run in list(root.iter(f"{{{_W}}}r")):
        paragraph = run.getparent()
        in_simple_field = False
        while paragraph is not None and paragraph.tag != f"{{{_W}}}p":
            in_simple_field = in_simple_field or paragraph.tag == f"{{{_W}}}fldSimple"
            paragraph = paragraph.getparent()
        for mark in run.iterchildren(f"{{{_W}}}fldChar"):
            kind = mark.get(f"{{{_W}}}fldCharType")
            field_depth += 1 if kind == "begin" else -1 if kind == "end" and field_depth else 0
        keep = any(node.tag in _KEEP_RUN_CHILDREN or _local(node.tag) == "AlternateContent"
                   for node in run)
        words = [node for node in run if node.tag in (f"{{{_W}}}t", f"{{{_W}}}delText")]
        if not words:
            continue
        if field_depth or in_simple_field:
            # 필드 결과(쪽 번호 등 계산 값)는 다시 계산되므로 글자만 지우고 옛 글자 목록에는 넣지 않는다.
            for node in words:
                run.remove(node)
            continue
        if paragraph is not None and paragraph not in texts:
            texts[paragraph] = []
            order.append(paragraph)
        if paragraph is not None:
            texts[paragraph].append("".join(node.text or "" for node in words))
        if keep:
            for node in words:
                run.remove(node)
        elif run.getparent() is not None:
            run.getparent().remove(run)
    for paragraph in order:
        removed.add("".join(texts[paragraph]))
    # VML 워드아트(워터마크) 글자와 그림 대체 글.
    for element in root.iter(f"{{{_V}}}textpath"):
        if element.get("string"):
            removed.add(element.get("string"))
            element.set("string", "")
    return sum(1 for _ in root.iter(f"{{{_W}}}drawing")) + sum(1 for _ in root.iter(f"{{{_W}}}pict"))
