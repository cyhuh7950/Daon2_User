"""틀의 표지·장 구분 디자인(실서버 제안서 보완).

학습 PPTX의 표지(첫 장)·장 구분 장은 반복 묶음이 없어 패턴(`pptx_patterns`)이 아니지만 덱 디자인의 얼굴이다. 이 장들을
"틀 장"으로 비워 남기고(슬라이드 이름 `daon:pattern:cover`·`daon:pattern:section`, 패턴 유형 목록에는 넣지 않는다)
표지·장 구분 슬라이드를 그 디자인에 채운다.

칸은 글자 대신 모양으로 찾는다(비운 뒤에도 같게 찾도록):
- 제목: 넓은(슬라이드 폭 `_WIDE` 이상) 글 상자 중 글자 크기가 가장 큰 것.
- 번호(장 구분만, 꼭 있어야 함): 좁은(`_NARROW` 미만) 글 상자 중 제목보다 글자가 크거나 같은 가장 큰 것.
- 부제: 제목 아래에서 가장 가까운 넓은 글 상자(제목보다 작은 글자).
장 구분 장은 번호 칸이 있고 표가 없으며 글 상자가 `_MAX_LEAVES`개 이하인, 패턴이 아닌 둘째 장 이후 첫 장이다.
표지는 첫 장이 패턴이 아니고 같은 조건(번호 칸은 필요 없음)일 때다.

채우기: 제목·부제·번호 칸에 넣고, 나머지 글 상자(로고·날짜·그림 자리 안내)는 지운다. 지운 글 상자만 담던(남긴 칸이 안에
없는) 작은 도형(슬라이드 넓이 `_HOLDER_AREA` 미만, 그림 자리 테두리)도 지운다. 제목이 상자에 안 들어가면 글자를
`_MIN_SCALE`까지 줄이고, 그래도 안 들어가면 아래 칸(부제, 없으면 슬라이드 90%) 위까지 상자를 늘린다. 그래도 못 넣으면 False
(렌더러가 복제본을 지우고 내장 틀로 그린다).
"""
from __future__ import annotations

import re
from typing import Any

from .pptx_geometry import resolve_frame, theme_fonts
from .pptx_patterns import PATTERN_NAME_PREFIX, _absolute, _leaves, _local, _Leaf, _ph_type
from .text_fit import measure_height

FRAME_TYPES = ("cover", "section")
_CHAPTER = re.compile(r"^\s*(?:제?\s*\d+\s*장|[IVXⅠ-Ⅹ]+\s*[.)]|\d+\s*[.)])\s*")
_WIDE = 0.40
_NARROW = 0.20
_MAX_LEAVES = 12
_HOLDER_AREA = 0.30
_MIN_SCALE = 0.7
_BOTTOM = 0.90
_P = "http://schemas.openxmlformats.org/presentationml/2006/main"
_A = "http://schemas.openxmlformats.org/drawingml/2006/main"


def frame_type_of(slide: Any) -> str | None:
    common = slide._element.find(f"{{{_P}}}cSld")
    name = common.get("name") if common is not None else None
    if not name or not name.startswith(PATTERN_NAME_PREFIX):
        return None
    kind = name[len(PATTERN_NAME_PREFIX):]
    return kind if kind in FRAME_TYPES else None


def _size(slide: Any) -> tuple[int, int]:
    prs = slide.part.package.presentation_part.presentation
    return int(prs.slide_width or 0), int(prs.slide_height or 0)


def _slots(slide: Any, kind: str) -> dict[str, _Leaf] | None:
    width, _ = _size(slide)
    if not width:
        return None
    leaves = [leaf for leaf in _leaves(slide) if leaf.has_runs]
    wide = [leaf for leaf in leaves if leaf.frame.w >= width * _WIDE]
    if not wide:
        return None
    title = max(wide, key=lambda leaf: (leaf.font_pt, -leaf.frame.y))
    slots = {"title": title}
    numbers = [leaf for leaf in leaves if leaf.frame.w < width * _NARROW and leaf.font_pt >= title.font_pt]
    if numbers:
        slots["number"] = max(numbers, key=lambda leaf: leaf.font_pt)
    elif kind == "section":
        return None
    below = [leaf for leaf in wide if leaf is not title and leaf.frame.y >= title.frame.y + title.frame.h * 0.5
             and leaf.font_pt < title.font_pt]
    if below:
        slots["subtitle"] = min(below, key=lambda leaf: leaf.frame.y)
    return slots


