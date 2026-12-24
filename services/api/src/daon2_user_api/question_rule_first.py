"""질문이 묻는 규칙을 먼저 고르고, 그 규칙의 조건을 하나씩 물어 사실을 읽는다(WO-N13).

판정은 하지 않는다. 못 읽으면 ValueError, 상한을 넘으면 McpError, 판본이 바뀌면 Stale이며 짐작해서 채우지 않는다.
"""

from __future__ import annotations

import json
import math
import re
import unicodedata
from dataclasses import dataclass, field
from datetime import date, datetime
from typing import Any, Callable, Literal, Mapping, Sequence

from .mcp_client import McpError
from .question_external_evidence import DAON2_APPROVED, DAON2_NOT_READY, _load_plan

MAX_RULES = 200
MAX_PICKED = 2
MAX_CONDITIONS = 12
LIST_PAGE = 20
LIST_CALLS = 11

PICK_SYSTEM = (
    "You are a rule selector. Never answer the user and never ask the user anything. From the listed rules choose at most two that the question directly asks about. "
    "Use only the question, the rule names and their purposes. A rule is directly asked about even when the user's situation may turn out not to meet it. "
    "Sharing only a general word is not enough. A rule is asked about only when what it decides is what the question asks for; "
    "naming the same event is not enough when the question asks about something the rule does not decide, such as until when the event may happen; "
    "a question about what the rule decides still matches, even when phrased as a situation. If no rule deals with what is asked, set sure to true and return an empty list. If more than two match or you cannot tell, set sure to false. "
    'Return one JSON object with exactly one key, "answer". Its value must be a string containing the choice as JSON, with no other words. Example: '
    '{"answer":"{\\"sure\\":true,\\"rules\\":[\\"R1\\"]}"}. '
    'With only the rule "주차장 2시간 초과 시 요금", the question "주차장에 3시간 세우면 돈을 내나요?" gives that rule, and the question "주차장 조명은 누가 고치나요?" gives {"answer":"{\\"sure\\":true,\\"rules\\":[]}"}. '
    'With only the rule "정기권 해지 시 주차 등록 말소", the question "정기권은 언제까지 해지할 수 있나요?" also gives {"answer":"{\\"sure\\":true,\\"rules\\":[]}"}, '
    'because that rule decides what happens after cancelling, not until when one can cancel. The question "정기권을 해지하면 주차 등록은 어떻게 되나요?" gives that rule.'
)
# 사실 뽑기 예시. 5차 재검수 뒤 원인 조사에서 가정형 예/아니오(「~했으면 …나요?」)를 AI가 「묻기만 함」으로 보는 일이 많아
# 예/아니오 가정(예·아니오)과 순수한 물음을 더했다. 검수 질문의 말은 쓰지 않는다(주차 예시만 쓴다).
FACT_EXAMPLES: tuple[tuple[str, str, Mapping[str, Any]], ...] = (
    ("주차 시간 (숫자)", "경차를 4시간 세우면 요금이 얼마인가요?", {"status": "said", "value": 4, "quote": "4시간 세우면"}),
    ("주차 등록 여부 (예/아니오)", "경차를 4시간 세우면 요금이 얼마인가요?", {"status": "not_said"}),
    ("주차 등록 여부 (예/아니오)", "주차 등록을 했으면 무료인가요?", {"status": "said", "value": True, "quote": "주차 등록을 했으면"}),
    ("주차 등록 여부 (예/아니오)", "주차 등록을 하지 않았으면 요금을 내나요?", {"status": "said", "value": False, "quote": "주차 등록을 하지 않았으면"}),
    # 사용자 자신이라고 밝히지 않은 일반 가정(「~이면 …어떻게 정하나요?」)도 그 조건의 값을 정한다(8차·A07 재확인 흔들림 조사).
    ("주차 등록 여부 (예/아니오)", "주차 등록을 하면 요금은 어떻게 정하나요?", {"status": "said", "value": True, "quote": "주차 등록을 하면"}),
    ("주차 등록 여부 (예/아니오)", "주차 등록을 해야 하나요?", {"status": "asked_only"}),
    ("주차 등록 여부 (예/아니오)", "친구가 주차 등록을 안 했으면 요금을 내나요?", {"status": "not_said"}),
)


def _fact_example(condition: str, message: str, result: Mapping[str, Any]) -> str:
    inner = json.dumps(result, ensure_ascii=False, separators=(",", ":"))
    return f'condition "{condition}" and message "{message}" give ' + json.dumps({"answer": inner}, ensure_ascii=False, separators=(",", ":"))


FACT_SYSTEM = (
    "You read one fact. Never answer the user and never ask the user anything. Decide whether the message itself gives the value of the one listed condition. "
    "status is \"said\" when the user states or supposes it, also in other words with the same meaning; \"asked_only\" when the message only asks about it; otherwise \"not_said\". "
    "A supposition about this condition, in the user's own case or in a general case, such as \"...했으면\", \"...하지 않았으면\" or \"...이면\" before the asked part, gives the value of a yes/no condition, so it is \"said\" even when the sentence ends as a question. Another person's case or a wish is \"not_said\"; "
    "\"asked_only\" is only for a message that asks whether the condition itself holds. "
    "Never guess and never infer it from common knowledge. A number belongs to the condition only when the message says that number about exactly this condition. "
    "value is true or false for yes/no, a number for numbers, otherwise the listed value or short text copied from the message. "
    "quote is the part of the message that states it, copied exactly, without the asked part. "
    'Return one JSON object with exactly one key, "answer". Its value must be a string containing the result as JSON, with no other words. Examples: '
    + "; ".join(_fact_example(*example) for example in FACT_EXAMPLES) + "."
)
OWNER_SYSTEM = (
    "You decide which one condition a number in the message is about. Never answer the user and never ask the user anything. Never guess. "
    "If the message does not make it clear, answer unknown. "
    'Return one JSON object with exactly one key, "answer". Its value must be a string containing the result as JSON, with no other words. Examples: '
    '{"answer":"{\\"owner\\":\\"F1\\"}"} or {"answer":"{\\"owner\\":\\"unknown\\"}"}.'
)

AskLlm = Callable[[str, str], "str | None"]
Call = Callable[[str, Mapping[str, Any]], Mapping[str, Any]]
Replies = Sequence[tuple[tuple[str, ...], str]]  # (앱이 물은 사실 이름들, 사용자가 이어 답한 말)


class Stale(RuntimeError):
    """처음 읽은 것과 다른 판본을 보았다."""


@dataclass(frozen=True, slots=True)
class Rule:
    ruleset_id: str
    revision: int
    name: str
    purpose: str
    package_id: str
    package_version: int


@dataclass(frozen=True, slots=True)
class Pick:
    kind: Literal["chosen", "none", "ambiguous"]
    rules: tuple[Rule, ...] = ()
    guessed: tuple[Rule, ...] = ()  # 확실하지 않다며 고른 규칙. 판정에는 쓰지 않고 안내할 조건을 가리는 데만 쓴다.


@dataclass(frozen=True, slots=True)
class Condition:
    key: str
    label: str | None
    items: tuple[Mapping[str, Any], ...]


@dataclass(frozen=True, slots=True)
class Reading:
    facts: dict[str, Any] = field(default_factory=dict)
    results: dict[str, str] = field(default_factory=dict)  # 조건별 결과. 값과 인용은 넣지 않는다.
    quotes: dict[str, str] = field(default_factory=dict)  # 쓴 숫자 사실마다 질문에서 확인한 「숫자+단위」. 답 근거 글에만 쓰고 감사 기록에는 넣지 않는다.
    rereads: dict[str, str] = field(default_factory=dict)  # 다시 물은 조건마다 읽은 결과 차례(예: asked_only>said>said). 값과 인용은 넣지 않는다.


def _plain(text: str) -> str:
    return "".join(unicodedata.normalize("NFKC", text).casefold().split())


_OUTCOMES = ("가능성", "불이익", "결과", "효과")


_ASKING = re.compile(r".*(?:나요|까요?|[인은는한운된]가요|[는은인]지(?:\s*(?:알려|말해|궁금).*)?)$")
_REPLYING = re.compile(r".*(?:면요?|이요|[데예에]요|죠)$")


def _sentence_asks(sentence: str) -> bool:
    text = sentence.strip()
    bare = text.rstrip("?!. ")
    if _ASKING.fullmatch(bare):
        return True
    return text.endswith("?") and len(bare.split()) >= 2 and not _REPLYING.fullmatch(bare)


