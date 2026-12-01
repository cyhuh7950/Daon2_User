"""PPTX 상속 해석 시험. 덱은 모두 시험 안에서 python-pptx로 만든다."""
from __future__ import annotations

import unittest

from lxml import etree
from pptx import Presentation
from pptx.oxml.ns import qn
from pptx.util import Emu

from daon2_user_api.authoring import pptx_geometry as geo


def _title_slide():
    prs = Presentation()
    slide = prs.slides.add_slide(prs.slide_layouts[0])  # ctrTitle + subTitle
    return prs, slide, slide.shapes.title


def _body_slide():
    prs = Presentation()
    slide = prs.slides.add_slide(prs.slide_layouts[1])  # title + body(idx=1)
    return prs, slide, slide.placeholders[1]


def _xfrm_of(sp):
    return sp._element.spPr.find(qn('a:xfrm'))


def _strip_sizes(prs, slide):
    layout = slide.slide_layout
    for root in (prs.part._element, layout._element, layout.slide_master._element):
        for el in root.iter():
            el.attrib.pop('sz', None)


def _lvl_defrpr(parent_el, sz, lvl_tag='a:lvl1pPr'):
    """lstStyle/txStyles 류 요소 아래 lvlNpPr/defRPr sz를 만든다."""
    lvl = parent_el.find(qn(lvl_tag))
    if lvl is None:
        lvl = etree.SubElement(parent_el, qn(lvl_tag))
    d = lvl.find(qn('a:defRPr'))
    if d is None:
        d = etree.SubElement(lvl, qn('a:defRPr'))
    d.set('sz', str(sz))


def _lst_style(sp_el):
    tx = sp_el.find(qn('p:txBody'))
    ls = tx.find(qn('a:lstStyle'))
    if ls is None:
        ls = etree.Element(qn('a:lstStyle'))
        tx.insert(1, ls)
    return ls


def _layout_ph(slide, idx):
    return [s for s in slide.slide_layout.placeholders if s.placeholder_format.idx == idx][0]


