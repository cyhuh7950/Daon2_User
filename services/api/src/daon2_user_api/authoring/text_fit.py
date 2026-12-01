"""글자 높이 측정: 글꼴 파일 메트릭(Pillow)으로 줄바꿈해 높이를 재고, 글 상자에 들어가는지 본다.

참고: OfficeCLI v1.0.163 PPTX 디자인 규칙의 넘침 추정 틀(줄 높이 라틴 1.2·한글 1.32)은 아이디어만 따랐다
(코드를 옮긴 것이 아니다. 설계서 WO-N11 §5.3). OfficeCLI는 글자 폭을 재지 않으므로 폭은 서버 글꼴 파일의
메트릭(Pillow)으로 잰다. 글꼴 파일이 없으면 한글 1em·라틴 0.55em 추정에 10% 여유를 둔다.
줄바꿈은 공백 단위, 한 낱말이 폭보다 길면 글자 단위. 여백·글 상자 해석은 pptx_geometry(OfficeCLI 옮김).
"""
from __future__ import annotations

import os
import re
import unicodedata
from functools import lru_cache
from itertools import groupby

from daon2_user_api.authoring.pptx_geometry import Frame

FONT_ROOT = '/usr/share/fonts'
_FONT_EXTS = ('.ttf', '.otf', '.ttc')
_FALLBACK_KOREAN_FONT = 'NanumGothic'
_UNIT = 100  # 글꼴 메트릭을 읽는 기준 크기(px). 크기 대신 비율로 환산해 힌팅 영향을 줄인다.
_EMU_PER_PT = 12700
_OVERFLOW_TOLERANCE = 1.05  # 전역 규칙: 높이 > 사용 높이×1.05면 넘침

_LATIN_LINE = 1.2
_KOREAN_LINE = 1.32
_FALLBACK_LATIN_EM = 0.55
_FALLBACK_WIDE_EM = 1.0
_FALLBACK_MARGIN = 1.10

_HANGUL = re.compile(r'[ᄀ-ᇿ㄰-㆏가-힯]')
_KOREAN_FONT_NAMES = frozenset({'malgungothic', 'gulim', 'dotum', 'batang', 'gungsuh', 'nanumgothic',
                                'nanummyeongjo', 'applesdgothicneo', 'hancomgothic'})


def _norm(name: str) -> str:
    return re.sub(r'[\s_\-]+', '', name).lower()


def _is_wide(ch: str) -> bool:
    return unicodedata.east_asian_width(ch) in ('W', 'F')


@lru_cache(maxsize=1)
def _font_index() -> dict[str, str]:
    """정규화한 파일 이름(확장자 제외) → 경로. 같은 이름이면 먼저 만난 것."""
    out: dict[str, str] = {}
    if not os.path.isdir(FONT_ROOT):
        return out
    for base, _dirs, files in os.walk(FONT_ROOT):
        for f in sorted(files):
            stem, ext = os.path.splitext(f)
            if ext.lower() in _FONT_EXTS:
                out.setdefault(_norm(stem), os.path.join(base, f))
    return out


def font_file(font_name: str) -> str | None:
    """`/usr/share/fonts`에서 글꼴 이름으로 파일을 찾는다. 한글 글꼴을 못 찾으면 NanumGothic. 없으면 None."""
    index = _font_index()
    if not index:
        return None
    key = _norm(font_name or '')
    if key:
        if key in index:
            return index[key]
        starts = sorted((k for k in index if k.startswith(key)), key=len)
        if starts:
            return index[starts[0]]
    if _HANGUL.search(font_name or '') or key in _KOREAN_FONT_NAMES:
        return index.get(_norm(_FALLBACK_KOREAN_FONT))
    return None


@lru_cache(maxsize=32)
def _load(path: str):
    from PIL import ImageFont
    try:
        return ImageFont.truetype(path, _UNIT)
    except OSError:
        return None


def _pil_font(font_name: str):
    """글꼴 이름(한글 글꼴 이름은 NanumGothic 대체)에 맞는 Pillow 글꼴. 파일이 없으면 None."""
    path = font_file(font_name)
    return _load(path) if path else None


def _is_korean_name(name: str) -> bool:
    return bool(_HANGUL.search(name)) or _norm(name) in _KOREAN_FONT_NAMES