_SENTENCES = re.compile(r"(?:[^?!.\n]|\.(?=\S))+[?!.]*")
_NOUNS = r"(?<!화)(?<!서)(?<!반)(?<!측)(?<!장)(?<!표)(?<!전)(?<!정)(?<!지)(?<!방)"
_BOUNDARY = re.compile(rf".*(?:[가-힣]{_NOUNS}면|지만|[는은한인된]데|[았었했됐]고|[하되않]고|[가-힣]*경우(?:에|에는|엔)?|[가-힣]*때(?:에|는|에는)?|[아어여]도|상태에서|거나),?$|.*,$")
_STATED_END = re.compile(r".*(?:[가-힣]{2,}한|된|던|하는|되는|있는|없는|중에|후에|로)$")


def _text(message: str) -> str:
    return unicodedata.normalize("NFKC", message)


def _spans(quote: str, text: str) -> list[tuple[int, int]]:
    """인용이 질문의 어디에 있는지. 띄어쓰기는 달라도 된다."""
    pattern = r"\s*".join(re.escape(letter) for letter in "".join(_text(quote).split()))
    return [match.span(1) for match in re.finditer(f"(?=({pattern}))", text, re.IGNORECASE)] if pattern else []


def _clauses(text: str) -> list[tuple[int, int, bool]]:
    """질문을 「~면, ~지만」에서 나눈 토막(시작, 끝, 묻는 토막인지)."""
    found: list[tuple[int, int, bool]] = []
    for sentence in _SENTENCES.finditer(text):
        words = [(sentence.start() + word.start(), sentence.start() + word.end(), word.group()) for word in re.finditer(r"\S+", sentence.group())]
        start, asks = None, _sentence_asks(sentence.group())
        for index, (left, right, word) in enumerate(words):
            start = left if start is None else start
            last = index == len(words) - 1
            if last or _BOUNDARY.fullmatch(word):
                found.append((start, right, last and asks))
                start = None
    return found


_NOT_HEAD = re.compile(r"(?:날|때|경우|기간|달)(?:도|에도|에는)")


def _stated_parts(span: tuple[int, int], text: str, value: Any) -> list[tuple[int, int]]:
    """인용이 놓인 토막 가운데 사용자가 말한 부분. 묻는 부분뿐이면 비어 있다."""
    touched = [clause for clause in _clauses(text) if clause[0] < span[1] and span[0] < clause[1]]
    plain = [(left, right) for left, right, asked in touched if not asked]
    if plain or not touched:
        return plain
    left, right, _ = touched[-1]
    end = span[1]
    while end < right and not text[end].isspace():
        end += 1  # 낱말 중간에서 자른 인용은 낱말 끝까지 본다.
    after, said = text[end:right].split(), text[left:end].split()
    if isinstance(value, bool):
        stated = len(after) >= 2 and bool(_STATED_END.fullmatch(said[-1]))
    else:
        stated = len(after) >= (1 if isinstance(value, str) else 2)
    return [(left, end)] if stated else []


_NEGATIONS = re.compile(r"않|(?<![가-힣])안\s|(?<![가-힣])안[가-힣]{0,2}[했된되한하]|(?<!잘)못|없|아니|아닌|말고|미(?:납|제출|지정|등록|신고|동의|반납|가입|달|사용|이행|참석|완료|수금|지급|발급|승인|확인|해결|보유)|불(?:가|참|이행|응|합격|인정|허|수리)|무(?:단|효|자격|면허)")


def _denied(quote: str, label: str) -> bool:
    """「아니오」는 그 조건을 가리키는 말과 부정하는 말이 인용에 함께 있을 때만 쓴다(말하지 않은 것을 아니오로 채우지 않는다)."""
    category = re.sub(r"\s*\([^()]*\)\s*$", "", label).strip()
    subject = re.sub(r"\s+(?:해당\s+)?여부$", "", category)
    if subject != category and subject and re.fullmatch(
        rf"(?:(?:저는|나는|제가)\s+)?{re.escape(subject)}\s*(?:이|가)\s*아닙니다\.?", quote.strip()
    ):
        return True
    said = _plain(quote)
    words = [_plain(word) for word in re.findall(r"[가-힣A-Za-z0-9]{2,}", label) if word not in {"여부", "존재", "해당"}]
    return bool(_NEGATIONS.search(quote)) and any(word[i:i + 2] in said for word in words for i in range(len(word) - 1))


_COUNTS = {"한": 1, "두": 2, "세": 3, "네": 4, "다섯": 5, "여섯": 6, "일곱": 7, "여덟": 8, "아홉": 9, "열": 10}
_COUNTED = re.compile(r"(?<![가-힣])(한|두|세|네|다섯|여섯|일곱|여덟|아홉|열)\s*(?:명|번|개|회|살|달|건|차례)")
_SCALES = {"": 1, "백": 10 ** 2, "천": 10 ** 3, "만": 10 ** 4, "백만": 10 ** 6, "천만": 10 ** 7, "억": 10 ** 8}
_NUMBER = re.compile(r"(?<![\d.,])(\d[\d,]*(?:\.\d+)?)\s*(천만|백만|억|만|천|백)?")
_SPOKEN = re.compile(r"\s*(개월|달|년|주|일|시간|분|초|회|번|차례|명|인|사람|개|대|권|장|건|원|%|퍼센트|살|세)")
_UNIT_NAMES = {"달": "개월", "번": "회", "차례": "회", "인": "명", "사람": "명", "퍼센트": "%", "살": "세"}
_LABEL_UNITS = ((("개월", "월수"), {"개월"}), (("년수", "연수"), {"년"}), (("주수",), {"주"}), (("일수", "경과일"), {"일"}), (("시간",), {"시간"}), (("횟수", "회수"), {"회", "건"}),
                (("인원", "명수"), {"명"}), (("나이", "연령"), {"세"}), (("비율", "률", "%"), {"%"}))


def _label_units(label: str) -> set[str]:
    found = {unit for words, units in _LABEL_UNITS if any(word in label for word in words) for unit in units}
    if found:
        return found
    if re.search(r"(?:금액|[료비금])$", label.strip()):
        return {"원"}
    if not label.rstrip().endswith("수"):
        return set()
    people = {"명"} if re.search(r"(?:[가-힣]{2}자|(?:인|직|회|정|사|대|요|구성)원|학생|강생|[고관승문람광용숙]객|사람|가족|명)\s*수$", label.rstrip()) else set()
    return {"회", "개", "대", "권", "장", "건"} | people


_PARTICLE = re.compile(r"(?:이|가|은|는|을|를|의|로|으로|와|과|도|만|면|에|예|입|까지|부터|정도|쯤)")
_RELATIVE = re.compile(r"\s*(?:전|뒤|후|이후|이전|안|내|이내|만|마다|당)(?:[가-힣]{0,2}(?:\s|$)|[^가-힣])")
_PLAIN_WORDS = {"여부", "존재", "해당", "총", "기준", "최대", "최소", "수", "일수", "횟수", "개월수", "시간", "금액", "이용", "사용"}
_HEAD = re.compile(r"(?:일수|횟수|개월수|수|시간|금액)[가-힣]?")


def _label_words(label: str) -> list[str]:
    words = [re.sub(r"(?:일수|횟수|개월수|수)$", "", word) if len(word) > 2 else word for word in re.findall(r"[가-힣A-Za-z]{2,}", _text(label))]
    return [_plain(word) for word in words if len(word) >= 2 and word not in _PLAIN_WORDS]


_CASE = r"(?:은|는|이|가|을|를|의|에|에서|도|만|로|으로|와|과|부터|까지)?"
_VERB = r"(?:하(?:면|고|는|니|여|다|지|려면)?|해(?:서|도|요)?|했(?:고|는데|으면|어요|다|지만)?|한|할|함|되(?:면|고|는)?|된|됐(?:고|으면|어요|다)?)"


def _is_word(word: str, said: str, ending: str = rf"(?:{_CASE}|{_VERB})") -> bool:
    """낱말 전체가 같은지. 뒤에는 조사나 「하다」만 붙을 수 있다(「조리실」은 「조리」가 아니다)."""
    return bool(re.fullmatch(re.escape(word) + ending, said))


def _name_alone(quote: str, label: str) -> bool:
    """인용이 조건 이름의 낱말뿐이라 그렇다고 말한 것이 아닌지. 이름의 낱말이 모두 있으면(「미성년 회원이」) 말한 것으로 본다."""
    names = [_plain(word) for word in re.findall(r"[가-힣A-Za-z0-9]{2,}", _text(label)) if word not in {"여부", "존재", "해당"}]
    said = [_plain(word) for word in re.findall(r"[가-힣A-Za-z0-9]+", _text(quote))]
    if any(not any(_is_word(name, word, _CASE) for name in names) for word in said):
        return False
    return len(said) < 2 or any(not any(_is_word(name, word, _CASE) for word in said) for name in names)