class ResolveFrameTests(unittest.TestCase):
    def test_resolve_frame_inherits_layout_placeholder(self):
        prs, slide, title = _title_slide()
        layout_title = _layout_ph(slide, title.placeholder_format.idx)
        layout_title.left, layout_title.top = Emu(111111), Emu(222222)
        layout_title.width, layout_title.height = Emu(3333333), Emu(444444)
        self.assertIsNone(_xfrm_of(title))
        f = geo.resolve_frame(title)
        self.assertEqual((f.x, f.y, f.w, f.h), (111111, 222222, 3333333, 444444))
        self.assertEqual((f.inset_l, f.inset_t, f.inset_r, f.inset_b), (91440, 45720, 91440, 45720))

    def test_resolve_frame_falls_back_to_master(self):
        prs, slide, title = _title_slide()
        layout = slide.slide_layout
        lt = _layout_ph(slide, title.placeholder_format.idx)
        x = _xfrm_of(lt)
        x.getparent().remove(x)  # 레이아웃 제목에서 위치 제거 -> 마스터 title
        master_title = [s for s in layout.slide_master.placeholders
                        if 'TITLE' in str(s.placeholder_format.type)][0]
        master_title.left, master_title.top = Emu(10), Emu(20)
        master_title.width, master_title.height = Emu(30), Emu(40)
        f = geo.resolve_frame(title)
        self.assertEqual((f.x, f.y, f.w, f.h), (10, 20, 30, 40))

    def test_own_xfrm_wins_and_insets_inherit_per_attribute(self):
        prs, slide, title = _title_slide()
        title.left, title.top, title.width, title.height = Emu(1), Emu(2), Emu(300), Emu(400)
        lt = _layout_ph(slide, title.placeholder_format.idx)
        lt._element.txBody.find(qn('a:bodyPr')).set('lIns', '12345')
        title._element.txBody.find(qn('a:bodyPr')).set('tIns', '777')
        f = geo.resolve_frame(title)
        self.assertEqual((f.x, f.y, f.w, f.h), (1, 2, 300, 400))
        self.assertEqual((f.inset_l, f.inset_t, f.inset_r, f.inset_b), (12345, 777, 91440, 45720))

    def test_textbox_without_xfrm_has_no_frame(self):
        prs = Presentation()
        slide = prs.slides.add_slide(prs.slide_layouts[6])
        tb = slide.shapes.add_textbox(Emu(5), Emu(6), Emu(7), Emu(8))
        x = tb._element.spPr.find(qn('a:xfrm'))
        x.getparent().remove(x)
        self.assertIsNone(geo.resolve_frame(tb))

    def test_idx_only_placeholder_matches_body_family(self):
        prs, slide, body = _body_slide()
        layout_body = _layout_ph(slide, 1)
        layout_body.left, layout_body.top = Emu(9), Emu(8)
        layout_body.width, layout_body.height = Emu(7), Emu(6)
        body._element.xpath('.//p:ph')[0].attrib.pop('type', None)  # idx만 있는 자리표시자
        f = geo.resolve_frame(body)
        self.assertEqual((f.x, f.y, f.w, f.h), (9, 8, 7, 6))

    def test_layout_placeholder_without_xfrm_continues_to_master_by_layout_idx(self):
        # 슬라이드 idx=13, 레이아웃 idx=13(위치 없음), 마스터 body idx=1: 슬라이드 idx만으로는 마스터와 안 맞지만
        # 레이아웃 자리표시자(type=body)를 거쳐 마스터 body를 물려받는다
        prs, slide, body = _body_slide()
        lb = _layout_ph(slide, 1)
        x = _xfrm_of(lb)
        if x is not None:
            x.getparent().remove(x)
        ph = lb._element.xpath('.//p:ph')[0]
        ph.set('idx', '13')
        ph.set('type', 'body')
        body._element.xpath('.//p:ph')[0].set('idx', '13')
        master_body = [s for s in slide.slide_layout.slide_master.placeholders
                       if 'BODY' in str(s.placeholder_format.type)][0]
        master_body.left, master_body.top = Emu(41), Emu(42)
        master_body.width, master_body.height = Emu(43), Emu(44)
        f = geo.resolve_frame(body)
        self.assertEqual((f.x, f.y, f.w, f.h), (41, 42, 43, 44))


class ResolveFontTests(unittest.TestCase):
    def test_resolve_font_pt_chain(self):
        prs, slide, body = _body_slide()
        _strip_sizes(prs, slide)
        layout = slide.slide_layout
        master = layout.slide_master
        layout_body = _layout_ph(slide, 1)
        master_body = [s for s in master.placeholders if 'BODY' in str(s.placeholder_format.type)][0]

        self.assertEqual(geo.resolve_font_pt(body), 24.0)  # 규격 기본값

        _lvl_defrpr(prs.part._element.find(qn('p:defaultTextStyle')), 1400)
        self.assertEqual(geo.resolve_font_pt(body), 14.0)

        _lvl_defrpr(master._element.find(qn('p:txStyles')).find(qn('p:bodyStyle')), 2400)
        self.assertEqual(geo.resolve_font_pt(body), 24.0)

        _lvl_defrpr(_lst_style(master_body._element), 2600)
        self.assertEqual(geo.resolve_font_pt(body), 26.0)

        _lvl_defrpr(_lst_style(layout_body._element), 2200)
        self.assertEqual(geo.resolve_font_pt(body), 22.0)

        _lvl_defrpr(_lst_style(body._element), 2000)
        self.assertEqual(geo.resolve_font_pt(body), 20.0)

        body.text_frame.text = '본문'
        p = body._element.txBody.find(qn('a:p'))
        ppr = p.find(qn('a:pPr'))
        if ppr is None:
            ppr = etree.Element(qn('a:pPr'))
            p.insert(0, ppr)
        etree.SubElement(ppr, qn('a:defRPr')).set('sz', '1900')
        self.assertEqual(geo.resolve_font_pt(body), 19.0)

        p.find(qn('a:r')).get_or_add_rPr().set('sz', '1800')
        self.assertEqual(geo.resolve_font_pt(body), 18.0)

    def test_resolve_font_pt_spec_defaults(self):
        prs, slide, _ = _title_slide()
        _strip_sizes(prs, slide)
        self.assertEqual(geo.resolve_font_pt(slide.shapes.title), 44.0)
        self.assertEqual(geo.resolve_font_pt(slide.placeholders[1]), 32.0)
        prs2, slide2, body = _body_slide()
        _strip_sizes(prs2, slide2)
        self.assertEqual(geo.resolve_font_pt(body), 24.0)

    def test_resolve_font_pt_uses_paragraph_level(self):
        prs, slide, body = _body_slide()
        _strip_sizes(prs, slide)
        _lvl_defrpr(_lst_style(body._element), 1600, 'a:lvl2pPr')
        body.text_frame.text = 'a'
        p2 = body.text_frame.add_paragraph()
        p2.text = 'b'
        p2.level = 1
        self.assertEqual(geo.resolve_font_pt(body, 1), 16.0)
        self.assertEqual(geo.resolve_font_pt(body, 0), 24.0)


