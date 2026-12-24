"""모델이 직접 지어낸 숫자 검사. 단위가 붙은 숫자(비율·금액·시간·기간·인원·건수·날짜)를 현재 사업의 자료와 값으로 대조한다.
참고 제안서의 옛 수치는 근거가 아니라서 부르는 쪽이 자료(sources)에 넣지 않는다.

자료에 없는 숫자는 한 번 다시 쓰게 하고, 그래도 남으면 확인 필요로 표시한다. PPT 장표는 칸 크기를 지키려고 숫자만 「○○」로 가리고
발표자 메모에 「확인 필요: …」를 남기며(`ground_numbers`), 워드는 값 자리를 「[확인 필요]」로 바꾼다(`ground_unit`·`ground_plan`).
자료에 있는 값으로 산출되는 값(합계·차이·비율·곱)은 남긴다(`_follows`). 「3단계」「4대 전략」처럼 구성·순서를 세는 숫자는 보지 않는다.
모델·저장소를 부르지 않는다."""
from __future__ import annotations

import copy
import logging
import re
from collections import defaultdict
from datetime import date
from itertools import combinations, permutations
from typing import Any, Callable, Iterable, Mapping, NamedTuple, Sequence

from ..document_understanding_adapter import _evidence_anchors
from .sheet_evidence import _ID_RUN

_LOG = logging.getLogger(__name__)

NUMBERS_FLAG = "NUMBER_WITHHELD"
MASK = "○○"
MARK = "[확인 필요]"
NOTE = "확인 필요: "

_WIDE = {code: code - 0xFEE0 for code in range(0xFF01, 0xFF5F)}  # 전각 숫자·기호 → 반각(글자 수가 그대로라 자리도 그대로)
_NUM = r"(?:\d{1,3}(?:,\d{3}){1,6}(?!\d)|\d{1,18})(?:\.\d{1,9})?"  # 길이를 묶어 숫자만 길게 이어진 글에서도 느려지지 않는다
_BIG = r"(?:[십백천]?[만억조]|[십백천])"
_AMOUNT = rf"{_NUM}(?:\s?{_BIG}(?:\s?{_NUM}\s?{_BIG}){{0,3}}(?:\s?\d{{1,4}}(?![\d,.]))?)?"
# 한 글자 단위 뒤에 올 수 있는 말(조사·꼬리). 「원칙」「회의」「분야」「1일차」의 첫 글자를 단위로 보지 않는다
_TAIL = r"(?![가-힣])|(?=[은는이가을를의에와과도만씩간내당째나여안임입였]|으로|로|까지|부터|마다|미만|정도|규모|보다|에서|에\s|처럼|다(?![가-힣]))"
_UNITS = (  # (모양, 견줄 이름, 배수)
    (r"%p?|퍼센트|percent\b|프로(?=[\s,.)를은이의]|$)", "%", 1), (r"천\s?원", "원", 1000), (rf"원(?!칙|화|인|가|본)(?:{_TAIL}|(?=대))|KRW\b|won\b", "원", 1), (rf"(?<=억)(?:{_TAIL})", "원", 1),
    (r"달러|USD\b|dollars?\b", "달러", 1),
    (r"시간(?!표)|hours?\b|hrs?\b", "초", 3600), (rf"분(?!의)(?:{_TAIL})|minutes?\b|mins?\b", "초", 60), (rf"초(?!과)(?:{_TAIL})|seconds?\b|secs?\b", "초", 1),
    (r"개월(?!차)|달(?:간|(?![가-힣]))|months?\b", "월", 1), (rf"년(?:{_TAIL})|years?\b", "월", 12),
    (rf"주일?(?!의|가|도|간\s?(?:보고|회의|업무|계획))(?!(?<=\s주)로)(?:{_TAIL})|weeks?\b", "일", 7), (rf"일(?!부|대)(?:{_TAIL})|days?\b", "일", 1),
    (rf"명(?:{_TAIL}|(?=대))|인(?!가|도|과|만|\s?\d\s?조)(?:{_TAIL})|people\b|persons?\b|users?\b|members?\b|staff\b", "명", 1),
    (rf"건(?:{_TAIL})", "건", 1), (rf"곳(?:{_TAIL})|개소|개사(?![가-힣])|개\s?(?:기관|지사|지점|부서|센터|기업|업체|학교|병원|매장|점포|사업장|국가|도시)", "곳", 1), (rf"회(?!의)(?:{_TAIL})|번(?!째)(?:{_TAIL})|times\b", "회", 1),
    (rf"배(?:{_TAIL})", "배", 1), (rf"점(?!\s?(?:척도|만점))(?:{_TAIL})|points?\b", "점", 1), (r"대(?=[를,.)/|]|$|\s?(?:도입|구축|증설|설치|규모|이상|이하|운영|교체|추가|구매|납품|확보|배치))", "대", 1),
    (r"M/M|MM\b", "M/M", 1), (r"ms\b|밀리초", "초", 0.001), (r"[KMGTP]B\b|[KMGT]bps\b|[TQ]PS\b", "", 1),
    (rf"개국(?:{_TAIL})", "곳", 1), (rf"개(?:{_TAIL})", "개", 1), (rf"종(?:{_TAIL})", "종", 1), (rf"석(?:{_TAIL})", "석", 1), (r"㎡|m²|제곱미터", "㎡", 1), (r"페이지", "페이지", 1),
    (rf"할(?:(?![가-힣])|(?=[을이로의은]))", "%", 10), (rf"(?<=만)(?!\s?가지)(?:{_TAIL})", "수", 1))