def _wide_font(font_name: str, ea_font_name: str | None):
    """한글·한자 글자를 잴 글꼴: 테마 ea 글꼴 → (한글 글꼴 이름이면) 본문 글꼴 → NanumGothic. 없으면 None."""
    for name in (ea_font_name, font_name if _is_korean_name(font_name) else None, _FALLBACK_KOREAN_FONT):
        if name:
            f = _pil_font(name)
            if f is not None:
                return f
    return None


def _width_fn(font_name: str, size_pt: float, ea_font_name: str | None = None):
    """문자열 폭(pt). 한글·한자는 한글 글꼴로, 나머지는 본문 글꼴로 나눠 잰다(글리프 없는 notdef 폭 방지).
    글꼴 파일이 없는 쪽은 한글 1em·라틴 0.55em 추정에 10% 여유."""
    latin_font = _pil_font(font_name)
    wide_font = _wide_font(font_name, ea_font_name)
    scale = size_pt / _UNIT

    def run_width(run: str, wide: bool) -> float:
        font = wide_font if wide else latin_font
        if font is not None:
            return font.getlength(run) * scale
        em = _FALLBACK_WIDE_EM if wide else _FALLBACK_LATIN_EM
        return len(run) * em * size_pt * _FALLBACK_MARGIN

    def width(s: str) -> float:
        return sum(run_width(''.join(g), w) for w, g in groupby(s, key=_is_wide))

    return width


def text_width_pt(text: str, *, font_name: str, size_pt: float, ea_font_name: str | None = None) -> float:
    """한 줄 글자 폭(pt)."""
    return _width_fn(font_name, size_pt, ea_font_name)(text)


def _wrap(paragraph: str, width, max_pt: float) -> list[str]:
    """공백 단위로 줄을 나누고, 폭보다 긴 낱말은 글자 단위로 나눈다."""
    lines: list[str] = []
    cur = ''
    for word in paragraph.split(' '):
        if word == '' and not cur:
            continue
        cand = word if not cur else cur + ' ' + word
        if width(cand) <= max_pt:
            cur = cand
            continue
        if cur:
            lines.append(cur)
            cur = ''
        if width(word) <= max_pt:
            cur = word
            continue
        for ch in word:  # 낱말이 폭보다 길다 -> 글자 단위
            nxt = cur + ch
            if cur and width(nxt) > max_pt:
                lines.append(cur)
                cur = ch
            else:
                cur = nxt
    lines.append(cur)
    return lines


# \v(\x0b)는 python-pptx가 <a:br>을 바꾼 글자다.
_LINE_BREAKS = re.compile('\r\n|[\n\r\x0b\x0c  ]')


def _lines(text: str, font_name: str, size_pt: float, max_pt: float, ea_font_name: str | None) -> list[str]:
    width = _width_fn(font_name, size_pt, ea_font_name)
    out: list[str] = []
    for para in _LINE_BREAKS.split(text):
        out.extend(_wrap(para, width, max_pt))
    return out


def measure_height(text: str, *, font_name: str, size_pt: float, width_emu: int,
                   ea_font_name: str | None = None) -> int:
    """폭 width_emu(글자 영역)에서 text를 줄바꿈했을 때의 높이(EMU). 줄 높이는 라틴 1.2·한글 1.32."""
    max_pt = max(width_emu, 1) / _EMU_PER_PT
    total = 0.0
    for line in _lines(text, font_name, size_pt, max_pt, ea_font_name):
        factor = _KOREAN_LINE if any(_is_wide(c) for c in line) else _LATIN_LINE
        total += size_pt * factor
    return round(total * _EMU_PER_PT)


def fits(text: str, frame: Frame, *, font_name: str, size_pt: float, ea_font_name: str | None = None) -> bool:
    """여백을 뺀 글자 영역에 text가 다 들어가는가. 높이가 사용 높이의 1.05배를 넘으면 넘침."""
    if not text.strip():
        return True
    w = frame.w - frame.inset_l - frame.inset_r
    h = frame.h - frame.inset_t - frame.inset_b
    if w <= 0 or h <= 0:
        return False
    return measure_height(text, font_name=font_name, size_pt=size_pt, width_emu=w,
                          ea_font_name=ea_font_name) <= h * _OVERFLOW_TOLERANCE
