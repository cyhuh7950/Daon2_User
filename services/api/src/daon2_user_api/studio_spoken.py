"""발표자 노트·내레이션이 청중에게 하는 말인지 본다(동영상은 이 글을 그대로 소리 내어 읽는다).

모델은 가끔 「~라고 말합니다」, 「그대로 말씀하시면 됩니다」처럼 발표자에게 이르는 말투로 쓴다. 이런 문장을 규칙으로 고쳐 쓰면
「피고는 계약이 무효라고 말합니다」 같은 남의 말이 사실로 바뀌므로, 글은 고치지 않고 모델에게 한 번 다시 쓰게 한다.
"""
from __future__ import annotations

import math
import re
from collections import Counter
from typing import Any, Callable, Collection, Mapping, Sequence

from .studio_grounding import Grounded, strings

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
    r"(?<![A-Za-z])(?:headline|narration|before_after)(?![A-Za-z])|(?<![A-Za-z])(?<![A-Za-z] )layer(?:은|는)"
    r"|(?<![A-Za-z])(?<![A-Za-z] )(?:kpi|matrix|funnel|pyramid|hierarchy)(?:로|은|는|의| ?장(?=과|은|에|이|의))"
    r"|두 시점에 잰 숫자는|시점마다 항목|바탕을 1로 (?:한 층|하여)|첫 항목이 (?:맨 위 )?꼭대기|한 장에는? 한 가지 변화만|둘이면 장을 나누|앞의? 장과 달리 (?:이번 장|여기서는)")
# 「~가 이 장의 핵심입니다」처럼 장을 가리켜 앞말을 되풀이하는 문장(동영상은 소리로 읽고 자막에도 낸다). 숫자가 들었으면 내용이 있을 수 있어 둔다.
_POINT = re.compile(r"이 (?:장|장면|슬라이드)의 (?:가장 )?(?:핵심|요점|요지)(?:입니다|이에요|은|는)")
_MANY = {"cards", "icon_rows", "steps", "timeline", "compare", "grid", "cycle", "funnel", "pyramid", "hierarchy", "hub", "matrix", "before_after"}

THIN_REMINDER = (" 앞서 쓴 답은 items에 항목을 하나만 쓰거나 비워 둔 장이 있었습니다. 이번에는 모든 장을 빠짐없이 쓰되, "
                 "소스에 여럿이 나오면(기관, 단계, 층, 할 일 등) 그 장의 items에 하나도 빼지 않고 모두 적습니다.")
STRANGE_REMINDER = (" 앞서 쓴 답에는 소스에 없는 이야기나 숫자를 지어낸 장이 있었습니다. 이번에는 모든 장을 빠짐없이 쓰되, "
                    "headline과 items는 그 장의 refs에 적은 구간에 나온 내용과 숫자로만 씁니다.")
REMINDER = (" 앞서 쓴 답은 notes·narration이 발표자에게 이르는 말투였습니다. 이번에는 모든 장을 빠짐없이 쓰되 "
            "'순환이라고 말합니다'가 아니라 '순환입니다'처럼 청중에게 하는 말로만 씁니다. 소스에 나온 사람이나 자료의 말은 누가 한 말인지 그대로 밝힙니다.")


def _sentences(text: object) -> list[str]:
    return _END.split(text.strip()) if isinstance(text, str) and text.strip() else []


def _leaked(sentences: Sequence[str], source: str) -> set[int]:
    """지시문의 말이 샌 문장과 장을 가리켜 되풀이하는 문장 번호. 그 말이 조사까지 그대로 소스에도 있으면(대소문자 무시) 내용으로 본다."""
    said = source.lower()
    found = lambda one: _RULES.findall(one) + ([] if _QUANTITY.search(one) else _POINT.findall(one))
    return {i for i, one in enumerate(sentences) if any(not re.search(r"(?<![a-z])" + re.escape(hit.lower()), said)
                                                      for hit in found(one))}


def without_rules(text: object, source: str = "") -> str:
    """지시문의 말이 샌 문장을 뺀다. 남는 문장이 없으면 빼지 않는다."""
    sentences = _sentences(text)
    leaked = _leaked(sentences, source)
    return " ".join(one for i, one in enumerate(sentences) if i not in leaked) or " ".join(sentences)


