"""질문 답변 가능 여부 표준 흐름(WO-N13).

「답할 수 있음 / 필요한 사실 빠짐 / 승인 근거 없음」은 Daon2가 판정한다. 사용자 앱은 질문에서 용어와 사실을 읽고,
필요할 때만 질문과 직접 관련된 규칙으로 한 번 좁힌다. 상태를 바꾸거나 덮어쓰지 않는다.
업무 패키지마다 answerability_check는 최대 3회다: 첫 호출, 사실을 채운 재호출, 규칙을 좁힌 재호출.
"""

from __future__ import annotations

import math
import re
from datetime import date, datetime
from typing import Any, Callable, Mapping, Sequence

from .mcp_client import McpError
from .question_external_evidence import (
    DAON2_APPROVED, JUDGMENT_FACT_LIMIT, JUDGMENT_RESULT, REJECTED_CONNECTION, ExternalEvidence, ExternalEvidenceError,
    NotebookKnowledgeEvidence, _load_plan, build_facts_prompt,
)

TOOL = "answerability_check"
MAX_TERMS = 20
MAX_TERM_CHARS = 200
MAX_TYPE_READS = 5
MAX_TRACE_NAMES = 20
CHECK_LIMIT = 3
MAX_BASIS_READS = 3
STATES = frozenset({"answerable", "missing_facts", "no_approved_basis"})
_WRAP_RULE = 'Return one JSON object with exactly one key, "answer". Its value must be a string containing the result as JSON, with no other words. Example: '
TERMS_SYSTEM = (
    "You are a term extractor. Never answer the user and never ask the user anything. From the user's question and the recent conversation, list the short business terms "
    "that name what the question is about, exactly as people say them. Keep terms as short nouns, at most 20, and never include names, phone numbers or other personal data. "
    + _WRAP_RULE + '{"answer":"{\\"terms\\":[\\"주소\\"]}"}.'
)
FACTS_SYSTEM = (
    "You are a fact extractor. Never answer the user and never ask the user anything. Decide the value of each listed condition only when the user stated it as their situation. "
    "Asking whether something is required or allowed is not stating it. Skip a condition the user did not state and never guess or calculate. "
    "Use true or false for boolean conditions and a number for numbers, only in the same unit as the condition. When the condition lists allowed wordings, use one of them exactly or skip it. "
    "For every fact copy the user's own words that state it into quote, exactly as written. "
    + _WRAP_RULE + '{"answer":"{\\"facts\\":[{\\"id\\":\\"F1\\",\\"value\\":2,\\"quote\\":\\"2명이에요\\"}]}"}.'
)
RULES_SYSTEM = (
    "You are a rule selector. Never answer the user and never ask the user anything. From the listed rule names, choose only the rules the question directly asks about. "
    "Judge only by the question and the names. Do not choose a rule just to reach a conclusion. "
    "If the question is ambiguous or touches several unrelated rules, return an empty list. "
    + _WRAP_RULE + '{"answer":"{\\"rules\\":[\\"R1\\"]}"}.'
)
NO_BASIS_NOTICE = "승인된 근거가 없어 답변할 수 없습니다."
_ASK_START, _ASK_END = "승인된 지식으로 확인하려면 다음 사실이 더 필요합니다: ", ". 알려 주시면 다시 확인하겠습니다."
_NAMELESS_NOTICE = "판단에 필요한 사실이 더 있습니다. 상황을 더 알려 주시면 다시 확인하겠습니다."


class KnowledgeFound(tuple):
    """찾은 근거. notice가 있으면 답변 모델 없이 그 안내로 끝내고, disclosure는 답변 뒤에 붙인다."""

    notice: str | None
    disclosure: str

    def __new__(cls, items: Sequence[ExternalEvidence], notice: str | None = None, disclosure: str = "") -> "KnowledgeFound":
        found = super().__new__(cls, items)
        found.notice, found.disclosure = notice, disclosure
        return found


