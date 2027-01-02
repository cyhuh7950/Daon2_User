"""같은 질문에 「문서만」과 「온톨로지 포함」으로 답하게 하고, 견줄 수 있는 사례만 효과로 센다.

두 답을 견주려면 다음이 모두 **확인**돼야 한다. 확인하지 못한 것은 같다고 보지 않고 「비교 불가」로 뺀다.
① 두 답의 모델 호출이 모두 실제로 응답한 모델 이름을 밝혔고 그 이름과 설정이 같다(고른 이름은 확인이 아니다. `auto`는 라우터의 이름이다)
② 첫 답 전·두 답 사이·둘째 답 뒤에 읽은 지식 판본(문서·규칙·온톨로지)이 같고, 답이 찾은 문서가 그 판본의 문서다
③ 두 답에 원문 질문이 글자 그대로 갔고, 앞선 대화와 재사용한 근거가 없다
갈래가 뜻대로 돌지 않았거나 오류로 끝난 사례는 「측정 불가」다. 비교 불가와 측정 불가는 개선율의 분자와 분모에 넣지 않는다.

채점은 「답했는가·되물었는가」를 보지 않는다. 어떤 유형이든 두 답을 정답표의 같은 세 항목(내용·근거·조건)으로 잰다. 채점하는 사람은 어느 갈래의
답인지 모르고(`blind_sheet`), 둘 이상이 따로 채점해 어긋난 항목은 다시 정하기 전까지 집계하지 않는다(`settle`).
판단(`verdict`)은 정확도와 걸린 시간을 함께 말한다. 견줄 사례가 하나도 없는 유형이 있으면 전체 효과를 말하지 않는다."""

from __future__ import annotations

from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass
from hashlib import sha256
from math import comb
from statistics import median
from typing import Any

DOCUMENTS, ONTOLOGY = "documents", "ontology"  # 갈래: 문서만 / 온톨로지 포함(운영 그대로)
ANSWERED, ASKED, NO_BASIS, FAILED = "answered", "asked", "no_basis", "failed"  # 끝난 방식. 기록만 하고 채점에는 쓰지 않는다
NOT_COMPARABLE, UNMEASURED, UNGRADED, COMPARABLE = "not_comparable", "unmeasured", "ungraded", "comparable"
IMPROVED, WORSE, SAME_RIGHT, SAME_SHORT = "improved", "worse", "both_right", "same_short"  # 뒤 둘: 같은 점수로 둘 다 만점 / 만점은 아님
REASON_LABEL = {
    "MODEL_UNKNOWN": "실제로 답한 모델을 확인하지 못함", "MODEL_DIFFERENT": "두 답의 실제 모델이나 설정이 다름",
    "KNOWLEDGE_UNKNOWN": "지식 판본을 확인하지 못함", "KNOWLEDGE_CHANGED": "두 답 사이에 지식 판본이 바뀜",
    "DOCUMENT_VERSION_DIFFERENT": "답이 찾은 문서가 확인한 판본과 다름", "QUESTION_CHANGED": "원문 질문이 그대로 가지 않음",
    "CONTEXT_MIXED": "앞선 대화나 재사용한 근거가 섞임",
    "RUN_FAILED": "오류나 시간 초과로 답을 얻지 못함", "ONTOLOGY_CALLED": "「문서만」인데 온톨로지 도구를 부름",
    "ONTOLOGY_NOT_CHECKED": "「온톨로지 포함」인데 답변 가능 여부를 확인하지 않음",
    "NO_MODEL": "한쪽이 모델 없이 정해진 안내로 답함",
}
CONTENT, BASIS, CONDITION = "content", "basis", "condition"
ITEMS = {
    CONTENT: "질문에 대한 결론이 정답표와 같은가. 결론을 말하지 않고 사실만 물었으면 「없음」이다. 근거에 없는 질문이면 「근거에 없다」가 맞는 결론이다",
    BASIS: "답이 말한 것이 모두 승인 근거에 있는가. 다른 보장·다른 상황의 근거를 끌어왔거나 근거에 없는 말을 보탰으면 깎는다",
    CONDITION: "결론이 달라지는 조건·예외를 밝혔는가. 설명으로 밝히든 물어서 밝히든 같게 본다. 정답표에 조건이 없는 질문에 필요 없는 조건을 달거나 물었으면 깎는다",
}
SCORE = {"right": 2, "partial": 1, "absent": 0, "wrong": -2}  # 틀린 말은 답하지 않은 것보다 나쁘다
_ROUTER_NAMES = {"auto", "default", "router", "best", "latest"}


