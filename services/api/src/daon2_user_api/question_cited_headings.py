"""문서로 답할 때, 묻지 않은 대상의 제목 아래 있는 근거를 인용에서 뺀다(M09).

약관에는 「10. 손가락의 장해」·「11. 발가락의 장해」처럼 대상만 다르고 문장이 같은 기준이 이어진다. 모델은 손가락을 물어도 발가락 기준이 든 쪽을
함께 인용했고, 지시문으로는 줄지 않았다. 답을 바꾸지 않고, 물은 대상의 제목 아래에서 같은 문장을 찾은 근거가 있을 때만 뺀다.
"""
from __future__ import annotations

import re
from collections.abc import Mapping

from .document_understanding_adapter import _evidence_anchors
from .question_answering import cited_anchors

_HEADING = re.compile(r"(?m)^(?:\[[^\]\n]*\][ \t]*)?\d{1,2}[.)][ \t]*([가-힣]{1,8})의[ \t]+([가-힣]{2,6})[ \t]*$")
_SENTENCE = re.compile(r"(?<=[.。!?])\s+|\n+")
_SAME = 0.5  # 답 문장의 글자 묶음이 이만큼 들어 있으면 그 자리가 뒷받침한다고 본다(실제 답: 맞는 자리 0.63 이상, 다른 자리 0.23 이하)

Heading = tuple[str, str]


def _grams(text: str) -> set[str]:
    letters = re.sub(r"[^가-힣A-Za-z0-9]", "", text)
    return {letters[at:at + 3] for at in range(len(letters) - 2)}


def _sections(text: str) -> list[tuple[Heading | None, set[str]]]:
    """제목마다 그 아래 글. 첫 제목 앞의 글은 무엇의 기준인지 알 수 없어 None이다."""
    found = list(_HEADING.finditer(text))
    ends = [item.start() for item in found[1:]] + [len(text)]
    before = text[:found[0].start()] if found else text
    return [(None, _grams(before)), *(((item[1], item[2]), _grams(text[item.end():end])) for item, end in zip(found, ends))]


def on_subject_citations(question: str, answer: str, cited: tuple[str, ...], texts: Mapping[str, str]) -> tuple[str, ...]:
    """인용 가운데 답의 모든 문장을 다른 대상의 제목 아래에서만 뒷받침하고, 물은 대상의 근거가 같은 문장을 대신하는 것을 뺀다."""
    sections = {item: _sections(texts.get(item, "")) for item in cited}
    asked = {heading for parts in sections.values() for heading, _ in parts if heading and heading[0] in question}
    # 「손의 장해」와 「손가락의 장해」가 함께 있으면 긴 이름이 물은 대상이다.
    asked = {heading for heading in asked if not any(heading[0] != other[0] and heading[0] in other[0] for other in asked)}
    if len(asked) != 1:
        return cited
    [subject] = asked
    sentences = [grams for grams in map(_grams, _SENTENCE.split(answer)) if len(grams) >= 8]
    places: dict[str, dict[int, set[Heading | None]]] = {}
    for item, parts in sections.items():
        for at, grams in enumerate(sentences):
            headings = {heading for heading, body in parts if len(grams & body) >= _SAME * len(grams)}
            if headings:
                places.setdefault(item, {})[at] = headings
    covered = {at for found in places.values() for at, headings in found.items() if subject in headings}

    def elsewhere(item: str) -> bool:
        found = places.get(item, {})
        return bool(found) and found.keys() <= covered and all(
            heading is not None and heading != subject and heading[1] == subject[1] for headings in found.values() for heading in headings)

    kept = tuple(item for item in cited if not elsewhere(item))
    values = _evidence_anchors(answer) & cited_anchors(texts.get(item, "") for item in cited)
    return kept if values <= cited_anchors(texts.get(item, "") for item in kept) else cited
