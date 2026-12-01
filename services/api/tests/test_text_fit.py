"""PPTX 글자 측정 시험. 글꼴 파일이 없을 때의 추정과, Pillow 기본 글꼴 측정 경로를 확인한다."""
from __future__ import annotations

import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from PIL import ImageFont

from daon2_user_api.authoring import text_fit as tf
from daon2_user_api.authoring.pptx_geometry import Frame

CM = 360000
PT = 12700


class FallbackMetricTests(unittest.TestCase):
    """실제 서버 글꼴 유무와 상관없이 항상 '글꼴 파일 없음'으로 시험한다."""

    def setUp(self):
        p = patch.object(tf, 'font_file', return_value=None)
        p.start()
        self.addCleanup(p.stop)

    def test_measure_breaks_long_korean_word_by_char(self):
        one = tf.measure_height('가', font_name='X', size_pt=10, width_emu=2 * CM)
        h = tf.measure_height('가' * 40, font_name='X', size_pt=10, width_emu=2 * CM)
        # 한 글자 11pt(1em+10%) -> 2cm(56.7pt)에 5자 -> 8줄
        self.assertEqual(h, 8 * one)

    def test_line_height_latin_vs_korean(self):
        lat = tf.measure_height('abc', font_name='X', size_pt=10, width_emu=10 * CM)
        kor = tf.measure_height('가나다', font_name='X', size_pt=10, width_emu=10 * CM)
        self.assertEqual(lat, round(10 * 1.2 * PT))
        self.assertEqual(kor, round(10 * 1.32 * PT))

    def test_words_wrap_at_spaces(self):
        # 라틴 한 글자 0.55em*1.1 = 6.05pt(10pt): 'aaaa'=24.2pt, 'aaaa aaaa'=54.45pt
        w = 60 * PT
        one = tf.measure_height('aaaa', font_name='X', size_pt=10, width_emu=w)
        two = tf.measure_height('aaaa aaaa aaaa', font_name='X', size_pt=10, width_emu=w)
        self.assertEqual(two, 2 * one)

    def test_newline_makes_paragraphs(self):
        one = tf.measure_height('a', font_name='X', size_pt=10, width_emu=10 * CM)
        self.assertEqual(tf.measure_height('a\n\na', font_name='X', size_pt=10, width_emu=10 * CM), 3 * one)

    def test_fits_uses_fallback_metric_without_font(self):
        # 한글 10자, 10pt: 한 글자 11pt -> 110pt 폭이 필요(여유 없는 추정은 100pt)
        text = '가' * 10
        line_h = round(10 * 1.32 * PT)

        def frame(w_pt):
            return Frame(0, 0, int(w_pt * PT), line_h, 0, 0, 0, 0)

        self.assertTrue(tf.fits(text, frame(110.1), font_name='X', size_pt=10))
        self.assertFalse(tf.fits(text, frame(109.0), font_name='X', size_pt=10))
        self.assertFalse(tf.fits(text, frame(105), font_name='X', size_pt=10))

    def test_fits_subtracts_insets_with_five_percent_tolerance(self):
        line_h = round(10 * 1.2 * PT)
        ok = Frame(0, 0, 100 * PT, line_h, 0, 0, 0, 0)
        self.assertTrue(tf.fits('a', ok, font_name='X', size_pt=10))
        # 위 여백 1 EMU 정도는 5% 여유 안
        self.assertTrue(tf.fits('a', Frame(0, 0, 100 * PT, line_h, 0, 1, 0, 0), font_name='X', size_pt=10))
        # 사용 높이가 줄 높이의 1/1.05보다 작으면 넘침
        tight = int(line_h / 1.06)
        self.assertFalse(tf.fits('a', Frame(0, 0, 100 * PT, tight, 0, 0, 0, 0), font_name='X', size_pt=10))
        near = int(line_h / 1.04)
        self.assertTrue(tf.fits('a', Frame(0, 0, 100 * PT, near, 0, 0, 0, 0), font_name='X', size_pt=10))
        # 여백을 빼면 글자 폭이 0
        self.assertFalse(tf.fits('a', Frame(0, 0, 10 * PT, line_h * 5, 5 * PT, 0, 5 * PT, 0),
                                 font_name='X', size_pt=10))

    def test_vertical_tab_and_cr_break_lines(self):
        one = tf.measure_height('a', font_name='X', size_pt=10, width_emu=10 * CM)
        for sep in (chr(11), chr(13), chr(13) + chr(10), chr(12)):
            self.assertEqual(tf.measure_height('a' + sep + 'a', font_name='X', size_pt=10, width_emu=10 * CM),
                             2 * one, repr(sep))

    def test_empty_text_fits(self):
        self.assertTrue(tf.fits('', Frame(0, 0, 1, 1, 0, 0, 0, 0), font_name='X', size_pt=10))


