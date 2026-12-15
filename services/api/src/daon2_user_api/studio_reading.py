"""소리로 읽는 글(speech)이 화면·자막에 보이는 글과 같은 내용인지 본다.

모델은 숫자를 읽는 대로 풀어 적으라는 speech에 가끔 요약이나 전혀 다른 문장을 적는다(2026-12-15 실제 동영상: 자막 259자에 소리는 한 문장).
그대로 합성하면 자막과 소리가 다르므로, 숫자·영문·기호를 읽는 법만 다를 때 speech를 쓰고 아니면 보이는 글을 읽게 한다.
읽는 법을 모르는 글은 같다고 보지 않는다: 그때는 보이는 글을 읽으므로 내용은 맞는다.
"""
from __future__ import annotations

import re
from decimal import Decimal
from functools import lru_cache

from .studio_v2_types import strip_ref_labels

_PLAIN = re.compile(r"[\s.,!?·…'\"“”‘’()\[\]「」『』〈〉《》:;。、，！？]+")
_PIECE = re.compile(r"(?P<number>\d[\d,]*(?:\.\d+)?(?:\s?[십백천만억조]+)?)|(?P<minus>(?<!\w)[-−](?=\d))|(?P<latin>[A-Za-z]+)|(?P<word>[^\W\d_A-Za-z]+)|(?P<sign>[^\w\s]|_)")
_SIGNS = {"", "퍼센트", "퍼센트포인트", "프로", "포인트", "에서", "부터", "내지", "대", "당", "분의", "슬래시", "및", "와", "과", "앤드",
          "곱하기", "바이", "도", "섭씨", "주식회사", "제곱미터", "번", "항"}
_SIGNED = {"+": {"", "플러스", "더하기"}, "-": {"", "다시", "에서", "빼기"}, "−": {"", "빼기"}, "$": {"달러"}, "₩": {"원"}, "￦": {"원"}, "€": {"유로"}, "¥": {"엔"}}
_ONES = {"영": 0, "공": 0, "일": 1, "이": 2, "삼": 3, "사": 4, "오": 5, "육": 6, "륙": 6, "칠": 7, "팔": 8, "구": 9}
_COUNTS = {"하나": 1, "한": 1, "첫": 1, "둘": 2, "두": 2, "셋": 3, "세": 3, "석": 3, "넷": 4, "네": 4, "넉": 4, "다섯": 5, "여섯": 6,
           "일곱": 7, "여덟": 8, "아홉": 9}
_TENS = {"열": 10, "스물": 20, "스무": 20, "서른": 30, "마흔": 40, "쉰": 50, "예순": 60, "일흔": 70, "여든": 80, "아흔": 90}
_UNITS = {"십": 10, "백": 100, "천": 1000}
_BIG = {"만": 10 ** 4, "억": 10 ** 8, "조": 10 ** 12}
_TOKEN = re.compile(r"\d+|" + "|".join(sorted([*_ONES, *_COUNTS, *_TENS, *_UNITS, *_BIG], key=len, reverse=True)))
_LONGEST_NUMBER = 40


def _whole(text: str) -> int | None:
    """「사억팔천만」「480000천」「스물네」의 값. 수가 아니면 None."""
    total = section = 0
    last: int | None = None  # 아직 자리 말이 붙지 않은 수
    end = 0
    for found in _TOKEN.finditer(text):
        if found.start() != end:
            return None
        end, one = found.end(), found.group()
        if one in _UNITS:
            section, last = section + (1 if last is None else last) * _UNITS[one], None
        elif one in _BIG:
            total, section, last = total + ((section + (last or 0)) or 1) * _BIG[one], 0, None
        elif last is not None:
            return None
        elif one in _TENS:
            section += _TENS[one]
        else:
            last = int(one) if one.isdecimal() else _ONES.get(one, _COUNTS.get(one))
    return total + section + (last or 0) if text and end == len(text) else None


def _spelled(text: str) -> str | None:
    """「일오팔팔」 → 「1588」. 숫자를 하나씩 읽은 글이 아니면 None."""
    digits = [one if one.isdecimal() else _ONES.get(one) for one in text]
    return None if not digits or None in digits else "".join(map(str, digits))


def _value(text: str) -> Decimal | None:
    whole, point, rest = text.partition("점")
    number, fraction = _whole(whole), _spelled(rest) if point else "0"
    return None if number is None or fraction is None else Decimal(f"{number}.{fraction}")


def _joined(text: str) -> str:
    return _PLAIN.sub("", re.sub(r"(?<=\d)\.(?=\d)", "점", text))


@lru_cache(maxsize=8192)
def _reads(kind: str, found: str, said: str) -> bool:
    if kind == "latin":
        return said.lower() == found.lower() or re.fullmatch(r"[가-힣]+", said) is not None
    if kind == "sign":
        return said == found or said in _SIGNED.get(found, _SIGNS)
    if kind == "minus":
        return said in (found, "마이너스")
    number = _joined(found)
    return (_value(said) is not None and _value(said) == _value(number)) or _spelled(said) == number or (number, said) in {("10", "시"), ("6", "유")}


def reads_same(shown: str, read: str) -> bool:
    """read가 shown을 그대로 읽은 글이다. 글자는 순서대로 모두 같고 숫자는 값이 같아야 한다. 영문은 한글로, 기호는 정해진 말로 읽을 수 있다."""
    if len(read.split()) > 2 * len(shown.split()) + 2:  # 「사 업 예 산」처럼 띄운 글은 읽지 못한다
        return False
    text = _joined(read)
    ends = {0}  # 지금까지의 조각을 읽은 뒤 있을 수 있는 자리
    for piece in _PIECE.finditer(shown):
        kind, found = str(piece.lastgroup), piece.group()
        if kind == "word":
            ends = {end + len(found) for end in ends if text.startswith(found, end)}
        elif not _PLAIN.fullmatch(found):
            most = {"latin": 4 * len(found) + 2, "sign": 6, "minus": 4, "number": _LONGEST_NUMBER}[kind]
            ends = {end + size for end in ends for size in range(kind != "sign", min(most, len(text) - end) + 1)
                    if _reads(kind, found, text[end:end + size])}
        if not ends:
            return False
    return bool(text) and len(text) in ends


def spoken_form(shown: str, read: str) -> str:
    """보이는 글과 따로 읽을 글. 보이는 글을 그대로 읽으면 되면 빈 글이다. 모델이 붙인 근거 표시([S1])는 읽지 않는다."""
    plain, said = strip_ref_labels(shown), strip_ref_labels(read)
    spoken = said if reads_same(plain, said) else plain
    return "" if spoken == shown else spoken