def paired_without_rules(narration: object, speech: object, source: str = "") -> tuple[str, str]:
    """내레이션(자막)과 소리로 읽는 글에서 지시문이 샌 같은 차례의 문장을 함께 뺀다. 「1로」·「일로」처럼 적는 법이 달라 한쪽에서만
    걸려도 둘 다 뺀다. 문장 수가 달라 짝을 맞출 수 없으면 읽는 글을 버린다(내레이션을 읽는다)."""
    shown, read = _sentences(narration), _sentences(speech)
    leaked, leaked_read = _leaked(shown, source), _leaked(read, source)
    if not read or not leaked and not leaked_read:
        return without_rules(narration, source), " ".join(read)
    if len(shown) != len(read):
        return without_rules(narration, source), ""
    kept = [i for i in range(len(shown)) if i not in leaked | leaked_read] or range(len(shown))
    return " ".join(shown[i] for i in kept), " ".join(read[i] for i in kept)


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


def _count(row: Mapping[str, Any]) -> int:
    """글이 있는 항목 수(빈 껍데기는 치지 않는다)."""
    items = row["items"] if isinstance(row.get("items"), list) else []
    return sum(any(item.get(key) for key in ("title", "text", "value")) if isinstance(item, Mapping) else bool(item) for item in items)


def _charted(row: Mapping[str, Any]) -> bool:
    """줄이 있는 표나 계열이 있는 차트가 있다(빈 껍데기는 치지 않는다)."""
    return any(isinstance(row.get(key), Mapping) and bool(row[key].get(body)) for key, body in (("table", "rows"), ("chart", "series")))


def _lacking(row: Mapping[str, Any]) -> bool:
    """항목이 여럿이어야 하는 그림에 하나 이하이거나, 숫자 장(kpi)이 비었다."""
    return not _charted(row) and (row.get("visual") in _MANY and _count(row) < 2 or row.get("visual") == "kpi" and not _count(row))


def _thin(data: Mapping[str, Any], few: Collection[str] = (), filled: bool = False) -> int:
    """항목이 여럿이어야 하는데 하나 이하로 적은 장 수(표지·표·차트·숫자·글 장은 빼고). few는 하나여도 되는 장의 제목이고,
    filled면 빈 장은 뒤에서 채우므로 세지 않는다."""
    return sum(_lacking(row) and not (filled and not _count(row)) and str(row.get("headline")) not in few for row in _rows(data)[1:])


def _rich(data: Mapping[str, Any]) -> Counter[str]:
    """표지를 뺀 장에서 항목이 둘 이상이거나(숫자 장은 하나 이상) 표·차트가 있는 장을 그림 유형마다 센 수."""
    return Counter(str(row.get("visual")) for row in _rows(data)[1:] if _charted(row) or _count(row) > (row.get("visual") != "kpi"))


def _refilled(first: Mapping[str, Any], again: Mapping[str, Any], share: float) -> bool:
    """모자란 장이 실제로 채워졌다: 여럿인 장이 늘었거나 새로 채운 그림 유형이 첫 답에서 모자랐던 것이고, 전체 항목도 첫 답만큼 있다.
    (모자란 장을 빼거나 다른 유형으로 이름만 바꾼 답은 아니다.)"""
    old, new = _rich(first), _rich(again)
    poor = {str(row.get("visual")) for row in _rows(first)[1:] if _lacking(row)}
    return (new.total() > old.total() or any(new[one] > old[one] for one in poor)) \
        and sum(map(_count, _rows(again))) >= sum(map(_count, _rows(first))) * share


def _filled(data: Mapping[str, Any]) -> list[int]:
    """장 수와 제목·말하는 글·근거 번호·본문이 있는 장 수."""
    rows = _rows(data)
    return [len(rows), len(_texts(data)), *(sum(any(row.get(key) for key in keys) for row in rows)
                                            for keys in (("headline",), ("refs",), ("items", "table", "chart")))]


