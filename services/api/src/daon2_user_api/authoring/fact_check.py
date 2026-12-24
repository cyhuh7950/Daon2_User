"""문장이 근거의 한 진술과 같은 말인지 모델 없이 확인한다.

모델은 근거에 없는 말(「보고용」 내보내기)이나 다른 대상에 붙인 값(전체 사업 기간을 「구현」 단계에)도 되풀이해 맞다고 답한다.
그래서 여기서는 뜻을 짐작하지 않는다. 근거를 진술(주어를 새로 세운 곳에서 나눈 글)로 나누고, 문장의 진술마다 다음이 모두 맞는 근거 진술이 하나 있어야 한다.
① 내용 낱말이 모두 그 진술에 있다 ② 숫자가 그 진술에 있거나 거기서 산출되고, 그 숫자의 대상도 문장에 적혀 있다
③ 부정·한정(이상·최대)·조건·주기·평균·목표·지난 일 표현이 같다 ④ 값의 방향(에서·으로)과 주어·목적어가 뒤바뀌지 않았다.
같은 뜻을 다른 낱말로 쓴 문장도 통과하지 못한다. 틀린 문장을 확인된 것으로 보이는 것보다 확인 필요로 남기는 편이 낫다."""

from __future__ import annotations

import re
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from functools import lru_cache

from .number_check import NumberCheck, has_figure

HEADING_CHARS = 40
_ITEM = re.compile(r"\s*[-•·*○●▪|\[]")  # 목록·표의 줄과 「[지난 제안서]」는 다음 줄의 제목이 아니다
_SENTENCE = re.compile(r"(?<=[.!?。])\s+|\n")
_VALUE = r"\d(?:[\d.,]*\d)?"
_UNIT = r"(?:\s?[십백천만억조]+(?:\s?\d[\d,]*\s?[십백천만억조]*)?)?\s?(?:원|%|퍼센트|명|건|분|시간|초|년|개월|(?<!\s)월|일|회|개|곳|대|점|배|주|종|석)?"
_JOSA = ("입니다", "이었다", "에서는", "으로는", "에게서", "까지의", "부터의", "에서", "에게", "에는", "으로", "부터", "까지", "이다", "이며", "이고", "이나", "마다", "보다", "처럼", "께서", "까지다",
         "은", "는", "이", "가", "을", "를", "의", "에", "와", "과", "로", "도", "임")
_FIGURE = re.compile(rf"{_VALUE}{_UNIT}(?:간(?![가-힣]))?(?:{'|'.join(_JOSA)}|씩)*")
_HADA = re.compile(r"^(.{2,}?)(?:하|한|할|함|합|해|했|되|된|될|됨|됩|돼|됐|시키|시킨|시켜)(?:니다|습니다|도록|려고|다|는|고|며|여|서|기|면|지|야|던)*$")
_SAME = {"줄이": "단축", "줄여": "단축", "낮추": "단축", "낮춰": "단축", "감축": "단축", "절감": "단축"}  # 값을 내리는 말. 뜻이 갈리지 않는 것만 둔다
_EMPTY = set("및 와 과 그리고 것 것을 것이 것은 수 이 그 한다 합니다 하는 하고 하며 하여 해 된다 됩니다 되는 있다 있습니다 있는 이다 입니다 위한 위해 위하여 대한 통해 통한".split())
_BEFORE, _AFTER = {"현재", "현행", "기존", "지금"}, {"목표"}  # 「40분에서 10분으로」의 앞값과 뒤값을 부르는 말
_IMPLIED = {"기간": r"\d\s?(?:년|개월|월|일)", "인력": r"\d\s?명", "투입": r"\d\s?명", "인원": r"\d\s?명", "시간": r"\d\s?(?:시간|분|초)", "건수": r"\d\s?건", "금액": r"\d\s?원|만원|억", "비율": r"\d\s?%", "동안": r"\d\s?(?:년|개월|주|일|시간|분)"}
_FREQUENCY = {"일": r"매일|하루|일\s?평균|일일|날마다", "주": r"매주|주간|주\s?평균|주마다", "월": r"매월|매달|(?<!개)월간|월별|(?<![\d가-힣])월(?=\s|\d|평균|$)(?!\s?\d{1,2}\s?일)", "분기": r"분기", "해": r"매년|연간|해마다|연\s?평균|연(?=\s?\d)"}
_MARKS = {
    "부정": r"않|없|못하|못한|말고|금지|제외|아니|불가|(?<![가-힣])안\s(?=[가-힣])", "조건": r"경우|때만|때에만|한하여|한해|조건|전제|다만|[하되으]면(?![가-힣])",
    "지난 일": r"[가-힣](?<=[았었했됐였렸졌췄켰겼])(?:다|습니다|으며|고|던|음)|완료", **{f"한정 {word}": word for word in ("이상", "이하", "미만", "초과", "이내", "안에", "최대", "최소", "넘")},
    **{f"주기 {name}": shape for name, shape in _FREQUENCY.items()}, "평균": r"평균", "목표": r"목표|예정|계획",
}
_MARK_WORDS = re.compile("|".join(shape for name, shape in _MARKS.items() if name.startswith(("한정", "주기", "평균"))))
_LEAD = re.compile(rf"^\s*(?:{'|'.join(_FREQUENCY.values())})?\s*(?:평균)?")
_ADNOMINAL = re.compile(r"(?:[하되있없않이리치키오보주지르]는|[높많같작좋늦짧적]은)$")
_JOIN = re.compile(r"(?:(?<=[가-힣]고)|(?<=[가-힣]며)|(?<=[가-힣]나)|(?<=지만)|(?<=,)|(?<=[건명원%분일월년회개]과)|(?<=[건명원%분일월년회개]와))\s+")