def _shares_name(said: str, label: str) -> bool:
    """말한 부분에 조건 이름과 겹치는 낱말(두 글자 이상)이 있는지. 「사용」처럼 흔한 말은 세지 않는다."""
    words = [re.sub(r"(?:여부|존재|해당|사용|이용|발생)", " ", word) for word in re.findall(r"[가-힣A-Za-z0-9]{2,}", _text(label))]
    pairs = {part[i:i + 2] for word in words for part in word.casefold().split() for i in range(len(part) - 1)}
    spoken = _words(said)
    return any(pair in _plain(said) for pair in pairs) or any(
        _alias_word(unit, word) for form in _name_forms(label) for unit in form if len(_alts(unit)) > 1 for word in spoken)


# 「예」는 문장 전체가 「(저는/어제) + 조건 이름 + 했어요/했으면/하면 (+ 묻는 말)」 틀에 맞을 때만 받는다. 틀 밖의 말은 모두 받지 않는다.
_LEAD = {"네", "예", "저는", "제가", "내가", "나는", "저도", "전", "저", "저희는", "저희가", "이미", "벌써", "미리", "새로", "직접", "정식으로", "무사히"}
# 이름 앞에 올 수 있는 때의 말. 내일·내년처럼 앞날을 가리키는 말은 받지 않는다.
_TIME = re.compile(r"(?:(?:19\d\d|20[0-2]\d)년|\d{1,2}(?:월|일)|이번|지난|저번|작년|재작년|올해|지난해|이번달|지난달|저번달|이번주|지난주|저번주|어제|어젯밤|그제|그저께|오늘|방금|아까|최근|"
                   r"학기|달|주|주말|말|초|중순|오전|오후|아침|저녁|밤)(?:에|에는|엔|부터)?")
_BETWEEN = {"이미", "다", "모두", "잘", "무사히", "정식으로"}
_PAST = r"(?:으면|는데요|는데|고|지만|으니|다면|어요|습니다|다|음)"
_JOINS = {"으면", "는데", "는데요", "고", "지만", "으니", "다면", "면", "이면", "인데", "이라면", "있으면", "있는데", "있고"}
_SAID = r"(?:했|됐)" + _PAST + r"|(?:하|되)면|한|된|이면|인데|이라면|이에요|예요|입니다|있" + r"(?:으면|는데|고|어요|습니다|다|음)"
_SAME_ACT = {"보유": r"있(?:으면|는데|고|어요|습니다|다|음)", "착용": rf"(?:썼|꼈|입었|신었){_PAST}|(?:쓰|끼|입으|신으)면", "탑승": rf"탔{_PAST}|타면",
             "수검": rf"받았{_PAST}|받으면", "이수": rf"마쳤{_PAST}|마치면", "사용": rf"썼{_PAST}|쓰(?:면|고)", "발생": rf"(?:났|생겼|튀었){_PAST}|(?:나|생기|튀)면",
             "변경": rf"(?:바꿨|바뀌었){_PAST}|(?:바꾸|바뀌)면", "근무": rf"일했{_PAST}|일하면", "수령": rf"받았{_PAST}|받으면"}
_HEADS = re.compile(r"(?:사람|분|경우)(?:도|은|는|이면|이라도)")
# 같은 문장의 뒷말이나 메시지의 다른 문장에 이런 말이 있으면 본인이 한 일이라고 보지 않는다(바람, 짐작, 남의 일, 전해 들은 말, 취소).
_UNSAID = re.compile(r"있는데|있어요|없|계세|싶|좋겠|좋았|텐데|바람|말겠|아직|같아|같은|줄\s*알|오해|착각|실수|잘못|정정|철회|취소|뻔|셈|모르|상관|관계없|무관|라고|"
                     r"대요|래요|된대|준대|할까|던데|아니|말고|했지만|겠지만|봐요|보려|하려|예정|계획|생각|이혼|다시|농담|거짓|장난|사실|말하면|얘기|이야기|일인데|"
                     r"가정|만약|만일|걱정|어쩌|복직|입사|돌아|이렇게|쓰면|적으면|서류|무효|반려|번복|가짜|게임|소설|예문|형식상|서류상|문자|번역|맞춤법|문장|기준이|건이|일이에요|말이에요|들었|들은|꿈|소문|뉴스|드라마|영화|대신|다녀|다니")
_WISH = re.compile(r"(?:하|해|했)(?:는|는데|고|기|면|길|서|요|도|다|으니)?|했는데|했지만")
# 앞 문장을 따옴말로 만드는 첫 말(「퇴사했어요. 하면 되나요?」).
_QUOTE_START = {"하면", "해도", "하고", "해서", "하니까", "라고", "이라고", "라면", "치면", "쓰면", "적으면"}
_PARTICLE_START = re.compile(r"는|은|를|을|라는|라고|란|고|이|가|이라는")


def _name_units(label: str) -> list[str]:
    return [_plain(word) for word in re.sub(r"(?:여부|존재|해당)", " ", _text(label)).split() if len(word) >= 2]


# 공통 동의어(조건 이름의 낱말 하나를 바꿔 말한 것). 30건 질문을 보지 않고 보험·생활의 흔한 말로 만들었다. 뜻이 넓은 말(되다·하다·있다)은 넣지 않는다.
_SAME_WORDS = (("합산", "합계"), ("동일", "같은"), ("재해", "사고"), ("중도", "도중"), ("통지", "알림"), ("청구", "신청"), ("해지", "해약"), ("수령", "수취"))
_ALIASES = {word: group for group in _SAME_WORDS for word in group}
_SOFT = {"구간", "실제"}


def _alts(unit: str) -> tuple[str, ...]:
    return _ALIASES.get(unit, (unit,))


def _alias_word(unit: str, word: str) -> bool:
    return any(_is_word(alt, word, _CASE) for alt in _alts(unit))


def _name_forms(label: str) -> list[list[str]]:
    """조건 이름의 표기들. 괄호 속 말을 빼고, 「또는·/」로 갈린 이름은 각각 표기로 만든다(한 낱말 토막에는 마지막 토막의 꼬리말을 붙인다).
    「·」는 「그리고」일 수 있어 풀지 않는다. 「구간·실제」는 두 낱말 이상 남을 때만 뺀다. 이름을 핵심 낱말 하나로 줄이지는 않는다."""
    plain = re.sub(r"\([^)]*\)", " ", _text(label))
    parts = [part.split() for part in re.split(r"\s+또는\s+|/", plain) if part.split()]
    if len(parts) > 1 and len(parts[-1]) > 1:
        parts = [part + parts[-1][1:] if len(part) == 1 else part for part in parts[:-1]] + [parts[-1]]
    forms = [_name_units(label)]
    for part in parts:
        units = [_plain(word) for word in part if word not in {"여부", "존재", "해당"} and len(word) >= 2]
        soft = [unit for unit in units if unit not in _SOFT]
        for form in (units, soft if len(soft) >= 2 else units):
            if form and form not in forms:
                forms.append(form)
    return [form for form in forms if form]


def _forms_with_letters(label: str, forms: Sequence[Sequence[str]]) -> list[list[str]]:
    """A08: 이름 가운데에 있는 한 글자 낱말(「납입기간 중 해지」의 「중」)을 그대로 둔 표기. 틀 검사(_frame_from)에서만 쓴다.
    이름에 있는 그 글자만 사이에 올 수 있고, 이름에 없는 말(「후」「전」)은 여전히 받지 않는다. 처음·끝 낱말은 한 글자가 될 수 없다."""
    plain = re.sub(r"\([^)]*\)", " ", _text(label))
    extra = []
    for part in re.split(r"\s+또는\s+|/", plain):
        units = [_plain(word) for word in part.split() if word not in {"여부", "존재", "해당"}]
        if len(units) >= 3 and len(units[0]) >= 2 and len(units[-1]) >= 2 and any(len(unit) == 1 for unit in units) and units not in forms:
            extra.append(units)
    return extra


def _noun_at(words: Sequence[str], i: int, units: Sequence[str]) -> int | None:
    """「같은 사고로」처럼 이름 낱말이 차례로 놓이고 마지막이 「~로·~으로」이면 그 낱말 자리."""
    if not units or i + len(units) > len(words):
        return None
    for k, unit in enumerate(units[:-1]):
        if not _alias_word(unit, words[i + k]):
            return None
    last = words[i + len(units) - 1]
    return i + len(units) - 1 if any(re.fullmatch(re.escape(alt) + r"(?:로|으로)", last) for alt in _alts(units[-1])) else None


