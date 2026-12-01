"""PPTX 자동 점검(WO-N11 ③ 작업 6, 설계 §5.3-E): 내보내기 전에 모델 없이 슬라이드마다 문제를 찾는다.

옮김: OfficeCLI v1.0.163 src/officecli/Handlers/Pptx/PowerPointHandler.View.cs `ViewAsIssues`(슬라이드 밖·가림·저대비),
src/officecli/Handlers/Pptx/PowerPointHandler.ShapeProperties.cs `CheckTextOverflow`(넘침) (Apache-2.0),
바꾼 점: 상속 위치를 먼저 풂(xfrm 없는 자리표시자는 레이아웃·마스터 위치, 글자 크기·색·글꼴도 상속 계층에서).
넘침은 글자 폭을 글꼴 메트릭으로 재는 text_fit을 쓰고(원본은 글자당 추정 폭) 문단마다 자기 크기로 센다. 저대비는 scheme 색과
상속된 글자 색까지 풀고(원본은 srgb만), 채움이 없으면 아래에 깔린 도형·슬라이드 배경을 채움으로 본다. 판정은 원본의 지각 밝기 문턱 대신 렌더러(`text_color_on`)와
같은 WCAG 대비다(큰 글자 18pt 이상·굵은 14pt 이상 3:1, 그 밖 4.5:1). 같은 줄 반복 요소 간격·정렬, 자리표시자 토큰, 옛 글자, 슬라이드 순서는 우리가 더한 점검이다.
원본 NOTICE·LICENSE는 third_party/officecli/에 있다.

코드: overflow, off_slide, occluded, low_contrast, uneven_gap, misaligned, placeholder_token, old_text, order.
"""
from __future__ import annotations

import io
import re
from dataclasses import dataclass, replace
from typing import Any

from lxml import etree
from pptx import Presentation

from .pptx_geometry import (Frame, body_pr_chain, resolve_font_name, resolve_font_pt, resolve_frame, text_property_layers,
                            theme_colors, theme_fonts)
from .pptx_layouts import contrast
from .text_fit import _OVERFLOW_TOLERANCE, measure_height

CODES = ('overflow', 'off_slide', 'occluded', 'low_contrast', 'uneven_gap', 'misaligned', 'placeholder_token',
         'old_text', 'order')

_A = 'http://schemas.openxmlformats.org/drawingml/2006/main'
_P = 'http://schemas.openxmlformats.org/presentationml/2006/main'
_NS = {'a': _A, 'p': _P}
_CM = 360000.0
_EMU_PT = 12700

_OFF_TOLERANCE = 180000  # 0.5cm
_OCCLUDE_RATIO = 0.20
_LARGE_RATIO = 3.0  # WCAG AA 큰 글자
_NORMAL_RATIO = 4.5  # WCAG AA 그 밖 글자
_OPAQUE_ALPHA = 0.80  # 채움 불투명도가 이보다 낮으면 비치는 채움으로 본다
_GAP_TOLERANCE = 36000  # 0.1cm
_SAME_LINE = 180000  # 위쪽(왼쪽)이 이 안이면 같은 줄로 본다
_SIZE_TOLERANCE = 0.10
_MIN_REPEAT = 3
_MIN_OLD_TEXT = 4
_CLR_MAP = {'bg1': 'lt1', 'tx1': 'dk1', 'bg2': 'lt2', 'tx2': 'dk2'}

# OfficeCLI PresetTextRectFactors: 도형 안쪽 글 영역(경계 상자 대비 폭·높이 비율).
_PRESET_TEXT_RECT = {'diamond': (0.50, 0.50), 'ellipse': (0.7071, 0.7071), 'triangle': (0.50, 0.50),
                     'rtTriangle': (0.50, 0.3333), 'pentagon': (0.60, 0.6667), 'hexagon': (0.7071, 0.7071),
                     'octagon': (0.7071, 0.7071), 'cloud': (0.60, 0.55), 'teardrop': (0.7071, 0.7071)}
