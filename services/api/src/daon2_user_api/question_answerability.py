"""질문에 답할 수 있는지 Daon2 answerability_check로 먼저 확인한다(WO-N13).

판정은 Daon2가 한다. 여기서는 질문에서 용어와 사실을 뽑아 부르고, 필요할 때만 관련 규칙으로 좁혀 한 번 더 부른다.
실패하거나 확실하지 않으면 「답할 수 있음」으로 바꾸지 않는다.
"""

from __future__ import annotations

import math
import re
import unicodedata
from dataclasses import dataclass, field
from datetime import date, datetime
from typing import Any, Callable, Mapping, Sequence

from .knowledge_connector_service import ConnectorError
from .mcp_client import McpError
from .question_external_evidence import DAON2_APPROVED, DAON2_NOT_READY, JUDGMENT_RESULT, REJECTED_CONNECTION, ExternalEvidence, ExternalEvidenceError, _load_plan

TOOL = "answerability_check"
MAX_TERMS = 3
MAX_PACKAGES = 3
MAX_PROPERTIES = 40
MAX_FACTS = 20
LOOKUP_LIMIT = 30
RULE_TEXT_LIMIT = 2
RULE_READ_LIMIT = 10
ATTEMPTS = 2  # 판본이 바뀌면 1회차부터 한 번만 다시 한다

ANSWERABLE, MISSING, NO_BASIS, FAILED = "answerable", "missing_facts", "no_approved_basis", "failed"
# 여러 업무 패키지의 결과를 하나로 합칠 때 앞에 있는 것이 이긴다.
CAUTION = (FAILED, MISSING, ANSWERABLE, NO_BASIS)

MISSING_PREFIX = "승인된 규칙으로 답하려면 사실을 더 알아야 합니다. 아래 내용을 알려 주세요."
NO_BASIS_NOTICE = "승인 근거 없음: 이 질문에 답할 승인된 규칙이나 판단 기준이 없습니다."
NOT_JUDGED_NOTICE = "※ 승인된 규칙이 없어 승인 지식에서 찾아 답했습니다. 규칙으로 판정한 답은 아닙니다."
FAILED_NOTICE = "답할 수 있는지 확인하지 못했습니다."
FAILED_HINTS = {
    "no_terms": "질문에 무엇에 대한 것인지 나타내는 말을 넣어 다시 질문해 주세요.",
    "too_many_packages": f"업무 패키지를 {MAX_PACKAGES}개 이하로 선택하고 다시 질문해 주세요.",
    "LIMIT_EXCEEDED": "관련 규칙이 너무 많거나 요청이 몰렸습니다. 질문을 더 구체적으로 쓰거나 잠시 뒤 다시 질문해 주세요.",
}
FAILED_DEFAULT_HINT = "잠시 뒤 다시 질문해 주세요."

