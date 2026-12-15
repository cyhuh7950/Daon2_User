"""슬라이드·동영상 계획에서 소스에 없는 이야기를 지어낸 장과 숫자를 지어낸 제목을 가려낸다(2026-12-15 실제 화면).

모델이 드물게 소스와 무관한 장(「청약철회, 전화 10초·모바일 20초면 가능」)이나 덱 전체를 지어내고 있는 근거 번호까지 붙인다. 장에 보이는 한국어
낱말이 소스에 얼마나 있는지로 가린다. 실제 모델 답 968장에서 지어낸 장은 0~57%, 낱말이 여덟 이상인 바른 장은 53% 이상이었고, 겹치는 구간의 지어낸 장은 근거 번호가 모두 가짜였다.
바른 장을 빼는 것이 더 나쁘므로 풀어 쓴 낱말이 많을 수 있는 짧은 소스, 말투를 지시한 생성, 다른 말로 된 소스, 다른 말로 쓴 장은 판단하지 않는다.
"""
from __future__ import annotations

import re
from typing import Any, Callable, Collection, Iterator, Mapping

from .studio_context_builder import ContextPack

Grounded = Callable[[Mapping[str, Any]], tuple[Mapping[str, Any], int]]
SOURCE_MIN = 500  # 소스의 한글 글자 수
WORDS_MIN = 8  # 이보다 적으면 「마지막 장면」처럼 소스에 없는 말로 쓴 바른 장과 가릴 수 없다(제목의 숫자까지 지어냈을 때만 본다)
SHARE_MIN = 0.4
SHARE_UNCITED = 0.7  # 근거 번호를 댔는데 모두 없는 번호일 때
KOREAN_MIN = 0.5  # 기술 문서는 한국어라도 영문이 많다
TITLE_MAX = 30
_WORD = re.compile(r"[가-힣]{2,}")
_SENTENCE = re.compile(r"(?<=[.!?。])\s+")
# 크기를 말하는 단위만 본다. 「4단계」·「2개 기준」은 항목 수를 센 말이고 「2026년」은 날짜를 줄인 말이라 소스에 그대로 없어도 된다.
_AMOUNT = re.compile(r"(?<![\d.,])(\d[\d,]*(?:\.\d+)?)\s*(시간|분(?![기야류의할석리량])|초(?![기안과등보])|개월|퍼센트|%|명|인|[천만억]\s?원|백만\s?원|원(?![칙인본]))")
_BARE = re.compile(r"(?<![\d.,])(\d[\d,]*(?:\.\d+)?)(?![\d.,]*\d|[ \t]*[가-힣%A-Za-z])")  # 단위 없이 적힌 숫자(표 머리에만 단위가 있거나 생략한 것)
_MARK = re.compile(r"(?m)^\s*(?:\d{1,3}[.)](?!\d)|-\s*\d{1,3}\s*-)")  # 「10. 검수」 같은 항목 번호와 「- 20 -」 같은 쪽 번호
_SAME_UNIT = {"퍼센트": "%", "인": "명"}


def _strings(value: object) -> Iterator[str]:
    if isinstance(value, str):
        yield value
    elif isinstance(value, Mapping):
        for one in value.values():
            yield from _strings(one)
    elif isinstance(value, (list, tuple)):
        for one in value:
            yield from _strings(one)


def _number(text: str) -> str:
    plain = text.replace(",", "")
    return plain.rstrip("0").rstrip(".") if "." in plain else plain


def _amounts(text: str) -> set[tuple[str, str]]:
    return {(_number(number), _SAME_UNIT.get(unit, re.sub(r"\s", "", unit))) for number, unit in _AMOUNT.findall(text)}


def _hangul(text: str) -> int:
    return len(re.findall(r"[가-힣]", text))


def _korean(text: str) -> bool:
    return _hangul(text) >= max(1, sum(map(str.isalpha, text)) * KOREAN_MIN)