def _as_full(first: Mapping[str, Any], again: Mapping[str, Any], share: float, few: Collection[str]) -> bool:
    """다시 물은 답이 첫 답의 share만큼 온전하다: 장·말하는 글·제목·근거·본문이 있는 장과 모자라지 않은 장의 수가 적지 않고(나누어떨어지지 않으면 내린다),
    항목 수와 본문 글자 수도 크게 줄지 않았다(설명을 비운 항목이나 줄이 준 표는 수로는 드러나지 않는다)."""
    def rows_of(data: Mapping[str, Any]) -> list[int]:
        rows = _rows(data)
        return [*_filled(data), len(rows) - _thin(data, few), sum(_charted(row) or _count(row) > 0 for row in rows),
                sum(bool(str(row.get("headline") or "").strip()) for row in rows)]

    def amounts(data: Mapping[str, Any]) -> list[int]:
        body = [row.get(key) for row in _rows(data) for key in ("items", "table", "chart")]
        return [sum(map(_count, _rows(data))), sum(len(text.strip()) for text in strings(body))]
    return all(new >= math.floor(old * share + 1e-9) for new, old in zip(rows_of(again), rows_of(first))) \
        and all(new >= old * share * 0.8 for new, old in zip(amounts(again), amounts(first)))


def better_plan(ask: Callable[[str], Mapping[str, Any]], wanted: int, failed: type[Exception], *,
                source: str = "", titles: Sequence[str] = (), few: Collection[str] = (),
                grounded: Grounded | None = None) -> Mapping[str, Any]:
    """계획을 묻고, 한두 장만 쓰고 끝냈거나 이르는 말투거나 항목이 하나뿐이거나 지어낸 장이 있으면 한 번만 다시 물어 나은 쪽을 쓴다.
    grounded(`grounding`)는 어림한 판단이라 틀릴 수 있다. 다른 까닭으로 고르는 규칙은 바꾸지 않고, 지어낸 장이 준 답이 첫 답만큼 온전할 때만 그것으로 바꾼다.
    장이 적은 답은 첫 답이 반 넘게 지어낸 데다 근거 번호까지 가짜일 때만 받는다.
    다시 묻기가 실패하면 첫 답을 쓴다. 말투나 항목 때문에 다시 물은 답은 장·제목·말하는 글·근거·본문이 첫 답만큼 있을 때만 쓴다. 장이 한둘 적은 것은 받지만,
    확정한 제목(titles)이 있으면 하나도 줄지 않고 그 제목이 첫 답만큼 다 있어야 한다. few는 확정한 요지가 하나라 항목이 하나여도 되는 장의 제목이다."""
    check = grounded or (lambda data: (0, 0, 0))
    first = ask("")
    strange, cited, invented = check(first)
    told, retell = _told(first, source)
    thin, short = _thin(first, few, bool(titles)), len(_rows(first)) * 3 < wanted
    if not short and not retell and not thin and not strange:
        return first
    try:
        again = ask((REMINDER if retell else "") + (THIN_REMINDER if thin else "") + (STRANGE_REMINDER if strange else ""))
    except failed:
        return first
    kept = {str(row.get("headline")) for row in _rows(first)} & set(titles) <= {str(row.get("headline")) for row in _rows(again)}
    told_again, retell_again = _told(again, source)
    thin_again = _thin(again, few, bool(titles))
    if strange:
        strange_again, cited_again, _ = check(again)
        rows, rows_again, share = len(_rows(first)), len(_rows(again)), 1.0
        if invented * 2 >= rows and strange_again * 4 <= rows_again and cited_again * 2 >= rows_again and rows_again * 3 >= wanted and not titles:
            share = min(1.0, min(rows_again, wanted) / rows)  # 거의 통째로 지어냈고 근거도 가짜다: 장이 적어도 근거가 있고 그 안에서 온전하면 된다
        if strange_again < strange and cited_again >= cited and _as_full(first, again, share, few) and kept and not (retell_again and told_again > told):
            return again
    if short:
        return again if len(_rows(again)) > len(_rows(first)) else first
    share = 1.0 if titles else 0.8
    whole = all(new >= old * share for new, old in zip(_filled(again), _filled(first)))
    worse = thin_again > thin or retell_again and told_again > told
    better = thin_again < thin and _refilled(first, again, share) or retell and told_again < told
    return again if better and not worse and whole and kept else first
