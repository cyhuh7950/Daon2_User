"""PPTX 상속 해석: 슬라이드 도형의 실제 위치·크기·여백·글자 크기·글꼴과 테마 색.

옮김: OfficeCLI v1.0.163 src/officecli/Handlers/Pptx/SlideComposition.cs,
src/officecli/Handlers/Pptx/PowerPointHandler.StyleList.cs (Apache-2.0),
바꾼 점: C#/Open XML SDK 대신 python-pptx·lxml로 다시 썼다. 자리표시자 짝짓기(idx → 같은 계열 type)와
글자 크기 계층(런 → 문단 → 도형 lstStyle → 레이아웃 → 마스터 → txStyles → defaultTextStyle → 규격 기본값)은
그대로 따르되, 레이아웃 → 마스터 단계는 레이아웃 자리표시자의 type 계열로 찾고(PowerPoint 방식), bodyPr 여백·글꼴은
속성별로 같은 순서에서 물려받는다. 여백 기본값(좌우 91440·상하 45720 EMU)은 같은 저장소
PowerPointHandler.HtmlPreview.Shapes.cs의 값이다. 원본 NOTICE·LICENSE는 third_party/officecli/에 있다.
"""
from __future__ import annotations

import re
from dataclasses import dataclass

from lxml import etree

_NS = {
    'a': 'http://schemas.openxmlformats.org/drawingml/2006/main',
    'p': 'http://schemas.openxmlformats.org/presentationml/2006/main',
    'r': 'http://schemas.openxmlformats.org/officeDocument/2006/relationships',
}
_THEME_REL = 'http://schemas.openxmlformats.org/officeDocument/2006/relationships/theme'

_DEFAULT_INSET_LR = 91440
_DEFAULT_INSET_TB = 45720
_INSET_ATTRS = (('lIns', _DEFAULT_INSET_LR), ('tIns', _DEFAULT_INSET_TB),
                ('rIns', _DEFAULT_INSET_LR), ('bIns', _DEFAULT_INSET_TB))

_TITLE_FAMILY = frozenset({'title', 'ctrTitle'})
_BODY_FAMILY = frozenset({'body', 'subTitle', 'obj'})

# 규격 기본 글자 크기(pt). 자리표시자가 아닌 도형은 PowerPoint 기본 defaultTextStyle의 18pt.
_DEFAULT_TITLE_PT = 44.0
_DEFAULT_SUBTITLE_PT = 32.0
_DEFAULT_BODY_PT = 24.0
_DEFAULT_OTHER_PT = 18.0
_DEFAULT_FONT = 'Calibri'

_HANGUL_OR_CJK = re.compile(r'[ᄀ-ᇿ㄰-㆏가-힯぀-ヿ㐀-鿿豈-﫿]')


@dataclass(frozen=True)
class Frame:
    """글 상자의 실제 위치·크기와 안쪽 여백(모두 EMU)."""
    x: int
    y: int
    w: int
    h: int
    inset_l: int
    inset_t: int
    inset_r: int
    inset_b: int


@dataclass(frozen=True)
class ThemeFonts:
    major_latin: str
    major_ea: str
    minor_latin: str
    minor_ea: str


def _x(el, path):
    return etree._Element.xpath(el, path, namespaces=_NS)


def _local(tag: str) -> str:
    return etree.QName(tag).localname


# ---------------------------------------------------------------- 자리표시자 짝짓기

def _ph_of(el):
    """도형·그림·그래픽 프레임의 `p:ph` 요소. 없으면 None."""
    found = _x(el, './*[1]/p:nvPr/p:ph')
    return found[0] if found else None


def _ph_idx(ph):
    v = ph.get('idx')
    return int(v) if v is not None and v.lstrip('-').isdigit() else None


def _ph_matches(slide_ph, other_ph) -> bool:
    """OfficeCLI SlideComposition.PlaceholderMatches 옮김."""
    s_idx, o_idx = _ph_idx(slide_ph), _ph_idx(other_ph)
    s_type, o_type = slide_ph.get('type'), other_ph.get('type')
    if s_idx is not None and o_idx is not None:
        return s_idx == o_idx
    if s_type is not None and o_type is not None:
        if s_type == o_type:
            return True
        return ((s_type in _TITLE_FAMILY and o_type in _TITLE_FAMILY)
                or (s_type in _BODY_FAMILY and o_type in _BODY_FAMILY))
    if s_idx is not None and s_type is None and o_type is not None and o_idx is None:
        return o_type in ('body', 'obj')
    if s_type is None and s_idx is None and o_type is not None:
        return o_type in ('title', 'ctrTitle', 'subTitle', 'body')
    return False