def _pieces(unit: str) -> list[str]:
    """「주소변경」→「주소」「변경」, 「근로계약서」→「근로」「계약서」(남는 글자는 마지막 토막에 붙인다)."""
    pieces = [unit[k:k + 2] for k in range(0, len(unit) - 1, 2)]
    if len(unit) % 2:
        pieces[-1] += unit[-1]
    return pieces


def _verb_at(words: Sequence[str], i: int, units: Sequence[str]) -> tuple[int, str] | None:
    """units가 words[i]부터 차례로 놓이고 끝에 「했다·하면」 꼴이 붙으면 (동사 자리, 동사 끝말)."""
    if not units or i >= len(words):
        return None
    unit, rest, word = units[0], units[1:], words[i]
    if rest:
        if unit == "지연" and word == "늦게" or _alias_word(unit, word):
            return _verb_at(words, i + 1, rest)
        return _verb_at(words, i, [*_pieces(unit), *rest]) if len(unit) >= 4 else None
    for alt in _alts(unit):
        if (found := re.fullmatch(re.escape(alt) + f"({_SAID})", word)):
            return i, found.group(1)
    if unit in _SAME_ACT and re.fullmatch(_SAME_ACT[unit], word):
        return i, word
    if _alias_word(unit, word):
        j = i + 1
        while j < len(words) and words[j] in _BETWEEN:
            j += 1
        if j < len(words) and (found := re.fullmatch(rf"(?:했|됐|받았)({_PAST})|(?:하|되|받으)(면)", words[j])):
            return j, found.group(1) or found.group(2)
        return None
    return _verb_at(words, i, _pieces(unit)) if len(unit) >= 4 else None


def _words(sentence: str) -> list[str]:
    return [word for word in (_plain(item).strip(".,!~?") for item in sentence.split()) if word]


# 꼬리와 다른 문장에 올 수 있는 말: 고른 규칙의 글(이름·목적·조건 이름)에 낱말 머리로 나오는 말과 정해진 질문 말뿐이다.
# 그 밖의 말(남, 휴직, 맞나요…)과 조건 이름 자체, 지난 일·반사실 어미, 남을 가리키는 말은 받지 않는다.
_ASK_WORDS = {"그럼", "그러면", "혹시", "그래도", "이때", "어떻게", "언제", "언제까지", "얼마", "얼마나", "몇", "무엇", "뭐", "뭘", "어디", "어디서", "누가", "누구",
              "수", "것", "건", "거", "게", "또", "꼭", "바로", "모두", "다", "저도", "저는", "제가", "경우", "경우에", "경우에는", "때", "때도", "때는", "이런", "그런",
              "회사에", "회사에서", "보험회사에", "보험사에", "안인가요", "안인지", "이내인가요", "이내인지", "넘나요", "넘는지"}
_ASK_HEADS = ("되", "돼", "될", "됩", "나오", "나와", "나올", "받", "있", "주", "줘", "줄", "드리", "가능", "해당",
              "적용", "지급", "보장", "보상", "면제", "인정", "처리", "정해", "정하", "평가", "보나", "봐", "볼", "알려", "알리", "알릴", "빠지", "빠질",
              "바뀌", "바뀔", "넘어", "할인", "돌려", "청구", "신청", "끝나", "제외", "포함", "환급", "물어야", "내야")
# 「하다」 꼴은 「~해야 하나요」「어떻게 하나요」처럼 앞말에 기댈 때만 받는다(「퇴사했으면 하나요?」는 바람으로 읽힌다).
_DO_WORDS = {"하나요", "하나", "합니까", "하죠", "할까요", "해요", "하면", "되나요"}
_ASK_END = re.compile(r".*(?:나요|까요|가요|습니까|는지|은지|인지|죠|요|야|면|고|을|는|게|지)$")
_STRIP = re.compile(r"(?:이랑|이나|에서|에게|으로|까지|부터|이면|이라도|이|가|을|를|은|는|도|만|에|로|의|와|과|나|면)$")
_PAST_MARK = re.compile(r"[았었였했됐웠겠]")
_OTHERS = re.compile(r"(?:근로자|노동자|사장|과장|부장|차장|팀장|대리|대표|회장|와이프|신랑|자녀|애들|아이들|남의|남이|남도|타인|상대방)")


def _vocab(text: str, units: Sequence[str]) -> tuple[str, ...]:
    """규칙의 글을 낱말로 나눠 조사를 뗀 머리를 모은다(한 글자 낱말은 「ㄹ 수」 비교에만 쓴다). 조건 이름으로 시작하는 낱말은 넣지 않는다."""
    heads = []
    for item in _text(text).split():
        for word in re.split(r"[·/,]", _plain(item).strip(".,!?~:;()[]\"'「」")):
            stem = _STRIP.sub("", word)
            for head in {word, stem} if len(stem) >= 2 else {word}:
                if head and not any(head.startswith(unit) for unit in units):
                    heads.append(head)
    return tuple(heads)


def _loose(syllable: str) -> str:
    """받침만 다른 글자를 모두 받는 글자 묶음(「힌」→「히·힌·힐…」)."""
    code = ord(syllable) - 0xAC00
    if not 0 <= code < 11172:
        return re.escape(syllable)
    base = 0xAC00 + code // 28 * 28
    return f"[{chr(base)}-{chr(base + 27)}]"


def _rule_word(word: str, vocab: Sequence[str], units: Sequence[str], before: str, after: str) -> bool:
    """꼬리·다른 문장의 낱말 하나가 받을 수 있는 말인지."""
    stem = _STRIP.sub("", word)
    if _PAST_MARK.search(word) or _OTHERS.match(word):
        return False
    if any(word.startswith(unit) for unit in units):
        # 조건 이름은 이름 그대로(조사만 붙은 꼴)일 때만 받는다. 「퇴사인가요」「퇴사였나요」는 받지 않는다.
        return any(_is_word(unit, word, _CASE) for unit in units)
    if word in _ASK_WORDS or re.fullmatch(r"\d+(?:[가-힣]{0,2}|%)(?:이면|이|가|을|를|은|는|도|에|면)?", word):
        return True
    if word.startswith(_ASK_HEADS) and _ASK_END.fullmatch(word):
        return True
    if word in _DO_WORDS and (before.endswith("야") or before in {"어떻게", "뭘", "무엇을", "언제"}):
        return True
    if any(len(head) >= 2 and (word.startswith(head) or (len(stem) >= 2 and head.startswith(stem))) for head in vocab):
        return True
    if len(stem) >= 3 and any(len(head) >= 6 and stem in head for head in vocab):
        return True
    # 「막히나요」(규칙: 막힌다)·「쓸 수」(규칙: 쓴다)처럼 끝 받침만 바뀐 꼴. 낱말 머리끼리만 비교한다.
    if len(word) >= 3:
        shape = re.compile(re.escape(word[0]) + _loose(word[1]))
        return any(len(head) >= 2 and shape.match(head) for head in vocab)
    if len(word) == 1 and after == "수":
        return any(re.match(_loose(word), head) for head in vocab)
    return False


def _only_rule_words(words: Sequence[str], vocab: Sequence[str], units: Sequence[str]) -> bool:
    return bool(words) and all(
        _rule_word(word, vocab, units, words[k - 1] if k else "", words[k + 1] if k + 1 < len(words) else "") for k, word in enumerate(words))


