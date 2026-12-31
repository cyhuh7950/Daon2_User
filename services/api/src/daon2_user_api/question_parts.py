"""한 질문에 물은 것이 여럿일 때 나누어, 확인된 근거에 그대로 적힌 것이 있는지 본다.

부분 승인 문서에서 하나는 확인된 쪽에, 다른 하나는 제외된 쪽에 있으면 모델이 전체를 「근거 부족」으로 돌려주곤 한다.
물은 말이 같은 대상의 근거 한 문장에 모두 적혀 있을 때만 확인된 것으로 본다. 말이 다르면 확인되지 않은 것으로 두고 지금처럼 답하지 않는다.
모델이 모자라다고 한 답이므로 모델의 글을 쓰지 않고, 모델이 고른 근거 문장을 그대로 보인다. 뜻이 뒤집히거나 대상이 바뀐 글이 나가지 않는다."""

from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass
from functools import lru_cache
from typing import Collection, Iterable, Sequence

from .document_coverage import CANNOT_ANSWER
from .document_understanding_adapter import _evidence_anchors

_ASKING = re.compile(r"(?:알려|말해|설명|정리|주세|주십|주시|주고|해\s?주|무엇|무슨|뭐|얼마|언제|어디|누구|누가|누굴|어떻|어떤|어느|며칠|몇|되[나는]|인가|있[나는고으]|하나요|각각|함께|모두|같이|궁금|표로|그리고|및$|또)")
_JOINED = re.compile(r"(?:와|과|하고|이고|이며|있고|있으며|시고|주고|랑|[,，])$")
_NOT_JOINED = re.compile(r"(?:결과|효과|성과|(?<!변)경과|초과|통과|부과|학과|일과|사과|교과|사랑|자랑|노랑|파랑)$")
_RELATED = re.compile(r"(?:관련|관한|같은|다른|비슷|달리|비교)")  # 「번호와 관련된 벌금」은 하나를 물은 것이다
_BETWEEN = re.compile(r"차이|거리|비교|합계|합산|합은|합을|더한|더하|모두 더|관계(?!자|기관|법|없)|사이|비율[은이을]|총액[은이을]")  # 둘을 견주거나 더한 것 하나를 묻는다
_PARTICLE = re.compile(r"(?:으로는|에서는|에게는|에는|에게|에서|으로|까지|부터|이나|하고|이랑|랑|은|는|이|가|을|를|의|에|도|로|와|과)$")
_ENDING = re.compile(r"(?:이었습니다|입니다|합니다|됩니다|있습니다|이며|이고|이다)$")
_COUNTED = re.compile(r"(?<!\d)(\d[\d,]*)([가-힣])")
_REST = f"그 밖에 물은 내용: {CANNOT_ANSWER}."
UNCONFIRMED_VALUE_NOTICE = "계산한 값처럼 문서로 확인되지 않은 값은 적지 않았습니다. 문서에 적힌 관련 내용은 다음과 같습니다."
QUOTED_LINES = 6
PART_RULE = (
    "Your previous answer said the evidence is insufficient for the whole question, but the question asks for several things and the supplied evidence states at least this part: {parts}. "
    "Answer that part from the evidence with cited_chunk_ids and insufficient=false. For every other part write only this sentence and nothing else about it: 「" + CANNOT_ANSWER + ".」"
)


@dataclass(frozen=True, slots=True)
class Part:
    text: str
    subject: str  # 무엇에 대한 것인가(이름의 첫 낱말). 뒤 부분이 대상을 따로 말하지 않으면 앞의 대상을 잇는다
    owner: str  # 대상의 전체 이름(「물빛회관」)
    words: tuple[str, ...]

    def lines_in(self, text: str) -> tuple[str, ...]:
        """물은 말이 모두 있는 근거 문장. 대상 이름은 그 문장이나 바로 위 제목에 있어야 한다(한 쪽에 두 대상이 있으면 남의 값을 고르지 않게).
        「60회」를 물었는데 「84회」도 있는 문장은 어느 쪽 값인지 알 수 없어 뺀다. 문장에 대상 이름이 다 적혀 있지 않으면 제목을 함께 보인다."""
        rows = [(heading, line) for heading, line in evidence_lines(text) if self.named_in(line) and not self._mixed(line)]
        full = [line for _heading, line in rows if _has(line, self.owner)]
        return tuple(full or [f"[{heading}] {line}" for heading, line in rows if self.subject and _has(heading, self.subject)])

    def named_in(self, text: str) -> bool:
        return all(_has(text, word) for word in self.words)

    def _mixed(self, line: str) -> bool:
        counts = dict(found.groups()[::-1] for word in self.words if (found := _COUNTED.match(word)))
        return bool(counts) and any(counts.get(unit, number) != number for number, unit in _COUNTED.findall(_squash(line)))


@lru_cache(maxsize=64)
def _sentences(text: str) -> tuple[str, ...]:
    return tuple(item.strip() for item in re.split(r"\n|(?<=[.。])\s+", text) if item.strip())


_MARK = re.compile(r"^(?:\[[^\]\n]{1,160}\]\s*)+")  # 근거 글 앞에 붙인 문서 이름·쪽 표시
_WHOLE = re.compile(r"[다오요][.。]$")
_BLOCK = re.compile(r"\n\s*\n|\n(?=\s*(?:[-*•·]|\d+[.)])\s)|\n(?=[^\n]*\|)|(?<=\|)\s*\n")