def _ph_family_matches(a_ph, b_ph) -> bool:
    """idx를 무시하고 type 계열만 본다. 레이아웃 → 마스터 단계용(마스터는 idx가 레이아웃과 달라도 type으로 짝이 된다)."""
    a, b = a_ph.get('type') or 'obj', b_ph.get('type') or 'obj'
    return a == b or (a in _TITLE_FAMILY and b in _TITLE_FAMILY) or (a in _BODY_FAMILY and b in _BODY_FAMILY)


def _tree_matches(tree_root, ph, *, by_family=False):
    """tree_root(레이아웃·마스터 요소) 안에서 ph와 짝인 p:sp 목록(문서 순서)."""
    out = []
    for sp in _x(tree_root, './p:cSld/p:spTree/p:sp'):
        cph = _ph_of(sp)
        if cph is None:
            continue
        if _ph_matches(ph, cph) or (by_family and _ph_family_matches(ph, cph)):
            out.append((sp, cph))
    return out


def _context(shape):
    """(layout 요소, master 요소). 슬라이드 도형이 아니면 (None, None)."""
    try:
        slide = shape.part.slide
        layout = slide.slide_layout
        master = layout.slide_master
    except (AttributeError, KeyError, ValueError):
        return None, None
    return layout._element, master._element


def _inherited_sps(shape):
    """이 자리표시자가 물려받는 레이아웃·마스터 p:sp 목록(높은 우선순위 먼저).

    슬라이드 ph → 레이아웃 짝, 그 레이아웃 짝 ph → 마스터 짝(type 계열), 마지막으로 슬라이드 ph → 마스터 짝.
    """
    ph = _ph_of(shape._element)
    if ph is None:
        return []
    layout_el, master_el = _context(shape)
    if layout_el is None:
        return []
    layout_hits = _tree_matches(layout_el, ph)
    out = [sp for sp, _ in layout_hits]
    seen = set()
    for _, lph in layout_hits:
        for sp, _ in _tree_matches(master_el, lph, by_family=True):
            if id(sp) not in seen:
                seen.add(id(sp))
                out.append(sp)
    for sp, _ in _tree_matches(master_el, ph):
        if id(sp) not in seen:
            seen.add(id(sp))
            out.append(sp)
    return out


# ---------------------------------------------------------------- 위치·여백

def _own_xfrm(el):
    for path in ('./p:spPr/a:xfrm', './p:xfrm', './p:grpSpPr/a:xfrm'):
        found = _x(el, path)
        if found:
            return found[0]
    return None


def _complete_xfrm(xfrm):
    """off(x,y)와 ext(cx,cy)가 모두 있으면 (x,y,w,h), 아니면 None. xfrm은 한 덩어리로만 쓴다."""
    if xfrm is None:
        return None
    off = xfrm.find('{%s}off' % _NS['a'])
    ext = xfrm.find('{%s}ext' % _NS['a'])
    if off is None or ext is None:
        return None
    try:
        return int(off.get('x')), int(off.get('y')), int(ext.get('cx')), int(ext.get('cy'))
    except (TypeError, ValueError):
        return None


def _inset(el_chain, attr, default):
    for el in el_chain:
        bpr = _x(el, './p:txBody/a:bodyPr')
        if bpr and bpr[0].get(attr) is not None:
            try:
                return int(bpr[0].get(attr))
            except ValueError:
                continue
    return default


def resolve_frame(shape) -> Frame | None:
    """도형의 실제 글 상자. xfrm이 없으면 레이아웃 → 마스터 자리표시자에서 물려받는다. 위치를 못 구하면 None."""
    el = shape._element
    geom = _complete_xfrm(_own_xfrm(el))
    chain = [el] + _inherited_sps(shape)
    if geom is None:
        for sp in chain[1:]:
            geom = _complete_xfrm(_own_xfrm(sp))
            if geom is not None:
                break
    if geom is None:
        return None
    ins = [_inset(chain, a, d) for a, d in _INSET_ATTRS]
    return Frame(geom[0], geom[1], geom[2], geom[3], ins[0], ins[1], ins[2], ins[3])


# ---------------------------------------------------------------- 글자 크기·글꼴