def _frame_yes(text: str, span: tuple[int, int], label: str, rule_text: str = "", others: Sequence[str] = ()) -> bool:
    """인용이 든 문장이 「(저는/어제) + 조건 이름 + 했어요/했으면/하면 (+ 묻는 말)」 틀에 통째로 맞는지.
    이름 앞에는 허용한 말만 올 수 있고, 메시지의 다른 문장에 남의 일·취소·부정을 가리키는 말이 있으면 받지 않는다.
    이름은 표기(_name_forms) 가운데 하나만 맞으면 된다. 같은 규칙의 다른 조건 이름이 「~로」 꼴로 앞에 오면(「같은 사고로 장해지급률 합계가 …」) 앞말로 받는다."""
    sentences = list(_SENTENCES.finditer(text))
    forms = _name_forms(label)
    mine = [sentence for sentence in sentences if sentence.start() <= span[0] < sentence.end()]
    if not forms or not mine:
        return False
    sentence = mine[0]
    units = [unit for form in forms for unit in form]
    vocab = _vocab(f"{rule_text} {label}", units)
    if not _others_ok(sentences, sentence, vocab, units):
        return False
    body = sentence.group().strip()
    words = _words(body)
    asks = body.endswith("?") or _sentence_asks(body)
    free = next((k for k, word in enumerate(words) if not (word in _LEAD or _TIME.fullmatch(word))), len(words))
    starts = set(range(min(free, len(words) - 1) + 1))
    other_forms = [form for name in others if name != label for form in _name_forms(name)]
    causes = {end + 1 for start in list(starts) for form in other_forms if (end := _noun_at(words, start, form)) is not None}
    if any(_frame_from(words, starts | causes, form, asks, vocab, units) for form in [*forms, *_forms_with_letters(label, forms)]):
        return True
    # 이 조건 이름이 「~로」 꼴이고, 뒤가 같은 규칙의 다른 조건 틀에 맞으면 받는다(「같은 사고로 장해지급률 합계가 50% 이상이면」).
    own = {end + 1 for start in starts for form in forms if (end := _noun_at(words, start, form)) is not None}
    return bool(own) and any(_frame_from(words, own, form, asks, vocab, units) for form in other_forms)


def _others_ok(sentences: Sequence[re.Match[str]], sentence: re.Match[str], vocab: Sequence[str], units: Sequence[str]) -> bool:
    """다른 문장은 남의 일·취소를 가리키지 않는 묻는 말만 둘 수 있다. 그 밖의 서술문이 하나라도 있으면 받지 않는다."""
    for other in sentences:
        if other is sentence:
            continue
        said = _words(other.group())
        if not said or not (other.group().strip().endswith("?") or _sentence_asks(other.group().strip())):
            return False
        if _UNSAID.search(other.group()) or _PERSON.search(other.group()) or _NEGATIONS.search(other.group()) or _PARTICLE_START.fullmatch(said[0]):
            return False
        if not _only_rule_words(said, vocab, units) or said[0] in _QUOTE_START:
            return False
    return True


def _clean_tail(tail: Sequence[str], asks: bool, vocab: Sequence[str], units: Sequence[str]) -> bool:
    joined = " ".join(tail)
    return bool(tail) and asks and not _UNSAID.search(joined) and not _PERSON.search(joined) and not _NEGATIONS.search(joined) and _only_rule_words(tail, vocab, units)


def _clean_lead(words: Sequence[str], vocab: Sequence[str]) -> bool:
    """숫자·부정 꾸밈말 앞의 말은 앞말(저는·어제), 조건 이름, 규칙 글의 낱말뿐이어야 한다(「남편이」「휴대폰을」「만약」은 받지 않는다)."""
    return all(word in _LEAD or _TIME.fullmatch(word) or (not _PERSON.fullmatch(word) and not _UNSAID.search(word) and _rule_word(word, vocab, (), "", ""))
               for word in words)


def _sentence_at(text: str, at: int) -> tuple[list[re.Match[str]], re.Match[str] | None]:
    sentences = list(_SENTENCES.finditer(text))
    return sentences, next((sentence for sentence in sentences if sentence.start() <= at < sentence.end()), None)


def _number_clause(text: str, left: int, right: int, label: str, rule_text: str) -> bool:
    """「간병인을 200일 썼으면 … 되나요?」: 숫자 앞은 깨끗한 앞말, 숫자 뒤는 같은 뜻 동사(「~으면·~는데」)와 깨끗한 묻는 꼬리여야 한다."""
    sentences, sentence = _sentence_at(text, left)
    if sentence is None:
        return False
    units = [unit for form in _name_forms(label) for unit in form]
    vocab = _vocab(f"{rule_text} {label}", ())
    if not _others_ok(sentences, sentence, vocab, ()):
        return False
    before = _words(text[sentence.start():left])
    after = _words(text[right:sentence.end()])
    if not after or not re.fullmatch(r"[가-힣%]{0,3}", after[0]) or len(after) < 2:
        return False
    verb, tail = after[1], after[2:]
    body = sentence.group().strip()
    asks = body.endswith("?") or _sentence_asks(body)
    if not _number_act(verb, label) or not _clean_lead(before, vocab):
        return False
    if not any(verb.endswith(join) for join in _JOINS):
        return not tail and not asks
    return not (tail and _WISH.fullmatch(tail[0])) and _clean_tail(tail, asks, vocab, units)


_NEG_ACT = {"사용": ("쓰지", "사용하지", "이용하지"), "착용": ("쓰지", "끼지", "입지", "신지", "착용하지"), "탑승": ("타지", "탑승하지"),
            "변경": ("바꾸지", "변경하지"), "근무": ("일하지", "근무하지"), "수령": ("받지", "수령하지"), "보유": ("갖지", "보유하지")}


def _not_clause(text: str, span: tuple[int, int], label: str, rule_text: str) -> bool:
    """「(저는) 간병인을 쓰지 않은 날도 급여금이 나오나요?」: 이름 낱말 + 같은 뜻 동사의 「~지 않은」 + 날·때·경우 + 깨끗한 묻는 꼬리."""
    sentences, sentence = _sentence_at(text, span[0])
    if sentence is None:
        return False
    forms = _name_forms(label)
    units = [unit for form in forms for unit in form]
    vocab = _vocab(f"{rule_text} {label}", units)
    if not _others_ok(sentences, sentence, vocab, units):
        return False
    body = sentence.group().strip()
    words = _words(body)
    asks = body.endswith("?") or _sentence_asks(body)
    for n, word in enumerate(words):
        if word not in {"않은", "안한", "못한"} or n < 2 or n + 1 >= len(words) or not _NOT_HEAD.fullmatch(words[n + 1]):
            continue
        verb, before, tail = words[n - 1], words[:n - 1], words[n + 2:]
        acts = {act for unit in units for act in (*_NEG_ACT.get(unit, ()), unit + "하지", unit + "되지")}
        lead = next((k for k, item in enumerate(before) if not (item in _LEAD or _TIME.fullmatch(item))), len(before))
        nouns = before[lead:]
        named = bool(nouns) and all(any(_alias_word(unit, item) for unit in units if unit not in _SOFT) for item in nouns)
        if verb in acts and named and tail and not re.match(r"[있없]", tail[0]) and _clean_tail(tail, asks, vocab, units):
            return True
    return False


def _frame_from(words: Sequence[str], starts: set[int], units: Sequence[str], asks: bool, vocab: Sequence[str], names: Sequence[str]) -> bool:
    for start in sorted(starts):
        hit = _verb_at(words, start, units)
        if not hit:
            continue
        at, end = hit
        tail = words[at + 1:]
        if end in {"한", "된"}:
            if not tail or not _HEADS.fullmatch(tail[0]):
                continue
            tail = tail[1:]
        elif not any(end.endswith(join) for join in _JOINS):
            if not tail and not asks:
                return True
            continue
        joined = " ".join(tail)
        wish = end.endswith("면") and _WISH.fullmatch(tail[0]) if tail else False
        if tail and asks and not wish and not _UNSAID.search(joined) and not _PERSON.search(joined) and not _NEGATIONS.search(joined) and _only_rule_words(tail, vocab, names):
            return True
    return False


_NOT_DONE = re.compile(r"려다|려고|려는|려면|준비|예정|계획|생각|싶|대신|방법|절차|위치|구역|그만|궁금|알려|물어|문의|는지")
_PERSON = re.compile(r"(친구|가족|동생|형|언니|누나|오빠|부모님?|엄마|아빠|어머니|아버지|남편|아내|동료|지인|이웃|아들|딸|손님|사촌|선배|후배|친척|삼촌|이모|고모|할머니|할아버지|배우자|직원|상사|[가-힣]+님|[가-힣]+분)"
                     r"(?:이|가|은|는|도|의|을|를|에게|한테|께서)?")


def _named(left: int, right: int, part: tuple[int, int], text: str, label: str, rule_text: str = "") -> bool:
    """조건 이름의 낱말이 숫자 바로 앞 낱말에 있거나 「12개의 화분」처럼 바로 뒤에 붙어 있는지."""
    before = text[part[0]:left].split()
    words = _label_words(label)
    if before and _HEAD.fullmatch(before[-1]):  # 「썰매 이용 시간이 5시간」: 이름의 나머지 낱말이 모두 그 앞에 있어야 한다.
        head = [_plain(word) for word in before[-len(_text(label).split()) - 1:]]
        return bool(words) and all(any(_is_word(word, said) for said in head) for word in words)
    before = before[-1:]
    spoken = _SPOKEN.match(text, right)
    end = spoken.end() if spoken else right
    modified = re.match(r"(?:의)?\s+([가-힣A-Za-z]+)", text[end:part[1]])
    near = [_plain(word) for word in [*before, *([modified.group(1)] if modified else [])]]
    if modified and _number_act(modified.group(1), label):
        return _number_clause(text, left, right, label, rule_text)
    return any(_is_word(word, said) for word in words for said in near)


