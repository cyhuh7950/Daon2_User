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

# 지시문·답 형식의 말이 노트로 샌 것(「layer는 맨 아래 바탕을 1로 한 층 번호」, 「앞의 kpi 장과 숫자가 겹치지만」). 청중에게 할 내용이 아니므로
# 문장째 뺀다. 소문자만 본다: 「KPI는 매출」은 보통 말이다.
_RULES = re.compile(
    r"(?<![A-Za-z])(?:layer|headline|narration|before_after|levels|cells|axes|refs)(?![A-Za-z])"
    r"|(?<![A-Za-z])(?:kpi|matrix|funnel|pyramid|hierarchy)(?=로|은|는|의| ?장(?:과|은|에|이|의))"
    r"|두 시점에 잰 숫자는|시점마다 항목|바탕을 1로 (?:한 층|하여)|첫 항목이 (?:맨 위 )?꼭대기|한 장에는? 한 가지 변화만|둘이면 장을 나누|앞의? 장과 달리")
_MANY = {"cards", "icon_rows", "steps", "timeline", "compare", "grid", "cycle", "funnel", "pyramid", "hierarchy", "hub", "matrix", "before_after"}

THIN_REMINDER = (" 앞서 쓴 답은 items에 항목을 하나만 쓴 장이 있었습니다. 이번에는 모든 장을 빠짐없이 쓰되, "
                 "소스에 여럿이 나오면(기관, 단계, 층, 할 일 등) 그 장의 items에 하나도 빼지 않고 모두 적습니다.")
REMINDER = (" 앞서 쓴 답은 notes·narration이 발표자에게 이르는 말투였습니다. 이번에는 모든 장을 빠짐없이 쓰되 "
            "'순환이라고 말합니다'가 아니라 '순환입니다'처럼 청중에게 하는 말로만 씁니다. 소스에 나온 사람이나 자료의 말은 누가 한 말인지 그대로 밝힙니다.")


def without_rules(text: object, source: str = "") -> str:
    """지시문의 말이 샌 문장을 뺀다. 그 말이 소스에도 있으면 내용이므로 두고, 남는 문장이 없으면 빼지 않는다."""
    text = text.strip() if isinstance(text, str) else ""
    return " ".join(one for one in _END.split(text) if all(found in source for found in _RULES.findall(one))) or text


def spoken_notes(notes: object, source: str = "") -> str:
    """발표자 노트에서 지시문의 말과 장·그림을 소개하는 문장만 뺀다. 소개하는 문장은 숫자가 들었으면 남기고, 남는 문장이 없으면 빼지 않는다."""
    text = without_rules(notes, source)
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


def _thin(data: Mapping[str, Any]) -> int:
    """항목이 여럿이어야 하는데 하나 이하로 적은 장 수(표지·표·차트·숫자·글 장은 빼고)."""
    return sum(row.get("visual") in _MANY and not row.get("table") and not row.get("chart")
               and (not isinstance(row.get("items"), list) or len(row["items"]) < 2) for row in _rows(data)[1:])


def _filled(data: Mapping[str, Any]) -> list[int]:
    """장 수와 제목·말하는 글·근거 번호·본문이 있는 장 수."""
    rows = _rows(data)
    return [len(rows), len(_texts(data)), *(sum(any(row.get(key) for key in keys) for row in rows)
                                            for keys in (("headline",), ("refs",), ("items", "table", "chart")))]


def better_plan(ask: Callable[[str], Mapping[str, Any]], wanted: int, failed: type[Exception], *,
                source: str = "", titles: Sequence[str] = ()) -> Mapping[str, Any]:
    """계획을 묻고, 한두 장만 쓰고 끝냈거나 이르는 말투거나 항목이 하나뿐인 장이 있으면 한 번만 다시 물어 나은 쪽을 쓴다.
    다시 묻기가 실패하면 첫 답을 쓴다. 말투나 항목 때문에 다시 물은 답은 장·제목·말하는 글·근거·본문이 첫 답만큼 있을 때만 쓴다. 장이 한둘 적은 것은 받지만,
    확정한 제목(titles)이 있으면 하나도 줄지 않고 그 제목이 첫 답만큼 다 있어야 한다."""
    first = ask("")
    told, retell = _told(first, source)
    thin, short = _thin(first), len(_rows(first)) * 3 < wanted
    if not short and not retell and not thin:
        return first
    try:
        again = ask((REMINDER if retell else "") + (THIN_REMINDER if thin else ""))
    except failed:
        return first
    if short:
        return again if len(_rows(again)) > len(_rows(first)) else first
    share = 1.0 if titles else 0.8
    whole = all(new >= old * share for new, old in zip(_filled(again), _filled(first)))
    kept = {str(row.get("headline")) for row in _rows(first)} & set(titles) <= {str(row.get("headline")) for row in _rows(again)}
    told_again, retell_again = _told(again, source)
    thin_again = _thin(again)
    worse = thin_again > thin or retell_again and not retell
    better = thin_again < thin or retell and told_again < told
    return again if better and not worse and whole and kept else first