# 「10개 항목」「12개 단계」처럼 이 문서의 구성을 세는 말과 한 자리 개수는 사실 주장으로 보지 않는다
_STRUCTURE = re.compile(r"\s?(?:단계|영역|분야|항목|요구|절|장|축|유형|구분|부문)")
_DURATION = re.compile(r"\s?(?:이내|간|동안|안에|내|이상|이하|전|후|만에|소요|마다)")  # 「15일 이내」는 날짜 15일이 근거가 아니다
_CHANGE = r"단축|절감|감소|줄|개선|증가|늘|빨라"
_SHARE = r"비율|비중|차지|" + _CHANGE
_TIMES = re.compile(r"(?:명|건|인|일|월|회|시간|대|곳|개)\s?당|씩|[×x*÷]|곱|나누|나눈|단가|수량|매월|매일|매주")
_BUDGET = re.compile(rf"(?:사업비|예산|계약\s?금액|사업\s?금액|추정\s?가격)[^\n\d]{{0,20}}(?P<sum>{_AMOUNT}\s?원?)")
_PAYMENT = re.compile(rf"(선금|선급금|착수금|중도금|잔금|기성금)[^\n\d%]{{0,15}}({_NUM})\s?%")
_UNIT = "|".join(f"(?P<u{at}>{shape})" for at, (shape, _, _) in enumerate(_UNITS))
_START = r"(?<![A-Za-z0-9_.])(?<![A-Za-z]-)(?<!\d,)(?<!제)(?<!제\s)"  # 「제3회」는 차례를 부르는 이름
# 「3억 6,000만원」을 줄여 쓴 「3억6천」「3억 6,000」. 억 뒤의 수는 만 단위로 읽는다. 뒤에 단위가 오면(「3억 6천 건」) 적힌 대로 읽는다
_BRIEF = (rf"(?P<brief>\d{{1,4}}\s?억\s?(?:\d[천백]|\d,\d{{3}}|\d{{3,4}}))(?![\d,.])(?:{_TAIL})"
          rf"(?!\s?(?:여\s?)?(?:[십백천]?만|{'|'.join(shape for shape, _, _ in _UNITS)}))")
_FACT = re.compile(
    rf"{_START}(?P<y>(?:19|20)\d\d)\s?(?:년\s?|[.\-/]\s?)(?P<m>\d{{1,2}})(?:\s?월|(?=\s?[.\-/]))(?:(?:\s?[.\-/])?\s?(?P<d>\d{{1,2}})(?:\s?일|(?!\d)))?"
    rf"|{_START}(?P<m2>\d{{1,2}})\s?월\s?(?P<d2>\d{{1,2}})\s?일"
    rf"|{_START}(?P<year>(?:19|20)\d\d)(?:\s?[~∼〜～-]\s?(?P<year2>(?:19|20)\d\d))?\s?년(?!간)"
    rf"|{_START}(?P<year3>(?:19|20)\d\d)\s?[~∼〜～]\s?(?P<year4>(?:19|20)\d\d)(?!\d)"
    rf"|{_START}(?P<m3>1[0-2]|0?[1-9])(?:\s?[~∼〜～-]\s?(?P<m4>1[0-2]|0?[1-9]))?\s?월(?:{_TAIL})"
    rf"|[₩￦]\s?(?P<won>{_AMOUNT})|\$\s?(?P<usd>{_AMOUNT})"
    rf"|(?<=['‘’])(?P<short>\d\d)\s?년"
    rf"|{_START}{_BRIEF}"
    rf"|{_START}(?P<a>{_AMOUNT})(?:\s?[~∼〜～-]\s?(?P<b>{_AMOUNT}))?\s?(?:여\s?)?(?:{_UNIT})", re.I)
_SECOND_DAY = re.compile(r"(?:19|20)\d\d\s?[.\-/]\s?\d{1,2}\s?[.\-/]\s?\d{1,2}\s?\.?\s?[~∼〜～]\s?(\d{1,2})\s?[.\-/]\s?(\d{1,2})(?!\d)")
_LOOSE = re.compile(rf"(?:(?<=\|)|(?<=\t)|^)\s*({_NUM})\s*(?=\||\t|$)|{_START}({_NUM})\s(?=[A-Za-z]{{2}})", re.M)  # 표의 숫자만 있는 칸, 영어 낱말 앞
_TABLE_UNIT = re.compile(r"[(\[]\s*(?:단위\s*[:：]\s*)?(천|만|백만|천만|억|십억)?\s?원\s*[),\]]")
_ROW_NUMBER = re.compile(r"^\s*\|\s*\d{1,4}\s*(?=\|)", re.M)  # 표 첫 칸의 순번은 근거가 아니다
_PAGE_NUMBER = re.compile(r"(^[^\n|\t]{13,}\n)\s*\d{1,4}\s*(?=\n[^\n|\t]{13,}|\Z)", re.M)  # 긴 본문 줄 사이에 숫자만 있는 줄은 쪽 번호다
_ROUND = re.compile(r"(?<!\d)24\s?[x×X*/]\s?(7|365)(?!\d)")
_SHORT_DAY = re.compile(r"['‘’](\d\d)\.\s?(\d{1,2})(?:\.\s?(\d{1,2}))?(?!\d)")
_YEAR_MONTH = re.compile(r"(?<!\d)((?:19|20)\d\d)[.\-/](0?[1-9]|1[0-2])(?![\d.\-/])")
_SERVERS = re.compile(rf"{_START}({_NUM})\s?대(?![가-힣])")
_WORDS = {word: str(at) for at, word in enumerate("one two three four five six seven eight nine ten eleven twelve".split(), 1)}
_NATIVE = {"한": "1", "두": "2", "세": "3", "네": "4", "다섯": "5", "여섯": "6", "일곱": "7", "여덟": "8", "아홉": "9", "열": "10"}
_COUNTS = {"명", "건", "곳", "회", "점", "대", "배", "개", "종", "석", "페이지", "수"}
_SCALE = {"십": 10, "백": 100, "천": 1000, "만": 10**4, "억": 10**8, "조": 10**12, "": 1}

Fact = tuple[Any, ...]


class _Figure(NamedTuple):
    """글에 적힌 숫자 하나: 견줄 값, 적힌 수(단위를 바꾸기 전), 적힌 자리까지의 반올림 폭."""
    fact: Fact
    printed: float = 0.0
    step: float = 0.0


def _value(amount: str) -> float:
    total = 0.0
    for number, big in re.findall(rf"({_NUM})\s?({_BIG})?", amount):
        total += float(number.replace(",", "")) * _times(big)
    return round(total, 6)


