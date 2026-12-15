"""슬라이드·동영상 계획에서 소스에 없는 이야기를 지어낸 장과 숫자를 지어낸 제목을 가려낸다(2026-12-15 실제 화면).

모델이 드물게 소스와 무관한 장(「청약철회, 전화 10초·모바일 20초면 가능」)이나 덱 전체를 지어내고 있는 근거 번호까지 붙인다. 장에 보이는 한국어
낱말이 소스에 얼마나 있는지로 가린다. 실제 모델 답 968장에서 지어낸 장은 0~57%, 낱말이 여덟 이상인 바른 장은 53% 이상이었고, 겹치는 구간의 지어낸 장은 근거 번호가 모두 가짜였다.
낱말로 어림한 판단이라 틀릴 수 있다. 그래서 장을 빼거나 고치지 않고, 다시 물을지와 두 답 중 어느 것이 나은지 정하는 데만 쓴다(`better_plan`).
풀어 쓴 낱말이 많을 수 있는 짧은 소스, 말투를 지시한 생성, 다른 말로 된 소스, 다른 말로 쓴 장은 판단하지 않는다.
"""
from __future__ import annotations

import re
from typing import Any, Callable, Iterator, Mapping

from .studio_context_builder import ContextPack

Grounded = Callable[[Mapping[str, Any]], tuple[int, int, int]]
SOURCE_MIN = 500  # 소스의 한글 글자 수
WORDS_MIN = 8  # 이보다 적으면 「마지막 장면」처럼 소스에 없는 말로 쓴 바른 장과 가릴 수 없다(제목의 숫자까지 지어냈을 때만 본다)
SHARE_MIN = 0.4
SHARE_UNCITED = 0.7  # 근거 번호를 댔는데 모두 없는 번호일 때
KOREAN_MIN = 0.5  # 기술 문서는 한국어라도 영문이 많다
_WORD = re.compile(r"[가-힣]{2,}")
# 크기를 말하는 단위만 본다. 「4단계」·「2개 기준」은 항목 수를 센 말이고 「2026년」은 날짜를 줄인 말이라 소스에 그대로 없어도 된다.
_AMOUNT = re.compile(r"(?<![\d.,])(\d[\d,]*(?:\.\d+)?)\s*(시간|분(?![기야류의할석리량])|초(?![기안과등보])|개월|퍼센트|%|명|인|[천만억]\s?원|백만\s?원|원(?![칙인본]))")
_BARE = re.compile(r"(?<![\d.,])(\d[\d,]*(?:\.\d+)?)(?![\d.,]*\d|[ \t]*[가-힣%A-Za-z])")  # 단위 없이 적힌 숫자(표 머리에만 단위가 있거나 생략한 것)
_MARK = re.compile(r"(?m)^[ \t]*(?:\d{1,3}[.)](?!\d)|-\s*\d{1,3}\s*-)")  # 「10. 검수」 같은 항목 번호와 「- 20 -」 같은 쪽 번호
_SAME_UNIT = {"퍼센트": "%", "인": "명"}
# 한글로 적은 수 뒤의 단위. 「이 분야」·「이 명단」·「삼분의 일」처럼 다른 낱말이 이어진 것은 아니다.
_SPELLED_UNIT = {"시간": "시간", "분": "분(?![기야류의할석리량])", "초": "초(?![기안과등보])", "개월": "(?:개월|달)", "명": "(?:명(?![단감])|사람)", "%": "퍼센트",
                 "천원": r"천\s?원", "만원": r"만\s?원", "억원": r"억\s?원", "백만원": r"백만\s?원"}
_ONES = ("", "일", "이", "삼", "사", "오", "육", "칠", "팔", "구")
_NATIVE = (("",), ("한",), ("두",), ("세", "석"), ("네", "넉"), ("다섯",), ("여섯",), ("일곱",), ("여덟",), ("아홉",))
_NATIVE_TENS = ("", "열", "스물", "서른", "마흔", "쉰", "예순", "일흔", "여든", "아흔")


def strings(value: object) -> Iterator[str]:
    if isinstance(value, str):
        yield value
    elif isinstance(value, Mapping):
        for one in value.values():
            yield from strings(one)
    elif isinstance(value, (list, tuple)):
        for one in value:
            yield from strings(one)


