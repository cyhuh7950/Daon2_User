"""발표자 노트·내레이션을 청중에게 바로 말하는 문장으로 다듬는다(모델이 쓴 글에만 쓴다).

모델은 가끔 「~라고 말합니다」, 「그대로 말씀하시면 됩니다」처럼 발표자에게 이르는 말투로 쓴다. 동영상은 이 글을 그대로 소리 내어 읽는다.
사람·자료의 말을 옮긴 문장이나 절차 안내를 사실처럼 바꾸면 안 되므로, 소스와 견주어 확실할 때만 고치고 아니면 그대로 둔다.
"""
from __future__ import annotations

import re
from typing import Iterable

_END = re.compile(r"(?<=[.!?。])\s+")
ABOUT_SLIDE = re.compile(
    r"^(이|이번|본) ?(슬라이드|장|장면|그림|도식|표지|표|네 칸)(은|는|이|가|에서는|에서) "
    r".*(보여 ?(줍니다|드립니다)|설명합니다|소개합니다|정리합니다|비교합니다|안내합니다|표지입니다)[.!]?$"
    r"|^(첫 장은 )?표지(입니다|로 시작합니다)[.!]?$|(?<![A-Za-z])(before_after|icon_\w+)(?![A-Za-z])"
    r"|(?<![A-Za-z])(kpi|matrix|funnel|pyramid|hierarchy) ?(항목|도식|그림|구성)", re.I)
_QUANTITY = re.compile(r"\d|[두세네]\s?배|절반")

_ADVERB = r"(?:(?:이어|이어서|먼저|다시|함께|한 번 더|가볍게|짧게|분명히|꼭)\s+)*"
_REPORT = re.compile(
    r"^(?P<said>.+)(?P<how>라고|다고|라는 (?:점|것|사실)을|다는 (?:점|것|사실)을)\s+" + _ADVERB +
    r"(?:(?:말|설명|강조|소개|안내|정리|시작|마무리)(?:합니다|하겠습니다|해 줍니다)|말씀드립니다|덧붙입니다|덧붙여 (?:말합니다|줍니다)"
    r"|짚습니다|짚어 (?:줍니다|말합니다)|알립니다|알려 줍니다|전합니다|맺습니다)[.!]?$")
_COACH_END = r"그대로 (?:읽어서 )?(?:말씀하시면|전달하시면|전하시면|읽으시면|읽어 주시면) 됩니다[.!]?$"
_COACH = re.compile(r"^(?P<said>.+)(?P<how>[라다]는 (?:점|것|사실)을)\s+" + _COACH_END)
_COACH_ONLY = re.compile(_COACH_END)

# 소스의 그 대목이 남의 말·절차를 옮긴 글이면 노트의 「~라고 말합니다」도 사실일 수 있다
_SOURCE_QUOTES = re.compile(r"[라다]고|[라다]는 (?:주장|의견|입장|지적)|주장|말했|말한|말하|말씀|밝혔|따르면|그대로|[\"“”‘’「」]")
_QUOTED = re.compile(
    r"보고서|논문|기사[는가]|전문가|연구[는가]|연구진|관계자|담당자|위원장|대표[는가]|장관|교수|저자|[가-힣]{2,3} 씨[는가]|따르면|많은 사람|에게|(?<!함)께 |한테|[\"'“”‘’「」]"
    r"|(?:들|정부|피고|원고|일부|협회|학회|업체|회사|당국|의사|환자|시민|주민|국민|고객|쪽|측)(?:은|는|이|가) ")
_TOPIC_FIRST = re.compile(r"^\S+(?<!에)(?<!에서)[은는] (?:.* )?\S+[이가] (?!아니)\S+$")  # 「순자는 본성이 악하다고」: 앞말이 말한 사람일 수 있다
_TOPIC_THEN_SUBJECT = re.compile(r"^\S+(?<!에)(?<!에서)[은는] (?:.* )?\S+[이가] (?!아니)")  # 「세종은 백성이 글을 몰라 …겪는다고」
_UNIT = re.compile(r"(?:\d|%|\d ?[가-힣A-Za-z]{1,3})$")
_SINGLE_NOUNS = frozenset("곳것점일때날")


def _final(char: str) -> int | None:
    """한글 글자의 받침 번호(없으면 0). 한글이 아니면 None."""
    code = ord(char) - 0xAC00
    return code % 28 if 0 <= code < 11172 else None


def _is_noun(word: str, known: str) -> bool:
    """소스·이름표에서 홀로 또는 조사를 달고 쓰인 낱말인가(동사 줄기 「마시·줄이」나 잘린 「곰팡」을 가려낸다)."""
    if not word or len(word) == 1 and word not in _SINGLE_NOUNS:
        return False
    head = rf"(?<![가-힣A-Za-z0-9]){re.escape(word)}"
    if re.search(head + r"(?:을|를|은|가|의|과|와|으로|에|도)?(?![가-힣A-Za-z0-9])", known):
        return True
    return bool(re.search(head + r"이(?:다|며)(?![가-힣])", known)) and not re.search(head + r"이(?:가|를|는|의|와|면|기|려|지|게|세)", known)