EXTRACT_SYSTEM = (
    "You are a term extractor. Never answer the user and never ask the user anything. "
    "kind is how the message must be handled: "
    "\"rule\" (the default) for every question about what applies, is allowed, required, covered, paid, valid, who is responsible or entitled, when or how something is decided or treated, "
    "and for a message that only supplies facts for such an earlier question; "
    "\"other\" only for an explicit request to summarize, define a word, list or find documents, write or edit text, or for small talk. When unsure, use \"rule\". "
    "terms are 1 to 3 short nouns naming the specific subject of the message, most specific first, each copied exactly as written there or in the earlier question, without particles or endings. "
    "Give at least one term for \"rule\". Never use words so general that they fit almost any question of that business field. Never translate, rephrase or invent a term. "
    "follow_up is true only when an earlier question is shown and the message answers the facts requested there; a message that asks a new question is not a follow_up. "
    'Return one JSON object with exactly one key, "answer". Its value must be a string containing the result as JSON, with no other words. Examples: '
    'message "회의실을 주말에도 빌릴 수 있나요?" gives {"answer":"{\\"kind\\":\\"rule\\",\\"terms\\":[\\"회의실\\",\\"주말\\"],\\"follow_up\\":false}"}; '
    'message "회의실 안내문을 요약해줘" gives {"answer":"{\\"kind\\":\\"other\\",\\"terms\\":[\\"회의실\\"],\\"follow_up\\":false}"}.'
)
QUOTED_FACTS_SYSTEM = (
    "You are a fact extractor. Never answer the user and never ask the user anything. For each listed condition, give a value only when the user's message states it as given, "
    "including as an if-clause. What the message asks about is never a fact. A condition that names a result, penalty or possible outcome is never a fact. Never guess and never infer a fact from common knowledge. Skip everything else. "
    "Use true or false for yes/no conditions, a number for numbers, and otherwise short text copied from the message. "
    "quote is the part of the message that states the fact, copied exactly. "
    'Return one JSON object with exactly one key, "answer". Its value must be a string containing the facts as JSON, with no other words. Example: '
    '{"answer":"{\\"facts\\":[{\\"id\\":\\"F1\\",\\"value\\":false,\\"quote\\":\\"exact words\\"}]}"}.'
)
CHOOSE_SYSTEM = (
    "You are a rule selector. Never answer the user and never ask the user anything. From the listed rule names choose the rules the question directly asks about, "
    "plus any listed rule that is an exception or limit able to change the conclusion of a chosen rule. Use only the question and the names. "
    "If the question is ambiguous, spans several unrelated rules, or no name clearly matches, set sure to false. "
    'Return one JSON object with exactly one key, "answer". Its value must be a string containing the choice as JSON, with no other words. Example: '
    '{"answer":"{\\"sure\\":true,\\"rules\\":[\\"R1\\"]}"}.'
)

AskLlm = Callable[[str, str], "str | None"]
Call = Callable[[str, Mapping[str, Any]], Mapping[str, Any]]


class PreCallNotAllowed(RuntimeError):
    """외부 전송 정책이 확인용 LLM 호출 자체를 허용하지 않는다."""


class _Stale(RuntimeError):
    """두 번째 호출이 첫 호출과 다른 판본을 보았다."""


@dataclass(frozen=True, slots=True)
class Extraction:
    judgment: bool
    terms: tuple[str, ...]
    follow_up: bool


@dataclass(frozen=True, slots=True)
class Verdict:
    state: str
    missing: tuple[str, ...] = ()
    judged: int = 0
    unjudged: int = 0
    evidence: tuple[ExternalEvidence, ...] = ()
    reason: str | None = None
    trace: Mapping[str, Any] = field(default_factory=dict)
    searched: bool = False  # 승인 규칙이 없어 승인 지식에서 찾은 내용으로 답한다(규칙 판정이 아니다).

    @property
    def blocking(self) -> bool:
        return self.state != ANSWERABLE and not self.searched

    def disclosure(self) -> str:
        return NOT_JUDGED_NOTICE if self.searched else self.unjudged_notice()

    def unjudged_notice(self) -> str:
        return (f"※ 질문과 직접 관련된 규칙 {self.judged}개로 판정했습니다. 함께 검색된 다른 규칙 {self.unjudged}개는 판정하지 않았으며, 결론에 영향을 줄 수 있습니다."
                if self.unjudged else "")

    def notice(self) -> str:
        """답변 모델 없이 끝낼 때 보여 줄 문장. 내부 키는 넣지 않는다."""
        if self.state == NO_BASIS:
            return NO_BASIS_NOTICE
        if self.state == MISSING:
            lines = [MISSING_PREFIX, *(f"- {name}" for name in self.missing)]
            if not self.missing:
                lines.append("- 질문한 상황을 더 자세히 적어 주세요.")
            return "\n".join([*lines, *(["", self.unjudged_notice()] if self.unjudged else [])])
        return f"{FAILED_NOTICE} {FAILED_HINTS.get(self.reason or '', FAILED_DEFAULT_HINT)}"