def _style_group(ph) -> str:
    t = ph.get('type') if ph is not None else None
    if ph is None:
        return 'otherStyle'
    if t in _TITLE_FAMILY:
        return 'titleStyle'
    if t is None or t in _BODY_FAMILY:
        return 'bodyStyle'
    return 'otherStyle'


def _paragraph(shape, paragraph_index):
    paras = _x(shape._element, './p:txBody/a:p')
    if 0 <= paragraph_index < len(paras):
        return paras[paragraph_index]
    return None


def _level(para) -> int:
    if para is None:
        return 0
    ppr = para.find('{%s}pPr' % _NS['a'])
    try:
        lvl = int(ppr.get('lvl', '0')) if ppr is not None else 0
    except ValueError:
        lvl = 0
    return min(max(lvl, 0), 8)


def _lvl_defrpr(style_el, level):
    if style_el is None:
        return None
    found = _x(style_el, './a:lvl%dpPr/a:defRPr' % (level + 1))
    return found[0] if found else None


def _layers(shape, paragraph_index, *, runs=True):
    """글자 속성(rPr·defRPr) 요소를 높은 우선순위부터. 각 요소는 sz·latin·ea를 가질 수 있다."""
    el = shape._element
    para = _paragraph(shape, paragraph_index)
    level = _level(para)
    out = []
    if para is not None:
        if runs:
            out.extend(_x(para, './a:r/a:rPr'))
        d = _x(para, './a:pPr/a:defRPr')
        out.extend(d)
    out.append(_lvl_defrpr((_x(el, './p:txBody/a:lstStyle') or [None])[0], level))
    for sp in _inherited_sps(shape):
        out.append(_lvl_defrpr((_x(sp, './p:txBody/a:lstStyle') or [None])[0], level))
    layout_el, master_el = _context(shape)
    if master_el is not None:
        tx = _x(master_el, './p:txStyles/p:%s' % _style_group(_ph_of(el)))
        out.append(_lvl_defrpr(tx[0] if tx else None, level))
    try:
        pres = shape.part.package.presentation_part._element
        dts = _x(pres, './p:defaultTextStyle')
        out.append(_lvl_defrpr(dts[0] if dts else None, level))
    except AttributeError:
        pass
    return [e for e in out if e is not None]


def text_property_layers(shape, paragraph_index: int = 0) -> list:
    """런 아래 단계의 글자 속성 요소(문단 defRPr → lstStyle → 레이아웃 → 마스터 → txStyles → defaultTextStyle), 높은 우선순위 먼저.
    런 자신의 rPr은 넣지 않는다. 글자 색처럼 크기 말고 다른 속성을 물려받을 때 쓴다."""
    return _layers(shape, paragraph_index, runs=False)


def body_pr_chain(shape) -> list:
    """도형 자신 → 레이아웃 → 마스터 자리표시자의 `a:bodyPr` 요소(높은 우선순위 먼저). 맞춤(autofit)·줄바꿈 같은 속성을 물려받을 때 쓴다."""
    out = []
    for el in [shape._element] + _inherited_sps(shape):
        out.extend(_x(el, './p:txBody/a:bodyPr'))
    return out


def _sz_pt(e):
    sz = e.get('sz') if e is not None else None
    return int(sz) / 100.0 if sz and sz.isdigit() and int(sz) > 0 else None


def resolve_font_pt(shape, paragraph_index: int = 0) -> float:
    """문단의 실제 글자 크기(pt). 런마다 (런 크기 또는 물려받은 크기)를 구해 가장 큰 값을 쓴다(넘침 점검에 안전).

    물려받는 순서: 문단 defRPr → 도형 lstStyle → 레이아웃 → 마스터 → txStyles → defaultTextStyle,
    계층에 크기가 없으면 제목 44·부제 32·본문 24(자리표시자 아니면 18).
    """
    base = None
    for e in _layers(shape, paragraph_index, runs=False):
        base = _sz_pt(e)
        if base is not None:
            break
    if base is None:
        ph = _ph_of(shape._element)
        if ph is None:
            base = _DEFAULT_OTHER_PT
        else:
            t = ph.get('type')
            base = (_DEFAULT_TITLE_PT if t in _TITLE_FAMILY
                    else _DEFAULT_SUBTITLE_PT if t == 'subTitle' else _DEFAULT_BODY_PT)
    para = _paragraph(shape, paragraph_index)
    sizes = []
    if para is not None:
        for r in _x(para, './a:r'):
            rpr = r.find('{%s}rPr' % _NS['a'])
            sizes.append(_sz_pt(rpr) or base)
    return max(sizes) if sizes else base