class FontFileTests(unittest.TestCase):
    def _with_root(self, names):
        td = tempfile.TemporaryDirectory()
        self.addCleanup(td.cleanup)
        d = Path(td.name) / 'truetype' / 'x'
        d.mkdir(parents=True)
        for n in names:
            (d / n).write_bytes(b'')
        p = patch.object(tf, 'FONT_ROOT', td.name)
        p.start()
        self.addCleanup(p.stop)
        tf._font_index.cache_clear()
        self.addCleanup(tf._font_index.cache_clear)

    def test_missing_root_returns_none(self):
        with patch.object(tf, 'FONT_ROOT', '/no/such/dir/xyz'):
            tf._font_index.cache_clear()
            try:
                self.assertIsNone(tf.font_file('Arial'))
                self.assertIsNone(tf.font_file('맑은 고딕'))
            finally:
                tf._font_index.cache_clear()

    def test_finds_by_name_ignoring_spaces_and_case(self):
        self._with_root(['Carlito-Regular.ttf', 'NanumGothic.ttf', 'NanumGothicBold.ttf'])
        self.assertTrue(tf.font_file('carlito').endswith('Carlito-Regular.ttf'))
        self.assertTrue(tf.font_file('Nanum Gothic').endswith('NanumGothic.ttf'))
        self.assertIsNone(tf.font_file('Calibri'))

    def test_korean_font_falls_back_to_nanum_gothic(self):
        self._with_root(['NanumGothic.ttf'])
        self.assertTrue(tf.font_file('맑은 고딕').endswith('NanumGothic.ttf'))
        self.assertTrue(tf.font_file('Malgun Gothic').endswith('NanumGothic.ttf'))
        self.assertIsNone(tf.font_file('Arial'))


class _Fake:
    def __init__(self, per_char):
        self.per_char = per_char

    def getlength(self, s):
        return self.per_char * len(s)


class SplitFontTests(unittest.TestCase):
    """한글·한자는 한글 글꼴, 나머지는 본문 글꼴로 나눠 잰다."""

    def _patch(self, fonts):
        p = patch.object(tf, '_pil_font', side_effect=lambda name: fonts.get(name))
        p.start()
        self.addCleanup(p.stop)

    def test_hangul_measured_with_korean_font_not_latin_notdef(self):
        # 라틴 글꼴은 글자당 10(한글 글리프 없어 notdef도 10), 한글 글꼴은 글자당 100
        self._patch({'Carlito': _Fake(10), 'NanumGothic': _Fake(100)})
        u = tf._UNIT
        w = tf.text_width_pt('ab가나', font_name='Carlito', size_pt=u)
        self.assertAlmostEqual(w, 2 * 10 + 2 * 100)

    def test_ea_font_preferred_then_nanum_then_estimate(self):
        u = tf._UNIT
        self._patch({'Carlito': _Fake(10), 'EaFont': _Fake(70), 'NanumGothic': _Fake(100)})
        self.assertAlmostEqual(tf.text_width_pt('가', font_name='Carlito', size_pt=u, ea_font_name='EaFont'), 70)
        self.assertAlmostEqual(tf.text_width_pt('가', font_name='Carlito', size_pt=u), 100)
        self._patch({'Carlito': _Fake(10)})  # 한글 글꼴 파일 전혀 없음 -> 1em+10%
        self.assertAlmostEqual(tf.text_width_pt('가', font_name='Carlito', size_pt=u), u * 1.10)
        self.assertAlmostEqual(tf.text_width_pt('a', font_name='Carlito', size_pt=u), 10)


class RealFontPathTests(unittest.TestCase):
    """Pillow 기본(내장) 글꼴로 글꼴 측정 경로를 확인한다."""

    def setUp(self):
        try:
            self.font = ImageFont.load_default(tf._UNIT)
            self.font.getlength('a')
        except Exception as exc:  # pragma: no cover
            self.skipTest(f'기본 글꼴 없음: {exc}')
        p = patch.object(tf, '_pil_font', return_value=self.font)
        p.start()
        self.addCleanup(p.stop)

    def test_measured_width_scales_with_size_and_has_no_margin(self):
        w10 = tf.text_width_pt('abcdef', font_name='X', size_pt=10)
        w20 = tf.text_width_pt('abcdef', font_name='X', size_pt=20)
        self.assertAlmostEqual(w20, 2 * w10, places=6)
        self.assertAlmostEqual(w10, self.font.getlength('abcdef') * 10 / tf._UNIT, places=6)

    def test_wrapping_uses_real_widths(self):
        w = tf.text_width_pt('iiii iiii', font_name='X', size_pt=10)
        one = tf.measure_height('iiii iiii', font_name='X', size_pt=10, width_emu=int(w * PT) + 10)
        two = tf.measure_height('iiii iiii', font_name='X', size_pt=10, width_emu=int((w - 1) * PT))
        self.assertEqual(two, 2 * one)


if __name__ == '__main__':
    unittest.main()
