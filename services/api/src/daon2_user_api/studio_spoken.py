"""발표자 노트·내레이션이 청중에게 하는 말인지 본다(동영상은 이 글을 그대로 소리 내어 읽는다).

모델은 가끔 「~라고 말합니다」, 「그대로 말씀하시면 됩니다」처럼 발표자에게 이르는 말투로 쓴다. 이런 문장을 규칙으로 고쳐 쓰면
「피고는 계약이 무효라고 말합니다」 같은 남의 말이 사실로 바뀌므로, 글은 고치지 않고 모델에게 한 번 다시 쓰게 한다.
"""
from __future__ import annotations

import re
from typing import Any, Callable, Mapping, Sequence

_END = re.compile(r"(?<=[.!?。])\s+")
_ABOUT_SLIDE = re.compile(
    r"^(이|이번|본) ?(슬라이드|장|장면|그림|도식|표지|표|네 칸)(은|는|이|가|에서는|에서) "
    r".*(보여 ?(줍니다|드립니다)|설명합니다|소개합니다|정리합니다|비교합니다|안내합니다|표지입니다)[.!]?$"
    r"|^(첫 장은 )?표지(입니다|로 시작합니다)[.!]?$|(?<![A-Za-z])(before_after|icon_\w+)(?![A-Za-z])"
    r"|(?<![A-Za-z])(kpi|matrix|funnel|pyramid|hierarchy) ?(항목|도식|그림|구성)", re.I)
_QUANTITY = re.compile(r"\d|[두세네]\s?배|절반")
_TOLD = re.compile(
    r"(?:[라다]고|[라다]는 (?:점|것|사실)을)\s+(?:\S+\s+){0,2}(?:(?:말|설명|강조|소개|안내|정리|시작|마무리)(?:합니다|하겠습니다|해 줍니다)"
    r"|덧붙입니다|덧붙여 \S+|짚습니다|짚어 (?:줍니다|말합니다)|알려 줍니다|전합니다|맺습니다)[.!]?$")
_COACHED = re.compile(r"(?:말씀하시면|말씀해 주시면|전달하시면|설명하시면|강조하시면|소개하시면|읽어 주시면|짚어 주시면) 됩니다[.!]?$")
# 주장·증언을 적은 소스면 「~라고 말합니다」가 맞는 말이다. 다시 쓰게 하면 누가 한 말인지 흐려질 수 있다(2026-12-15 실제 모델 답).
_CLAIMS = re.compile(r"주장|증언|진술|원고|피고|따르면|[라다]고 (?:말|밝|답|했|보았|본다|전했|설명)")

REMINDER = (" 앞서 쓴 답은 notes·narration이 발표자에게 이르는 말투였습니다. 이번에는 모든 장을 빠짐없이 쓰되 "
            "'순환이라고 말합니다'가 아니라 '순환입니다'처럼 청중에게 하는 말로만 씁니다. 소스에 나온 사람이나 자료의 말은 누가 한 말인지 그대로 밝힙니다.")


def spoken_notes(notes: object) -> str:
    """발표자 노트에서 장·그림을 소개하는 문장만 뺀다. 숫자가 든 문장은 남기고, 남는 문장이 없으면 빼지 않는다."""
    text = notes.strip() if isinstance(notes, str) else ""
    return " ".join(one for one in _END.split(text) if _QUANTITY.search(one) or not _ABOUT_SLIDE.search(one)) or text


def _rows(data: Mapping[str, Any]) -> list[Mapping[str, Any]]:
    rows = data.get("slides") if isinstance(data.get("slides"), list) else data.get("scenes")
    return [row for row in rows if isinstance(row, Mapping)] if isinstance(rows, list) else []


def _texts(data: Mapping[str, Any]) -> list[str]:
    """청중이 듣는 글: 동영상이면 narration, 슬라이드면 notes."""
    found = [row.get("narration") if "narration" in row else row.get("notes") for row in _rows(data)]
    return [one.strip() for one in found if isinstance(one, str) and one.strip()]


def _told(data: Mapping[str, Any], source: str = "") -> tuple[int, bool]:
    """(이르는 말투가 든 장 수, 다시 물을 만한가). 「~라고 말합니다」는 남의 말을 옮긴 것일 수 있어
    소스에 주장·증언이 없고 절반 이상일 때만 다시 묻는다."""
    texts = _texts(data)
    coached = sum(any(_COACHED.search(one) for one in _END.split(text)) for text in texts)
    told = sum(any(_TOLD.search(one) or _COACHED.search(one) for one in _END.split(text)) for text in texts)
    return told, coached > 0 or told >= 2 and told * 2 >= len(texts) and not _CLAIMS.search(source)


def _filled(data: Mapping[str, Any]) -> list[int]:
    """장 수와 제목·말하는 글·근거 번호·본문이 있는 장 수."""
    rows = _rows(data)
    return [len(rows), len(_texts(data)), *(sum(any(row.get(key) for key in keys) for row in rows)
                                            for keys in (("headline",), ("refs",), ("items", "table", "chart")))]


def better_plan(ask: Callable[[str], Mapping[str, Any]], wanted: int, failed: type[Exception], *,
                source: str = "", titles: Sequence[str] = ()) -> Mapping[str, Any]:
    """계획을 묻고, 한두 장만 쓰고 끝냈거나 이르는 말투면 한 번만 다시 물어 나은 쪽을 쓴다. 다시 묻기가 실패하면 첫 답을 쓴다.
    말투 때문에 다시 물은 답은 장·제목·말하는 글·근거·본문이 첫 답만큼 있을 때만 쓴다. 장이 한둘 적은 것은 받지만,
    확정한 제목(titles)이 있으면 하나도 줄지 않고 그 제목이 첫 답만큼 다 있어야 한다."""
    first = ask("")
    told, retell = _told(first, source)
    short = len(_rows(first)) * 3 < wanted
    if not short and not retell:
        return first
    try:
        again = ask(REMINDER if retell else "")
    except failed:
        return first
    if short:
        return again if len(_rows(again)) > len(_rows(first)) else first
    share = 1.0 if titles else 0.8
    whole = all(new >= old * share for new, old in zip(_filled(again), _filled(first)))
    kept = {str(row.get("headline")) for row in _rows(first)} & set(titles) <= {str(row.get("headline")) for row in _rows(again)}
    return again if _told(again)[0] < told and whole and kept else first
