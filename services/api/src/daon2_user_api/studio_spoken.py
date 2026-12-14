"""발표자 노트·내레이션을 청중에게 바로 말하는 문장으로 다듬는다(모델이 쓴 글에만 쓴다).

모델은 가끔 「~라고 말합니다」, 「그대로 말씀하시면 됩니다」처럼 발표자에게 이르는 말투로 쓴다. 동영상은 이 글을 그대로 소리 내어 읽는다.
"""
from __future__ import annotations

import re
from typing import Iterable

_END = re.compile(r"(?<=[.!?。])\s+")
ABOUT_SLIDE = re.compile(
    r"^(이|이번|본) ?(슬라이드|장|장면|그림|도식|표지|표|네 칸)(은|는|이|가|에서는|에서) "
    r".*(보여 ?(줍니다|드립니다)|설명합니다|소개합니다|정리합니다|비교합니다|안내합니다|표지입니다)[.!]?$"
    r"|그대로 (읽어서 )?(말씀하시면|말하시면|말하면|읽으시면|읽으면|전달하시면) 됩니다[.!]?$"
    r"|^(첫 장은 )?표지(입니다|로 시작합니다)[.!]?$|(?<![A-Za-z])(before_after|icon_\w+)(?![A-Za-z])"
    r"|(?<![A-Za-z])(kpi|matrix|funnel|pyramid|hierarchy) ?(항목|도식|그림|구성)", re.I)
_QUANTITY = re.compile(r"\d|[두세네]\s?배|절반")

_CLAUSE = r"^(?P<said>.+)(?P<how>라고|다고|라는 (?:점|것|사실)을|다는 (?:점|것|사실)을)\s+"
_ADVERB = r"(?:(?:이어|이어서|먼저|다시|함께|그대로|한 번 더|가볍게|짧게|분명히|꼭|읽어서|읽고)\s+)*"
_REPORT = re.compile(
    _CLAUSE + _ADVERB + r"(?:(?:말|설명|강조|소개|안내|정리|시작|마무리)(?:합니다|하겠습니다|해 줍니다)|말씀드립니다|덧붙입니다|덧붙여 (?:말합니다|줍니다)"
    r"|짚습니다|짚어 (?:줍니다|말합니다)|알립니다|알려 줍니다|전합니다|맺습니다)[.!]?$")
_COACH = re.compile(
    _CLAUSE + _ADVERB + r"(?:말씀하시면|말하시면|말하면|말씀해 주시면|전달하시면|전하시면|설명하시면|설명해 주시면|강조하시면|소개하시면|안내하시면|읽으시면|읽어 주시면|짚어 주시면) 됩니다[.!]?$")
# 소스에 나온 사람·자료의 말을 옮긴 문장은 사실이므로 고치지 않는다
_QUOTED = re.compile(r"보고서|논문|기사|전문가|연구|관계자|담당자|위원장|대표|장관|교수|저자|씨[는가]|따르면|[\"'”’」]\s*(?:이?라고|다고)")
_KEEPS_I = re.compile(r"(어린이|젊은이|늙은이|고양이|호랑이|원숭이|종이|놀이|높이|넓이|길이|깊이|먹이|손잡이|목걸이)$")


def _final(char: str) -> int | None:
    """한글 글자의 받침 번호(없으면 0). 한글이 아니면 None."""
    code = ord(char) - 0xAC00
    return code % 28 if 0 <= code < 11172 else None


def _plain_ending(said: str, how: str) -> str | None:
    """「순환이라고」 → 「순환입니다」, 「전한다고」 → 「전합니다」. 바꿀 수 없으면 None."""
    if how.startswith("라"):
        if said.endswith("아니"):
            return said[:-1] + "닙니다"
        if re.search(r"(하|으|어|아)$", said):  # 「하라고 말합니다」는 시키는 말이다
            return None
        if said.endswith("이") and len(said) > 1 and _final(said[-2]) != 0 and not _KEEPS_I.search(said):
            said = said[:-1]
        return said + "입니다"
    if len(said) < 2 or (final := _final(said[-1])) is None:
        return None
    if said[-1] == "는" and _final(said[-2]):  # 먹는다 → 먹습니다
        return said[:-1] + "습니다"
    if final in (0, 4, 8):  # 크다·전한다·길다 → 큽니다·전합니다·깁니다
        return said[:-1] + chr(ord(said[-1]) - final + 17) + "니다"
    return said + "습니다"


def _direct(sentence: str, told: bool) -> str:
    found = _COACH.match(sentence) or (_REPORT.match(sentence) if told and not _QUOTED.search(sentence) else None)
    plain = _plain_ending(found["said"], found["how"]) if found else None
    return f"{plain}." if plain else sentence


def told_style(texts: Iterable[object]) -> bool:
    """글 여럿 가운데 절반 이상이(둘 이상) 「~라고 말합니다」 말투인가. 한두 장뿐이면 소스의 말을 옮긴 것일 수 있어 두고 본다."""
    written = [str(t).strip() for t in texts if str(t or "").strip()]
    count = sum(any(_REPORT.match(one) and not _QUOTED.search(one) for one in _END.split(text)) for text in written)
    return count >= 2 and count * 2 >= len(written)


def spoken(text: object, told: bool = False, *, read: object = None) -> tuple[str, str]:
    """(다듬은 글, 다듬은 읽는 글). 이르는 말투는 바로 말하는 문장으로 바꾸고 장·그림을 소개하는 문장은 뺀다.
    숫자가 든 문장은 남기고, 남는 문장이 없으면 빼지 않는다. 읽는 글(read)은 문장 수가 같을 때 같은 자리의 문장을 뺀다."""
    plain, aloud = str(text or "").strip(), str(read or "").strip()
    written, written_aloud = _END.split(plain), _END.split(aloud)
    sentences = [_direct(one, told) for one in written]
    spoken_aloud = [_direct(one, told) for one in written_aloud]
    kept = [i for i, one in enumerate(sentences) if _QUANTITY.search(one) or not ABOUT_SLIDE.search(one)]
    if kept and len(kept) < len(sentences):
        if len(spoken_aloud) == len(sentences):
            spoken_aloud = [spoken_aloud[i] for i in kept]
        sentences = [sentences[i] for i in kept]
    return (plain if sentences == written else " ".join(sentences)), (aloud if spoken_aloud == written_aloud else " ".join(spoken_aloud))