def _times(big: str) -> float:
    value = 1.0
    for unit in big:
        value *= _SCALE[unit]
    return value


def _last_big(amount: str) -> str:
    found = re.findall(_BIG, amount)
    return found[-1] if found else ""


def _figure(name: str, amount: str, scale: float = 1) -> _Figure:
    places = len(amount.rsplit(".", 1)[1].rstrip(" 십백천만억조")) if "." in amount else 0
    return _Figure((name, round(_value(amount) * scale, 6)), _value(amount), 10.0 ** -places * _times(_last_big(amount)) * scale)


def _figures(match: re.Match[str]) -> list[_Figure]:
    """찾은 숫자 하나(범위면 둘)의 견줄 값."""
    if match["y"]:
        return [_Figure(("날", int(match["y"]), int(match["m"]), int(match["d"]) if match["d"] else None))]
    if match["m2"]:
        return [_Figure(("날", None, int(match["m2"]), int(match["d2"])))]
    if match["year"]:
        return [_Figure(("해", int(year))) for year in (match["year"], match["year2"]) if year]
    if match["year3"]:
        return [_Figure(("해", int(match["year3"]))), _Figure(("해", int(match["year4"])))]
    if match["m3"]:
        return [_Figure(("달", int(month))) for month in (match["m3"], match["m4"]) if month]
    if match["won"] or match["usd"]:
        return [_figure("원" if match["won"] else "달러", match["won"] or match["usd"])]
    if match["brief"]:
        return [_figure("원", f"{match['brief']}만")]
    if match["short"]:
        return [_Figure(("해", 2000 + int(match["short"])))]
    at = next(at for at in range(len(_UNITS)) if match[f"u{at}"] is not None)
    name, scale = _UNITS[at][1] or match[f"u{at}"].upper(), _UNITS[at][2]
    first, last = match["a"], match["b"]
    if last and not _last_big(first):
        first += _last_big(last)  # 「3~5억원」의 3은 3억
    return [_figure(name, amount, scale) for amount in (first, last) if amount]


def _facts(match: re.Match[str]) -> list[Fact]:
    return [figure.fact for figure in _figures(match)]


def _plain(text: str) -> str:
    """요구 번호(SFR-001)를 같은 길이의 빈칸으로 바꾼 글(찾은 자리를 원문에 그대로 쓴다)."""
    return _ID_RUN.sub(lambda match: " " * len(match[0]), text.translate(_WIDE))


# ---------------------------------------------------------------- 산출되는 값

_SENTENCE = re.compile(r"(?<=[.!?。])\s+|\n")
_ANY = re.compile(rf"{_START}(?<![A-Za-z]\s)({_NUM})(?![\d])(?:\s?(?:여\s?)?(?:개|종|석|만))?")  # 규격 이름(ISO 9001)은 남긴다
_DATES = ("날", "해", "달")
_DOT_MONTH = re.compile(r"(?<![\d.])((?:19|20)\d\d)\.\s?(0[1-9]|1[0-2])(?!\s?\.?\s?\d)")  # 「2027.03~2027.08」
_ORDER = re.compile(r"(?<![\d.,])\d{1,2}\s?(?:단계|phase\b)|^\s*\(?\d{1,2}[.)](?=\s)", re.M | re.I)  # 「1단계」「1. 분석」
_YEARLY = (("월", 12), ("분기", 4), ("주", 52), ("일", 365))
NEAR, WIDE = 4, 3  # 한 문장·한 장표에서 짝지어 볼 같은 단위 값의 수. 많으면 아무 숫자나 우연히 맞는다


def _same(left: float, right: float) -> bool:
    return abs(left - right) <= 1e-6 * max(1.0, abs(right))


def _follows(figure: _Figure, given: Sequence[_Figure], text: str, near: bool, own: str = "") -> bool:
    """given(근거가 있는 값)으로 산출되는 값인가: 합계·차이·비율·배수, 같은 문장(near)에서는 곱·나눗셈·나머지·연간 값도."""
    (unit, value), step = figure.fact, figure.step

    def about(result: float) -> bool:  # 적힌 자리까지 반올림하거나 버린 값
        return abs(result - value) <= step * 0.5001 or 0 <= result - value < step
    groups: dict[str, list[float]] = defaultdict(list)
    for other in given:
        if other.fact[0] not in _DATES:
            groups[other.fact[0]].append(other.fact[1])
    mine = groups.get(unit, [])
    if len(mine) > 1 and _same(sum(mine), value):
        return True
    limit = NEAR if near else WIDE
    few = [found for found in map(set, groups.values()) if 1 < len(found) <= limit]
    pairs = list(combinations(set(mine), 2)) if len(set(mine)) <= limit else []
    if any(_same(abs(a - b), value) or _same(a + b, value) for a, b in pairs):
        return True
    if unit in ("%", "배") and (near or unit == "배" or re.search(_SHARE, own)):  # 다른 줄의 값으로 낸 비율은 그렇게 말할 때만
        ratios = [a / b for name, found in groups.items() if name != "%" and set(found) in few for a, b in permutations(set(found), 2) if b]
        if any(about(ratio) if unit == "배" else about(ratio * 100) or about(abs(1 - ratio) * 100) for ratio in ratios):
            return True
    if not near:
        return False
    if unit == "%" and any(_same(100 - part, value) for part in mine):
        return True
    if unit == "M/M" and any(_same(a * b, value) for a in groups["명"] for b in groups["월"]):
        return True
    if mine and "평균" in text and about(sum(mine) / len(mine)):
        return True
    if re.search(r"연|년", text) and any(_same(a * times, value) for a in mine for word, times in _YEARLY if word in text):
        return True
    multiplied = _TIMES.search(text)
    others = [other for other in given if other.fact[0] not in (unit, *_DATES) and other.printed > 0][:6]
    parts = [other.printed / 100 for other in others if other.fact[0] == "%"]
    counts = [other.printed for other in others if multiplied and other.fact[0] != "%" and other.printed > 1]
    products = [*counts, *(a * b for a, b in combinations(counts, 2))]
    return any(any(_same(a * times, value) or about(a / times) for times in products)
               or any(about(a * part) or about(a * (1 - part)) or about(a * (1 + part)) for part in parts) for a in set(mine))


