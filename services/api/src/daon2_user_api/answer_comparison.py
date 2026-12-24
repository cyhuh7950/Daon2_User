"""같은 질문에 「문서만」과 「온톨로지 포함」으로 답하게 하고, 견줄 수 있는 사례만 효과로 센다.

두 답을 견주려면 다음이 모두 **확인**돼야 한다. 확인하지 못한 것은 같다고 보지 않고 「비교 불가」로 뺀다.
① 두 답의 모델 호출이 모두 실제로 응답한 모델 이름을 밝혔고 그 이름과 설정이 같다(고른 이름은 확인이 아니다. `auto`는 라우터의 이름이다)
② 첫 답 전·두 답 사이·둘째 답 뒤에 읽은 지식 판본(문서·규칙·온톨로지)이 같고, 답이 찾은 문서가 그 판본의 문서다
③ 두 답에 원문 질문이 글자 그대로 갔고, 앞선 대화와 재사용한 근거가 없다
④ 두 갈래가 다 낼 수 있는 결과로 채점한다. 「문서만」에는 되묻는 기능이 없어, 되물음을 정답으로 두면 언제나 온톨로지가 이긴다.
갈래가 뜻대로 돌지 않았거나 오류로 끝난 사례는 「측정 불가」다. 비교 불가와 측정 불가는 개선율의 분자와 분모에 넣지 않는다."""

from __future__ import annotations

from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any

DOCUMENTS, ONTOLOGY = "documents", "ontology"  # 갈래: 문서만 / 온톨로지 포함(운영 그대로)
ANSWERED, ASKED, NO_BASIS, FAILED = "answered", "asked", "no_basis", "failed"  # 끝난 방식
NOT_COMPARABLE, UNMEASURED = "not_comparable", "unmeasured"
IMPROVED, WORSE, SAME_RIGHT, SAME_WRONG = "improved", "worse", "both_right", "both_wrong"
REASON_LABEL = {
    "MODEL_UNKNOWN": "실제로 답한 모델을 확인하지 못함", "MODEL_DIFFERENT": "두 답의 실제 모델이나 설정이 다름",
    "KNOWLEDGE_UNKNOWN": "지식 판본을 확인하지 못함", "KNOWLEDGE_CHANGED": "두 답 사이에 지식 판본이 바뀜",
    "DOCUMENT_VERSION_DIFFERENT": "답이 찾은 문서가 확인한 판본과 다름", "QUESTION_CHANGED": "원문 질문이 그대로 가지 않음",
    "CONTEXT_MIXED": "앞선 대화나 재사용한 근거가 섞임",
    "NO_COMMON_SCALE": "「문서만」은 되물을 수 없어 같은 잣대로 채점할 수 없음",
    "RUN_FAILED": "오류나 시간 초과로 답을 얻지 못함", "ONTOLOGY_CALLED": "「문서만」인데 온톨로지 도구를 부름",
    "ONTOLOGY_NOT_CHECKED": "「온톨로지 포함」인데 답변 가능 여부를 확인하지 않음",
}
_ROUTER_NAMES = {"auto", "default", "router", "best", "latest"}


@dataclass(frozen=True, slots=True)
class Case:
    """expected는 채점에만 쓴다. 답을 만드는 쪽에는 question만 넘긴다(`compare`)."""

    case_id: str
    group: str
    question: str
    expected: str  # ANSWERED / ASKED / NO_BASIS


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


@dataclass(frozen=True, slots=True)
class Compared:
    case: Case
    runs: Mapping[str, ArmRun]
    status: str
    reasons: tuple[str, ...] = field(default=())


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


def change(case: Case, runs: Mapping[str, ArmRun]) -> str:
    """기대한 방식으로 끝났는가를 견준다. 답 글의 맞고 틀림은 사람이 본다."""
    before, after = runs[DOCUMENTS].outcome == case.expected, runs[ONTOLOGY].outcome == case.expected
    return IMPROVED if after and not before else WORSE if before and not after else SAME_RIGHT if after else SAME_WRONG


def compare(cases: Iterable[Case], ask: Callable[[str, str], ArmRun], edition: Callable[[], Edition | None],
            done: Callable[[Compared], None] = lambda _result: None) -> list[Compared]:
    """사례마다 두 갈래를 실행한다. 먼저 도는 갈래는 번갈아 바꾼다. ask(원문 질문, 갈래)에는 기대 답도 사례 번호도 넘기지 않는다.

    앞 사례의 마지막 판본이 다음 사례의 첫 판본이다. 그 사이에 바뀌었으면 다음에 읽은 판본과 달라 드러난다. done은 한 건이 끝날 때마다 받는다."""
    out: list[Compared] = []
    last = edition()
    for index, case in enumerate(cases):
        order = (DOCUMENTS, ONTOLOGY) if index % 2 == 0 else (ONTOLOGY, DOCUMENTS)
        seen = [last or edition()]
        runs = {}
        for arm in order:
            runs[arm] = ask(case.question, arm)
            seen.append(edition())
        status, reasons = exclusion(runs[order[0]], runs[order[1]], seen)
        if status != UNMEASURED and case.expected == ASKED:
            status, reasons = NOT_COMPARABLE, (*reasons, "NO_COMMON_SCALE")
        last = seen[-1]
        out.append(Compared(case, runs, status or change(case, runs), reasons))
        done(out[-1])
    return out


def summary(results: Sequence[Compared]) -> dict[str, dict[str, Any]]:
    """묶음별 집계. improved_rate = 나아진 사례 / 비교한 사례. 비교한 사례가 없으면 None이다(0%가 아니다)."""
    out: dict[str, dict[str, Any]] = {}
    for group in dict.fromkeys(result.case.group for result in results):
        rows = [result for result in results if result.case.group == group]
        kept = [row for row in rows if row.status not in (NOT_COMPARABLE, UNMEASURED)]
        counts = {status: sum(row.status == status for row in rows) for status in (IMPROVED, WORSE, SAME_RIGHT, SAME_WRONG, NOT_COMPARABLE, UNMEASURED)}
        reasons = [reason for row in rows for reason in row.reasons]
        out[group] = {"cases": len(rows), "compared": len(kept), **counts,
                      "improved_rate": counts[IMPROVED] / len(kept) if kept else None, "worse_rate": counts[WORSE] / len(kept) if kept else None,
                      "excluded": {reason: reasons.count(reason) for reason in dict.fromkeys(reasons)}}
    return out