def _plain_title(row: Mapping[str, Any], backed: Callable[[str], bool]) -> str | None:
    """지어낸 숫자가 든 제목 대신 쓸 글: 항목 이름을 들어가는 데까지 이은 것, 없으면 말하는 글의 첫 문장."""
    items = row["items"] if isinstance(row.get("items"), list) else []
    names = [str(item.get("title") or "").strip() if isinstance(item, Mapping) else "" for item in items]
    joined = ["·".join(names[:size]) for size in range(len(names), 1, -1)] if all(names) else []
    told = next((one for one in (row.get("narration"), row.get("notes")) if isinstance(one, str) and one.strip()), "")
    for text in (*joined, _SENTENCE.split(told.strip())[0].rstrip(".")):
        if 2 < len(text) <= TITLE_MAX and backed(text):
            return text
    return None


def grounding(pack: ContextPack, *, said: str = "", styled: bool = False, titles: Collection[str] = ()) -> Grounded:
    """(지어낸 장을 빼고 지어낸 제목을 바꾼 계획, 그런 장 수)를 주는 함수. said는 사용자 지시(거기 쓴 말은 지어낸 말이 아니다)이고, styled는 비유·말투를
    시켰을 수 있는 자유 지시가 있다는 뜻이다. titles는 사용자가 확정한 제목이다: 장을 빼거나 제목을 바꾸지 않고 본문만 비워 뒤에서 확정한 요지로
    채우게 한다(순번으로도 짝지으므로 자리를 지킨다). 첫 장(표지)은 보지 않는다."""
    known = {passage.ref: passage.text for passage in pack.passages}
    source = "\n".join([*known.values(), said])
    flat, allowed = re.sub(r"\s", "", source), _amounts(source)
    bare = {_number(number) for number in _BARE.findall(_MARK.sub(" ", source))}
    texts = "\n".join(known.values())
    readable = not styled and _korean(texts) and _hangul(texts) >= SOURCE_MIN
    translated = any(not _korean(text) for text in known.values() if sum(map(str.isalpha, text)) >= 100)  # 옮겨 쓸 만한 다른 말 구간이 있다
    fixed = {title.strip() for title in titles}

    def backed(text: str) -> bool:
        return all(amount in allowed or amount[0] in bare for amount in _amounts(text))

    def made_up(row: Mapping[str, Any], refs: list[str], headline: str) -> bool:
        words = _WORD.findall(" ".join(_strings([headline, row.get("items"), row.get("table"), row.get("chart")])))
        if len(words) < (WORDS_MIN if backed(headline) else 2):
            return False
        found = sum(any(word[:size] in flat for size in range(2, len(word) + 1)) for word in words)
        return found < len(words) * (SHARE_UNCITED if refs and not any(ref in known for ref in refs) else SHARE_MIN)

    def check(data: Mapping[str, Any]) -> tuple[Mapping[str, Any], int]:
        key = next((key for key in ("slides", "scenes") if isinstance(data.get(key), list) and data[key]), None)
        if not readable or key is None:
            return data, 0
        kept: list[Any] = data[key][:1]
        strange = 0
        for row in data[key][1:]:
            if not isinstance(row, Mapping):
                kept.append(row)
                continue
            refs = [ref for ref in row["refs"] if isinstance(ref, str)] if isinstance(row.get("refs"), list) else []
            cited = "\n".join(known[ref] for ref in refs if ref in known)
            headline = row.get("headline") if isinstance(row.get("headline"), str) else ""
            if not _korean(cited) if cited else translated:
                kept.append(row)
            elif made_up(row, refs, "" if headline.strip() in fixed else headline):
                strange += 1
                if fixed:
                    kept.append({"headline": headline, "items": [], "refs": refs})
            elif not fixed and not backed(headline):
                strange += 1
                kept.append({**row, "headline": _plain_title(row, backed) or headline})
            else:
                kept.append(row)
        return ({**data, key: kept}, strange) if strange else (data, 0)
    return check