def typed_value(value: Any, datatype: Any) -> Any:
    """규칙 조건의 값 종류에 맞는 값만 돌려준다. 종류를 모르거나 안 맞으면 None(사실을 넣지 않는다)."""
    if datatype == "boolean":
        if isinstance(value, bool):
            return value
        return {"true": True, "false": False}.get(value.strip().lower()) if isinstance(value, str) else None
    if datatype in {"integer", "decimal"}:
        if isinstance(value, bool):
            return None
        try:
            number = float(value)
        except (TypeError, ValueError):
            return None
        if not math.isfinite(number) or (datatype == "integer" and not number.is_integer()):
            return None
        return int(number) if number.is_integer() else number
    if not isinstance(value, str):
        return None
    text = value.strip()
    if datatype in {"string", "uri"}:
        return text or None
    try:  # Daon2는 날짜도 글자로 비교하므로 자릿수가 같은 표준 형식만 쓴다.
        if datatype == "date":
            return text if date.fromisoformat(text).isoformat() == text else None
        if datatype == "datetime":
            return text if datetime.fromisoformat(text).isoformat() == text else None
    except ValueError:
        return None
    return None


_COUNTS = {"한": 1, "두": 2, "세": 3, "네": 4, "다섯": 5, "여섯": 6, "일곱": 7, "여덟": 8, "아홉": 9, "열": 10}
_COUNTED = re.compile(r"(한|두|세|네|다섯|여섯|일곱|여덟|아홉|열)\s*(?:명|번|개|회|살|달|건|차례)")
_UNITS = (("월", re.compile(r"\d\s*(?:개월|달)"), ("개월", "월수")), ("년", re.compile(r"\d\s*년"), ("년수", "연수")),
          ("주", re.compile(r"\d\s*주"), ("주수",)), ("일", re.compile(r"\d\s*일"), ("일수",)))


def _flat(text: str) -> str:
    return re.sub(r"\s+", "", text)


def number_stated(value: float, quote: str, label: str) -> bool:
    """사용자가 말한 숫자 그대로이고 단위가 다르지 않은지 본다(3개월을 일수 3으로 쓰지 않는다)."""
    said = [float(item) for item in re.findall(r"\d+(?:\.\d+)?", quote.replace(",", ""))] or [float(_COUNTS[item]) for item in _COUNTED.findall(quote)]
    if float(value) not in said:
        return False
    asked = {name for name, _, words in _UNITS if any(word in label for word in words)}
    spoken = {name for name, pattern, _ in _UNITS if pattern.search(quote)}
    return not asked or not spoken or bool(asked & spoken)


def _texts(rows: Any, limit: int) -> list[str]:
    found = [row.strip()[:MAX_TERM_CHARS] for row in rows if isinstance(row, str) and row.strip()] if isinstance(rows, list) else []
    return list(dict.fromkeys(found))[:limit]


def _rows(result: Mapping[str, Any], name: str) -> list[Mapping[str, Any]]:
    rows = result.get(name)
    return [row for row in rows if isinstance(row, Mapping)] if isinstance(rows, list) else []


def _missing_names(result: Mapping[str, Any]) -> list[str]:
    return list(dict.fromkeys(row["name"] for row in _rows(result, "missing_facts") if isinstance(row.get("name"), str) and row["name"]))