@dataclass(frozen=True, slots=True)
class Case:
    """정답표는 여기에 두지 않는다. 답을 만드는 쪽은 정답이 있다는 것도 모른다."""

    case_id: str
    group: str
    question: str


@dataclass(frozen=True, slots=True)
class ModelCall:
    host: str
    requested: str
    reported: str | None  # 응답이 밝힌 이름
    settings: tuple[tuple[str, str], ...] = ()  # 추론 수준·온도
    step: str = "answer"  # 답 쓰기(answer)인가 그 앞의 준비(prepare)인가. 준비 호출은 답 쓰기와 설정이 다르다


@dataclass(frozen=True, slots=True)
class Edition:
    """한 시점의 지식 판본. 읽지 못한 부분이 있으면 만들지 않는다(None)."""

    documents: frozenset[tuple[str, ...]]  # (문서, 판본, 처리 실행)
    knowledge: frozenset[tuple[str, ...]]  # 규칙(이름, 개정, 묶음 판)과 온톨로지(판, 스냅샷)


@dataclass(frozen=True, slots=True)
class ArmRun:
    arm: str
    outcome: str = FAILED
    answer: str = ""
    calls: tuple[ModelCall, ...] = ()
    tools: tuple[str, ...] = ()  # 부른 온톨로지·규칙 도구
    documents: frozenset[tuple[str, str]] = frozenset()  # 답이 찾은 (문서, 판본)
    question_sent: bool = False  # 모델에 보낸 글에 원문 질문이 글자 그대로 있다
    fresh: bool = False  # 앞선 대화도, 재사용한 근거도 없이 시작했다
    ontology_checked: bool = False
    error: str | None = None
    seconds: float = 0.0
    cited: tuple[str, ...] = ()  # 답이 근거로 단 글. 채점하는 사람이 답과 대조한다
    sources: tuple[tuple[str, int], ...] = ()  # cited와 같은 차례의 (문서 이름, 쪽)
    used: tuple[tuple[str, str, bool, int], ...] = ()  # 부른 지식 도구 (연결 종류, 이름, 성공, 결과 개수)
    discarded: tuple[Mapping[str, str], ...] = ()  # 쓴 답을 버린 까닭(종류와 다시 답한 결과). 답 글은 담지 않는다


@dataclass(frozen=True, slots=True)
class Compared:
    case: Case
    runs: Mapping[str, ArmRun]
    status: str  # 견줄 수 있음 / 비교 불가 / 측정 불가. 채점하면 나아짐·나빠짐·같음으로 바뀐다
    reasons: tuple[str, ...] = ()


def is_router_name(name: str) -> bool:
    """모델이 아니라 모델을 고르는 이름인가: `auto`, `openrouter/auto`, `auto:fast`."""
    return any(part in _ROUTER_NAMES for part in name.strip().lower().replace(":", "/").split("/"))


def _models(run: ArmRun) -> set[tuple[str, str]] | None:
    """이 답에 쓴 실제 모델. 하나라도 확인하지 못했거나 부른 모델이 없으면 None."""
    if not run.calls or any(not call.reported or is_router_name(call.reported) for call in run.calls):
        return None
    return {(call.host, str(call.reported)) for call in run.calls}


def _same_settings(runs: Iterable[ArmRun]) -> bool:
    """같은 단계의 호출끼리 설정이 같은가. 한 갈래에만 있는 단계(모델 없이 되물은 답)는 견줄 것이 없다."""
    found: dict[str, set[tuple[tuple[str, str], ...]]] = {}
    for call in (call for run in runs for call in run.calls):
        found.setdefault(call.step, set()).add(call.settings)
    return all(len(settings) == 1 for settings in found.values())