def _bare(text: str) -> str:
    return re.sub(r"[^\w%]", "", text).lower()


def _open(char: str) -> tuple[str, int]:
    """(받침을 뗀 글자, 받침 번호)."""
    at = ord(char) - 0xAC00
    return (chr(ord(char) - at % 28), at % 28) if 0 <= at < 11172 else (char, 0)


def _stem(word: str) -> str:
    """견줄 꼴: 조사와 「하다」, 흔한 풀이말 끝을 뗀다. 모르는 꼴은 그대로 두어 맞지 않는 것으로 남긴다."""
    word = _bare(word)
    if found := _HADA.match(word):
        return _SAME.get(found[1], found[1])
    plain = word
    if word.endswith("니다") and len(word) > 3:
        head, final = _open(word[-3])
        plain = word[:-3] + (head if final == 17 else word[-3]) if word[-3] != "습" else word[:-3]
        if word[-3] == "입" and len(word) > 4 and plain not in _SAME:
            plain = word[:-3]  # 「무료입니다」는 「무료이다」와 같다
    elif word.endswith("는다") and len(word) > 3:
        plain = word[:-2]
    elif word.endswith("다") and len(word) > 2:
        head, final = _open(word[-2])
        plain = word[:-2] + (head if final == 4 else word[-2])
    elif re.search(r"(?:이|리|드|추|우|나)[고며는기]$", word) and len(word) > 2:
        plain = word[:-1]
    elif word[:2] in _SAME and len(word) <= 3:
        plain = word[:2]
    if plain != word and not word.endswith("이다") or plain in _SAME:
        return _SAME.get(plain, plain)
    for _ in range(2):
        josa = next((j for j in _JOSA if word.endswith(j) and len(word) - len(j) >= 2), "")
        if not josa:
            break
        word = word[:-len(josa)]
    return _SAME.get(word, word)


def _role(word: str) -> str:
    word = _bare(word)
    return next((role for role, shape in (("주어", "[이가]"), ("목적어", "[을를]"), ("상대", "(?:의|에게)")) if re.search(rf"[가-힣]{{2}}{shape}$", word)), "")


@dataclass(frozen=True, slots=True)
class _Statement:
    text: str
    words: tuple[tuple[str, str], ...]  # (견줄 꼴, 역할). 숫자·주기·한정 표현은 뺀다
    marks: frozenset[str]
    before: frozenset[str]  # 「40분에서」의 40
    after: frozenset[str]  # 「10분으로」의 10