class LargestRunTests(unittest.TestCase):
    def test_resolve_font_pt_uses_largest_run(self):
        prs, slide, body = _body_slide()
        _strip_sizes(prs, slide)
        _lvl_defrpr(_lst_style(body._element), 2000)
        p = body.text_frame.paragraphs[0]
        r1 = p.add_run()
        r1.text = '가'
        r1.font.size = Emu(12 * 12700)
        r2 = p.add_run()
        r2.text = '나'
        r2.font.size = Emu(30 * 12700)
        r3 = p.add_run()
        r3.text = '다'  # 크기 없음 -> 물려받은 20pt
        self.assertEqual(geo.resolve_font_pt(body), 30.0)
        r2.font.size = Emu(10 * 12700)
        self.assertEqual(geo.resolve_font_pt(body), 20.0)  # 크기 없는 런의 물려받은 20pt가 가장 큼


class ThemeTests(unittest.TestCase):
    def test_font_name_theme_refs_and_ea_preference(self):
        prs, slide, title = _title_slide()
        theme = geo.ThemeFonts('MajorLat', 'MajorEa', 'MinorLat', 'MinorEa')
        title.text_frame.text = 'Hello'
        rpr = title._element.txBody.find(qn('a:p')).find(qn('a:r')).get_or_add_rPr()
        etree.SubElement(rpr, qn('a:latin')).set('typeface', '+mj-lt')
        self.assertEqual(geo.resolve_font_name(title, theme), 'MajorLat')
        title.text_frame.text = '한글 제목'
        rpr = title._element.txBody.find(qn('a:p')).find(qn('a:r')).get_or_add_rPr()
        etree.SubElement(rpr, qn('a:latin')).set('typeface', 'Arial')
        etree.SubElement(rpr, qn('a:ea')).set('typeface', '+mn-ea')
        self.assertEqual(geo.resolve_font_name(title, theme), 'MinorEa')
        # 글꼴 지정이 없으면 본문은 minor, 제목은 major
        prs3, slide3, body = _body_slide()
        self.assertEqual(geo.resolve_font_name(body, theme), 'MinorLat')
        self.assertEqual(geo.resolve_font_name(slide3.shapes.title, theme), 'MajorLat')

    def test_theme_fonts_read_from_presentation(self):
        prs = Presentation()
        t = geo.theme_fonts(prs)
        self.assertTrue(t.major_latin)
        self.assertTrue(t.minor_latin)

    def test_theme_colors(self):
        colors = geo.theme_colors(Presentation())
        for k in ('accent1', 'accent6', 'dk1', 'lt1', 'dk2', 'lt2'):
            self.assertRegex(colors[k], r'^[0-9A-F]{6}$')
        self.assertEqual(colors['lt1'], 'FFFFFF')
        self.assertEqual(colors['dk1'], '000000')

    def test_luminance_bounds(self):
        self.assertEqual(geo.luminance('000000'), 0.0)
        self.assertEqual(geo.luminance('FFFFFF'), 1.0)
        self.assertEqual(geo.luminance('#ffffff'), 1.0)
        self.assertLess(geo.luminance('1F3864'), 0.2)
        self.assertGreater(geo.luminance('FFE699'), 0.5)


if __name__ == '__main__':
    unittest.main()