def _totals(text: str) -> set[Fact]:
    """자료 한 문장·이어진 목록에 나열한 같은 단위 값들의 합계."""
    out: set[Fact] = set()

    def add(figures: Sequence[Fact]) -> None:
        groups: dict[str, list[float]] = defaultdict(list)
        for fact in figures:
            if fact[0] not in _DATES:
                groups[fact[0]].append(fact[1])
        out.update((unit, round(sum(values), 6)) for unit, values in groups.items() if len(values) > 1)
    run: list[Fact] = []
    for line in [*text.split("\n"), ""]:
        for sentence in _SENTENCE.split(line):
            add([fact for match in _FACT.finditer(sentence) for fact in _facts(match)])
        found = [fact for match in _FACT.finditer(line) for fact in _facts(match)]
        if len(found) == 1:
            run.append(found[0])
        else:
            add(run)
            run = []
    return out


_JOIN = re.compile(r"[^\n]{0,8}?(?:[~∼〜～–-]|부터|에서)[^\n\d]{0,8}$")


def _periods(text: str) -> set[Fact]:
    """자료의 「시작일 ~ 종료일」에서 나오는 기간(개월·일)과 그 사이의 달."""
    out: set[Fact] = set()
    found = [(match, fact) for match in _FACT.finditer(text) for fact in _facts(match) if fact[0] == "날"]
    for (before, start), (after, end) in zip(found, found[1:]):
        year = end[1] or start[1]
        if not start[1] or not _JOIN.fullmatch(text[before.end():after.start()]):
            continue
        months = (year - start[1]) * 12 + end[2] - start[2]
        if not 0 <= months <= 240:
            continue
        out.update({("월", float(months)), ("월", float(months + 1))} - {("월", 0.0)})
        for at in range(start[2] - 1, start[2] + months):
            out.update({("달", at % 12 + 1), ("날", start[1] + at // 12, at % 12 + 1, None), ("해", start[1] + at // 12)})
        try:
            days = (date(year, end[2], end[3]) - date(start[1], start[2], start[3])).days if start[3] and end[3] else 0
        except ValueError:
            days = 0
        if days > 0:
            out.update({("일", float(days)), ("일", float(days + 1))})
    return out


def _rounded(value: float) -> set[float]:
    return {round(value, 6), float(round(value)), float(int(value)), round(value, 1), int(value * 10 + 1e-6) / 10}


def _source_results(text: str) -> dict[Fact, str]:
    """자료 한 줄의 값만으로 산출되는 값 → 그 값을 쓸 수 있는 말: 「3시간에서 1시간」의 단축률과 차이, 「8명이 6개월」의 M/M."""
    out: dict[Fact, str] = {}
    for sentence in _SENTENCE.split(text):
        found = [(match, _facts(match)[0]) for match in _FACT.finditer(sentence) if not match["b"]]
        for (before, first), (after, second) in zip(found, found[1:]):
            if first[0] == second[0] and first[0] not in _DATES and first[1] and re.fullmatch(r"\s*(?:에서|→|->|⇒)[^\d]{0,10}", sentence[before.end():after.start()]):
                out[(first[0], round(abs(first[1] - second[1]), 6))] = _CHANGE
                if first[0] != "%":
                    out.update({("%", value): _CHANGE for value in _rounded(abs(1 - second[1] / first[1]) * 100)})
        people, months = ({fact[1] for _, fact in found if fact[0] == unit} for unit in ("명", "월"))
        if len(people) == len(months) == 1:
            out[("M/M", round(people.pop() * months.pop(), 6))] = ""
    return out


def _payments(texts: Sequence[str]) -> dict[Fact, str]:
    """사업비와 지급 비율로 산출되는 선금·중도금·잔금."""
    totals = {fact[1] for text in texts for match in _BUDGET.finditer(text) for part in _FACT.finditer(match["sum"]) for fact in _facts(part) if fact[0] == "원"}
    if len(totals) != 1:
        return {}
    total, out = totals.pop(), {}
    for text in texts:
        for name, share in _PAYMENT.findall(text):
            out[("원", round(total * _value(share) / 100, 6))] = name
            out.setdefault(("원", round(total * (100 - _value(share)) / 100, 6)), "잔금|잔액|나머지")
    return out


class NumberCheck:
    """sources(현재 사업의 근거·입력·요구사항)에 있는 숫자를 모아 두고 글을 대조한다."""

    def __init__(self, sources: Iterable[str]) -> None:
        self._known: set[Fact] = set()
        self._loose: set[float] = set()
        self._raw: set[float] = set()  # 단위와 상관없이 자료에 적힌 모든 수(단위 없는 표 칸을 견준다)
        self._bare_months: set[Fact] = set()  # 해를 함께 적지 않은 달
        self._days: set[Fact] = set()  # 날짜의 「15일」. 「15일 이내」의 근거는 아니다
        self._results: dict[Fact, str] = {}  # 자료 한 줄로 산출되는 값 → 함께 있어야 하는 말
        texts = [_plain(str(source or "")) for source in sources]
        self._results.update(_payments(texts))
        for text in texts:
            self._results.update(_source_results(text))
            text = re.sub(rf"\b(?:{'|'.join(_WORDS)})\b", lambda match: _WORDS[match[0].lower()], text, flags=re.I)
            text = re.sub(rf"(?<![가-힣])({'|'.join(_NATIVE)})\s?(?=시간|달|곳|명|건|주|배|번|차례)", lambda match: _NATIVE[match[1]], text)
            self._raw.update(_value(number) for number in re.findall(rf"(?<![\d.,]){_NUM}", text))
            for match in _FACT.finditer(text):
                self._known.update(_facts(match))
            # 자료에서만 알아보는 모양: 「24x365」「'26.3.1」「2026-03」, 뒤에 무슨 말이 오든 「20대」
            self._known.update(fact for days in _ROUND.findall(text) for fact in (("초", 86400.0), ("일", float(days))))
            self._known.update(("날", 2000 + int(year), int(month), int(day) if day else None) for year, month, day in _SHORT_DAY.findall(text))
            self._known.update(("날", int(year), int(month), None) for year, month in _YEAR_MONTH.findall(text))
            self._known.update(("대", _value(number)) for number in _SERVERS.findall(text))
            self._known.update(("날", None, int(month), int(day)) for month, day in _SECOND_DAY.findall(text))
            bare = {_value(first or second) for first, second in _LOOSE.findall(_FACT.sub(" ", _ROW_NUMBER.sub(" ", _PAGE_NUMBER.sub(r"\1", text))))}
            self._loose |= bare
            for big in set(_TABLE_UNIT.findall(text)):
                self._known.update(("원", round(value * _value(f"1{big}"), 6)) for value in bare)
            self._known |= _totals(text) | _periods(text)
        self._bare_months = {fact for fact in self._known if fact[0] == "달"}
        for _, year, month, day in [fact for fact in self._known if fact[0] == "날"]:
            self._known.update({("날", None, month, day), ("날", year, month, None), ("해", year), ("달", month)})
            self._days.add(("일", float(day or 0)))
        self._days -= self._known

    def also(self, texts: Iterable[str]) -> "NumberCheck":
        """texts에서 근거가 있거나 산출되는 값까지 아는 새 대조(본문에서 확인한 값을 요약에서도 쓴다)."""
        out = copy.copy(self)
        out._known = self._known.union(*(self._accepted([text], True) for text in map(_plain, texts)))
        return out

    def _grounded(self, fact: Fact) -> bool:
        if fact in self._known or fact[0] in _COUNTS and fact[1] in self._loose:
            return True
        if fact[0] == "날" and fact[3] is None:  # 「2026년 3월 ~ 5월」의 5월
            return ("해", fact[1]) in self._known and ("달", fact[2]) in self._bare_months
        return fact[0] == "날" and ("해", fact[1]) in self._known and ("날", None, *fact[2:]) in self._known and fact[3] is not None \
            and not any(known[0] == "날" and known[1] not in (None, fact[1]) and known[2:] == fact[2:] for known in self._known)

    def _backed(self, match: re.Match[str], fact: Fact, text: str) -> bool:
        """글 text 안의 숫자가 근거에 있거나 근거 한 줄로 산출되는가."""
        if fact in self._days and fact not in self._known:
            return not _DURATION.match(match.string[match.end():])
        if self._grounded(fact) or fact[0] == "수" and any(known[1] == fact[1] for known in self._known if known[0] not in _DATES):
            return True
        word = self._results.get(fact)
        return word is not None and re.search(word, text) is not None

    def _accepted(self, scopes: Iterable[str], near: bool, own: str = "") -> set[Fact]:
        """scopes(문장이나 장표 하나씩, `_plain`을 거친 글)에서 근거가 있거나 그 값들로 산출되는 값."""
        out: set[Fact] = set()
        for scope in scopes:
            pairs = [(figure, match) for match in _FACT.finditer(scope) for figure in _figures(match)]
            figures = [figure for figure, _ in pairs]
            given = [figure for figure, match in pairs if self._backed(match, figure.fact, scope if near else own)]
            left = [figure for figure in figures if figure not in given and figure.fact[0] not in _DATES]
            for _ in range(2):  # 산출한 소계로 다시 산출한 합계까지
                more = [figure for figure in left if _follows(figure, given, scope, near, own)]
                if not more:
                    break
                given += list(dict.fromkeys(more))
                left = [figure for figure in left if figure not in more]
            out.update(figure.fact for figure in given)
        return out

    def _missing(self, text: str, around: str = "", near: Sequence[str] = (), derive: bool = True) -> list[re.Match[str]]:
        """근거가 없고 산출되지도 않는 숫자. around는 함께 읽는 글(장표 전체·본문 전체), near는 한 문장처럼 읽는 글(표의 한 행·열)."""
        plain = _plain(text)

        def name(match: re.Match[str]) -> bool:
            """사실 주장이 아닌 숫자: 세는 기준(1인당), 관용 표현(1건도, 1인 기업), 고르는 번호, 나이대, 구성을 세는 말, 제품 이름(Office 365 users)."""
            rest, unit = plain[match.end():], _facts(match)[0][0]
            if match["a"] is None:
                return False
            value = _value(match["a"])
            if match["a"] == "1" and re.match(r"당|도(?![가-힣])|\s?단위|\s?(?:창조|기업|가구)", rest) or match[0].endswith("번") and re.search(r"선택|항목|문항|보기|질문", plain):
                return True
            if unit in ("개", "종") and (value < 10 or _STRUCTURE.match(rest)):
                return True
            if unit == "대" and value in range(10, 80, 10) and re.search(r"연령|세대|청년|고객층|이용자층", plain):
                return True
            return match[0][-1:].isascii() and match[0][-1:].isalpha() and re.search(r"[A-Za-z]\s$", plain[max(0, match.start() - 2):match.start()]) is not None

        said = "\n".join([plain, *map(_plain, near)])
        missing = [match for match in _FACT.finditer(plain) if not name(match) and not all(self._backed(match, fact, said) for fact in _facts(match))]
        if not missing or not derive:
            return missing
        whole = _plain(around)
        known = self._accepted([*_SENTENCE.split(plain), *_SENTENCE.split(whole), *map(_plain, near)], True) | self._accepted([f"{plain}\n{whole}"], False, said)
        return [match for match in missing if not all(self._backed(match, fact, said) or fact in known and not (
            fact in self._days and _DURATION.match(match.string[match.end():])) for fact in _facts(match))]

    def invented(self, text: str, around: str = "", near: Sequence[str] = ()) -> list[str]:
        """자료에 없는 숫자(단위까지, 나온 순서)."""
        return list(dict.fromkeys(text[match.start():match.end()].strip() for match in self._missing(text, around, near)))

    def masked(self, text: str, around: str = "", near: Sequence[str] = ()) -> str:
        """자료에 없는 숫자의 숫자 부분만 가린 글. 단위와 나머지 글은 그대로 둔다."""
        for match in reversed(self._missing(text, around, near)):
            names = ("b", "a") if match["a"] else ("d", "m", "y", "d2", "m2", "year2", "year", "year4", "year3", "m4", "m3", "won", "usd", "short", "brief")
            for name in names:
                if match[name]:
                    text = text[:match.start(name)] + MASK + text[match.end(name):]
        return text

    def marked(self, text: str, around: str = "", near: Sequence[str] = ()) -> str:
        """자료에 없는 숫자를 단위까지 「[확인 필요]」로 바꾼 글(워드)."""
        for match in reversed(self._missing(text, around, near)):
            text = text[:match.start()] + MARK + text[match.end():]
        return text

    def derived(self, text: str) -> str:
        """근거에 적혀 있지는 않지만 근거로 산출되는 값만 모은 글(근거 글자 그대로를 찾는 다른 검사가 막지 않게 알린다)."""
        plain = _plain(text)
        kept = {match.start() for match in self._missing(text)}
        return " ".join(match[0] for match in _FACT.finditer(plain) if match.start() not in kept and not all(self._grounded(fact) for fact in _facts(match)))

    def unproven(self, text: str) -> str:
        """근거와 글자로 견줄 것만 남긴 글: 근거가 있거나 산출되는 숫자(「8월 31일」「4월」「3억6천」), 차례를 매긴 번호, 단위 없이 근거의 값을 적은 수를 빈칸으로 바꾼다."""
        text = _DOT_MONTH.sub(r"\1년 \2월", text)
        missing = {match.start() for match in self._missing(text)}
        plain = _plain(text)
        for match in _FACT.finditer(plain):
            if match.start() not in missing:
                text = text[:match.start()] + " " * len(match[0]) + text[match.end():]
        text = _ORDER.sub(lambda match: " " * len(match[0]), text)
        return re.sub(rf"(?<![\w.,-])({_NUM})(?![\w,.-]*\w)", lambda match: " " * len(match[0]) if _value(match[1]) in self._raw else match[0], text)

    def backs(self, text: str) -> bool:
        """글에 단위가 붙은 숫자가 있고, 글의 숫자가 모두 이 자료에 있거나 산출되는가. 숫자가 없는 글은 알 수 없으므로 아니다."""
        return MASK not in text and bool(_FACT.search(_ORDER.sub(" ", _plain(text)))) and not self._missing(text, text) and not re.search(r"\d", self.unproven(text))

    def without(self, text: str, around: str = "", derive: bool = True) -> str:
        """자료에 없는 숫자를 단위까지 뺀 글. 모델에게만 보이는 글용(가림표를 남기면 본문에 그대로 옮겨 쓴다)."""
        for match in reversed(self._missing(text, around, derive=derive)):
            text = text[:match.start()].rstrip(" ") + re.sub(r"^(?:으로|[을를은는이가의에과와로])(?=\s|$)", "", text[match.end():])
        return text.strip()

    def old_text(self, text: str) -> str:
        """모델에게 보여 줄 참고 제안서 글: 이번 사업 자료에 없는 수치와 표의 숫자 칸을 뺀다(문체·구성만 참고하게)."""
        text = self.without(text, derive=False)
        return _ANY.sub(lambda match: match[0] if _value(match[1]) < 10 or _value(match[1]) in self._raw else "", text)


# ---------------------------------------------------------------- 표

_BARE = re.compile(rf"\s*(?:약\s*)?({_NUM})\s*")
_HEAD_UNIT = re.compile(r"[(\[]\s*(?:단위\s*[:：]\s*)?([^()\[\]\d]{1,6}?)\s*[)\]]")
_COUNTER = re.compile(r"번호|순번|순서|순위|차수|회차|단계|버전|코드|\bNo\b|\bID\b|^#$|^(?:장|절|항|쪽|페이지)$", re.I)


def differs(text: str, sources: Sequence[str]) -> bool:
    """글에 근거와 다른 숫자·날짜·식별자가 있는가(「근거와 다름」 표시). 근거 없는 값을 가리는 `NumberCheck`와 같은 눈으로 본다."""
    known = _evidence_anchors("\n".join(sources))
    return not _evidence_anchors(text) <= known and not _evidence_anchors(NumberCheck(sources).unproven(text)) <= known


def ground_table(table: Mapping[str, Any], check: NumberCheck, around: str = "", *, mark: bool = False, found: list[str] | None = None) -> dict[str, Any]:
    """표의 칸을 대조한 새 표. 단위를 열 이름에 적은 칸(「건수(건)」 아래 「120」)은 단위를 붙여, 단위를 모르는 칸은 수만 견준다.
    근거 없는 값은 「○○」(mark면 「[확인 필요]」)로 바꾸고 found에 더한다."""
    columns, rows = [str(cell) for cell in table["columns"]], [[str(cell) for cell in row] for row in table["rows"]]

    def bare(cell: str) -> str | None:
        match = _BARE.fullmatch(cell.translate(_WIDE))
        return match[1] if match else None

    def full(row: Sequence[str], at: int) -> str:
        """단위를 붙인 칸 글."""
        number = bare(row[at])
        for head in (columns[at] if at < len(columns) else "", row[0]) if number else ():
            unit = _HEAD_UNIT.search(head)
            if unit and _FACT.fullmatch(f"{number}{unit[1]}"):
                return f"{number}{unit[1]}"
        return row[at]
    wide = [[full(row, at) for at in range(len(row))] for row in rows]
    body = "\n".join([around, " | ".join(columns), *(" | ".join(row) for row in wide)])
    last = " | ".join(wide[-1]) if wide else ""

    def change(text: str, near: Sequence[str] = ()) -> str:
        if found is not None:
            found.extend(check.invented(text, body, near))
        return (check.marked if mark else check.masked)(text, body, near)

    def cell(y: int, x: int) -> str:
        text, line = rows[y][x], wide[y]
        near = [" | ".join(columns) + " | " + " | ".join(line), " | ".join([*line, last]), " | ".join(row[x] for row in wide if x < len(row))]
        number = bare(text)
        if number is None:
            unit = _HEAD_UNIT.search(columns[x]) if x < len(columns) else None
            text = change(text, near)
            if unit is None or not re.search(r"\d", text) or re.search(r"[가-힣]{3,}", text):
                return text

            def part(match: re.Match[str]) -> str:  # 「4,300↑」「55 → 30」처럼 기호가 붙은 칸은 숫자마다 열 이름의 단위로 본다
                name = f"{match[1]}{unit[1]}"
                if not _FACT.fullmatch(name) or not check.invented(name, body, near):
                    return match[0]
                if found is not None:
                    found.append(name)
                return MARK if mark else MASK
            return re.sub(rf"{_START}({_NUM})(?![,.]?\d)(?!\s?(?:{_UNIT}))", part, text)
        value = _value(number)
        if line[x] != text:
            wrong = bool(check.invented(line[x], body, near))
        elif x == 0 or value < 10 or x < len(columns) and _COUNTER.search(columns[x].strip()):
            return text
        else:
            sides = ([row[x] for at, row in enumerate(rows) if at != y and x < len(row)], [other for at, other in enumerate(rows[y]) if at != x])
            sums = [sum(_value(other) for other in map(bare, side) if other) for side in sides]
            wrong = value not in check._raw and not any(_same(total, value) for total in sums)
        if wrong and found is not None:
            found.append(line[x])
        return (MARK if mark else MASK) if wrong else text
    return {**table, "columns": [change(name) for name in columns], "rows": [[cell(y, x) for x in range(len(row))] for y, row in enumerate(rows)]}


# ---------------------------------------------------------------- PPT 장표

def _each_text(slide: Mapping[str, Any], change: Callable[[str], str], table: Callable[[Mapping[str, Any]], Any] | None = None) -> dict[str, Any]:
    """장표에서 사람이 보는 글(헤드라인·항목·표·차트 이름·대본)마다 change를, 표에는 table을 적용한 새 장표."""
    grid, chart = slide.get("table"), slide.get("chart")

    def cells(part: Mapping[str, Any]) -> dict[str, Any]:
        return {**part, "columns": [change(str(cell)) for cell in part["columns"]], "rows": [[change(str(cell)) for cell in row] for row in part["rows"]]}
    return {**slide, "headline": change(slide["headline"]), "notes": change(slide["notes"]),
            "items": [{**item, **{key: change(item[key]) for key in ("title", "text", "value") if isinstance(item.get(key), str)}} for item in slide["items"]],
            "table": (table or cells)(grid) if grid else grid,
            "chart": {**chart, "categories": [change(str(name)) for name in chart["categories"]],
                      "series": [{**row, "name": change(str(row.get("name") or ""))} for row in chart["series"]]} if chart else chart}


def _shape(slide: Mapping[str, Any]) -> tuple[Any, ...]:
    table, chart = slide["table"], slide["chart"]
    return (slide["visual"], len(slide["items"]), table and (len(table["columns"]), len(table["rows"])),
            chart and (len(chart["categories"]), len(chart["series"])))


def _texts(slide: Mapping[str, Any]) -> list[str]:
    out: list[str] = []
    _each_text(slide, lambda text: out.append(text) or text)
    return out


def has_figure(text: str) -> bool:
    """차례를 매긴 번호(「1단계」「1. 분석」)를 뺀 숫자나 가린 값이 있는가."""
    return MASK in text or bool(re.search(r"\d", _ORDER.sub(" ", _plain(text))))


def _slide_checked(slide: Mapping[str, Any], check: NumberCheck) -> tuple[dict[str, Any], list[str]]:
    """(지어낸 숫자를 가린 장표, 지어낸 숫자). 한 장표의 글은 함께 읽어 산출한 값을 가린다."""
    whole, found = "\n".join(_texts(slide)), []

    def change(text: str) -> str:
        found.extend(check.invented(text, whole))
        return check.masked(text, whole)
    out = _each_text(slide, change, lambda table: ground_table(table, check, whole, found=found))
    return out, list(dict.fromkeys(found))


def note_masked(notes: str, texts: Iterable[str]) -> str:
    """가린 자리가 있는 글을 발표자 메모의 「확인 필요: …」 줄에 남긴다(미결 항목과 같은 자리)."""
    marks = list(dict.fromkeys(line.strip()[:60] for text in texts for line in text.split("\n") if MASK in line and NOTE not in line and line.strip()[:60] not in notes))
    if not marks:
        return notes
    value = " / ".join(marks[:5])
    return f"{notes} / {value}" if notes.rsplit("\n", 1)[-1].startswith(NOTE) else "\n".join(part for part in (notes, NOTE + value) if part)


def mask_plan(rows: Iterable[dict[str, Any]], check: NumberCheck) -> None:
    """쓰기 전에 기획의 지어낸 숫자를 없애 본문이 따라 쓰지 않게 한다. 사람이 보는 헤드라인은 가리고 알리며, 목적·필요 자료에서는 뺀다."""
    for row in rows:
        kept = row.pop("headline_source", None)  # 앞서 가린 헤드라인의 원문. 그 뒤에 고치지 않았으면 원문을 지금 근거로 다시 본다
        source = kept["source"] if isinstance(kept, Mapping) and kept.get("shown") == row["headline"] else row["headline"]
        row["headline"] = check.masked(source)
        if row["headline"] != source:
            row["headline_source"] = {"source": source, "shown": row["headline"]}
        row.update({key: check.without(row[key]) for key in ("purpose", "needs") if isinstance(row.get(key), str)})
        if MASK in row["headline"]:
            row["flags"] = list(dict.fromkeys([*(row.get("flags") or []), NUMBERS_FLAG]))


def ground_numbers(slides: dict[int, dict[str, Any]], flags: dict[int, list[str]], rows: Sequence[Mapping[str, Any]], check: NumberCheck,
                   again: Callable[[list[Mapping[str, Any]], list[str]], tuple[dict[int, dict[str, Any]], dict[int, list[str]]] | None]) -> None:
    """저장하기 전에 지어낸 숫자가 있는 장표만 `again`으로 한 번 다시 받는다(slides·flags를 바꾼다). 다시 받은 장표는 모양(유형·항목 수·표 크기)이 같고
    지어낸 숫자가 줄었을 때만 쓰고, 그래도 남은 숫자는 가리고 `NUMBERS_FLAG`와 메모로 알린다."""
    found = {number: numbers for number, slide in slides.items() if (numbers := _slide_checked(slide, check)[1])}
    if found:
        _rewrite(slides, flags, [row for row in rows if int(row["slide_no"]) in found], found, check, again)
    for number, slide in slides.items():
        final = _slide_checked(slide, check)[0] if number in found else slide
        texts = _texts(final)
        if any(MASK in text for text in texts):  # 모델이 스스로 비워 둔 자리도 채울 값으로 알린다
            slides[number] = {**final, "notes": note_masked(final["notes"], texts)}
            flags[number] = list(dict.fromkeys([*flags[number], NUMBERS_FLAG]))


def ground_slides(slides: Sequence[dict[str, Any]], check: NumberCheck) -> list[dict[str, Any]]:
    """본문에서 뽑아 만든 슬라이드의 근거 없는 숫자를 가리고 메모에 남긴 새 목록."""
    out = []
    for slide in slides:
        final, found = _slide_checked(slide, check)
        out.append({**final, "notes": note_masked(final["notes"], _texts(final))} if found else slide)
    return out


def _rewrite(slides: dict[int, dict[str, Any]], flags: dict[int, list[str]], asked: list[Mapping[str, Any]], found: Mapping[int, list[str]],
             check: NumberCheck, again: Callable[[list[Mapping[str, Any]], list[str]], Any]) -> None:
    issues = [f"{row['slide_no']}번 장표: 근거에 없는 숫자 {', '.join(found[int(row['slide_no'])])}를 썼습니다. 근거에 있는 숫자만 쓰고, 없으면 숫자 없이 쓰세요."
              for row in asked]
    fresh, fresh_flags = again(asked, issues) or ({}, {})
    for number, numbers in found.items():
        new = fresh.get(number)
        if new is not None and _shape(new) == _shape(slides[number]) and len(_slide_checked(new, check)[1]) < len(numbers):
            slides[number], flags[number] = new, list(fresh_flags[number])
    left = sum(bool(_slide_checked(slides[number], check)[1]) for number in found)
    _LOG.warning("AUTHORING_NUMBERS_REWRITTEN count=%d masked=%d", len(found), left)


# ---------------------------------------------------------------- 워드

def ground_unit(paragraphs: Sequence[Mapping[str, Any]], check: NumberCheck) -> tuple[list[dict[str, Any]], list[str]]:
    """(근거 없는 값을 「[확인 필요]」로 바꾼 문단, 미결 목록에 남길 글)."""
    whole = "\n".join(str(row["text"]) for row in paragraphs)
    out = [{**row, "text": check.marked(str(row["text"]), whole)} for row in paragraphs]
    pending = [sentence.strip()[:200] for old, new in zip(paragraphs, out) if new["text"] != old["text"]
               for sentence in _SENTENCE.split(new["text"]) if MARK in sentence]
    return out, [f"근거에 없는 숫자: {text}" for text in dict.fromkeys(pending)]


def ground_plan(plan: Mapping[str, Any], check: NumberCheck) -> dict[str, Any]:
    """워드 문서 구성(장 요약·강조 숫자·표). 본문을 다시 적는 자리라 근거 없는 요약 문장·강조 상자는 빼고, 요약이 비게 되거나 표 칸이면 표시한다."""
    chapters = []
    for item in plan["chapters"]:
        whole = "\n".join(item["summary"])
        summary = [text for text in item["summary"] if not check.invented(text, whole)]
        blocks = []
        for block in item["blocks"]:
            texts = [str(block.get("text") or ""), *(f"{row['label']} {row['value']}" for row in block.get("items") or [])]
            if any(check.invented(text, "\n".join(texts)) for text in texts):
                continue
            blocks.append({**block, "table": ground_table(block["table"], check, mark=True)} if block.get("table") else block)
        chapters.append({**item, "summary": summary or [check.marked(text, whole) for text in item["summary"]], "blocks": blocks})
    return {**plan, "chapters": chapters}


# ---------------------------------------------------------------- 앞서 써 둔 본문

def flag_earlier_units(session: Mapping[str, Any], check: NumberCheck) -> None:
    """대조가 생기기 전에 쓴 소목차·장표를 마칠 때 대조해 확인 필요로 알린다(session을 바꾼다). 그때 쓴 지식 근거를 지금은 다 갖고 있지 않아
    글의 값은 바꾸지 않고, 표시와 미결 목록·메모에 값을 적는다. 사람이 고쳐 고정한 글은 보지 않는다."""
    for unit in session.get("units") or []:
        if unit.get("locked") or unit.get("numbers_checked"):
            continue
        slides = [row for row in unit.get("slides") or [] if isinstance(row.get("slide"), Mapping)] if "target_slides" in unit else []
        flagged = False
        for row in slides:
            if row.get("numbers_checked") or NUMBERS_FLAG in (row.get("flags") or []):
                continue
            found = _slide_checked(row["slide"], check)[1]
            if found:
                notes = "\n".join(part for part in (str(row["slide"].get("notes") or ""), NOTE + ", ".join(found[:10])) if part)
                row.update({"slide": {**row["slide"], "notes": notes}, "flags": [*(row.get("flags") or []), NUMBERS_FLAG], "status": "flagged"})
                flagged = True
        rows = [] if "target_slides" in unit else [row for row in unit.get("paragraphs") or [] if row.get("origin") != "user"]
        whole = "\n".join(str(row["text"]) for row in rows)
        found = list(dict.fromkeys(number for row in rows for number in check.invented(str(row["text"]), whole)))
        if found and not any(warning.get("code") == NUMBERS_FLAG for warning in unit.get("warnings") or []):
            unit["warnings"] = [*(unit.get("warnings") or []), {"code": NUMBERS_FLAG, "path": f"units.{unit['key']}"}]
            unit["open_items"] = [*(unit.get("open_items") or []), "근거에 없는 숫자: " + ", ".join(found[:10])]
            flagged = True
        if flagged and unit.get("status") == "done":
            unit["status"] = "flagged"
