"""F8-06: 참고 제안서의 수행 단계 수와 작성 본문의 단계 수 대조. 모델을 부르지 않는 순수 함수.

합성 평가에서 기존 제안서가 세 단계(three-phase)인데 장마다 따로 쓰면서 '두 단계로 구성', '넷째·다섯째 단계'가 섞였다.
판정은 오탐을 줄이려고 분명한 표현만 본다: 개수는 고유어 수사('세 단계', '세 개 단계'), 차례는 서수('넷째 단계',
'네 번째 단계', 붙여 쓴 숫자 '4단계'). '단계적으로'·'각 단계' 같은 말은 보지 않는다.
"""
from __future__ import annotations

import re
from typing import Iterable

_NATIVE = {"두": 2, "세": 3, "네": 4, "다섯": 5, "여섯": 6, "일곱": 7}
_ORDINAL = {"첫째": 1, "둘째": 2, "셋째": 3, "넷째": 4, "다섯째": 5, "여섯째": 6, "일곱째": 7}
_ENGLISH = {"one": 1, "two": 2, "three": 3, "four": 4, "five": 5, "six": 6, "seven": 7}

_COUNT_KO = re.compile(r"(?<![가-힣])(두|세|네|다섯|여섯|일곱)\s*(?:개\s*)?단계(?![가-힣]*적)")
_ORDINAL_KO = re.compile(r"(?<![가-힣])(첫째|둘째|셋째|넷째|다섯째|여섯째|일곱째)\s*단계")
_NTH_KO = re.compile(r"(?<![가-힣])(첫|두|세|네|다섯|여섯|일곱)\s*번째\s*단계")
_DIGIT_KO = re.compile(r"(?<!\d)([1-9])단계")
_COUNT_EN = re.compile(r"\b(two|three|four|five|six|seven)[- ]phase", re.I)
_PHASE_EN = re.compile(r"\bphase\s+(one|two|three|four|five|six|seven|[1-9])\b", re.I)
_NTH_NATIVE = {"첫": 1, "두": 2, "세": 3, "네": 4, "다섯": 5, "여섯": 6, "일곱": 7}


def _counts(text: str) -> set[int]:
    return {_NATIVE[m.group(1)] for m in _COUNT_KO.finditer(text)} | {_ENGLISH[m.group(1).lower()] for m in _COUNT_EN.finditer(text)}


def _max_ordinal(text: str) -> int:
    found = [_ORDINAL[m.group(1)] for m in _ORDINAL_KO.finditer(text)]
    found += [_NTH_NATIVE[m.group(1)] for m in _NTH_KO.finditer(text)]
    found += [int(m.group(1)) for m in _DIGIT_KO.finditer(text)]
    for m in _PHASE_EN.finditer(text):
        word = m.group(1).lower()
        found.append(int(word) if word.isdigit() else _ENGLISH[word])
    return max(found, default=0)


def reference_stage_count(texts: Iterable[str]) -> int | None:
    """참고 자료가 개수 표현('세 단계', 'three-phase')으로 밝힌 단계 수. 없거나 서로 다르거나 더 큰 차례가 있으면 None.
    서수만으로는 정하지 않는다('2단계 인증'·'1단계 사업' 같은 무관한 표현이 흔하다)."""
    joined = "\n".join(texts)
    counts = _counts(joined)
    if len(counts) != 1:
        return None
    count = next(iter(counts))
    return count if _max_ordinal(joined) <= count else None


def stage_conflicts(paragraphs: Iterable[str], expected: int | None) -> list[int]:
    """expected 단계와 다른 개수를 말하거나 expected보다 큰 차례를 말하는 문단 번호(0부터)."""
    if expected is None:
        return []
    return [index for index, text in enumerate(paragraphs)
            if any(count != expected for count in _counts(text)) or _max_ordinal(text) > expected]