@lru_cache(maxsize=64)
def evidence_lines(text: str) -> tuple[tuple[str, str], ...]:
    """(바로 위 제목, 근거 문장). 원문이 줄을 바꾼 문장은 이어 붙이고, 앞이 끊긴 문장은 조건이 빠질 수 있어 뺀다. 표의 줄은 머리글 없이 뜻을 알 수 없어 뺀다."""
    found: dict[str, str] = {}
    heading, broken = "", False
    for block in _BLOCK.split(_MARK.sub("", text)):
        if "|" in block:
            continue
        for item in re.split(r"(?<=[다오요][.。])\s+", " ".join(block.split())):
            if not item:
                continue
            if _WHOLE.search(item):
                if not broken:
                    found.setdefault(item, heading)
                broken = False
            elif len(item) <= 60:
                heading, broken = item, False
            else:
                heading, broken = "", True  # 긴 제목이거나 끊긴 문장이다. 앞 제목을 잇지 않고 다음 문장은 싣지 않는다
    return tuple((heading, line) for line, heading in found.items())


def quoted_evidence(question: str, values: Collection[str], cited_texts: Iterable[str]) -> str:
    """근거에 없는 값(계산한 금액 따위) 때문에 답을 만들지 못했을 때, 모델이 고른 값이 적힌 근거 문장을 그대로 옮긴 글. 없으면 빈 글."""
    wanted = set(values) - _evidence_anchors(question)
    lines = dict.fromkeys(f"[{heading}] {line}" if heading else line for text in cited_texts for heading, line in evidence_lines(text) if _evidence_anchors(line) & wanted)
    return "\n".join([UNCONFIRMED_VALUE_NOTICE, *(f"- {line}" for line in list(lines)[:QUOTED_LINES])]) if lines else ""


def _has(text: str, word: str) -> bool:
    if not word:
        return True
    squashed = _squash(text)
    return re.search(r"(?<!\d)" + re.escape(word), squashed) is not None if word[0].isdigit() else word in squashed


@lru_cache(maxsize=1024)
def _squash(text: str) -> str:
    return re.sub(r"\s+", "", unicodedata.normalize("NFKC", text)).casefold()


def _word(token: str) -> str:
    token = re.sub(r"[^\w]+", "", token)
    short = _PARTICLE.sub("", token)
    return _squash(short if len(short) > 1 else token)


def _supported(sentence: str, text: str) -> bool:
    """모델 문장의 낱말이 모두 그 근거 문장에 있는가. 모델이 어느 근거 문장을 답으로 골랐는지 이것으로 안다."""
    words = [_word(_ENDING.sub("", re.sub(r"[^\w,]+", "", token))) for token in sentence.split()]
    return all(_has(text, word) for word in words if word)


def question_parts(question: str) -> tuple[Part, ...]:
    if _BETWEEN.search(question):
        return ()
    groups: list[list[str]] = []
    for sentence in re.split(r"[.?!。？！\n]+", unicodedata.normalize("NFKC", question)):
        current: list[str] = []
        tokens = sentence.split()
        for at, token in enumerate(tokens):
            if _ASKING.match(token) or (at and tokens[at - 1] == "몇"):  # 「몇 번이고」의 단위도 묻는 말이다
                if _JOINED.search(token) or token in ("및", "그리고"):
                    groups.append(current)
                    current = []
                continue
            current.append(token)
            if _JOINED.search(token) and not _NOT_JOINED.search(token) and not _RELATED.match(" ".join(tokens[at + 1:at + 2])):
                groups.append(current)
                current = []
        groups.append(current)
    if groups and len(groups[0]) == 1:  # 「어린이와 성인의 입장료」「60회와 84회 지급금」은 뒤의 것 하나를 물은 것일 수 있다
        return ()
    parts: list[Part] = []
    for group in groups:
        owner = max((at for at, token in enumerate(group) if token.endswith("의") and len(token) > 2), default=-1)
        words = tuple(word for token in group[owner + 1:] if len(word := _word(token)) > 1)
        if not words:
            continue
        subject = _word(group[0]) if owner >= 0 else parts[0].subject or parts[0].words[0] if parts else ""
        full = "".join(_word(token) for token in group[:owner + 1]) if owner >= 0 else parts[0].owner or subject if parts else ""
        text = re.sub(r"[,，]$", "", " ".join(group))
        parts.append(Part(_PARTICLE.sub("", text), subject, full, words))
    return tuple(parts)


def covered_parts(question: str, texts: Sequence[str]) -> tuple[str, ...]:
    """물은 것이 둘 이상일 때, 한 근거에 그대로 적힌 것."""
    parts = question_parts(question)
    return tuple(part.text for part in parts if any(part.lines_in(text) for text in texts)) if len(parts) > 1 else ()


def confirmed_part_answer(question: str, answer: str, cited_texts: Iterable[str]) -> str:
    """모델이 근거 부족으로 표시한 답이 확인된 부분을 답했으면, 그 부분의 근거 문장을 그대로 적은 글. 없으면 빈 글."""
    parts, texts = question_parts(question), tuple(cited_texts)
    if len(parts) < 2:
        return ""
    plain = re.sub(rf"(?:이며|이고|이지만|이나),?\s+(?=[^.。\n]*{CANNOT_ANSWER})", "입니다. ", answer)
    kept: list[str] = []
    answered: set[Part] = set()
    for sentence in dict.fromkeys(_sentences(plain)):
        for part in (part for part in parts if part.named_in(sentence)):
            lines = [line for text in texts for line in part.lines_in(text) if _supported(sentence, f"{line} {part.text}")]
            if lines:
                answered.add(part)
                kept += [line for line in lines if line not in kept]
    if not kept:
        return ""
    return "\n".join(kept) + ("" if len(answered) == len(parts) else f"\n\n{_REST}")