def _words(text: str) -> tuple[tuple[str, str], ...]:
    left = _MARK_WORDS.sub(" ", _FIGURE.sub(" ", text))
    return tuple((_stem(word), _role(word)) for word in re.findall(r"[\w%]+", left) if word not in _EMPTY and len(_bare(word)) and not (len(word) == 1 and word in _JOSA))


def _statement(text: str) -> _Statement:
    text = re.sub(rf"({_VALUE}\s?[가-힣%]*)\s*(?:→|⇒|->)\s*({_VALUE}\s?[가-힣%]*)", r"\1에서 \2으로", text)
    ends = [frozenset(re.sub(r"\D", "", n) for n in re.findall(rf"({_VALUE})\s?[가-힣%]{{0,3}}?(?:{shape})", text)) for shape in ("에서|부터", "으로|(?<=[분초배개회명대])로")]
    return _Statement(text, _words(text), frozenset(name for name, shape in _MARKS.items() if re.search(shape, text)), *ends)


def _has_topic(text: str) -> bool:
    """주어를 새로 세웠는가: 「내보내기 요청은」. 꾸미는 말(「처리하는」)은 아니다."""
    return any(re.search(r"[가-힣A-Za-z]{2,}[은는]$", word) and not _ADNOMINAL.search(word) for word in text.split())


def _pieces(sentence: str) -> list[str]:
    """한 문장을 진술로 나눈다. 뒤가 주어를 새로 세웠거나 양쪽에 숫자가 있는 나열이면 나누고, 주기·평균(「월 평균」)은 이어받는다.
    나누지 않은 말은 한 진술이라 서로 다른 근거에서 하나씩 가져올 수 없다."""
    parts = _JOIN.split(sentence)
    out = [parts[0]]
    for part in parts[1:]:
        listed = has_figure(out[-1]) and has_figure(part) and re.search(rf"{_VALUE}{_UNIT}(?:,|과|와|이고|이며)$", out[-1].rstrip())
        if _has_topic(part) and (_has_topic(out[-1]) or has_figure(out[-1])) or listed:
            lead = _LEAD.match(out[-1])
            out.append(f"{lead[0].strip()} {part}" if lead and lead[0].strip() and has_figure(part) and not _LEAD.match(part)[0].strip() else part)  # type: ignore[index]
        else:
            out[-1] += f" {part}"
    return out


@lru_cache(maxsize=256)
def _source_statements(text: str) -> tuple[tuple[_Statement, NumberCheck, tuple[str, ...]], ...]:
    out: list[tuple[_Statement, NumberCheck, tuple[str, ...]]] = []
    heading: tuple[str, ...] = ()
    for line in filter(str.strip, text.split("\n")):
        for sentence in filter(str.strip, _SENTENCE.split(line)):
            name, _, rest = sentence.partition(": ")  # 「작성 목적: 사업 기간은 …」의 이름표는 뒤가 주어를 따로 세웠으면 그 글의 제목이다
            own = tuple(word for word, _ in _words(name)) if rest and _has_topic(rest) else ()
            out += [(_statement(piece), NumberCheck([piece]), own or heading) for piece in _pieces(rest if own else re.sub(r"[:：]\s", " ", sentence))]
        if len(line) <= HEADING_CHARS and not re.search(r"[다요.:,]\s*$", line) and not _ITEM.match(line):
            heading = tuple(word for word, _ in _words(line))
    return tuple(out)


def _claims(text: str) -> list[_Statement]:
    """「제목: 설명」의 제목은 설명의 진술마다 함께 견준다(제목이 다른 대상이면 값의 임자가 바뀐다)."""
    *heads, body = re.split(r"\s*[:：]\s+", text.strip())
    lines = [line for line in _SENTENCE.split(body) if line.strip()] or [""]
    return [_statement(" ".join((*heads, piece))) for line in lines for piece in _pieces(line)]


def numbers_said(text: str, check: NumberCheck, said: str) -> bool:
    """글의 숫자가 모두 근거 글(said)에 있거나 거기서 산출되는가. 대조가 모르는 단위(「새벽 2시」)는 단위의 첫 글자까지 그대로 있어야 한다."""
    said = re.sub(r"\s", "", said)
    left = re.findall(r"\d(?:[\d.,:]*\d)?\s*[^\W\d_]?", check.unproven(text))
    return all(re.search(rf"(?<![\d.,:]){re.escape(re.sub(r'\s', '', number))}(?!\d)", said) for number in left)


