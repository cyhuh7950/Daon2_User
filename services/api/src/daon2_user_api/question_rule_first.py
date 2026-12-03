"""질문이 묻는 규칙을 먼저 고르고, 그 규칙의 조건을 하나씩 물어 사실을 읽는다(WO-N13).

판정은 하지 않는다. 못 읽으면 ValueError, 상한을 넘으면 McpError, 판본이 바뀌면 Stale이며 짐작해서 채우지 않는다.
"""

from __future__ import annotations

import math
import re
import unicodedata
from dataclasses import dataclass, field
from datetime import date, datetime
from typing import Any, Callable, Literal, Mapping, Sequence

from .mcp_client import McpError
from .question_external_evidence import DAON2_APPROVED, _load_plan

MAX_RULES = 200
MAX_PICKED = 2
MAX_CONDITIONS = 12
LIST_PAGE = 20
LIST_CALLS = 11

PICK_SYSTEM = (
    "You are a rule selector. Never answer the user and never ask the user anything. From the listed rules choose at most two that the question directly asks about. "
    "Use only the question, the rule names and their purposes. A rule is directly asked about even when the user's situation may turn out not to meet it. "
    "Sharing only a general word is not enough. If no rule deals with what is asked, set sure to true and return an empty list. If more than two match or you cannot tell, set sure to false. "
    'Return one JSON object with exactly one key, "answer". Its value must be a string containing the choice as JSON, with no other words. Example: '
    '{"answer":"{\\"sure\\":true,\\"rules\\":[\\"R1\\"]}"}.'
)
FACT_SYSTEM = (
    "You read one fact. Never answer the user and never ask the user anything. Decide whether the message itself gives the value of the one listed condition. "
    "status is \"said\" when the user states or supposes it, also in other words with the same meaning; \"asked_only\" when the message only asks about it; otherwise \"not_said\". "
    "Never guess and never infer it from common knowledge. A number belongs to the condition only when the message says that number about exactly this condition. "
    "value is true or false for yes/no, a number for numbers, otherwise the listed value or short text copied from the message. "
    "quote is the part of the message that states it, copied exactly, without the asked part. "
    'Return one JSON object with exactly one key, "answer". Its value must be a string containing the result as JSON, with no other words. Examples: '
    'condition "주차 시간 (숫자)" and message "경차를 4시간 세우면 요금이 얼마인가요?" give {"answer":"{\\"status\\":\\"said\\",\\"value\\":4,\\"quote\\":\\"4시간 세우면\\"}"}; '
    'condition "주차 등록 여부 (예/아니오)" and the same message give {"answer":"{\\"status\\":\\"not_said\\"}"}.'
)
OWNER_SYSTEM = (
    "You decide which one condition a number in the message is about. Never answer the user and never ask the user anything. Never guess. "
    "If the message does not make it clear, answer unknown. "
    'Return one JSON object with exactly one key, "answer". Its value must be a string containing the result as JSON, with no other words. Examples: '
    '{"answer":"{\\"owner\\":\\"F1\\"}"} or {"answer":"{\\"owner\\":\\"unknown\\"}"}.'
)

AskLlm = Callable[[str, str], "str | None"]
Call = Callable[[str, Mapping[str, Any]], Mapping[str, Any]]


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


@dataclass(frozen=True, slots=True)
class Condition:
    key: str
    label: str | None
    items: tuple[Mapping[str, Any], ...]


@dataclass(frozen=True, slots=True)
class Reading:
    facts: dict[str, Any] = field(default_factory=dict)
    results: dict[str, str] = field(default_factory=dict)  # 조건별 결과. 값과 인용은 넣지 않는다.


def _plain(text: str) -> str:
    return "".join(unicodedata.normalize("NFKC", text).casefold().split())


_OUTCOMES = ("가능성", "불이익", "결과", "효과")


def _asked_part(quote: str, message: str) -> bool:
    """인용이 질문 문장의 끝(묻는 말)까지 담고 있는지 본다."""
    said = _plain(quote).rstrip("?!.")
    return any(_plain(sentence).rstrip("?!.").endswith(said) for sentence in re.findall(r"[^?!.\n]*\?", message.replace("？", "?")))