class AnswerabilityFlow:
    """질문 한 번의 판정 흐름. ask(사용자 내용, 지시문) -> LLM 답 문자열 또는 None."""

    def __init__(self, question: str, history: Sequence[tuple[str, str]], ask: Callable[[str, str], str | None]) -> None:
        self._question, self._history, self._ask = question.strip(), tuple(history)[-3:], ask
        self._terms: list[str] | None = None
        self._follow, self._asked = self._continuation()
        self._judged: dict[tuple[str, str], bool] = {}
        self.planned: frozenset[tuple[str, str]] = frozenset()  # 이번 계획이 판정하려는 업무 패키지(검색기가 채운다).
        self.packages: frozenset[tuple[str, str]] = frozenset()  # 노트북에서 선택한 업무 패키지(검색기가 채운다).
        self.trace: list[dict[str, Any]] = []  # 검수 기록. 사실 값과 내부 키는 담지 않는다.
        self._missing: list[str] = []
        self._disclosures: list[str] = []

    # ------------------------------------------------------------ 결과
    @property
    def disclosure(self) -> str:
        skipped = len(self.planned - self._judged.keys())
        return " ".join([*dict.fromkeys(self._disclosures), *([f"선택한 업무 패키지 {skipped}개는 호출 한도 때문에 판정하지 못했습니다."] if skipped else [])])

    @property
    def notice(self) -> str | None:
        states = {item["state"] for item in self.trace}
        if "missing_facts" in states:
            names = list(dict.fromkeys(self._missing))
            text = f"{_ASK_START}{', '.join(names)}{_ASK_END}" if names else _NAMELESS_NOTICE
            return f"{text}\n\n{self.disclosure}" if self.disclosure else text
        # 선택한 패키지 중 판정하지 못한 것이 하나라도 있으면 「승인 근거 없음」이라고 단정하지 않는다.
        complete = bool(self._judged) and all(self._judged.values()) and self.packages <= self._judged.keys()
        return NO_BASIS_NOTICE if states == {"no_approved_basis"} and complete else None

    # ------------------------------------------------------------ 판정
    def judge(self, call: Any, connector_id: str, package: Mapping[str, str], remaining: Callable[[], int]) -> list[ExternalEvidence] | None:
        """업무 패키지 하나를 판정한다. None이면 이 흐름을 쓸 수 없어 기존 판정을 해야 한다."""
        key = (package["project_id"], package["work_package_id"])
        if key in self._judged:
            return [] if self._judged[key] else None
        self._judged[key] = False
        # 아직 판정하지 않은 패키지 몫을 남긴다.
        reserved = CHECK_LIMIT * len(self.planned - self._judged.keys())
        found = self._judge(call, connector_id, package, lambda: remaining() - reserved)
        self._judged[key] = found is not None
        return found

    def _judge(self, call: Any, connector_id: str, package: Mapping[str, str], remaining: Callable[[], int]) -> list[ExternalEvidence] | None:
        terms = self._read_terms()
        if not terms:
            return None
        result = first = self._check(call, terms, [])
        if result is None or first is None:
            return None
        steps = [result]
        facts: list[dict[str, Any]] = []
        names: dict[str, str] = {}
        rules: dict[str, Mapping[str, Any]] = {}
        picked: list[Mapping[str, Any]] = []
        narrowed = 0
        if result["state"] == "missing_facts":
            candidates = [row for row in _rows(result, "rulesets") if isinstance(row.get("ruleset_id"), str)]
            picked = self._pick(candidates)
            readable = self._read_rules(call, candidates, picked, rules, remaining)
            facts, names = self._fill(result, readable, rules)
            # 값 종류를 확인하지 못한 규칙이 있으면 전체를 다시 판정하지 않는다(틀린 종류의 값은 「불충족」으로 확정된다).
            if facts and len(readable) == len(candidates) and remaining() > 0:
                result = self._next(call, first, terms, facts, steps) or result
            if result["state"] == "missing_facts" and picked and len(picked) < len(candidates) and remaining() > 0:
                after = self._next(call, first, terms, facts, steps, [str(row["ruleset_id"]) for row in picked])
                if after is not None:
                    result, narrowed = after, len(candidates) - len(picked)
        disclosure = ""
        if narrowed:
            disclosure = f"질문과 직접 관련된 규칙 {len(_rows(result, 'rulesets'))}개로 판정했고, 함께 찾은 다른 규칙 {narrowed}개는 판정하지 않았습니다. 다른 규칙에 따라 결론이 달라질 수 있습니다."
            self._disclosures.append(disclosure)
        self._missing += _missing_names(result) if result["state"] == "missing_facts" else []
        # 승인 지식에 있는 용어만 남긴다. 나머지는 개인 정보가 섞일 수 있어 개수만 남긴다.
        resolved = {row.get("term") for row in _rows(first, "resolved_terms")}
        known = [term for term in terms if term in resolved]
        self.trace.append({
            "state": result["state"], "terms": known[:MAX_TRACE_NAMES], "other_terms": len(terms) - len(known),
            "fact_names": [names[item["key"]] for item in facts][:MAX_TRACE_NAMES], "missing": _missing_names(result)[:MAX_TRACE_NAMES],
            "calls": [{"state": step["state"], "candidates": len(_rows(step, "rulesets"))} for step in steps], "narrowed": bool(narrowed),
            "picked": [str(row.get("name") or "") for row in picked]})
        if result["state"] != "answerable":
            return []
        given = ", ".join(f"{names[item['key']]} = {NotebookKnowledgeEvidence._fact_text(item['value'])}" for item in facts) or "없음"  # noqa: SLF001
        return self._evidence(call, connector_id, package, result, given, rules, remaining)

    def _continuation(self) -> tuple[list[str], list[str]]:
        """직전 답이 사실을 알려 달라는 안내였을 때만 앞 질문과 물어본 항목을 이어 쓴다. 다른 사건의 사실을 섞지 않는다."""
        questions: list[str] = []
        asked: list[str] = []
        for question, answered in reversed(self._history):
            if not answered.startswith((_ASK_START, _NAMELESS_NOTICE)):
                break
            questions.insert(0, question)
            if not asked and answered.startswith(_ASK_START):
                asked = answered[len(_ASK_START):].split(_ASK_END)[0].split(", ")
        return questions, asked

    def _read_terms(self) -> list[str]:
        if self._terms is None:
            lines = ["[최근 대화]", *(f"질문: {asked[:300]}\n답변: {answered[:400]}" for asked, answered in self._history), ""] if self._history else []
            loaded = _load_plan(self._ask("\n".join([*lines, "[이번 질문]", self._question]), TERMS_SYSTEM) or "")
            self._terms = _texts(loaded.get("terms") if isinstance(loaded, Mapping) else None, MAX_TERMS)
        return self._terms

    @staticmethod
    def _check(call: Any, terms: list[str], facts: list[dict[str, Any]], ruleset_ids: list[str] | None = None) -> Mapping[str, Any] | None:
        """한 번 판정한다. 쓸 수 없는 응답은 None, 거절된 토큰(401)은 그대로 올린다."""
        try:
            result = call(TOOL, {"terms": terms, "facts": facts, **({} if ruleset_ids is None else {"ruleset_ids": ruleset_ids})})
        except McpError as error:
            if error.code == REJECTED_CONNECTION:
                raise
            return None
        except ExternalEvidenceError:
            return None
        return result if result.get("provenance") == DAON2_APPROVED and result.get("state") in STATES else None

    def _next(self, call: Any, first: Mapping[str, Any], terms: list[str], facts: list[dict[str, Any]], steps: list[Mapping[str, Any]],
              ruleset_ids: list[str] | None = None) -> Mapping[str, Any] | None:
        """다시 판정한다. 1회차와 판본이나 규칙 목록이 달라졌으면 쓰지 않는다(빠진 사실을 그대로 묻는다)."""
        result = self._check(call, terms, facts, ruleset_ids)
        if result is None:
            return None
        pins = self._pins(first)
        if ruleset_ids is not None:
            pins = {key: pin for key, pin in pins.items() if key in ruleset_ids}
        if self._pins(result) != pins:
            return None
        steps.append(result)
        return result

    @staticmethod
    def _pins(result: Mapping[str, Any]) -> dict[Any, tuple[Any, Any]]:
        return {row.get("ruleset_id"): (row.get("revision"), row.get("package_version")) for row in _rows(result, "rulesets")}

    def _pick(self, candidates: list[Mapping[str, Any]]) -> list[Mapping[str, Any]]:
        """질문이 직접 묻는 규칙. 이름만 보고 고르며, 고를 수 없으면 빈 목록이다."""
        named = [row for row in candidates if isinstance(row.get("ruleset_id"), str) and isinstance(row.get("name"), str) and row["name"]]
        if len(candidates) < 2 or not named:
            return []
        by_alias = {f"R{index}": row for index, row in enumerate(named, start=1)}
        text = "\n".join(["[질문]", self._spoken(), "", "[규칙]", *(f"- {alias}: {row['name']}" for alias, row in by_alias.items())])
        loaded = _load_plan(self._ask(text, RULES_SYSTEM) or "")
        return [by_alias[alias] for alias in _texts(loaded.get("rules") if isinstance(loaded, Mapping) else None, len(named)) if alias in by_alias]

    def _spoken(self) -> str:
        """사용자가 한 말만 모은다(앞선 답변은 넣지 않는다)."""
        return "\n".join([*(question[:300] for question in self._follow), self._question])

    def _read_rules(self, call: Any, candidates: list[Mapping[str, Any]], picked: list[Mapping[str, Any]], rules: dict[str, Mapping[str, Any]],
                    remaining: Callable[[], int]) -> set[str]:
        """값 종류를 확인한 규칙. 후보 전체를 못 읽으면 질문이 가리키는 규칙만, 그것도 다 못 읽으면 비운다."""
        for group in (candidates, picked):
            ids = {str(row["ruleset_id"]) for row in group}
            if not ids or len(ids) > MAX_TYPE_READS or len(ids - rules.keys()) > remaining() - 2:  # 재호출과 좁히기 몫을 남긴다.
                continue
            if all([self._rule(call, str(row["ruleset_id"]), rules).get("revision") == row.get("revision") for row in group]):
                return ids
        return set()

    def _fill(self, result: Mapping[str, Any], readable: set[str], rules: Mapping[str, Mapping[str, Any]]) -> tuple[list[dict[str, Any]], dict[str, str]]:
        """빠진 사실의 값을 사용자가 한 말에서 찾는다. 사용자의 말을 그대로 인용한 값만 넣는다."""
        used = {key: rule for key, rule in rules.items() if key in readable}
        conditions, by_id = [], {}
        for index, row in enumerate(_rows(result, "missing_facts")[:JUDGMENT_FACT_LIMIT], start=1):
            if not isinstance(row.get("key"), str) or not isinstance(row.get("name"), str) or not row["name"]:
                continue
            datatype, words = self._datatype(row["key"], used)
            if datatype is None:
                continue
            by_id[f"F{index}"] = (row["key"], row["name"], datatype, words)
            hint = f", 쓸 수 있는 표현: {', '.join(words)}" if words else ""
            conditions.append({"id": f"F{index}", "label": row["name"], "datatype": datatype + hint})
        if not conditions:
            return [], {}
        spoken = self._spoken()
        text = build_facts_prompt(spoken, conditions)
        if self._asked:
            text += "\n\n[앞에서 물어본 항목]\n" + "\n".join(f"- {name}" for name in self._asked)
        loaded = _load_plan(self._ask(text, FACTS_SYSTEM) or "")
        facts, names = [], {}
        for item in _rows(loaded, "facts") if isinstance(loaded, Mapping) else []:
            if item.get("id") not in by_id or not isinstance(item.get("quote"), str) or not _flat(item["quote"]) or _flat(item["quote"]) not in _flat(spoken):
                continue
            key, name, datatype, words = by_id[item["id"]]
            value = typed_value(item.get("value"), datatype)
            if value is None or key in names or (datatype in {"string", "uri"} and value not in words):
                continue
            if datatype == "datetime" and any(value[19:] != word[19:] for word in words):  # 초 아래 자리와 시간대가 다르면 글자 비교가 틀린다.
                continue
            if datatype in {"integer", "decimal"} and not number_stated(value, item["quote"], name):
                continue
            facts.append({"key": key, "value": value})
            names[key] = name
        return facts, names

    @staticmethod
    def _rule(call: Any, ruleset_id: str, rules: dict[str, Mapping[str, Any]]) -> Mapping[str, Any]:
        if ruleset_id not in rules:
            rules[ruleset_id] = {}
            try:
                rule = call("ruleset_get", {"ruleset_id": ruleset_id})
            except McpError as error:
                if error.code == REJECTED_CONNECTION:
                    raise
            except ExternalEvidenceError:
                pass
            else:
                if rule.get("provenance") == DAON2_APPROVED and rule.get("published") is True:
                    rules[ruleset_id] = rule
        return rules[ruleset_id]

    @classmethod
    def _datatype(cls, key: str, rules: Mapping[str, Mapping[str, Any]]) -> tuple[str | None, list[str]]:
        """사실의 값 종류와 규칙에서 쓰는 표현. 규칙마다 종류가 다르거나 규칙에 적힌 값과 종류가 어긋나면 모르는 것으로 본다."""
        found = [item for rule in rules.values() for item in cls._conditions(rule.get("formal")) if item.get("subject") == key]
        kinds = {item.get("datatype") for item in found}
        if len(kinds) != 1 or not isinstance(next(iter(kinds)), str):
            return None, []
        datatype = next(iter(kinds))
        if any(item.get("operator") == "CONTAINS" or (item.get("operator") == "IN" and not isinstance(item.get("value"), list)) for item in found):
            return None, []  # 글자 일부만 같아도 참이 되는 비교라 값을 넣지 않고 묻는다.
        expected = [value for item in found for value in (item["value"] if isinstance(item.get("value"), list) else [item.get("value")]) if value is not None]
        if any(type(value) is not type(typed_value(value, datatype)) and not (type(value) in (int, float) and typed_value(value, datatype) is not None) for value in expected):
            return None, []
        return datatype, list(dict.fromkeys(value for value in expected if isinstance(value, str)))[:10]

    @classmethod
    def _conditions(cls, node: Any) -> list[Mapping[str, Any]]:
        """조건(if)과 예외(unless)를 가리지 않고 사실 대상이 적힌 항목을 모은다."""
        if isinstance(node, Mapping):
            own = [node] if "subject" in node and "datatype" in node else []
            return own + [item for value in node.values() for item in cls._conditions(value)]
        return [item for value in node for item in cls._conditions(value)] if isinstance(node, list) else []

    def _evidence(self, call: Any, connector_id: str, package: Mapping[str, str], result: Mapping[str, Any], given: str, rules: dict[str, Mapping[str, Any]],
                  remaining: Callable[[], int]) -> list[ExternalEvidence]:
        """판정 결과를 근거 하나로 묶는다. 규칙 일부만 답변 모델에 전해지지 않게 나누지 않는다."""
        judged = [row for row in _rows(result, "rulesets") if isinstance(row.get("ruleset_id"), str)]
        criteria = [str(row["title"]) for row in _rows(result, "criteria") if isinstance(row.get("title"), str) and row["title"]]
        if not judged and not criteria:
            return []
        title = str(judged[0].get("name") or "승인 규칙") if judged else criteria[0]
        count = len(judged) if judged else len(criteria)
        lines = ["규칙 판정(참고 판정, 저장되지 않는 시뮬레이션)", f"사용한 사실: {given}"]
        for index, row in enumerate(judged):
            if index < MAX_BASIS_READS and (row["ruleset_id"] in rules or remaining() > 0):
                self._rule(call, row["ruleset_id"], rules)
            lines += [f"규칙: {row.get('name') or '이름 없음'}", f"결과: {JUDGMENT_RESULT.get(str(row.get('result')), '확인 필요')}"]
            purpose = rules.get(row["ruleset_id"], {}).get("purpose")
            lines += [f"규칙 목적: {purpose}"] if purpose else []
        lines += [f"관련 판단 기준: {item}" for item in criteria]
        document_id = judged[0]["ruleset_id"] if judged else str(_rows(result, "criteria")[0].get("criterion_id") or "criteria")
        version = judged[0].get("revision") if judged else _rows(result, "criteria")[0].get("revision")
        name = f"규칙 판정 · {title}" + (f" 외 {count - 1}개" if count > 1 else "")
        return [NotebookKnowledgeEvidence._named_evidence(connector_id, package, name, document_id, f"judgment-rev-{version}", "\n".join(lines), 0.65)]  # noqa: SLF001