_ARROW_TEXT_RECT = frozenset(('chevron', 'homePlate'))  # 글 영역 폭이 모양 비율에 따라 달라 따로 계산(_arrow_text_width)

_TOKEN = re.compile(r'\{\{|xxxx|lorem|\(\s*\)|\[\s*\]|\[(?:작성|확인) 필요\]', re.IGNORECASE)  # 미결 표시도


def _x(el, path):
    return etree._Element.xpath(el, path, namespaces=_NS)


def _local(el) -> str:
    return etree.QName(el.tag).localname


def _large_text(shape, para_index: int, run) -> bool:
    """WCAG 큰 글자: 18pt 이상, 또는 굵은 14pt 이상. 크기·굵기는 런 → 물려받은 계층 순."""
    rpr = run.find(f'{{{_A}}}rPr')
    sz = rpr.get('sz') if rpr is not None else None
    pt = int(sz) / 100.0 if sz and sz.isdigit() else resolve_font_pt(shape, para_index)
    bold = rpr.get('b') if rpr is not None else None
    if bold is None:
        bold = next((layer.get('b') for layer in text_property_layers(shape, para_index) if layer.get('b') is not None), '0')
    return pt >= 18 or (bold in ('1', 'true') and pt >= 14)


def _cm(emu: float) -> str:
    return f'{emu / _CM:.1f}cm'


# ---------------------------------------------------------------- 도형 목록(그룹 풀기)

@dataclass
class _Item:
    shape: Any
    kind: str  # sp | pic | graphicFrame | cxnSp | grpSp
    frame: Frame | None  # 슬라이드 좌표계 위치·크기(EMU)와 안쪽 여백

    @property
    def el(self):
        return self.shape._element

    @property
    def name(self) -> str:
        return self.shape.name or self.kind

    @property
    def box(self) -> tuple[int, int, int, int] | None:
        f = self.frame
        return (f.x, f.y, f.w, f.h) if f is not None else None


def _group_map(group, outer: tuple[float, float, float, float]):
    """그룹 안 좌표 → 슬라이드 좌표 변환 (ax, bx, ay, by): X = ax*x + bx."""
    xfrm = _x(group._element, './p:grpSpPr/a:xfrm')
    if not xfrm:
        return outer
    xfrm = xfrm[0]
    try:
        off, ext = xfrm.find('{%s}off' % _A), xfrm.find('{%s}ext' % _A)
        ch_off, ch_ext = xfrm.find('{%s}chOff' % _A), xfrm.find('{%s}chExt' % _A)
        gx, gy, gw, gh = int(off.get('x')), int(off.get('y')), int(ext.get('cx')), int(ext.get('cy'))
        cx0, cy0 = (int(ch_off.get('x')), int(ch_off.get('y'))) if ch_off is not None else (gx, gy)
        cw, ch = (int(ch_ext.get('cx')), int(ch_ext.get('cy'))) if ch_ext is not None else (gw, gh)
    except (AttributeError, TypeError, ValueError):
        return outer
    sx = gw / cw if cw else 1.0
    sy = gh / ch if ch else 1.0
    ax, bx, ay, by = outer
    return ax * sx, ax * (gx - cx0 * sx) + bx, ay * sy, ay * (gy - cy0 * sy) + by


def _items(shapes, mapping=(1.0, 0.0, 1.0, 0.0)) -> list[_Item]:
    out: list[_Item] = []
    ax, bx, ay, by = mapping
    for shape in shapes:
        kind = _local(shape._element)
        frame = resolve_frame(shape)
        if frame is not None and mapping != (1.0, 0.0, 1.0, 0.0):
            frame = replace(frame, x=round(ax * frame.x + bx), y=round(ay * frame.y + by),
                            w=round(ax * frame.w), h=round(ay * frame.h))
        out.append(_Item(shape, kind, frame))
        if kind == 'grpSp':
            out.extend(_items(shape.shapes, _group_map(shape, mapping)))
    return out


# ---------------------------------------------------------------- 색