def _noun_ending(said: str, how: str, known: str) -> str | None:
    """「순환이라고」 → 「순환입니다」. 명사인지 확실하지 않으면 None."""
    if said.endswith("아니"):
        return said[:-1] + "닙니다"
    plain = said[:-1] if said.endswith("이") else said
    if _UNIT.search(plain) and (plain != said or _final(plain[-1]) in (None, 0)):
        return plain + "입니다"
    if how == "라고" and re.search(r"[을를] ", said):  # 「이 현상을 온실효과라고」는 이름 붙이기다
        return None
    word = plain.split()[-1] if plain.split() else ""
    if not word or _final(word[-1]) is None:
        return None
    if plain != said:
        if _final(word[-1]) and _is_noun(word, known):
            return plain + "입니다"
        word, plain = said.split()[-1], said
    return plain + "입니다" if _final(word[-1]) == 0 and _is_noun(word, known) else None


def _verb_ending(said: str) -> str | None:
    """「전한다고」 → 「전합니다」."""
    if len(said) < 2 or (final := _final(said[-1])) is None:
        return None
    if said[-1] == "는" and _final(said[-2]):  # 먹는다 → 먹습니다
        return said[:-1] + "습니다"
    if final in (0, 4, 8):  # 크다·전한다·길다 → 큽니다·전합니다·깁니다
        return said[:-1] + chr(ord(said[-1]) - final + 17) + "니다"
    return said + "습니다"


def told_style(texts: Iterable[object]) -> bool:
    """글 여럿 가운데 절반 이상이(둘 이상) 「~라고 말합니다」 말투인가. 한두 장뿐이면 소스의 말을 옮긴 것일 수 있다."""
    written = [t.strip() for t in texts if isinstance(t, str) and t.strip()]
    count = sum(any(_REPORT.match(one) and not _QUOTED.search(one) for one in _END.split(text)) for text in written)
    return count >= 2 and count * 2 >= len(written)


def _direct(sentence: str, told: bool, source: str, known: str) -> str:
    found = _COACH.match(sentence) or (_REPORT.match(sentence) if told else None)
    if not found or _SOURCE_QUOTES.search(source) or _QUOTED.search(sentence) or (
            _TOPIC_THEN_SUBJECT if found["how"].startswith("다") else _TOPIC_FIRST).search(found["said"]):
        return sentence
    said = found["said"]
    plain = _noun_ending(said, found["how"], known) if found["how"].startswith("라") else _verb_ending(said)
    return f"{plain}." if plain else sentence


def _is_aside(sentence: str, source: str) -> bool:
    """장·그림을 소개하거나 발표자에게 이르기만 하는 문장."""
    return bool(ABOUT_SLIDE.search(sentence) or _COACH_ONLY.search(sentence) and not _SOURCE_QUOTES.search(source))


def spoken(text: object, told: bool = False, *, source: str = "", known: str = "", read: object = None) -> tuple[str, str]:
    """(다듬은 글, 다듬은 읽는 글). 이르는 말투는 바로 말하는 문장으로 바꾸고 장·그림을 소개하는 문장은 뺀다.
    source는 그 장의 근거 원문, known은 낱말을 확인할 소스 전체와 이름표다. 숫자가 든 문장은 남기고, 남는 문장이 없으면 빼지 않는다.
    읽는 글(read)은 같은 자리의 문장을 함께 고친다. 짝을 맞출 수 없으면 비워서 다듬은 글을 읽게 한다."""
    plain = text.strip() if isinstance(text, str) else ""
    aloud = read.strip() if isinstance(read, str) else ""
    written, written_aloud = _END.split(plain), _END.split(aloud)
    sentences = [_direct(one, told, source, known) for one in written]
    kept = [i for i, one in enumerate(sentences) if _QUANTITY.search(one) or not _is_aside(one, source)] or list(range(len(sentences)))
    if sentences == written and len(kept) == len(written):
        return plain, aloud
    result = " ".join(sentences[i] for i in kept)
    if not aloud or len(written_aloud) != len(written):
        return result, ""
    read_out = []
    for i in kept:
        one = written_aloud[i]
        if sentences[i] != written[i]:
            changed = _direct(one, told, source, known)
            if changed == one:
                return result, ""
            one = changed
        read_out.append(one)
    return result, " ".join(read_out)


def names_of(rows: Iterable[object]) -> str:
    """장 제목과 항목 이름표(낱말 확인용)."""
    names: list[str] = []
    for row in rows:
        if isinstance(row, dict):
            names.append(str(row.get("headline") or ""))
            items = row.get("items")
            names += [str(i.get("title") or "") for i in items if isinstance(i, dict)] if isinstance(items, list) else []
    return "\n".join(names)