def _found(at: int, stems: Sequence[str], source: Sequence[str]) -> bool:
    """붙여 쓴 말(「처리시간」)과 띄어 쓴 말은 같다. 낱말 가운데서 끊긴 것(「이용」과 「이용자」)은 다르다."""
    joined = "".join(source)
    starts = [sum(map(len, source[:n])) for n in range(len(source) + 1)]
    near = {stems[at], *(["".join(stems[at - 1:at + 1])] if at else []), "".join(stems[at:at + 2])}
    return any(joined.startswith(word, start) and start + len(word) in starts for word in near for start in starts[:-1])


def _wrong(claim: _Statement, source: _Statement, check: NumberCheck, heading: Sequence[str]) -> list[str]:
    """claim이 source와 다른 점. 없으면 같은 말이다. heading: 근거 진술 위의 제목 줄(「SFR-001 민원 접수 시스템」)로, 그 진술의 대상이다."""
    stems, known = [word for word, _ in claim.words], [word for word, _ in source.words]
    said = frozenset(re.sub(r"\D", "", n) for n in re.findall(_VALUE, claim.text))
    wrong = []
    for at, word in enumerate(stems):
        if _found(at, stems, known) or _found(at, stems, heading) or word in _IMPLIED and re.search(_IMPLIED[word], claim.text) and re.search(_IMPLIED[word], source.text):
            continue
        if word in _BEFORE and said & source.before or word in _AFTER and said & source.after:
            continue
        wrong.append(word)
    marks = claim.marks ^ source.marks
    if said & source.after and "목표" not in source.marks:
        marks -= {"목표"}
    wrong += sorted(marks)
    if claim.before & source.after or claim.after & source.before:
        wrong.append("값의 방향")
    roles = {word: role for word, role in source.words if role}
    wrong += [f"{word}의 역할" for word, role in claim.words if role and roles.get(word) and role != roles[word] and "주어" in (role, roles[word])]
    if has_figure(claim.text):
        if not numbers_said(claim.text, check, source.text):
            wrong.append("숫자")
        wrong += _target_dropped(claim, source, stems)
    return list(dict.fromkeys(wrong))


def _target_dropped(claim: _Statement, source: _Statement, stems: Sequence[str]) -> list[str]:
    """문장이 옮긴 숫자의 대상(근거에서 그 숫자 바로 앞의 말) 가운데 문장에 없는 것: 「처리 시간 40분」은 무엇의 처리인지 빠졌다."""
    out = []
    for chunk in _JOIN.split(source.text):
        first = re.search(rf"(?<![가-힣]){_VALUE}", chunk)
        if first is None or not {re.sub(r"\D", "", n) for n in re.findall(_VALUE, chunk)} & {re.sub(r"\D", "", n) for n in re.findall(_VALUE, claim.text)}:
            continue
        target = [word for word, _ in _words(chunk[:first.start()]) if word not in _BEFORE]
        out += [word for at, word in enumerate(target) if not _found(at, target, stems) and not (word in _IMPLIED and re.search(_IMPLIED[word], claim.text))]
    return out


def unbacked(text: str, sources: Iterable[str]) -> list[str]:
    """text에서 근거의 한 진술로 확인되지 않은 부분. 빈 목록이면 모두 확인됐다. 가장 가까운 근거 진술과 다른 점을 돌려준다."""
    known = [row for source in sources for row in _source_statements(source)]
    out: list[str] = []
    for claim in _claims(text):
        if not claim.words and not has_figure(claim.text):
            return ["내용 없음"]
        best = min((_wrong(claim, *row) for row in known), key=lambda wrong: len(wrong) + 3 * ("숫자" in wrong), default=["근거 없음"])
        out += best
    # 글에 적힌 말을 앞에 둔다(「보고용」). 화면에 「근거에서 찾지 못한 부분」으로 보인다
    return sorted(dict.fromkeys(out), key=lambda word: word not in text)