def _color(el, theme: dict[str, str], clr_map: dict[str, str]) -> tuple[str | None, bool]:
    """색 요소 → (RRGGBB 또는 None, 반투명 여부). 밝기를 바꾸는 변환(lumMod 등)이 있으면 색은 None."""
    translucent = False
    modified = False
    for child in el:
        name = _local(child)
        if name == 'alpha':
            try:
                translucent = translucent or int(child.get('val', '100000')) < _OPAQUE_ALPHA * 100000
            except ValueError:
                pass
        else:
            modified = True
    name = _local(el)
    if name == 'srgbClr':
        value = el.get('val')
    elif name == 'sysClr':
        value = el.get('lastClr')
    elif name == 'schemeClr':
        key = el.get('val') or ''
        value = theme.get(clr_map.get(key, key))
    else:
        value = None
    if modified or not value or not re.fullmatch(r'[0-9A-Fa-f]{6}', value):
        return None, translucent
    return value.upper(), translucent


def _color_child(parent):
    for child in parent:
        if _local(child) in ('srgbClr', 'schemeClr', 'sysClr', 'prstClr'):
            return child
    return None


@dataclass(frozen=True)
class _Fill:
    opaque: bool
    hex: str | None = None


_NO_FILL = _Fill(False)


def _fill_of(item: _Item, theme: dict[str, str], clr_map: dict[str, str]) -> _Fill:
    """도형 자신의 채움. 없음·반투명은 불투명 아님. 그라데이션·그림·무늬는 불투명(색 모름)."""
    if item.kind == 'pic':
        return _Fill(True)  # 그림은 불투명으로 본다(투명 PNG는 알 수 없다)
    if item.kind != 'sp':
        return _NO_FILL
    sp_pr = _x(item.el, './p:spPr')
    if sp_pr:
        for child in sp_pr[0]:
            name = _local(child)
            if name == 'noFill':
                return _NO_FILL
            if name == 'solidFill':
                color = _color_child(child)
                if color is None:
                    return _Fill(True)
                value, translucent = _color(color, theme, clr_map)
                return _NO_FILL if translucent else _Fill(True, value)
            if name in ('gradFill', 'blipFill', 'pattFill'):
                return _Fill(True)
    ref = _x(item.el, './p:style/a:fillRef')
    if ref and ref[0].get('idx', '0') != '0':
        color = _color_child(ref[0])
        value, translucent = _color(color, theme, clr_map) if color is not None else (None, False)
        return _NO_FILL if translucent else _Fill(True, value)
    return _NO_FILL


def _background(slide, theme: dict[str, str], clr_map: dict[str, str]) -> str | None:
    """슬라이드 → 레이아웃 → 마스터 순으로 처음 만나는 배경의 단색. 색을 모르면 None, 배경 정의가 없으면 흰색."""
    master = slide.slide_layout.slide_master
    for owner in (slide, slide.slide_layout, master):
        bg = _x(owner._element, './p:cSld/p:bg')
        if not bg:
            continue
        fills = _x(bg[0], './p:bgPr/a:solidFill')
        if fills:
            color = _color_child(fills[0])
            return _color(color, theme, clr_map)[0] if color is not None else None
        ref = _x(bg[0], './p:bgRef')
        if ref:
            color = _color_child(ref[0])
            return _color(color, theme, clr_map)[0] if color is not None else None
        return None
    return theme.get('lt1', 'FFFFFF')


def _backdrop(index: int, items: list[_Item], fills: list[_Fill], slide_bg: str | None) -> str | None:
    """index번 글 상자 뒤 색. 자기 채움 → 아래에 깔려 중심을 덮는 도형의 채움 → 배경. 모르면 None."""
    own = fills[index]
    if own.opaque:
        return own.hex
    box = items[index].box
    if box is None:
        return None
    cx, cy = box[0] + box[2] / 2, box[1] + box[3] / 2
    for j in range(index - 1, -1, -1):
        other = items[j]
        if other.kind not in ('sp', 'pic') or not fills[j].opaque or other.box is None:
            continue
        x, y, w, h = other.box
        if x <= cx <= x + w and y <= cy <= y + h:
            return fills[j].hex
    return slide_bg