def _number_act(word: str, label: str) -> bool:
    """숫자 바로 뒤 낱말이 조건 이름 낱말의 같은 뜻 동사인지(「사용일수」의 「200일 썼으면」)."""
    names = {re.sub(r"(?:일수|횟수|개월수|시간|수)$", "", item) for item in re.findall(r"[가-힣]{2,}", _text(label))}
    return any(name in _SAME_ACT and re.fullmatch(_SAME_ACT[name], _plain(word)) for name in names)


_WITHDRAWAL_ELAPSED = {
    "보험증권수령일부터철회판단일까지경과일": r"(?:보험\s*)?증권(?:을|이)?\s*(?:받은|수령한)\s*지\s*$",
    "청약일부터철회판단일까지경과일": r"청약(?:을)?\s*한\s*지\s*$",
}


def _number_fits(row: tuple[int, int, float, str], part: tuple[int, int], text: str, label: str, asked: bool, rule_text: str = "") -> bool:
    """단위가 어긋나지 않고, 조건 이름이 바로 옆에 있거나 그 조건 하나만 되물은 데 대한 답일 때만 그 조건의 숫자다."""
    left, right, _, unit = row
    units, spoken = _label_units(label), _SPOKEN.match(text, right)
    end = spoken.end() if spoken else right
    if units and unit and unit not in units:
        return False
    if not spoken and units and re.match(r"[가-힣A-Za-z]", text[end:]) and not _PARTICLE.match(text, end):
        return False  # 모르는 단위
    if unit and _RELATIVE.match(text[end:]) and not any(word in label for word in ("전", "뒤", "후", "경과", "지난")):
        return False  # 「3일 전」「3일 안에」「3일마다」는 그 조건의 값이 아니다.
    elapsed = _WITHDRAWAL_ELAPSED.get(_plain(label))
    if elapsed and not asked:
        if _not_own_no(text, [text[part[0]:part[1]]]):
            return False
        if unit == "일" and re.search(elapsed, text[part[0]:left]):
            return bool(re.match(r"\s*(?:[,.;!?]|$|(?:이\s*)?(?:됐|되었|지났|경과했|입니다|이에요|이고|이지만))", text[end:part[1]]))
    return asked or _named(left, right, part, text, label, rule_text)


def _numbers(text: str) -> list[tuple[int, int, float, str]]:
    """질문에 적힌 숫자(시작, 끝, 값, 단위). 「3만 5천」처럼 이어진 것은 값을 짐작하지 않는다."""
    digits = [(match.start(), match.end(), float(match.group(1).replace(",", "")) * _SCALES[match.group(2) or ""], bool(match.group(2))) for match in _NUMBER.finditer(text)]
    found = []
    for index, (left, right, number, scaled) in enumerate(digits):
        near = [digits[i] for i in (index - 1, index + 1) if 0 <= i < len(digits)]
        if any((other[3] or scaled) and (not text[other[1]:left].strip() if other[0] < left else not text[right:other[0]].strip()) for other in near):
            continue
        found.append((left, right, number))
    found += [(match.start(), match.end(1), float(_COUNTS[match.group(1)])) for match in _COUNTED.finditer(text)]
    rows = []
    for left, right, number in found:
        unit = _SPOKEN.match(text, right)
        rows.append((left, right, number, _UNIT_NAMES.get(unit.group(1), unit.group(1)) if unit else ""))
    return rows


_REPLY_ONLY = re.compile(r"(?:(?:네|예)[,.]?\s*)?(?:총|모두)?\s*(?:\d[\d,]*(?:\.\d+)?\s*(?:천만|백만|억|만|천|백)?|한|두|세|네|다섯|여섯|일곱|여덟|아홉|열)\s*"
                         r"(?:개월|달|년|주|일|시간|분|초|회|번|차례|명|인|사람|개|대|권|장|건|원|%|퍼센트|살|세)?\s*(?:이?요|예요|이에요|이예요|입니다|이었어요|였어요)?\s*[.!]?")


def _only_number(reply: str, label: str) -> bool:
    """답이 (조건 이름과) 숫자뿐인지. 다른 말이 섞이면 무엇의 숫자인지 알 수 없다."""
    named = r"\s*".join(re.escape(letter) for letter in _plain(label))
    return bool(_REPLY_ONLY.fullmatch(re.sub(rf"^\s*{named}\s*(?:은|는|이|가)?\s+", "", reply, flags=re.IGNORECASE).strip()))


def _reply_spans(replies: Replies, text: str, label: str) -> list[tuple[int, int]]:
    """이 조건 하나만 되물었고 숫자만 말한 답의 자리. 답은 합친 글의 끝에 차례로 놓여 있다."""
    found, end = [], len(text)
    for names, reply in reversed(replies):
        start = end - len(_text(reply))
        if start < 0 or text[start:end] != _text(reply):
            return []
        if len(names) == 1 and _plain(names[0]) == _plain(label):
            if _only_number(text[start:end], label):
                found.append((start, end))
            break  # 같은 것을 다시 물었으면 마지막 답만 본다.
        end = start - 1
    return found


def _places(value: float, span: tuple[int, int], parts: Sequence[tuple[int, int]], text: str, label: str, replies: Replies, rule_text: str = "") -> set[int]:
    """인용 속에서 값과 단위가 맞는 숫자의 자리. 숫자의 일부만 인용해도 숫자 전체로 본다."""
    answers = _reply_spans(replies, text, label)
    return {row[0] for row in _numbers(text) for part in parts
            if row[0] < span[1] and span[0] < row[1] and part[0] <= row[0] < part[1] and row[2] == value
            and _number_fits(row, part, text, label, any(a <= row[0] < b for a, b in answers), rule_text)}


def _number(value: Any) -> float | None:
    if isinstance(value, bool):
        return None
    if isinstance(value, str):
        said = re.findall(r"\d+(?:\.\d+)?", value.replace(",", "")) or [str(_COUNTS[item]) for item in _COUNTED.findall(value)]
        return float(said[0]) if len(said) == 1 and re.match(r"\s*\d", value) else None
    try:
        number = float(value)
    except OverflowError:
        return None
    return number if math.isfinite(number) else None


_YES, _NO = {"true", "예", "네", "yes"}, {"false", "아니오", "아니요", "no"}


def _conditions(node: Any) -> list[Mapping[str, Any]]:
    """조건과 예외를 가리지 않고 사실을 쓰는 항목을 모은다."""
    if isinstance(node, Mapping):
        own = [node] if "subject" in node and "datatype" in node else []
        return own + [item for value in node.values() for item in _conditions(value)]
    return [item for value in node for item in _conditions(value)] if isinstance(node, list) else []


def _fits(value: Any, datatype: Any) -> bool:
    """값이 규칙이 요구하는 종류와 형식에 그대로 맞는지 본다. 바꿔 맞추지 않는다."""
    if datatype == "boolean":
        return isinstance(value, bool)
    if datatype in {"integer", "decimal"}:
        return isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value) and (datatype == "decimal" or float(value).is_integer())
    if not isinstance(value, str) or not value:
        return False
    try:
        if datatype == "date":
            return date.fromisoformat(value).isoformat() == value
        if datatype == "datetime":
            return datetime.fromisoformat(value).isoformat() == value
    except ValueError:
        return False
    return datatype in {"string", "uri"}


def _usable(value: Any, item: Mapping[str, Any]) -> bool:
    listed, operator, datatype = item.get("value"), item.get("operator"), item.get("datatype")
    if operator == "CONTAINS" or (operator == "IN" and not isinstance(listed, list)) or not _fits(value, datatype):
        return False
    expected = [row for row in (listed if isinstance(listed, list) else [listed]) if row is not None]
    if any(not _fits(row, datatype) for row in expected):
        return False
    if datatype in {"string", "uri"}:
        return value in expected
    # 시간대가 다르면 글자 비교가 틀린다.
    return datatype != "datetime" or all(value[19:] == row[19:] for row in expected)