class GatedEvidence(tuple):  # type: ignore[type-arg]
    """승인 근거 묶음에 판정 결과와 실제로 한 호출을 함께 들고 다닌다."""

    verdict: Verdict | None
    pre_called: bool
    packages: tuple[str, ...]

    @classmethod
    def of(cls, evidence: Sequence[ExternalEvidence], verdict: Verdict | None, pre_called: bool = False, packages: Sequence[str] = ()) -> "GatedEvidence":
        out = cls(evidence)
        out.verdict, out.pre_called, out.packages = verdict, pre_called, tuple(packages)
        return out


def _plain(text: str) -> str:
    return "".join(unicodedata.normalize("NFKC", text).casefold().split())


def parse_extraction(raw: str | None, message: str) -> Extraction | None:
    """용어는 질문에 글자 그대로 있는 것만 쓴다. 읽을 수 없으면 None."""
    loaded = _load_plan(raw) if isinstance(raw, str) else None
    if not isinstance(loaded, Mapping) or loaded.get("kind") not in {"rule", "other"}:
        return None
    source, terms = _plain(message), {}
    rows = loaded.get("terms")
    for item in rows if isinstance(rows, list) else []:
        if isinstance(item, str) and item.strip() and len(item) <= 200 and _plain(item) in source:
            terms.setdefault(_plain(item), item.strip())
    return Extraction(loaded["kind"] == "rule", tuple(terms.values())[:MAX_TERMS], loaded.get("follow_up") is True)


_OUTCOMES = ("가능성", "불이익", "결과", "효과")


def _asked_part(quote: str, message: str) -> bool:
    """인용이 질문 문장의 끝(묻는 말)까지 담고 있는지 본다."""
    said = _plain(quote).rstrip("?!.")
    return any(_plain(sentence).rstrip("?!.").endswith(said) for sentence in re.findall(r"[^?!.\n]*\?", message.replace("？", "?")))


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


def parse_quoted_facts(raw: str | None, properties: Sequence[tuple[str, str]], message: str) -> dict[str, Any]:
    """인용이 질문에 글자 그대로 있고 값이 인용과 맞는 사실만 남긴다. 같은 속성에 다른 값이 오면 버린다."""
    loaded = _load_plan(raw) if isinstance(raw, str) else None
    rows = loaded.get("facts") if isinstance(loaded, Mapping) else None
    keys = {f"F{index}": key for index, (key, _) in enumerate(properties, start=1)}
    labels = dict(properties)
    source, found, conflicted = _plain(message), {}, set()
    for row in rows if isinstance(rows, list) else []:
        if not isinstance(row, Mapping) or row.get("id") not in keys or not isinstance(row.get("value"), (bool, int, float, str)):
            continue
        key, value, quote = keys[row["id"]], row["value"], row.get("quote")
        if not isinstance(quote, str) or not quote.strip() or _plain(quote) not in source or not _stated(value, quote, labels[key]):
            continue
        if isinstance(value, bool) and (_asked_part(quote, message) or labels[key].rstrip().endswith(_OUTCOMES)):
            continue  # 묻는 말과 결과를 나타내는 항목은 사용자가 말한 사실이 아니다.
        if key in found and (type(found[key]) is not type(value) or found[key] != value):
            conflicted.add(key)
        found.setdefault(key, value)
    return dict([(key, value) for key, value in found.items() if key not in conflicted][:MAX_FACTS])


def parse_choice(raw: str | None, count: int) -> tuple[int, ...] | None:
    """확실하다고 답했고 전부 아는 규칙이며 후보 일부만 골랐을 때만 쓴다."""
    loaded = _load_plan(raw) if isinstance(raw, str) else None
    rows = loaded.get("rules") if isinstance(loaded, Mapping) and loaded.get("sure") is True else None
    known = {f"R{index + 1}": index for index in range(count)}
    if not isinstance(rows, list) or not rows or any(not isinstance(item, str) or item not in known for item in rows):
        return None
    chosen = tuple(sorted({known[item] for item in rows}))
    return chosen if len(chosen) < count else None