def _run_color(shape, para_index: int, run, theme, clr_map) -> str | None:
    """런 글자 색: 런 → 상속 계층 → 도형 스타일 글꼴 참조 → 테마 tx1(dk1). 색을 못 풀면 None."""
    own_el = shape._element
    inherited = text_property_layers(shape, para_index)
    own = [e for e in inherited if own_el in e.iterancestors()]  # 문단 defRPr·도형 lstStyle
    outer = [e for e in inherited if own_el not in e.iterancestors()]  # 레이아웃·마스터·txStyles·defaultTextStyle
    rpr = run.find('{%s}rPr' % _A)
    is_placeholder = bool(_x(own_el, './p:nvSpPr/p:nvPr/p:ph'))
    ref = [] if is_placeholder else _x(own_el, './p:style/a:fontRef')

    def resolve(layer):
        fill = layer.find('{%s}solidFill' % _A)
        if fill is not None:
            color = _color_child(fill)
            value, translucent = _color(color, theme, clr_map) if color is not None else (None, False)
            return True, (None if translucent else value)
        if layer.find('{%s}noFill' % _A) is not None:
            return True, None
        return False, None

    # 런 → 문단·도형 lstStyle → (자리표시자가 아니면) 도형 스타일 fontRef → 레이아웃·마스터·기본 글자 스타일 → 테마 dk1
    for layer in ([rpr] if rpr is not None else []) + own:
        done, value = resolve(layer)
        if done:
            return value
    if ref:
        color = _color_child(ref[0])
        if color is not None:
            return _color(color, theme, clr_map)[0]
    for layer in outer:
        done, value = resolve(layer)
        if done:
            return value
    return theme.get('dk1')


# ---------------------------------------------------------------- 글

def _para_text(para) -> str:
    out = []
    for child in para:
        name = _local(child)
        if name == 'r' or name == 'fld':
            out.append(''.join(_x(child, './a:t/text()')))
        elif name == 'br':
            out.append('\n')
    return ''.join(out)


def _shape_text(item: _Item) -> str:
    return '\n'.join(_para_text(p) for p in _x(item.el, './p:txBody/a:p')) if item.kind == 'sp' else ''


def _all_paragraphs(item: _Item) -> list[str]:
    """표 칸을 포함해 이 도형의 문단 글자(그룹은 자식이 따로 목록에 있으므로 제외)."""
    if item.kind in ('grpSp', 'pic', 'cxnSp'):
        return []
    return [''.join(_x(p, './/a:t/text()')) for p in _x(item.el, './/a:p')]


def _paragraph_spacing(para) -> tuple[float, float, float | None]:
    """(줄 간격 배수, 앞뒤 간격 합 pt, 고정 줄 높이 pt)"""
    ppr = para.find('{%s}pPr' % _A)
    mult, fixed, space = 1.0, None, 0.0
    if ppr is None:
        return mult, space, fixed
    pct = _x(ppr, './a:lnSpc/a:spcPct/@val')
    pts = _x(ppr, './a:lnSpc/a:spcPts/@val')
    if pct and str(pct[0]).isdigit():
        mult = int(pct[0]) / 100000.0
    if pts and str(pts[0]).isdigit():
        fixed = int(pts[0]) / 100.0
    for tag in ('spcBef', 'spcAft'):
        v = _x(ppr, './a:%s/a:spcPts/@val' % tag)
        if v and str(v[0]).isdigit():
            space += int(v[0]) / 100.0
    return mult, space, fixed


def _text_area(item: _Item) -> Frame | None:
    """글이 들어가는 영역. 안쪽 글 영역이 좁은 도형 모양은 비율로 줄인다."""
    f = item.frame
    if f is None:
        return None
    prst = _x(item.el, './p:spPr/a:prstGeom/@prst')
    factor = _PRESET_TEXT_RECT.get(str(prst[0])) if prst else None
    if factor:
        f = replace(f, w=round(f.w * factor[0]), h=round(f.h * factor[1]))
    elif prst and str(prst[0]) in _ARROW_TEXT_RECT:
        f = replace(f, w=_arrow_text_width(item.el, str(prst[0]), f.w, f.h))
    return f