def _converted(value: Any, items: Sequence[Mapping[str, Any]], label: str) -> Any:
    """같은 값을 다른 종류로 받았을 때만 규칙의 종류로 바꾼다(글자 「2명」→숫자 2). 뜻을 바꾸지 않으며, 못 쓰면 None."""
    for option in (value, *_other_kinds(value, label)):
        if all(_usable(option, item) for item in items):
            return option
    return None


def _other_kinds(value: Any, label: str) -> tuple[Any, ...]:
    if isinstance(value, str):
        numbers = _numbers(_text(value))
        if len(numbers) == 1 and (not _label_units(label) or not numbers[0][3] or numbers[0][3] in _label_units(label)):
            return (int(numbers[0][2]) if numbers[0][2].is_integer() else numbers[0][2],)
    elif isinstance(value, (int, float)) and not isinstance(value, bool):
        return (str(value),)
    return ()


_KINDS = {"boolean": "예/아니오", "integer": "숫자", "decimal": "숫자", "date": "날짜", "datetime": "날짜"}


def _kind(items: Sequence[Mapping[str, Any]]) -> str:
    """조건이 받는 값의 종류. 글자는 규칙에 적힌 값만 통하므로 함께 보이고, 숫자 기준은 답을 유도하지 않게 보이지 않는다."""
    kind = _KINDS.get(str(items[0].get("datatype")))
    if kind:
        return kind
    allowed = [row for item in items for row in (item.get("value") if isinstance(item.get("value"), list) else [item.get("value")])]
    return "글자: " + ", ".join(dict.fromkeys(str(row) for row in allowed if row is not None))


def _loaded(ask: AskLlm, system: str, text: str) -> Mapping[str, Any]:
    """AI 답을 읽는다. 글 모양이 깨져 읽을 수 없을 때만 한 번 더 묻는다."""
    for _ in range(2):
        raw = ask(system, text)
        loaded = _load_plan(raw) if isinstance(raw, str) else None
        if isinstance(loaded, Mapping):
            return loaded
        if not isinstance(raw, str):
            break
    raise ValueError("unreadable")


def _rule(row: Any) -> Rule:
    if not isinstance(row, Mapping) or row.get("published") is not True:
        raise ValueError("rule")
    texts = [row.get(name) for name in ("ruleset_id", "name", "package_id")]
    numbers = [row.get(name) for name in ("revision", "package_version")]
    if any(not isinstance(item, str) or not item for item in texts) or any(type(item) is not int for item in numbers):
        raise ValueError("rule")
    purpose = row.get("purpose")
    return Rule(row["ruleset_id"], row["revision"], row["name"], purpose if isinstance(purpose, str) else "", row["package_id"], row["package_version"])


def list_rules(call: Call) -> list[Rule]:
    """게시된 규칙을 끝까지 읽는다. 일부만 보고 고르지 않도록 다 읽지 못하면 실패다."""
    rules: dict[str, Rule] = {}
    seen: set[str] = set()
    cursor: str | None = None
    for _ in range(LIST_CALLS):
        try:
            page = call("ruleset_list", {"limit": LIST_PAGE, **({"cursor": cursor} if cursor else {})})
        except McpError as error:
            if cursor and error.code in {"CURSOR_INVALID", "INVALID_PARAMS", "MCP_RPC_ERROR", "MCP_ARGUMENTS_INVALID", *DAON2_NOT_READY}:
                raise Stale from None  # 읽는 사이에 게시된 판본이 바뀌었다.
            raise
        rows = page.get("rulesets")
        if page.get("provenance") != DAON2_APPROVED or not isinstance(rows, list):
            raise ValueError("list")
        for row in rows:
            item = _rule(row)
            if item.ruleset_id in rules:
                raise ValueError("duplicate")
            rules[item.ruleset_id] = item
        if len(rules) > MAX_RULES:
            break
        cursor = page.get("next_cursor")
        if cursor is None:
            return list(rules.values())
        if not isinstance(cursor, str) or not cursor or cursor in seen:
            raise ValueError("cursor")
        seen.add(cursor)
    raise McpError("LIMIT_EXCEEDED")


def pick_rules(rules: Sequence[Rule], message: str, ask: AskLlm) -> Pick:
    if not rules:
        return Pick("none")
    listed = [f"- R{i}: {rule.name}" + (f" — {rule.purpose}" if rule.purpose else "") for i, rule in enumerate(rules, start=1)]
    loaded = _loaded(ask, PICK_SYSTEM, "\n".join(["[질문]", message, "", "[규칙]", *listed]))
    rows, known = loaded.get("rules"), {f"R{i}": rule for i, rule in enumerate(rules, start=1)}
    if type(loaded.get("sure")) is not bool or not isinstance(rows, list) or any(not isinstance(item, str) or item not in known for item in rows):
        raise ValueError("pick")
    chosen = list(dict.fromkeys(rows))
    if loaded["sure"] is False or len(chosen) > MAX_PICKED:
        return Pick("ambiguous", guessed=tuple(known[item] for item in chosen) if len(chosen) <= MAX_PICKED else ())
    return Pick("chosen", tuple(known[item] for item in chosen)) if chosen else Pick("none")


def read_published_rule(call: Call, rule: Rule) -> Mapping[str, Any]:
    try:
        body = call("ruleset_get", {"ruleset_id": rule.ruleset_id})
    except McpError as error:
        if error.code == "NOT_FOUND":
            raise Stale from None
        raise
    if body.get("provenance") != DAON2_APPROVED or body.get("published") is not True or not isinstance(body.get("formal"), Mapping):
        raise ValueError("rule")
    if (body.get("ruleset_id"), body.get("revision"), body.get("package_id"), body.get("package_version")) != (rule.ruleset_id, rule.revision, rule.package_id, rule.package_version):
        raise Stale
    return body


def _label(call: Call, key: str) -> str | None:
    try:
        found = call("ontology_get_concept", {"concept_id": key})
    except McpError as error:
        if error.code == "NOT_FOUND":
            return None
        raise
    if found.get("provenance") != DAON2_APPROVED or found.get("concept_id") != key or found.get("node_type") != "PROPERTY":
        return None
    return found["label"] if isinstance(found.get("label"), str) and found["label"].strip() else None


def read_conditions(call: Call, rules: Sequence[Rule]) -> list[Condition]:
    """고른 규칙이 사실을 쓰는 항목(조건과 예외)을 속성별로 모으고 이름을 찾는다."""
    items: dict[str, list[Mapping[str, Any]]] = {}
    for rule in rules:
        for item in _conditions(read_published_rule(call, rule)["formal"]):
            if not isinstance(item["subject"], str) or not item["subject"]:
                raise ValueError("subject")
            items.setdefault(item["subject"], []).append(item)
    if len(items) > MAX_CONDITIONS:
        raise McpError("LIMIT_EXCEEDED")
    return [Condition(key, _label(call, key), tuple(rows)) for key, rows in items.items()]


def _given(value: Any, items: Sequence[Mapping[str, Any]]) -> Any:
    """같은 뜻의 다른 표기(글자 「예」, 따옴표 친 숫자)를 하나로 맞춘다."""
    if not isinstance(value, str):
        return value
    text = _plain(value)
    if all(item.get("datatype") == "boolean" for item in items):
        return True if text in _YES else False if text in _NO else value
    if re.fullmatch(r"\d+(?:\.\d+)?", text):
        return float(text) if "." in text else int(text)
    return value