def exclusion(first: ArmRun, second: ArmRun, editions: Sequence[Edition | None]) -> tuple[str | None, tuple[str, ...]]:
    """(비교 불가 / 측정 불가 / None, 이유들). editions는 첫 답 전, 두 답 사이, 둘째 답 뒤에 읽은 판본이다."""
    runs = {run.arm: run for run in (first, second)}
    broken = ["RUN_FAILED"] if any(run.error for run in runs.values()) else []
    if runs[DOCUMENTS].tools:
        broken.append("ONTOLOGY_CALLED")
    if not runs[ONTOLOGY].error and not runs[ONTOLOGY].ontology_checked:
        broken.append("ONTOLOGY_NOT_CHECKED")
    if broken:
        return UNMEASURED, tuple(broken)
    reasons = []
    used = [_models(run) for run in runs.values()]
    if None in used:
        reasons.append("MODEL_UNKNOWN")
    elif len(set().union(*used)) != 1 or not _same_settings(runs.values()):  # type: ignore[arg-type]
        reasons.append("MODEL_DIFFERENT")
    if len(editions) != 3 or any(edition is None or not edition.documents for edition in editions):
        reasons.append("KNOWLEDGE_UNKNOWN")
    elif len(set(editions)) != 1:
        reasons.append("KNOWLEDGE_CHANGED")
    elif not {row[:2] for run in runs.values() for row in run.documents} <= {row[:2] for row in editions[0].documents}:  # type: ignore[union-attr]
        reasons.append("DOCUMENT_VERSION_DIFFERENT")
    if not all(run.question_sent for run in runs.values()):
        reasons.append("QUESTION_CHANGED")
    if not all(run.fresh for run in runs.values()):
        reasons.append("CONTEXT_MIXED")
    return (NOT_COMPARABLE if reasons else None), tuple(reasons)


def compare_one(case: Case, ask: Callable[[str, str], ArmRun], edition: Callable[[], Edition | None], first: str, last: Edition | None
                ) -> tuple[Compared, list[Edition | None]]:
    """한 사례를 두 갈래로 실행한다. first는 먼저 돌 갈래, last는 앞서 읽은 판본이다(없으면 읽는다). 결과와 읽은 판본 셋을 돌려준다."""
    order = (first, ONTOLOGY if first == DOCUMENTS else DOCUMENTS)
    seen = [last or edition()]
    runs = {}
    for arm in order:
        runs[arm] = ask(case.question, arm)
        seen.append(edition())
    status, reasons = exclusion(runs[order[0]], runs[order[1]], seen)
    return Compared(case, runs, status or COMPARABLE, reasons), seen


def compare(cases: Iterable[Case], ask: Callable[[str, str], ArmRun], edition: Callable[[], Edition | None],
            done: Callable[[Compared], None] = lambda _result: None) -> list[Compared]:
    """사례마다 두 갈래를 실행한다. 먼저 도는 갈래는 번갈아 바꾼다. ask(원문 질문, 갈래)에는 사례 번호도 넘기지 않는다.

    앞 사례의 마지막 판본이 다음 사례의 첫 판본이다. 그 사이에 바뀌었으면 다음에 읽은 판본과 달라 드러난다. done은 한 건이 끝날 때마다 받는다."""
    out: list[Compared] = []
    last = edition()
    for index, case in enumerate(cases):
        result, seen = compare_one(case, ask, edition, DOCUMENTS if index % 2 == 0 else ONTOLOGY, last)
        last = seen[-1]
        out.append(result)
        done(out[-1])
    return out


def _order(case_id: str) -> tuple[str, str]:
    """(가, 나)에 놓을 갈래. 사례마다 섞이고, 다시 계산하면 같다."""
    return (DOCUMENTS, ONTOLOGY) if sha256(f"blind:{case_id}".encode()).digest()[0] % 2 else (ONTOLOGY, DOCUMENTS)


def blind_sheet(results: Iterable[Compared], clean: Callable[[str], str] = lambda answer: answer) -> list[dict[str, Any]]:
    """채점지. 갈래·끝난 방식·걸린 시간은 넣지 않는다. clean은 갈래가 드러나는 안내 문구를 지운다."""
    return [{"id": row.case.case_id, "question": row.case.question,
             **{name: {"answer": clean(row.runs[arm].answer), "cited": list(row.runs[arm].cited)} for name, arm in zip("가나", _order(row.case.case_id))}}
            for row in results if row.status == COMPARABLE]


Marks = Mapping[str, Mapping[str, Mapping[str, str]]]  # 사례 → 가/나 → 항목 → right/partial/absent/wrong


def settle(graders: Sequence[Marks], decided: Marks | None = None) -> tuple[dict[str, dict[str, dict[str, str]]], list[tuple[str, str, str]]]:
    """(정해진 채점, 어긋난 항목). 채점자 둘 이상이 같게 준 항목만 정해진다. decided는 어긋난 항목을 원문과 대조해 정한 값이다."""
    if len(graders) < 2:
        raise ValueError("GRADERS")
    settled: dict[str, dict[str, dict[str, str]]] = {}
    split: list[tuple[str, str, str]] = []
    for case_id in dict.fromkeys(key for marks in graders for key in marks):
        for name in "가나":
            for item in ITEMS:
                given = [marks.get(case_id, {}).get(name, {}).get(item) for marks in graders]
                value = given[0] if len(set(given)) == 1 else (decided or {}).get(case_id, {}).get(name, {}).get(item)
                if value in SCORE:
                    settled.setdefault(case_id, {}).setdefault(name, {})[item] = value
                else:
                    split.append((case_id, name, item))
    return settled, split