def _arrow_text_width(el, prst: str, w: int, h: int) -> int:
    """갈매기형·오각 화살표의 글 영역 폭(OOXML 모양 정의). x1 = 짧은 변 × adj / 100000(adj 기본 50000, 폭/짧은 변 한도).
    chevron: il = x1, ir = 폭 − x1(뾰족한 양 끝을 뺀다). homePlate: ir = (폭 − x1 + 폭) / 2."""
    ss = min(w, h)
    adj = 50000
    value = _x(el, './p:spPr/a:prstGeom/a:avLst/a:gd[@name="adj"]/@fmla')
    if value and str(value[0]).startswith('val '):
        try:
            adj = int(str(value[0])[4:])
        except ValueError:
            pass
    x1 = ss * max(0, min(adj, 100000 * w // max(ss, 1))) / 100000
    if prst == 'chevron':
        return max(round(w - 2 * x1), 0) if w > 2 * x1 else w
    return round(w - x1 / 2)


def _check_overflow(item: _Item, prs, fonts) -> str | None:
    el = item.el
    if item.kind != 'sp' or not _shape_text(item).strip():
        return None
    chain = body_pr_chain(item.shape)
    font_scale, line_reduction = 1.0, 0.0
    for bp in chain:  # 맞춤은 처음 정한 곳(도형 → 레이아웃 → 마스터)을 따른다
        fit = [c for c in bp if _local(c) in ('normAutofit', 'spAutoFit', 'noAutofit')]
        if fit:
            if _local(fit[0]) == 'spAutoFit':
                return None  # 상자가 글에 맞춰 자란다
            if _local(fit[0]) == 'normAutofit':  # 저장된 줄임 비율(fontScale·lnSpcReduction)만 반영, 없으면 줄이지 않은 것으로 본다
                try:
                    font_scale = int(fit[0].get('fontScale', '100000')) / 100000.0
                    line_reduction = int(fit[0].get('lnSpcReduction', '0')) / 100000.0
                except ValueError:
                    pass
            break
    wrap = next((bp.get('wrap') for bp in chain if bp.get('wrap')), 'square')
    vert = next((bp.get('vert') for bp in chain if bp.get('vert')), 'horz')
    if wrap == 'none' or vert != 'horz':
        return None  # 줄바꿈이 없거나 세로쓰기: 폭 기준으로 잴 수 없다
    area = _text_area(item)
    if area is None:
        return None
    usable_w = area.w - area.inset_l - area.inset_r
    usable_h = area.h - area.inset_t - area.inset_b
    if usable_w <= 0 or usable_h <= 0:
        return f"글 상자 '{item.name}'이 안쪽 여백보다 작아 글이 들어가지 않습니다"
    ph = _x(el, './p:nvSpPr/p:nvPr/p:ph')
    is_title = bool(ph) and ph[0].get('type') in ('title', 'ctrTitle')
    ea = (fonts.major_ea if is_title else fonts.minor_ea) or None
    font = resolve_font_name(item.shape, fonts)
    need_pt = 0.0
    for index, para in enumerate(_x(el, './p:txBody/a:p')):
        size = resolve_font_pt(item.shape, index) * font_scale
        mult, space, fixed = _paragraph_spacing(para)
        mult = max(mult - line_reduction, 0.1)
        height = measure_height(_para_text(para), font_name=font, size_pt=size, width_emu=usable_w,
                                ea_font_name=ea) / _EMU_PT
        if fixed is not None:
            lines = max(round(height / (size * 1.2)), 1)
            height = lines * fixed
        need_pt += height * mult + space
    available_pt = usable_h / _EMU_PT
    if need_pt > available_pt * _OVERFLOW_TOLERANCE:
        percent = round((need_pt / available_pt - 1) * 100)
        return f"글 상자 '{item.name}'의 글이 상자보다 {percent}% 깁니다"
    return None


# ---------------------------------------------------------------- 슬라이드 점검

def _check_slide(slide, prs, theme, clr_map, fonts, size) -> list[dict]:
    slide_w, slide_h = size
    items = _items(slide.shapes)
    fills = [_fill_of(i, theme, clr_map) for i in items]
    issues: list[tuple[str, str]] = []

    # 넘침
    for item in items:
        detail = _check_overflow(item, prs, fonts)
        if detail:
            issues.append(('overflow', detail))

    # 슬라이드 밖: 글이 든 도형, 밖으로 나간 글 상자를 담은 글 없는 도형, 아예 슬라이드 밖에 있는 요소
    off_text: list[tuple[int, int, int, int]] = []
    for item in items:
        if item.kind == 'sp' and item.box is not None and _shape_text(item).strip():
            x, y, w, h = item.box
            if max(-x, x + w - slide_w, -y, y + h - slide_h) > _OFF_TOLERANCE:
                off_text.append(item.box)
    for item in items:
        if item.box is None:
            continue
        x, y, w, h = item.box
        edges = {'왼쪽': -x, '오른쪽': x + w - slide_w, '위쪽': -y, '아래쪽': y + h - slide_h}
        edge, worst = max(edges.items(), key=lambda kv: kv[1])
        if item.kind == 'sp':
            if worst <= _OFF_TOLERANCE:
                continue
            if _shape_text(item).strip():
                issues.append(('off_slide', f"글 상자 '{item.name}'이 슬라이드 {edge} 가장자리를 {_cm(worst)} 넘습니다"))
            elif not (w >= slide_w - _OFF_TOLERANCE or h >= slide_h - _OFF_TOLERANCE) and any(
                    bx < x + w and bx + bw > x and by < y + h and by + bh > y for bx, by, bw, bh in off_text):
                issues.append(('off_slide', f"도형 '{item.name}'이 슬라이드 {edge} 가장자리를 {_cm(worst)} 넘어 "
                                            f'안의 글을 자릅니다'))
        elif item.kind in ('pic', 'graphicFrame') and worst > _OFF_TOLERANCE and w > 0 and h > 0:
            full_bleed = item.kind == 'pic' and w >= slide_w - _OFF_TOLERANCE and h >= slide_h - _OFF_TOLERANCE
            kind_name = '그림' if item.kind == 'pic' else '표·차트'
            if not full_bleed:  # 슬라이드 크기만 한 배경 그림은 제외
                issues.append(('off_slide', f"{kind_name} '{item.name}'이 슬라이드 {edge} 가장자리를 {_cm(worst)} 넘습니다"))
        elif w > 0 and h > 0 and (x >= slide_w or y >= slide_h or x + w <= 0 or y + h <= 0):
            issues.append(('off_slide', f"'{item.name}'이 슬라이드 밖에 있어 보이지 않습니다"))

    # 가림: 뒤에 그린 불투명 도형이 글 상자를 20% 이상 덮음
    for i, item in enumerate(items):
        if item.kind != 'sp' or item.box is None or not _shape_text(item).strip():
            continue
        x, y, w, h = item.box
        if w * h <= 0:
            continue
        for j in range(i + 1, len(items)):
            other = items[j]
            if other.kind not in ('sp', 'pic') or other.box is None or not fills[j].opaque:
                continue
            ox, oy, ow, oh = other.box
            iw = min(x + w, ox + ow) - max(x, ox)
            ih = min(y + h, oy + oh) - max(y, oy)
            if iw > 0 and ih > 0 and iw * ih >= _OCCLUDE_RATIO * w * h:
                issues.append(('occluded', f"글 상자 '{item.name}'의 글이 도형 '{other.name}'에 가려집니다"))
                break

    # 저대비: 글자와 바탕의 WCAG 대비가 기준 미만(큰 글자 3:1, 그 밖 4.5:1). 렌더러의 글자 색 고르기(text_color_on)와 같은 대비.
    slide_bg = _background(slide, theme, clr_map)
    for i, item in enumerate(items):
        if item.kind != 'sp' or not _shape_text(item).strip():
            continue
        back = _backdrop(i, items, fills, slide_bg)
        if back is None:
            continue
        found = False
        for p_index, para in enumerate(_x(item.el, './p:txBody/a:p')):
            for run in _x(para, './a:r'):
                if not ''.join(_x(run, './a:t/text()')).strip():
                    continue
                text_hex = _run_color(item.shape, p_index, run, theme, clr_map)
                if not text_hex:
                    continue
                need = _LARGE_RATIO if _large_text(item.shape, p_index, run) else _NORMAL_RATIO
                ratio = contrast(text_hex, back)
                if ratio < need:
                    issues.append(('low_contrast', f"글 상자 '{item.name}'의 글자(#{text_hex})와 바탕(#{back})의 대비가 "
                                                   f'{ratio:.1f}:1로 기준 {need:g}:1보다 낮아 잘 보이지 않습니다'))
                    found = True
                    break
            if found:
                break

    issues.extend(_repeat_issues(items, size))

    # 자리표시자 문구
    seen: set[tuple[str, str]] = set()
    for item in items:
        for text in _all_paragraphs(item):
            for match in _TOKEN.finditer(text):
                key = (item.name, match.group(0).lower())
                if key not in seen:
                    seen.add(key)
                    issues.append(('placeholder_token', f"'{item.name}'에 자리표시자 문구 '{match.group(0)}'가 남아 있습니다"))
    return [{'code': c, 'detail': d} for c, d in issues]


def _repeat_issues(items: list[_Item], size) -> list[tuple[str, str]]:
    """같은 줄(가로·세로)에 반복된 같은 크기 요소의 간격·정렬. 크기가 ±10% 같은 도형 3개 이상이 위쪽(왼쪽)을 거의 공유하면 한 줄."""
    slide_w, slide_h = size
    cand = [i for i in items if i.kind in ('sp', 'pic', 'graphicFrame') and i.box is not None
            and i.box[2] >= _OFF_TOLERANCE and i.box[3] >= _OFF_TOLERANCE
            and i.box[2] * i.box[3] < 0.5 * slide_w * slide_h]
    out: list[tuple[str, str]] = []
    taken: set[int] = set()
    for a_index, seed in enumerate(cand):
        if a_index in taken:
            continue
        sw, sh = seed.box[2], seed.box[3]
        cluster = [k for k, o in enumerate(cand) if k not in taken
                   and abs(o.box[2] - sw) <= _SIZE_TOLERANCE * sw and abs(o.box[3] - sh) <= _SIZE_TOLERANCE * sh]
        taken.update(cluster)
        members = [cand[k] for k in cluster]
        if len(members) < _MIN_REPEAT:
            continue
        out.extend(_line_issues(members, horizontal=True))
        out.extend(_line_issues(members, horizontal=False))
    return out


def _line_issues(members: list[_Item], *, horizontal: bool) -> list[tuple[str, str]]:
    cross, along, span = (1, 0, 2) if horizontal else (0, 1, 3)  # box 인덱스: 같은 줄 판단 축, 늘어선 축, 늘어선 축 크기
    ordered = sorted(members, key=lambda i: i.box[cross])
    lines: list[list[_Item]] = []
    for item in ordered:
        if lines and item.box[cross] - lines[-1][0].box[cross] <= _SAME_LINE:
            lines[-1].append(item)
        else:
            lines.append([item])
    out: list[tuple[str, str]] = []
    edge = '위쪽' if horizontal else '왼쪽'
    for line in lines:
        if len(line) < _MIN_REPEAT:
            continue
        line = sorted(line, key=lambda i: i.box[along])
        gaps = [b.box[along] - (a.box[along] + a.box[span]) for a, b in zip(line, line[1:])]
        if min(gaps) >= _GAP_TOLERANCE and max(gaps) - min(gaps) > _GAP_TOLERANCE:  # 맞닿은 묶음(제목+설명)은 간격 반복이 아니다
            out.append(('uneven_gap', f'같은 줄에 늘어선 {len(line)}개 요소의 간격이 {_cm(min(gaps))}에서 '
                                      f'{_cm(max(gaps))}까지 고르지 않습니다'))
        starts = [i.box[cross] for i in line]
        if max(starts) - min(starts) > _GAP_TOLERANCE:
            out.append(('misaligned', f'같은 줄에 늘어선 {len(line)}개 요소의 {edge}이 '
                                      f'{_cm(max(starts) - min(starts))}까지 어긋납니다'))
    return out


# ---------------------------------------------------------------- 옛 글자·순서

def _norm(text: str) -> str:
    return re.sub(r'\s+', ' ', text).strip().casefold()


def _old_text_issues(slide, items: list[_Item], banned: list[str]) -> list[tuple[str, str]]:
    if not banned:
        return []
    body = _norm('\n'.join(t for item in items for t in _all_paragraphs(item)))
    notes = ''
    if slide.has_notes_slide:
        notes = _norm(slide.notes_slide.notes_text_frame.text if slide.notes_slide.notes_text_frame is not None else '')
    out = []
    for phrase in banned:
        if phrase in body:
            out.append(('old_text', f"옛 글자 '{phrase}'가 슬라이드에 남아 있습니다"))
        if notes and phrase in notes:
            out.append(('old_text', f"옛 글자 '{phrase}'가 발표자 노트에 남아 있습니다"))
    return out


def _order_issues(visuals: list[str]) -> list[tuple[int, str]]:
    """표지는 맨 앞, 목차는 표지 바로 뒤(내용·장 구분보다 앞), 장 구분은 그 장 내용 앞(바로 뒤가 내용이어야 함)."""
    out: list[tuple[int, str]] = []
    for index, visual in enumerate(visuals):
        number = index + 1
        if visual == 'cover' and index != 0:
            out.append((number, '표지가 첫 슬라이드가 아닙니다'))
        elif visual == 'agenda' and any(v != 'cover' for v in visuals[:index]):
            out.append((number, '목차가 표지 다음이 아니라 내용이나 장 구분 뒤에 있습니다'))
        elif visual == 'section':
            nxt = visuals[index + 1] if index + 1 < len(visuals) else None
            if nxt is None or nxt in ('section', 'cover', 'agenda'):
                out.append((number, '장 구분 뒤에 그 장의 내용 슬라이드가 없습니다'))
    return out


def check_deck(content: bytes, *, banned_texts: list[str], visuals: list[str]) -> list[dict]:
    """PPTX를 점검해 `{"slide": 1부터, "code": str, "detail": str}` 목록을 돌려준다(슬라이드 번호 → 코드 순)."""
    prs = Presentation(io.BytesIO(content))
    theme = theme_colors(prs)
    master = prs.slide_masters[0]
    clr_map = dict(_CLR_MAP)
    mapping = _x(master._element, './p:clrMap')
    if mapping:
        clr_map.update(mapping[0].attrib)
    fonts = theme_fonts(prs)
    size = (int(prs.slide_width), int(prs.slide_height))
    banned = []
    for phrase in banned_texts or []:
        normalized = _norm(str(phrase))
        if len(normalized) >= _MIN_OLD_TEXT and normalized not in banned:
            banned.append(normalized)

    result: list[dict] = []
    for number, slide in enumerate(prs.slides, start=1):
        found = [{'code': i['code'], 'detail': i['detail']} for i in _check_slide(slide, prs, theme, clr_map, fonts, size)]
        items = _items(slide.shapes)
        found.extend({'code': c, 'detail': d} for c, d in _old_text_issues(slide, items, banned))
        found.extend({'code': 'order', 'detail': d} for n, d in _order_issues(list(visuals or [])) if n == number)
        found.sort(key=lambda i: CODES.index(i['code']))  # 안정 정렬: 같은 코드는 찾은 순서
        result.extend({'slide': number, **i} for i in found)
    return result