def _checked_value(loaded: Mapping[str, Any], condition: Condition, message: str, replies: Replies, rule_text: str = "", others: Sequence[str] = ()) -> tuple[Any, str, set[int]]:
    """(쓸 값, "used", 숫자의 자리) 또는 (None, 버린 이유, 빈 묶음). 인용이 여러 곳에 있으면 모든 곳에서 맞아야 한다."""
    label, quote, text = condition.label or "", loaded.get("quote"), _text(message)
    value = _given(loaded.get("value"), condition.items)
    spans = _spans(quote, text) if isinstance(quote, str) else []
    if not spans and value is True and isinstance(quote, str) and len(_plain(quote)) >= 5:
        spans = _spans(quote.rstrip(" ,.?!")[:-1], text)  # 말끝 한 글자만 바꿔 적은 인용. 부정과 묻는 말은 토막 전체로 다시 본다.
    if not isinstance(value, (bool, int, float, str)) or not spans:
        return None, "quote_not_in_message", set()
    if label.rstrip().endswith(_OUTCOMES):
        return None, "asked_or_outcome", set()
    if isinstance(value, str) and (not value.strip() or _plain(value) not in _plain(str(quote))):
        return None, "value_not_in_quote", set()
    if value is True and _name_alone(str(quote), label):
        return None, "name_only", set()
    number, places = _number(value), set()
    if isinstance(value, (int, float)) and not isinstance(value, bool) and number is None:
        return None, "value_not_in_quote", set()
    for span in spans:
        parts = _stated_parts(span, text, value)
        if not parts and value is False and _not_clause(text, span, label, rule_text):
            parts = [span]
        if not parts:
            return None, "asked_or_outcome", set()
        said = [text[left:right] for left, right in parts]
        if value is True and any(_NEGATIONS.search(part) for part in said) and not _NEGATIONS.search(label):
            return None, "denied", set()
        if value is True and not (any(_shares_name(part, label) for part in said) and _frame_yes(text, span, label, rule_text, others)):
            return None, "name_not_said", set()
        if value is False and not any(_denied(part, label) for part in said):
            return None, "not_denied", set()
        if value is False and _not_own_no(text, said):
            return None, "not_own_case", set()
        if number is not None and any(_NEGATIONS.search(part) for part in said) and not _NEGATIONS.search(label):
            return None, "denied", set()
        if number is not None:
            here = _places(number, span, parts, text, label, replies, rule_text)
            if not here and not isinstance(value, str):
                return None, "value_not_in_quote", set()
            places |= here
    converted = _converted(value, condition.items, label)
    if converted is not None and not isinstance(converted, (bool, str)) and not places:
        return None, "value_not_in_quote", set()
    return (None, "wrong_kind", set()) if converted is None else (converted, "used", places)


# 「아니요」는 부정하는 말이 원래 들어 있어 「예」의 _UNSAID(없·아니 포함)를 쓸 수 없다. 남의 일·바람·가정·전해 들은 말만 본다.
_NOT_OWN = re.compile(r"좋겠|싶|바람|텐데|예정|계획|생각|만약|만일|가정|얘기|이야기|라고|대요|래요")
_NOT_OWN_ASK = re.compile(r"는지|려면|려고|려는")


def _not_own_no(text: str, said: Sequence[str]) -> bool:
    """메시지에 남(남편·와이프 등)·바람·가정이 있거나, 인용이 조건 자체를 묻는 꼴(「안 했는지」)이면 본인의 「아니요」가 아니다."""
    return bool(_PERSON.search(text) or _OTHERS.search(text) or _NOT_OWN.search(text) or any(_NOT_OWN_ASK.search(part) for part in said))


def _one_owner(conditions: Mapping[str, Condition], found: dict[str, tuple[Any, set[int]]], results: dict[str, str], message: str, ask: AskLlm) -> None:
    """같은 자리의 숫자를 여러 조건이 쓰면 한 조건만 남긴다. 모르면 모두 버린다."""
    groups: list[tuple[set[int], list[str]]] = []
    for key, (_, spots) in found.items():
        places, keys = spots, [key]
        for group in [item for item in groups if item[0] & places]:
            groups.remove(group)
            places, keys = places | group[0], [*group[1], *keys]
        groups.append((places, keys))
    for _, keys in groups:
        if len(keys) < 2:
            continue
        listed = [f"- F{i}: {conditions[key].label}" for i, key in enumerate(keys, start=1)]
        owner = _loaded(ask, OWNER_SYSTEM, "\n".join(["[조건]", *listed, "", "[숫자]", str(found[keys[0]][0]), "", "[메시지]", message])).get("owner")
        for i, key in enumerate(keys, start=1):
            if owner != f"F{i}":
                del found[key]
                results[key] = "number_of_other_condition"


def _number_words(text: str, places: set[int]) -> str:
    """확인한 숫자 자리의 「숫자+단위」(예: 「200일」). 인용의 묻는 부분이나 다른 숫자는 담지 않는다. 숫자가 아닌 사실은 빈 글."""
    said = []
    for left, right, _, _ in _numbers(text):
        if left in places:
            spoken = _SPOKEN.match(text, right)
            said.append("".join(text[left:spoken.end() if spoken else right].split()))
    return ", ".join(dict.fromkeys(said))


def _status(loaded: Mapping[str, Any]) -> str:
    status = loaded.get("status")
    if status not in ("said", "not_said", "asked_only"):
        raise ValueError("status")
    return str(status)


REREAD_LIMIT = 2  # 질문 하나에서 다시 묻는 조건 수. 다시 묻는 조건마다 AI 호출이 최대 2번 늘어난다.


def _name_in_message(message: str, label: str) -> bool:
    """조건 이름의 표기 하나(_name_forms)의 낱말이 모두(공통 동의어 포함) 메시지에 낱말로 있는지. 다시 묻기를 정할 때만 쓴다(사실로 받는 검사는 따로 거친다)."""
    words = _words(_text(message))  # 끝말은 조사와 하다꼴(「동일한」, 「등록했으면」)까지 받는다
    return any(form and all(any(_is_word(alt, word) for alt in _alts(unit) for word in words) for unit in form) for form in _name_forms(label))


def _read_one(ask: AskLlm, condition: Condition, message: str, reread: bool) -> tuple[Mapping[str, Any], list[str]]:
    """조건 하나를 읽고, 다시 물었다면 읽은 결과 차례(감사 기록용)를 함께 돌려준다.

    예/아니오 조건을 「묻기만 함」으로 읽으면 같은 글로 다시 묻는다. 두 번째가 「말함」이면 세 번째를 물어, 두 번째와 세 번째가 같은 값의 「말함」일 때만
    두 번째 결과를 쓴다(그 뒤에도 인용·부정·남의 일 검사는 그대로 거친다). 기본 모델 게이트웨이(Media Bridge)는 temperature를 받지 않아 같은 입력에도 답이 갈린다
    (8차·A07 재확인, A09). 처음부터 「말함」이거나 숫자·날짜·글자 조건이면 한 번만 묻는다. 갈리거나 뒤쪽 답을 읽지 못하면 처음 읽은 결과를 둔다.
    A09(12-05 재조사): 「말하지 않음」도 조건 이름이 메시지에 그대로(공통 동의어 포함) 있으면 같은 방식으로 다시 묻는다. 이름이 없으면 한 번으로 끝낸다.
    """
    text = "\n".join(["[조건]", f"{condition.label} ({_kind(condition.items)})", "", "[메시지]", message])
    first = _loaded(ask, FACT_SYSTEM, text)
    status = _status(first)
    if status == "said" or _kind(condition.items) != _KINDS["boolean"] or not reread:
        return first, []
    if status == "not_said" and not _name_in_message(message, str(condition.label)):
        return first, []
    seen = [status]
    try:
        second = _loaded(ask, FACT_SYSTEM, text)
        seen.append(_status(second))
        if seen[-1] != "said":
            return first, seen
        third = _loaded(ask, FACT_SYSTEM, text)
        seen.append(_status(third))
    except ValueError:
        return first, [*seen, "unreadable"]
    values = [(type(item.get("value")), item.get("value")) for item in (second, third)]
    if seen[-1] != "said" or values[0] != values[1]:
        return first, seen
    if status == "not_said" and second.get("value") is not True:
        return first, seen  # 「말하지 않음」에서 시작한 다시 묻기는 「예」만 받는다(「아니요」는 틀 검사가 약해 가정을 사실로 쓸 수 있다)
    return second, seen


def read_facts(conditions: Sequence[Condition], message: str, ask: AskLlm, replies: Replies = (), rule_text: str = "") -> Reading:
    """조건마다 묻고(_read_one: 예/아니오 「묻기만 함」은 다시 묻는다), 인용과 값이 맞는 사실만 남긴다. 조건의 첫 답을 읽지 못하면 실패다."""
    rule_text = " ".join([rule_text, *(item.label or "" for item in conditions)])
    found: dict[str, tuple[Any, set[int]]] = {}
    results: dict[str, str] = {}
    quotes: dict[str, str] = {}
    rereads: dict[str, str] = {}
    for condition in conditions:
        if condition.label is None:
            results[condition.key] = "no_name"
            continue
        loaded, seen = _read_one(ask, condition, message, len(rereads) < REREAD_LIMIT)
        if seen:
            rereads[condition.key] = ">".join(seen)
        status = loaded["status"]
        if status != "said":
            results[condition.key] = status
            continue
        value, results[condition.key], places = _checked_value(loaded, condition, message, replies, rule_text, [item.label or "" for item in conditions])
        if value is not None:
            found[condition.key] = (value, places)
            if words := _number_words(_text(message), places):
                quotes[condition.key] = words
    _one_owner({item.key: item for item in conditions}, found, results, message, ask)
    return Reading({key: value for key, (value, _) in found.items()}, results, {key: quotes[key] for key in found if quotes.get(key)}, rereads)