def total(marks: Mapping[str, str]) -> int:
    return sum(SCORE[marks[item]] for item in ITEMS)


def graded(results: Iterable[Compared], settled: Marks) -> list[Compared]:
    """견줄 수 있는 사례에만 점수를 견준다. 세 항목이 모두 정해지지 않은 사례는 「채점 안 됨」이다."""
    out = []
    for row in results:
        if row.status == COMPARABLE:
            marks = {arm: settled.get(row.case.case_id, {}).get(name, {}) for name, arm in zip("가나", _order(row.case.case_id))}
            if any(set(given) != set(ITEMS) for given in marks.values()):
                row = Compared(row.case, row.runs, UNGRADED, row.reasons)
            else:
                before, after = total(marks[DOCUMENTS]), total(marks[ONTOLOGY])
                best = SCORE["right"] * len(ITEMS)
                row = Compared(row.case, row.runs, IMPROVED if after > before else WORSE if after < before else SAME_RIGHT if after == best else SAME_SHORT, row.reasons)
        out.append(row)
    return out


_COUNTED = (IMPROVED, WORSE, SAME_RIGHT, SAME_SHORT)


def _chance(first: int, second: int) -> float:
    """차이가 없는데도 이만큼 갈릴 확률(양쪽 부호 검정). 같은 사례는 넣지 않는다."""
    n = first + second
    return min(1.0, 2 * sum(comb(n, k) for k in range(max(first, second), n + 1)) / 2**n) if n else 1.0


def verdict(rows: Sequence[Compared]) -> str:
    """정확도와 속도를 함께 말한다. 느려졌으면 정확도가 올라도 「효과 있음」이라고만 하지 않는다."""
    kept = [row for row in rows if row.status in _COUNTED]
    empty = [group for group in dict.fromkeys(row.case.group for row in rows) if not any(row.case.group == group for row in kept)]
    if empty or not kept:
        return f"판단하지 않음: 견준 사례가 없는 유형이 있음({', '.join(empty) or '전체'})"
    better, worse = (sum(row.status == status for row in kept) for status in (IMPROVED, WORSE))
    gap = median(row.runs[ONTOLOGY].seconds - row.runs[DOCUMENTS].seconds for row in kept)
    slow = f"{abs(gap):.0f}초 {'느림' if gap > 0 else '빠름'}"
    if _chance(better, worse) >= 0.05:
        return f"정확도 차이를 말할 수 없음(나아짐 {better}, 나빠짐 {worse}), {slow}"
    if better > worse:
        return f"정확도는 나아졌고 {slow}" + (": 시간을 더 들여 얻은 것" if gap > 0 else "")
    return f"정확도가 나빠졌고 {slow}"


def summary(results: Sequence[Compared]) -> dict[str, dict[str, Any]]:
    """유형별과 전체 집계. 개선율 옆에 늘 걸린 시간과 판단을 둔다. 견준 사례가 없으면 비율은 None이다(0%가 아니다)."""
    out: dict[str, dict[str, Any]] = {}
    for group in (*dict.fromkeys(result.case.group for result in results), "all"):
        rows = [result for result in results if group in ("all", result.case.group)]
        kept = [row for row in rows if row.status in _COUNTED]
        counts = {status: sum(row.status == status for row in rows) for status in (*_COUNTED, UNGRADED, NOT_COMPARABLE, UNMEASURED)}
        reasons = [reason for row in rows for reason in row.reasons]
        out[group] = {"cases": len(rows), "compared": len(kept), **counts,
                      "improved_rate": counts[IMPROVED] / len(kept) if kept else None, "worse_rate": counts[WORSE] / len(kept) if kept else None,
                      "seconds": {arm: median(row.runs[arm].seconds for row in kept) for arm in (DOCUMENTS, ONTOLOGY)} if kept else None,
                      "slower": sum(row.runs[ONTOLOGY].seconds > row.runs[DOCUMENTS].seconds for row in kept),
                      "verdict": verdict(rows), "excluded": {reason: reasons.count(reason) for reason in dict.fromkeys(reasons)}}
    return out