_CONDITION_END = re.compile(r"^.*(?:으|이|하|되|다|라|지|나|가|오|기|쓰|주|내)면(?=[\s,])")


_NEGATIONS = re.compile(r"않|안\s|안[했된되한]|못|없|아니|아닌|미[가-힣]|불[가-힣]|말고")


def _denied(quote: str, label: str) -> bool:
    """「아니오」는 그 조건을 가리키는 말과 부정하는 말이 인용에 함께 있을 때만 쓴다(말하지 않은 것을 아니오로 채우지 않는다)."""
    said = _plain(quote)
    words = [_plain(word) for word in re.findall(r"[가-힣A-Za-z0-9]{2,}", label) if word not in {"여부", "존재", "해당"}]
    return bool(_NEGATIONS.search(quote)) and any(word[i:i + 2] in said for word in words for i in range(len(word) - 1))


_COUNTS = {"한": 1, "두": 2, "세": 3, "네": 4, "다섯": 5, "여섯": 6, "일곱": 7, "여덟": 8, "아홉": 9, "열": 10}
_COUNTED = re.compile(r"(?<![가-힣])(한|두|세|네|다섯|여섯|일곱|여덟|아홉|열)\s*(?:명|번|개|회|살|달|건|차례)")
_UNITS = (("월", re.compile(r"\d\s*(?:개월|달)"), ("개월", "월수")), ("년", re.compile(r"\d\s*년"), ("년수", "연수")),
          ("주", re.compile(r"\d\s*주"), ("주수",)), ("일", re.compile(r"\d\s*일"), ("일수",)))


def _number_stated(value: float, quote: str, label: str) -> bool:
    """사용자가 말한 숫자 그대로이고 단위가 다르지 않은지 본다(3개월을 일수 3으로 쓰지 않는다)."""
    said = [float(item) for item in re.findall(r"\d+(?:\.\d+)?", quote.replace(",", ""))] or [float(_COUNTS[item]) for item in _COUNTED.findall(quote)]
    if float(value) not in said:
        return False
    asked = {name for name, _, words in _UNITS if any(word in label for word in words)}
    spoken = {name for name, pattern, _ in _UNITS if pattern.search(quote)}
    return not asked or not spoken or bool(asked & spoken)


def _stated(value: Any, quote: str, label: str) -> bool:
    if isinstance(value, bool):
        return True
    if isinstance(value, (int, float)):
        return _number_stated(value, quote, label)
    return bool(value.strip()) and _plain(value) in _plain(quote)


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
        said = re.findall(r"\d+(?:\.\d+)?", value.replace(",", "")) or [str(_COUNTS[item]) for item in _COUNTED.findall(value)]
        if len(said) == 1 and _number_stated(float(said[0]), value, label):
            return (float(said[0]) if "." in said[0] else int(said[0]),)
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


def _loaded(raw: str | None) -> Mapping[str, Any]:
    loaded = _load_plan(raw) if isinstance(raw, str) else None
    if not isinstance(loaded, Mapping):
        raise ValueError("unreadable")
    return loaded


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
        page = call("ruleset_list", {"limit": LIST_PAGE, **({"cursor": cursor} if cursor else {})})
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
    loaded = _loaded(ask(PICK_SYSTEM, "\n".join(["[질문]", message, "", "[규칙]", *listed])))
    rows, known = loaded.get("rules"), {f"R{i}": rule for i, rule in enumerate(rules, start=1)}
    if type(loaded.get("sure")) is not bool or not isinstance(rows, list) or any(not isinstance(item, str) or item not in known for item in rows):
        raise ValueError("pick")
    chosen = list(dict.fromkeys(rows))
    if loaded["sure"] is False or len(chosen) > MAX_PICKED:
        return Pick("ambiguous")
    return Pick("chosen", tuple(known[item] for item in chosen)) if chosen else Pick("none")


def _rule_body(call: Call, rule: Rule) -> Mapping[str, Any]:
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
    return body["formal"]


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
        for item in _conditions(_rule_body(call, rule)):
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