def pending_questions(history: Sequence[tuple[str, str]]) -> tuple[str, ...]:
    """바로 앞 답이 사실을 물은 안내였다면 그 안내로 이어진 질문들."""
    found: list[str] = []
    for asked, answered in reversed(history):
        if not answered.startswith(MISSING_PREFIX):
            break
        found.insert(0, asked)
    return tuple(found)


def extraction_prompt(message: str, pending: Sequence[str], requested: str = "") -> str:
    lines = ["[앞선 질문]", *pending, "", "[앞서 요청한 사실]", requested, ""] if pending else []
    return "\n".join([*lines, "[이번 메시지]", message.strip()])


def failed(reason: str | None = None) -> Verdict:
    return Verdict(FAILED, reason=reason, trace={"state": FAILED, "reason": reason or ""})


def combine(verdicts: Sequence[Verdict]) -> Verdict:
    """업무 패키지별 결과를 가장 조심스러운 하나로 합친다."""
    if not verdicts:
        return failed()
    state = next(item for item in CAUTION if any(v.state == item for v in verdicts))
    same = [v for v in verdicts if v.state == state]
    if len(verdicts) == 1:
        return verdicts[0]
    traces = [dict(v.trace) for v in verdicts]
    return Verdict(state, tuple(dict.fromkeys(name for v in same for name in v.missing)), sum(v.judged for v in same), sum(v.unjudged for v in same),
                   tuple(item for v in same for item in v.evidence), same[0].reason, {**same[0].trace, "packages": len(traces), "package_states": [t.get("state", "") for t in traces]})


def _properties(call: Call, terms: Sequence[str]) -> list[tuple[str, str]]:
    """용어와 관련된 속성(키, 이름). Daon2 facts는 속성 키를 요구하므로 먼저 찾는다."""
    found: dict[str, str] = {}

    def add(row: Any) -> None:
        if isinstance(row, Mapping) and row.get("node_type") == "PROPERTY" and isinstance(row.get("concept_id"), str) and isinstance(row.get("label"), str) and row["label"]:
            if len(found) < MAX_PROPERTIES:
                found.setdefault(row["concept_id"], row["label"])

    for term in terms:
        listed = call("ontology_search_concepts", {"query": term, "limit": LOOKUP_LIMIT}).get("concepts")
        rows = [row for row in listed if isinstance(row, Mapping) and row.get("provenance") == DAON2_APPROVED] if isinstance(listed, list) else []
        for row in rows:
            add(row)
        concept = next((row["concept_id"] for row in rows if row.get("node_type") in {"CLASS", "INSTANCE"} and isinstance(row.get("concept_id"), str)), None)
        if concept is None:
            continue
        try:
            nodes = call("ontology_traverse", {"concept_id": concept, "depth": 1, "max_nodes": LOOKUP_LIMIT, "relation_types": ["PROPERTY_OF"]}).get("nodes")
        except McpError as error:
            if error.code != "NOT_FOUND":
                raise
            continue
        for node in nodes if isinstance(nodes, list) else []:
            add(node)
    return list(found.items())


def _checked(result: Mapping[str, Any]) -> Mapping[str, Any]:
    """판정 응답이 스스로 맞는지 본다. 어긋나면 실패로 본다."""
    rulesets, criteria, missing, state = result.get("rulesets"), result.get("criteria"), result.get("missing_facts"), result.get("state")
    if result.get("provenance") != DAON2_APPROVED or not all(isinstance(item, list) for item in (rulesets, criteria, missing)):
        raise ValueError
    if any(not isinstance(row, Mapping) or not isinstance(row.get("ruleset_id"), str) or row.get("published") is not True for row in rulesets):  # type: ignore[union-attr]
        raise ValueError
    review = any(row.get("result") not in {"satisfied", "not_satisfied"} for row in rulesets)  # type: ignore[union-attr]
    consistent = {ANSWERABLE: not review and not missing and bool(rulesets or criteria), MISSING: review, NO_BASIS: not rulesets and not criteria and not missing}
    if not isinstance(state, str) or not consistent.get(state, False):
        raise ValueError
    return result


