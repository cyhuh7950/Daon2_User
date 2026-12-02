"""질문 답변 가능 여부 표준 흐름(WO-N13).

「답할 수 있음 / 필요한 사실 빠짐 / 승인 근거 없음」은 Daon2가 판정한다. 사용자 앱은 질문에서 용어와 사실을 읽고,
필요할 때만 질문과 직접 관련된 규칙으로 한 번 좁힌다. 상태를 바꾸거나 덮어쓰지 않는다.
업무 패키지마다 answerability_check는 최대 3회다: 첫 호출, 사실을 채운 재호출, 규칙을 좁힌 재호출.
"""

from __future__ import annotations

import math
from typing import Any, Callable, Mapping, Sequence

from .mcp_client import McpError
from .question_external_evidence import (
    DAON2_APPROVED, FACTS_SYSTEM, JUDGMENT_FACT_LIMIT, JUDGMENT_RESULT, REJECTED_CONNECTION, ExternalEvidence, ExternalEvidenceError,
    NotebookKnowledgeEvidence, _load_plan, build_facts_prompt, parse_facts,
)

TOOL = "answerability_check"
MAX_TERMS = 20
MAX_TERM_CHARS = 200
MAX_STATEMENTS = 20
MAX_TYPE_READS = 4
MAX_BASIS_READS = 3
STATES = frozenset({"answerable", "missing_facts", "no_approved_basis"})
_WRAP_RULE = 'Return one JSON object with exactly one key, "answer". Its value must be a string containing the result as JSON, with no other words. Example: '
TERMS_SYSTEM = (
    "You are a term extractor. Never answer the user and never ask the user anything. From the user's question and the recent conversation, list the short business terms "
    "that name what the question is about, exactly as people say them, and the facts about the situation that the user stated. "
    "Keep terms as short nouns, at most 20. Take facts only from what the user said, never from earlier answers, and never guess. "
    + _WRAP_RULE + '{"answer":"{\\"terms\\":[\\"주소\\"],\\"facts\\":[\\"주소를 바꿨다\\"]}"}.'
)
RULES_SYSTEM = (
    "You are a rule selector. Never answer the user and never ask the user anything. From the listed rule names, choose only the rules the question directly asks about. "
    "Judge only by the question and the names. Do not choose a rule just to reach a conclusion. "
    "If the question is ambiguous or touches several unrelated rules, return an empty list. "
    + _WRAP_RULE + '{"answer":"{\\"rules\\":[\\"R1\\"]}"}.'
)
NO_BASIS_NOTICE = "승인된 근거가 없어 답변할 수 없습니다."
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
    if datatype in {"string", "date", "datetime", "uri"}:
        return (value.strip() or None) if isinstance(value, str) else None
    return None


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
        self._extracted: tuple[list[str], list[str]] | None = None
        self._judged: dict[tuple[str, str], bool] = {}
        self.packages: frozenset[tuple[str, str]] = frozenset()  # 노트북에서 선택한 업무 패키지(검색기가 채운다).
        self.trace: list[dict[str, Any]] = []  # 검수 기록. 사실 값과 내부 키는 담지 않는다.
        self._missing: list[str] = []
        self._disclosures: list[str] = []

    # ------------------------------------------------------------ 결과
    @property
    def disclosure(self) -> str:
        return " ".join(dict.fromkeys(self._disclosures))

    @property
    def notice(self) -> str | None:
        states = {item["state"] for item in self.trace}
        if "missing_facts" in states:
            names = list(dict.fromkeys(self._missing))
            text = f"승인된 지식으로 확인하려면 다음 사실이 더 필요합니다: {', '.join(names)}. 알려 주시면 다시 확인하겠습니다." if names else _NAMELESS_NOTICE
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
        found = self._judge(call, connector_id, package, remaining)
        self._judged[key] = found is not None
        return found

    def _judge(self, call: Any, connector_id: str, package: Mapping[str, str], remaining: Callable[[], int]) -> list[ExternalEvidence] | None:
        terms, statements = self._read_question()
        if not terms:
            return None
        result = self._check(call, terms, [])
        if result is None:
            return None
        steps = [result]
        facts: list[dict[str, Any]] = []
        names: dict[str, str] = {}
        rules: dict[str, Mapping[str, Any]] = {}
        picked: list[Mapping[str, Any]] = []
        narrowed = 0
        if result["state"] == "missing_facts":
            picked = self._pick(_rows(result, "rulesets"))
            facts, names = self._fill(call, result, picked, statements, rules, remaining)
            if facts and remaining() > 0:
                result = self._next(call, terms, facts, steps) or result
        if result["state"] == "missing_facts" and picked and remaining() > 0:
            candidates = {row.get("ruleset_id") for row in _rows(result, "rulesets")}
            chosen = [str(row["ruleset_id"]) for row in picked if row["ruleset_id"] in candidates]
            if chosen and len(chosen) < len(candidates):
                after = self._next(call, terms, facts, steps, chosen)
                if after is not None:
                    result, narrowed = after, len(candidates) - len(chosen)
        disclosure = ""
        if narrowed:
            disclosure = f"질문과 직접 관련된 규칙 {len(_rows(result, 'rulesets'))}개로 판정했고, 함께 찾은 다른 규칙 {narrowed}개는 판정하지 않았습니다. 다른 규칙에 따라 결론이 달라질 수 있습니다."
            self._disclosures.append(disclosure)
        self._missing += _missing_names(result) if result["state"] == "missing_facts" else []
        self.trace.append({
            "state": result["state"], "terms": terms, "fact_names": [names[item["key"]] for item in facts], "missing": _missing_names(result),
            "calls": [{"state": step["state"], "candidates": len(_rows(step, "rulesets"))} for step in steps], "narrowed": bool(narrowed),
            "picked": [str(row.get("name") or "") for row in picked]})
        if result["state"] != "answerable":
            return []
        given = ", ".join(f"{names[item['key']]} = {NotebookKnowledgeEvidence._fact_text(item['value'])}" for item in facts) or "없음"  # noqa: SLF001
        return self._evidence(call, connector_id, package, result, given, rules, remaining)

    def _read_question(self) -> tuple[list[str], list[str]]:
        if self._extracted is None:
            lines = ["[최근 대화]", *(f"질문: {asked[:300]}\n답변: {answered[:400]}" for asked, answered in self._history), ""] if self._history else []
            loaded = _load_plan(self._ask("\n".join([*lines, "[이번 질문]", self._question]), TERMS_SYSTEM) or "")
            found = loaded if isinstance(loaded, Mapping) else {}
            self._extracted = (_texts(found.get("terms"), MAX_TERMS), _texts(found.get("facts"), MAX_STATEMENTS))
        return self._extracted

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

    def _next(self, call: Any, terms: list[str], facts: list[dict[str, Any]], steps: list[Mapping[str, Any]], ruleset_ids: list[str] | None = None) -> Mapping[str, Any] | None:
        result = self._check(call, terms, facts, ruleset_ids)
        if result is not None:
            steps.append(result)
        return result

    def _pick(self, candidates: list[Mapping[str, Any]]) -> list[Mapping[str, Any]]:
        """질문이 직접 묻는 규칙. 이름만 보고 고르며, 고를 수 없으면 빈 목록이다."""
        named = [row for row in candidates if isinstance(row.get("ruleset_id"), str) and isinstance(row.get("name"), str) and row["name"]]
        if len(candidates) < 2 or not named:
            return []
        by_alias = {f"R{index}": row for index, row in enumerate(named, start=1)}
        text = "\n".join(["[질문]", self._spoken(()), "", "[규칙]", *(f"- {alias}: {row['name']}" for alias, row in by_alias.items())])
        loaded = _load_plan(self._ask(text, RULES_SYSTEM) or "")
        return [by_alias[alias] for alias in _texts(loaded.get("rules") if isinstance(loaded, Mapping) else None, len(named)) if alias in by_alias]

    def _spoken(self, statements: Sequence[str]) -> str:
        """사용자가 한 말만 모은다(앞선 답변은 넣지 않는다)."""
        return "\n".join([*(asked[:300] for asked, _ in self._history), self._question, *statements])

    def _fill(self, call: Any, result: Mapping[str, Any], picked: list[Mapping[str, Any]], statements: list[str], rules: dict[str, Mapping[str, Any]],
              remaining: Callable[[], int]) -> tuple[list[dict[str, Any]], dict[str, str]]:
        """빠진 사실의 값을 사용자가 한 말에서 찾는다. 값 종류가 다르면 Daon2가 「불충족」으로 확정하므로 종류를 아는 사실만 넣는다."""
        missing = [row for row in _rows(result, "missing_facts") if isinstance(row.get("key"), str) and isinstance(row.get("name"), str) and row["name"]][:JUDGMENT_FACT_LIMIT]
        if not missing:
            return [], {}
        first = [row["ruleset_id"] for row in picked]
        needed = [item.get("ruleset_id") for row in missing for item in _rows(row, "required_by")]
        for ruleset_id in list(dict.fromkeys(item for item in [*first, *needed] if isinstance(item, str)))[:MAX_TYPE_READS]:
            if remaining() <= 2:  # 재호출과 좁히기 몫을 남긴다.
                break
            self._rule(call, ruleset_id, rules)
        conditions, by_id = [], {}
        for index, row in enumerate(missing, start=1):
            datatype, words = self._datatype(row["key"], rules)
            if datatype is None:
                continue
            by_id[f"F{index}"] = (row["key"], row["name"], datatype)
            hint = f", 규칙에서 쓰는 표현: {', '.join(words)}" if words else ""
            conditions.append({"id": f"F{index}", "label": row["name"], "datatype": datatype + hint})
        if not conditions:
            return [], {}
        values = parse_facts(self._ask(build_facts_prompt(self._spoken(statements), conditions), FACTS_SYSTEM) or "", conditions)
        facts, names = [], {}
        for fact_id, raw in values.items():
            key, name, datatype = by_id[fact_id]
            value = typed_value(raw, datatype)
            if value is not None:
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
        expected = [value for item in found for value in (item["value"] if isinstance(item.get("value"), list) else [item.get("value")]) if value is not None]
        if any(typed_value(value, datatype) is None or isinstance(value, str) != isinstance(typed_value(value, datatype), str) for value in expected):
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