def _checked_value(loaded: Mapping[str, Any], condition: Condition, message: str) -> tuple[Any, str]:
    """(쓸 값, 인용) 또는 (None, 버린 이유)."""
    label, quote = condition.label or "", loaded.get("quote")
    value = _given(loaded.get("value"), condition.items)
    if not isinstance(value, (bool, int, float, str)) or not isinstance(quote, str) or not _plain(quote) or _plain(quote) not in _plain(message):
        return None, "quote_not_in_message"
    if label.rstrip().endswith(_OUTCOMES):
        return None, "asked_or_outcome"
    if _asked_part(quote, message):
        matched = _CONDITION_END.search(" ".join(quote.split()))  # 묻는 말까지 인용했으면 「~면」까지만 쓴다.
        if matched is None:
            return None, "asked_or_outcome"
        quote = matched.group()
    if value is True and _NEGATIONS.search(quote) and not _NEGATIONS.search(label):
        return None, "denied"
    if value is False and not _denied(quote, label):
        return None, "not_denied"
    if not _stated(value, quote, label):
        return None, "value_not_in_quote"
    value = _converted(value, condition.items, label)
    return (None, "wrong_kind") if value is None else (value, quote)


def _places(value: Any, quote: str, message: str) -> set[int]:
    """인용 속 그 숫자가 질문의 어느 자리에 있는지. 인용이 여러 번 나오면 모두 넣는다."""
    text = unicodedata.normalize("NFKC", message)
    pattern = r"\s*".join(re.escape(letter) for letter in unicodedata.normalize("NFKC", "".join(quote.split())))
    found: set[int] = set()
    for span in re.finditer(f"(?=({pattern}))", text, re.IGNORECASE):
        part, start = span.group(1), span.start()
        said = [(match.start(), float(match.group().replace(",", ""))) for match in re.finditer(r"\d[\d,]*(?:\.\d+)?", part) if match.group().replace(",", "")]
        said = said or [(match.start(), float(_COUNTS[match.group(1)])) for match in _COUNTED.finditer(part)]
        found |= {start + at for at, number in said if number == float(value)}
    return found


def _number(value: Any) -> Any:
    if isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        return value
    return value if isinstance(value, str) and re.fullmatch(r"\d+(?:\.\d+)?", value) else None


def _one_owner(conditions: Mapping[str, Condition], found: dict[str, tuple[Any, str]], results: dict[str, str], message: str, ask: AskLlm) -> None:
    """같은 자리의 숫자를 여러 조건이 쓰면 한 조건만 남긴다. 모르면 모두 버린다."""
    groups: list[tuple[set[int], list[str]]] = []
    for key, (value, quote) in found.items():
        if _number(value) is None:
            continue
        places, keys = _places(value, quote, message), [key]
        for group in [item for item in groups if item[0] & places]:
            groups.remove(group)
            places, keys = places | group[0], [*group[1], *keys]
        groups.append((places, keys))
    for _, keys in groups:
        if len(keys) < 2:
            continue
        listed = [f"- F{i}: {conditions[key].label}" for i, key in enumerate(keys, start=1)]
        number = str(found[keys[0]][0])
        owner = _loaded(ask(OWNER_SYSTEM, "\n".join(["[조건]", *listed, "", "[숫자]", number, "", "[메시지]", message]))).get("owner")
        for i, key in enumerate(keys, start=1):
            if owner != f"F{i}":
                del found[key]
                results[key] = "number_of_other_condition"


def read_facts(conditions: Sequence[Condition], message: str, ask: AskLlm) -> Reading:
    """조건마다 한 번씩 묻고, 인용과 값이 맞는 사실만 남긴다. 한 번이라도 답을 읽지 못하면 실패다."""
    found: dict[str, tuple[Any, str]] = {}
    results: dict[str, str] = {}
    for condition in conditions:
        if condition.label is None:
            results[condition.key] = "no_name"
            continue
        text = "\n".join(["[조건]", f"{condition.label} ({_kind(condition.items)})", "", "[메시지]", message])
        loaded = _loaded(ask(FACT_SYSTEM, text))
        status = loaded.get("status")
        if status not in ("said", "not_said", "asked_only"):
            raise ValueError("status")
        if status != "said":
            results[condition.key] = status
            continue
        value, note = _checked_value(loaded, condition, message)
        results[condition.key] = note if value is None else "used"
        if value is not None:
            found[condition.key] = (value, note)
    _one_owner({item.key: item for item in conditions}, found, results, message, ask)
    return Reading({key: value for key, (value, _) in found.items()}, results)