def _version(row: Mapping[str, Any]) -> tuple[Any, ...]:
    return row["ruleset_id"], row.get("revision"), row.get("package_id"), row.get("package_version")


def _narrow(call: Call, request: Mapping[str, Any], chosen: Sequence[Mapping[str, Any]]) -> Mapping[str, Any]:
    try:
        second = _checked(call(TOOL, {**request, "ruleset_ids": [row["ruleset_id"] for row in chosen]}))
    except McpError as error:
        if error.code in {"NOT_FOUND", *DAON2_NOT_READY}:
            raise _Stale from None
        raise
    if {_version(row) for row in second["rulesets"]} != {_version(row) for row in chosen}:
        raise _Stale
    return second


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


def _unfit_facts(call: Call, rows: Sequence[Mapping[str, Any]], facts: Mapping[str, Any]) -> set[str]:
    """Daon2는 종류가 다른 값을 「불충족」으로 확정한다. 판정에 쓴 규칙에서 종류가 맞지 않는 사실을 찾는다. 규칙을 못 읽으면 실패다."""
    if not facts or not rows:
        return set()
    if len(rows) > RULE_READ_LIMIT:
        raise McpError("LIMIT_EXCEEDED")
    unfit: set[str] = set()
    for row in rows:
        try:
            rule = call("ruleset_get", {"ruleset_id": row["ruleset_id"]})
        except McpError as error:
            if error.code == REJECTED_CONNECTION:
                raise
            raise ValueError from None  # 규칙을 못 읽은 것은 「승인 근거 없음」이 아니다.
        if rule.get("provenance") != DAON2_APPROVED or rule.get("published") is not True or rule.get("revision") != row.get("revision") or not isinstance(rule.get("formal"), Mapping):
            raise ValueError
        unfit |= {item["subject"] for item in _conditions(rule["formal"]) if item["subject"] in facts and not _usable(facts[item["subject"]], item)}
    return unfit


def _rule_text(call: Call, row: Mapping[str, Any]) -> list[str]:
    try:
        rule = call("ruleset_get", {"ruleset_id": row["ruleset_id"]})
    except (McpError, ConnectorError, ExternalEvidenceError):
        return []
    if rule.get("provenance") != DAON2_APPROVED or rule.get("published") is not True or rule.get("revision") != row.get("revision"):
        return []
    return [f"규칙 목적: {rule['purpose']}"] if isinstance(rule.get("purpose"), str) and rule["purpose"] else []


def _fact_text(value: Any) -> str:
    return "예" if value is True else "아니오" if value is False else str(value)


def _evidence(call: Call, make: Callable[..., ExternalEvidence], result: Mapping[str, Any], used: str) -> tuple[ExternalEvidence, ...]:
    found = []
    for index, row in enumerate(result["rulesets"]):
        name = row.get("name") if isinstance(row.get("name"), str) and row["name"] else "승인 규칙"
        lines = [f"승인 규칙 판정: {name}", f"결과: {JUDGMENT_RESULT.get(str(row.get('result')), '확인 필요')}", f"사용한 사실: {used}"]
        lines += _rule_text(call, row) if index < RULE_TEXT_LIMIT else []
        found.append(make(f"규칙 판정 · {name}", row["ruleset_id"], f"answerability-rev-{row.get('revision')}", "\n".join(lines), 0.9))
    for row in result["criteria"]:
        if isinstance(row, Mapping) and isinstance(row.get("criterion_id"), str) and isinstance(row.get("title"), str):
            found.append(make(f"규칙 판정 · {row['title']}", row["criterion_id"], f"criterion-rev-{row.get('revision')}", f"승인 판단 기준: {row['title']}\n사용한 사실: {used}", 0.8))
    return tuple(found)


