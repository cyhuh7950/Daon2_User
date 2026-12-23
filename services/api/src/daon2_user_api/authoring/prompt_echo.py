"""모델이 쓴 장표 글에 작성 지시가 섞였는지 가린다.

정해 둔 금칙어를 찾는 것이 아니라 실제로 보낸 지시문과 대조한다. 두 가지를 본다.
1) 글자 수 한도: 지시문이 준 글자 수를 한도로 말한다("설명 30자 이하로 맞추었습니다"). 근거가 같은 대상에 같은 글자 수를
   말하면("게시판 제목은 30자 이하") 사업 내용이므로 섞인 것이 아니다.
2) 문장 옮김: 지시문과 띄어쓰기·부호를 뺀 `RUN`자 이상이 이어서 같고 근거에는 없다.
모델을 부르지 않는 순수 함수."""
from __future__ import annotations

import re
from typing import Iterable, Mapping

RUN = 12
_NEAR = 24  # 근거에서 글자 수와 그 대상이 떨어져도 되는 거리(글자)
_LENGTH = re.compile(r"(?<![\d.,제])(\d{1,3})\s*자(?=$|[^가-힣]|(?:이하|이내|미만|까지|로|를|을|씩|만|안)(?![가-힣]*리))")
_GIVEN = re.compile(r"((?:\d{1,3}/)*\d{1,3})\s*자(?![가-힣])")  # "30자", 항목 수별 상한 "16/40자"
_LIMIT = re.compile(r"\s*(?:이하|이내|미만|까지|안으로|안에|제한|예산|를\s*(?:넘|지)|로\s*(?:맞|제한|줄))")
_JOSA = re.compile(r"(?<=[가-힣]{2})(?:으로|에는|에서|은|는|이|가|을|를|의|도|에)$")


def _subjects(before: str) -> list[str]:
    """글자 수 바로 앞 세 낱말의 줄기(한 글자 낱말은 뺀다)."""
    words = re.findall(r"[가-힣A-Za-z]+", before)[-3:]
    return [stem for stem in (_JOSA.sub("", word) for word in words) if len(stem) >= 2]


def _letters(text: str) -> str:
    return re.sub(r"[\W_]+", "", text).lower()


class PromptGuard:
    """instructions: 보낸 지시문(데이터 블록 제외), allowed: 장표에 써도 되는 글(근거·사업 개요 등)."""

    def __init__(self, instructions: str, allowed: Iterable[str]) -> None:
        self._allowed = [str(text) for text in allowed if text]
        self._numbers = {number for found in _GIVEN.findall(instructions) for number in found.split("/")}
        self._pairs = {(stem, match.group(1)) for match in _LENGTH.finditer(instructions)
                       for stem in _subjects(instructions[max(0, match.start() - 20):match.start()])[-1:]}
        plain = _letters(instructions)
        self._runs = {plain[at:at + RUN] for at in range(len(plain) - RUN + 1)}
        self._known = "\n".join(_letters(text) for text in self._allowed)

    def _in_evidence(self, number: str, subjects: list[str]) -> bool:
        for text in self._allowed:
            for match in _LENGTH.finditer(text):
                near = text[max(0, match.start() - _NEAR):match.end() + _NEAR]
                if match.group(1) == number and (not subjects or any(stem in near for stem in subjects)):
                    return True
        return False

    def copied(self, text: str) -> str | None:
        """섞인 부분(없으면 None)."""
        text = str(text or "")
        for match in _LENGTH.finditer(text):
            number, subjects = match.group(1), _subjects(text[:match.start()])
            told = _LIMIT.match(text, match.end()) or (subjects and (subjects[-1], number) in self._pairs)
            if number in self._numbers and told and not self._in_evidence(number, subjects):
                return text[max(0, match.start() - 10):match.end() + 6].strip()
        plain = _letters(text)
        for at in range(len(plain) - RUN + 1):
            run = plain[at:at + RUN]
            if run in self._runs and run not in self._known:
                return run
        return None

    def copied_body(self, slide: Mapping[str, object]) -> str | None:
        """장표에 보이는 글(항목·표·차트)에 섞인 부분."""
        parts: list[object] = [item.get(key) for item in slide.get("items") or [] for key in ("value", "title", "text")]  # type: ignore[attr-defined, union-attr]
        table, chart = slide.get("table"), slide.get("chart")
        if isinstance(table, Mapping):
            parts += [cell for row in [table["columns"], *table["rows"]] for cell in row]
        if isinstance(chart, Mapping):
            parts += [*chart["categories"], *(series["name"] for series in chart["series"])]
        return next((found for part in parts if part and (found := self.copied(str(part)))), None)