def _number(text: str) -> str:
    plain = text.replace(",", "")
    return plain.rstrip("0").rstrip(".") if "." in plain else plain


def _amounts(text: str) -> set[tuple[str, str]]:
    return {(_number(number), _SAME_UNIT.get(unit, re.sub(r"\s", "", unit))) for number, unit in _AMOUNT.findall(text)}


def _spelled(number: str, unit: str) -> re.Pattern[str] | None:
    """한글로 적은 같은 수를 찾는 식: ('6', '개월') → 육 개월·여섯 달·6달. 아흔아홉까지만 본다. 「이 시간」이 흔해 시간은 여덟 시간처럼만 적는 것으로 본다."""
    if unit not in _SPELLED_UNIT or not number.isdigit() or not 0 < int(number) < 100:
        return None
    tens, ones = divmod(int(number), 10)
    words = [number, *(["스무"] if number == "20" else [_NATIVE_TENS[tens] + one for one in _NATIVE[ones]])]
    if unit != "시간":
        words.append((_ONES[tens] if tens > 1 else "") + ("십" if tens else "") + _ONES[ones])
    return re.compile(rf"(?<![가-힣\d.,])(?:{'|'.join(words)})\s?{_SPELLED_UNIT[unit]}")


def _hangul(text: str) -> int:
    return len(re.findall(r"[가-힣]", text))


def _korean(text: str) -> bool:
    return _hangul(text) >= max(1, sum(map(str.isalpha, text)) * KOREAN_MIN)


def grounding(pack: ContextPack, *, said: str = "", styled: bool = False) -> Grounded:
    """(지어낸 장과 지어낸 숫자가 든 제목의 수, 있는 근거 번호를 댄 장의 수, 지어냈는데 근거 번호까지 모두 없는 번호인 장의 수)를 주는 함수.
    said는 사용자가 쓴 말(지시와 확정한 구성, 거기 쓴 말은 지어낸 말이 아니다)이고, styled는 비유·말투를 시켰을 수 있는 자유 지시가 있다는 뜻이다. 첫 장(표지)은 보지 않는다."""
    known = {passage.ref: passage.text for passage in pack.passages}
    source = "\n".join([*known.values(), said])
    flat, allowed = re.sub(r"\s", "", source), _amounts(source)
    bare = {_number(number) for number in _BARE.findall(_MARK.sub(" ", source))}
    everything = "\n".join(known.values())
    readable = not styled and _korean(everything) and _hangul(everything) >= SOURCE_MIN
    translated = any(not _korean(text) for text in known.values() if sum(map(str.isalpha, text)) >= 100)  # 옮겨 쓸 만한 다른 말 구간이 있다

    def backed(text: str) -> bool:
        return all(amount in allowed or amount[0] in bare or (spelled := _spelled(*amount)) is not None and spelled.search(source) is not None
                   for amount in _amounts(text))

    def made_up(row: Mapping[str, Any], refs: list[str], headline: str) -> bool:
        words = _WORD.findall(" ".join(strings([headline, row.get("items"), row.get("table"), row.get("chart")])))
        if len(words) < (WORDS_MIN if backed(headline) else 2):
            return False
        found = sum(any(word[:size] in flat for size in range(2, len(word) + 1)) for word in words)
        return found < len(words) * (SHARE_UNCITED if refs and not any(ref in known for ref in refs) else SHARE_MIN)

    def check(data: Mapping[str, Any]) -> tuple[int, int, int]:
        key = next((key for key in ("slides", "scenes") if isinstance(data.get(key), list) and data[key]), None)
        strange = cited = invented = 0
        for i, row in enumerate(data[key] if key else ()):
            if not isinstance(row, Mapping):
                continue
            refs = [ref for ref in row["refs"] if isinstance(ref, str)] if isinstance(row.get("refs"), list) else []
            texts = "\n".join(known[ref] for ref in refs if ref in known)
            cited += bool(texts)
            headline = row.get("headline") if isinstance(row.get("headline"), str) else ""
            if i and readable and (_korean(texts) if texts else not translated):
                odd = made_up(row, refs, headline) or not backed(headline)
                strange += odd
                invented += odd and bool(refs) and not texts
        return strange, cited, invented
    return check