def check_package(call: Call, make: Callable[..., ExternalEvidence], extraction: Extraction, message: str, ask: AskLlm) -> Verdict:
    """업무 패키지 하나를 확인한다. 어떤 실패든 FAILED로 끝난다(토큰 거절만 연결 확인 안내로 올린다)."""
    if not extraction.terms:
        return failed("no_terms")
    checks = [0]

    def counted(tool: str, arguments: Mapping[str, Any]) -> Mapping[str, Any]:
        checks[0] += tool == TOOL
        return call(tool, arguments)

    trace: dict[str, Any] = {"narrowed": False, "candidates": 0, "chosen": [], "fact_names": [], "term_labels": [], "unresolved_terms": 0}

    def done(state: str, **values: Any) -> Verdict:
        trace.update(state=state, checks=checks[0], reason=values.get("reason") or "")
        return Verdict(state, trace=dict(trace), **values)

    try:
        properties = _properties(counted, extraction.terms)
        facts: dict[str, Any] = {}
        if properties:
            listed = "\n".join(["[조건]", *(f"- F{i}: {label}" for i, (_, label) in enumerate(properties, start=1)), "", "[메시지]", message])
            facts = parse_quoted_facts(ask(QUOTED_FACTS_SYSTEM, listed), properties, message)
        labels = dict(properties)
        for _ in range(ATTEMPTS):
            trace.update(fact_names=[labels[key] for key in facts], narrowed=False, chosen=[])
            used = ", ".join(f"{labels[key]} = {_fact_text(value)}" for key, value in facts.items()) or "없음"
            request = {"terms": list(extraction.terms), "facts": [{"key": key, "value": value} for key, value in facts.items()]}
            result = first = _checked(counted(TOOL, request))
            trace["candidates"] = len(first["rulesets"])
            resolved = first.get("resolved_terms")
            trace["term_labels"] = list(dict.fromkeys(str(row.get("label")) for row in resolved if isinstance(row, Mapping)))[:20] if isinstance(resolved, list) else []
            trace["unresolved_terms"] = len(first["unresolved_terms"]) if isinstance(first.get("unresolved_terms"), list) else 0
            unjudged = 0
            if first["state"] == MISSING and len(first["rulesets"]) >= 2:
                names = [str(row.get("name") or "") for row in first["rulesets"]]
                prompt = "\n".join(["[질문]", message, "", "[규칙]", *(f"- R{i}: {name}" for i, name in enumerate(names, start=1))])
                picked = parse_choice(ask(CHOOSE_SYSTEM, prompt), len(names))
                if picked is not None:
                    try:
                        result = _narrow(counted, request, [first["rulesets"][index] for index in picked])
                    except _Stale:
                        continue
                    trace.update(narrowed=True, chosen=[names[index] for index in picked])
                    unjudged = len(names) - len(picked)
            if result["state"] == NO_BASIS:
                return done(NO_BASIS)
            judged = len(result["rulesets"])
            if result["state"] == MISSING:
                missing = tuple(dict.fromkeys(row["name"] for row in result["missing_facts"] if isinstance(row, Mapping) and isinstance(row.get("name"), str) and row["name"]))
                trace["missing_names"] = list(missing)
                return done(MISSING, missing=missing, judged=judged, unjudged=unjudged)
            unfit = _unfit_facts(counted, result["rulesets"], facts)
            if unfit:  # 맞지 않는 사실을 빼고 1회차부터 다시 한다. 빠진 사실이면 Daon2가 알려 준다.
                facts = {key: value for key, value in facts.items() if key not in unfit}
                continue
            return done(ANSWERABLE, judged=judged, unjudged=unjudged, evidence=_evidence(counted, make, result, used))
        return done(FAILED, reason="stale")
    except McpError as error:
        if error.code == REJECTED_CONNECTION:
            raise
        return done(NO_BASIS) if error.code in DAON2_NOT_READY else done(FAILED, reason=error.code)
    except ConnectorError as error:
        return done(FAILED, reason=error.code)
    except (ExternalEvidenceError, PreCallNotAllowed, ValueError, KeyError, TypeError, AttributeError):
        return done(FAILED, reason="invalid")


__all__ = ["Extraction", "GatedEvidence", "Verdict", "PreCallNotAllowed", "check_package", "combine", "parse_choice", "parse_extraction",
           "parse_quoted_facts", "pending_questions", "extraction_prompt", "failed"]