def theme_fonts(prs) -> ThemeFonts:
    """첫 마스터의 테마 글꼴(major/minor × latin/ea). 없으면 빈 문자열."""
    root = _theme_root(prs)
    if root is None:
        return ThemeFonts('', '', '', '')

    def face(group, slot):
        f = _x(root, './/a:fontScheme/a:%sFont/a:%s' % (group, slot))
        return (f[0].get('typeface') or '') if f else ''

    return ThemeFonts(face('major', 'latin'), face('major', 'ea'), face('minor', 'latin'), face('minor', 'ea'))


def _theme_root(prs):
    try:
        master = prs.slide_masters[0]
        part = master.part.part_related_by(_THEME_REL)
        return etree.fromstring(part.blob)
    except (AttributeError, KeyError, IndexError, etree.XMLSyntaxError):
        return None


def _shape_text(shape) -> str:
    return ''.join(_x(shape._element, './/a:t/text()'))


def _theme_ref(face, theme: ThemeFonts) -> str:
    """+mj-lt·+mn-ea 같은 테마 참조를 테마 글꼴 이름으로 바꾼다. 일반 이름은 그대로."""
    m = re.fullmatch(r'\+(mj|mn)-(lt|ea|cs)', face or '')
    if not m:
        return face or ''
    major = m.group(1) == 'mj'
    if m.group(2) == 'ea':
        return (theme.major_ea if major else theme.minor_ea)
    return (theme.major_latin if major else theme.minor_latin)


def resolve_font_name(shape, theme) -> str:
    """도형 글꼴 이름. `+mj-lt`·`+mn-lt` 같은 참조는 테마 글꼴로 바꾸고, 한글이 있으면 ea 글꼴을 우선한다.

    theme는 ThemeFonts 또는 Presentation.
    """
    if not isinstance(theme, ThemeFonts):
        theme = theme_fonts(theme)
    layers = _layers(shape, 0)
    ph = _ph_of(shape._element)
    is_title = ph is not None and ph.get('type') in _TITLE_FAMILY

    def first(slot):
        for e in layers:
            f = e.find('{%s}%s' % (_NS['a'], slot))
            if f is not None and f.get('typeface'):
                return f.get('typeface')
        return ''

    latin = _theme_ref(first('latin'), theme)
    ea = _theme_ref(first('ea'), theme)
    if not latin:
        latin = theme.major_latin if is_title else theme.minor_latin
    if not ea:
        ea = theme.major_ea if is_title else theme.minor_ea
    if _HANGUL_OR_CJK.search(_shape_text(shape)) and ea:
        return ea
    return latin or ea or _DEFAULT_FONT


# ---------------------------------------------------------------- 테마 색·휘도

_COLOR_NAMES = ('dk1', 'lt1', 'dk2', 'lt2', 'accent1', 'accent2', 'accent3', 'accent4', 'accent5',
                'accent6', 'hlink', 'folHlink')


def theme_colors(prs) -> dict[str, str]:
    """첫 마스터 테마의 색표: 이름 → `RRGGBB`(대문자)."""
    root = _theme_root(prs)
    out: dict[str, str] = {}
    if root is None:
        return out
    for name in _COLOR_NAMES:
        found = _x(root, './/a:clrScheme/a:%s/*' % name)
        if not found:
            continue
        c = found[0]
        val = c.get('val') if _local(c.tag) == 'srgbClr' else c.get('lastClr')
        if val and re.fullmatch(r'[0-9A-Fa-f]{6}', val):
            out[name] = val.upper()
    return out


def luminance(rgb: str) -> float:
    """WCAG 상대 휘도: `000000`→0, `FFFFFF`→1."""
    s = rgb.lstrip('#')
    if not re.fullmatch(r'[0-9A-Fa-f]{6}', s):
        raise ValueError(f'RRGGBB 아님: {rgb!r}')

    def lin(v):
        c = v / 255.0
        return c / 12.92 if c <= 0.04045 else ((c + 0.055) / 1.055) ** 2.4

    r, g, b = (lin(int(s[i:i + 2], 16)) for i in (0, 2, 4))
    return 0.2126 * r + 0.7152 * g + 0.0722 * b
