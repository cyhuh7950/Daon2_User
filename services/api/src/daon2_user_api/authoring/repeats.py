"""F8-06: 장마다 따로 쓰는 제안서에서 앞 소목차 설명의 되풀이와 본문에 섞인 작성 상황 설명(군말)을 찾는다. 모델을 부르지 않는 순수 함수.

되풀이는 문장의 낱말(앞 두 글자)이 앞 소목차 하나에 거의 다 들어 있을 때다. 실서버 제안서 4건의 문장으로 기준값을 정했다.
"""
from __future__ import annotations

import re
from typing import Callable, Iterable

from .diff import split_sentences

REPEATED = 0.8  # 문장 낱말 중 앞 소목차 하나에 이미 있는 비율
_LEAST = 4  # 이보다 낱말이 적은 문장은 판정하지 않는다
_WORD = re.compile(r"[가-힣]{2,}|[A-Za-z]{2,}|\d+")
_COMMON = frozenset("이 제안 이후 위해 위한 통해 대한 각각 다음 먼저 그다 그리 이어 있다 한다 하며 하고 정한 정리 진행 수행 제공 다룬 다룹".split())
STAGE_TITLE = re.compile(r"단계|일정|절차|방법론|phase|schedule|delivery", re.I)

# 이 절은 …을 정리한다 / 다룬다: 내용 없이 문서를 소개하는 문장
_LINKED = r"(?:(?!하고|하며|하여|되고|되며)[^,])"  # 이어지는 서술이 없는 짧은 문장만(실제 내용이 든 문장은 남긴다)
_INTRO = re.compile(rf"^(?:이|본)\s*(?:절|소목차|문단)(?:은|는|에서는|에서)\s{_LINKED}{{0,50}}(?:정리|설명|기술|제시|소개|다루|다룬|다룹|담는|담습).{{0,8}}[.。]?$"
                    r"|^(?:이|본)\s*(?:문서|제안서)(?:은|는)\s.*작성(?:되었|됐|하였|했).{0,3}[.。]?$")
# 모델에 준 작성 지시가 본문으로 샌 문장
_STYLE = re.compile(r"(?:처럼\s*역할로|수행\s*계획으로)\s*표현(?:한다|합니다)"
                    r"|(?:성과|경고|단정)[^.]{0,20}\s표현(?:은|을)\s*(?:쓰지|사용하지)\s*않"
                    r"|^(?:항목|문장|서술|표현)\s?(?:기준|방식)?(?:은|는)\s[^.]{0,12}병렬적으로\s*(?:정리|서술|기술)")
_MARK = re.compile(r"^\s*[-•·*▪]\s+")
_NUMBER = re.compile(r"\d+(?:[.,]\d+)*")
# 자료가 없어 비워 둔다는 작성 상황 설명
_GAP = re.compile(
    r"(?:미결|확정되지\s*않은\s*상태|정해지지\s*않은\s*(?:항목|상태))(?:로|으로)\s*(?:남|둔|두)(?!\S*\s*않)"
    r"|(?:RFP|제안요청서|참고\s*(?:제안서|자료)|원문|제공된\s*자료)\s*구간(?!별)"
    r"|(?:현황|배경)(?:은|는|을|를)\s*(?:이\s*문단에서\s*)?(?:반영|기술|기재|포함|다루|작성)하?지\s*않"
)


def _words(text: str) -> set[str]:
    return {word[:2] for word in _WORD.findall(text.lower())} - _COMMON


def repeated_sentences(text: str, earlier: Iterable[str]) -> list[str]:
    """text의 문장 중 앞 소목차 하나(earlier의 한 항목)에 이미 거의 다 쓴 문장."""
    known = [(words, set(_NUMBER.findall(other))) for other in earlier if (words := _words(other))]
    found = []
    for sentence in split_sentences(text):
        words = _words(sentence)
        numbers = set(_NUMBER.findall(sentence))  # 앞에 없던 숫자는 새 내용이다
        if len(words) >= _LEAST and any(len(words & other) >= REPEATED * len(words) and numbers <= seen for other, seen in known):
            found.append(sentence)
    return found


def split_notes(text: str) -> tuple[str, list[str]]:
    """(군말을 뺀 본문, 미결 목록으로 옮길 문장). 숫자가 든 문장은 요구 내용일 수 있어 그대로 둔다. 뺄 것이 없으면 text 그대로."""
    notes: list[str] = []

    def keep(sentence: str) -> bool:
        if re.search(r"\d", sentence):
            return True
        if _GAP.search(sentence):
            notes.append(sentence)
            return False
        return not (_INTRO.match(_MARK.sub("", sentence)) or _STYLE.search(sentence))
    return _filtered(text, keep), notes


def _filtered(text: str, keep: Callable[[str], bool]) -> str:
    """keep인 문장만 남긴 글. 줄(글머리표)은 그대로 두고, 뺄 것이 없는 줄은 고치지 않는다."""
    out = []
    for line in text.split("\n"):
        sentences = split_sentences(line)
        left = [sentence for sentence in sentences if keep(sentence)]
        if len(left) == len(sentences):
            out.append(line)
        elif left:
            mark = _MARK.match(line)
            rest = " ".join(left)
            out.append(mark.group(0) + rest if mark and not _MARK.match(rest) else rest)
    return "\n".join(out)