def frame_kind(slide: Any, index: int) -> str | None:
    """원본(또는 비운) 슬라이드가 틀 장이면 그 유형. 패턴으로 분류된 슬라이드는 부르지 않는다."""
    if any(getattr(shape, "has_table", False) and shape.has_table for shape in slide.shapes):
        return None
    leaves = _leaves(slide)
    if len(leaves) > _MAX_LEAVES:
        return None
    if any(_ph_type(leaf.shape._element) == "body" for leaf in leaves):
        return None  # 제목+본문 자리표시자 장(일반 내용 장)은 표지·장 구분 디자인이 아니다
    if index == 0 and _slots(slide, "cover") is not None:
        return "cover"
    if index > 0 and _slots(slide, "section") is not None:
        return "section"
    return None


def _put(leaf: _Leaf, text: str) -> None:
    from .pptx_fill import _put_paragraphs

    body = leaf.shape._element.find(f"{{{_P}}}txBody")
    _put_paragraphs(body, [text])


def _set_size(leaf: _Leaf, pt: float) -> None:
    for props in leaf.shape._element.iter(f"{{{_A}}}rPr"):
        props.set("sz", str(int(round(pt * 100))))


def _fit_title(slide: Any, slots: dict[str, _Leaf], text: str) -> bool:
    """제목을 상자에 맞춘다(글자 줄이기 → 상자 늘리기). 못 맞추면 False."""
    title = slots["title"]
    frame = resolve_frame(title.shape)
    if frame is None:
        return False
    fonts = theme_fonts(slide.part.package.presentation_part.presentation)
    inner = max(frame.w - frame.inset_l - frame.inset_r, 1)

    def need(pt: float) -> int:
        return measure_height(text, font_name=fonts.major_latin or "Malgun Gothic", size_pt=pt, width_emu=inner,
                              ea_font_name=fonts.major_ea or None) + frame.inset_t + frame.inset_b
    base = title.font_pt
    pt = base
    while pt > base * _MIN_SCALE and need(pt) > frame.h:
        pt -= 1
    if pt != base:
        _set_size(title, pt)
    height = need(pt)
    if height <= frame.h:
        return True
    _, slide_h = _size(slide)
    below = slots.get("subtitle")
    limit = below.frame.y if below is not None else int(slide_h * _BOTTOM)
    if title.frame.y + height > limit:
        return False
    title.shape.height = height
    return True


def fill_frame(slide: Any, spec: dict, number: str) -> bool:
    kind = frame_type_of(slide)
    slots = _slots(slide, kind) if kind else None
    if slots is None:
        return False
    headline = str(spec.get("headline") or "").strip()
    items = [item for item in spec.get("items") or [] if isinstance(item, dict)]
    subtitle = str(items[0].get("text") or items[0].get("title") or "").strip() if items else ""
    if kind == "section" and "number" in slots:
        headline = _CHAPTER.sub("", headline, count=1) or headline  # 번호 칸과 겹치는 "1장"·"제1장"·"Ⅰ." 머리
    if not headline:
        return False
    _put(slots["title"], headline)
    if not _fit_title(slide, slots, headline):
        return False
    if "number" in slots:
        if kind == "section":
            _put(slots["number"], number)
        else:
            del slots["number"]
    if "subtitle" in slots:
        if subtitle:
            _put(slots["subtitle"], subtitle)
        else:
            del slots["subtitle"]
    _drop_unused(slide, slots)
    common = slide._element.find(f"{{{_P}}}cSld")
    if common is not None and common.get("name"):
        del common.attrib["name"]
    return True


def _drop_unused(slide: Any, slots: dict[str, _Leaf]) -> None:
    kept = [leaf for leaf in slots.values()]
    kept_ids = {id(leaf.shape._element) for leaf in kept}
    dropped = [leaf for leaf in _leaves(slide) if leaf.has_runs and id(leaf.shape._element) not in kept_ids]
    centers = [(leaf.cx, leaf.cy) for leaf in kept]
    gone = [(leaf.cx, leaf.cy) for leaf in dropped]
    for leaf in dropped:
        element = leaf.shape._element
        if element.getparent() is not None:
            element.getparent().remove(element)
    width, height = _size(slide)
    for shape in list(slide.shapes):
        element = shape._element
        if _local(element.tag) not in ("sp", "grpSp") or id(element) in kept_ids:
            continue
        frame = resolve_frame(shape) if _local(element.tag) == "sp" else None
        if frame is None:
            continue
        box = _absolute(frame, [])
        if box.w * box.h >= width * height * _HOLDER_AREA:
            continue

        def inside(point: tuple[float, float]) -> bool:
            return box.x <= point[0] <= box.x + box.w and box.y <= point[1] <= box.y + box.h
        if any(inside(point) for point in gone) and not any(inside(point) for point in centers):
            element.getparent().remove(element)
