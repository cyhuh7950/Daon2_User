"""관리자 화면 「답변 비교」의 사례 세트·실행·결과·판정(WO-N18).

가리는 규칙은 여기 한 곳에서 지킨다. 그 사례의 모든 회차를 판정하기 전에는 어느 답이 어느 갈래의 것인지 알 수 있는 값을 하나도 내보내지 않는다.
작업자(AnswerComparisonQueue)는 정답을 볼 수 없다. 실행에 베껴 둔 사례 번호·유형·질문만 읽는다."""

from __future__ import annotations

import json
import re
import secrets
from collections import Counter
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import asdict, dataclass
from hashlib import sha256
from statistics import median
from typing import Any

from .answer_comparison import (
    _COUNTED, ASKED, COMPARABLE, DOCUMENTS, FAILED, IMPROVED, ITEMS, NOT_COMPARABLE, ONTOLOGY, REASON_LABEL, SAME_RIGHT, SAME_SHORT, SCORE, UNGRADED, UNMEASURED, WORSE,
    ArmRun, Case, Compared, Edition, is_router_name, total, verdict,
)
from .cloud_storage import CloudAccessContext, CloudDatabaseError

ADMIN, WORKER = "answer_comparison.admin", "answer_comparison.worker"
ACTIVE, ENDED = ("queued", "running", "stopping"), ("stopped", "failed", "done")
RETRYABLE = ("RUN_FAILED", "MODEL_UNKNOWN", "KNOWLEDGE_UNKNOWN", "KNOWLEDGE_CHANGED")  # 다시 돌리면 달라질 수 있는 이유
TRANSIENT = frozenset(RETRYABLE[:3])  # 이어지면 지식 서버나 모델이 죽은 것이다
MAX_RUNS, MAX_CASES, MAX_CALLS, CALLS_PER_PAIR = 50, 200, 5000, 20
LEASE_SECONDS, MAX_STALLS = 300, 3
TEXT_EACH, TEXT_ALL = 4_000, 40_000
SIDES = ("가", "나")
NOTHING = "선택한 원문 근거에 질문에 답할 정보가 없습니다."
_CASE = {"id": 40, "group": 40, "question": 4000, "answer": 4000, "condition": 2000}
_CASE_ID = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_-]{0,39}$")
ANSWER_COMPARISON_PUBLIC_CODES = frozenset({
    "COMPARISON_NOT_FOUND", "COMPARISON_CASES_INVALID", "COMPARISON_NAME_INVALID", "COMPARISON_VERSION_CONFLICT", "COMPARISON_BUSY", "COMPARISON_MODEL_UNAVAILABLE",
    "COMPARISON_PACKAGE_UNAVAILABLE", "COMPARISON_ONTOLOGY_UNAVAILABLE", "COMPARISON_LIMIT_INVALID", "COMPARISON_STATE_INVALID", "COMPARISON_TOO_MANY_RUNS", "COMPARISON_MARKS_INVALID",
    "COMPARISON_NOTHING_TO_RETRY", "COMPARISON_REQUEST_REUSED", "COMPARISON_NOT_COMPARABLE_SETS", "COMPARISON_UNAVAILABLE",
})


class AnswerComparisonError(RuntimeError):
    def __init__(self, code: str, status: int = 400, details: dict[str, object] | None = None) -> None:
        super().__init__(code)
        self.code, self.status, self.details = code, status, details


@dataclass(frozen=True, slots=True)
class ComparisonContext:
    tenant_id: str
    workspace_id: str
    actor_id: str
    trace_id: str = "answer-comparison"


# -- 사례 ---------------------------------------------------------------------

def parse_cases(raw: Any) -> list[dict[str, Any]]:
    """가져온 사례. 하나라도 틀리면 몇 번째의 무엇이 틀렸는지 알리고 통째로 받지 않는다."""
    def wrong(at: int, field: str) -> AnswerComparisonError:
        return AnswerComparisonError("COMPARISON_CASES_INVALID", 400, {"case": at + 1, "field": field})

    if not isinstance(raw, list) or not 1 <= len(raw) <= MAX_CASES:
        raise AnswerComparisonError("COMPARISON_CASES_INVALID", 400, {"case": 0, "field": "cases"})
    out: list[dict[str, Any]] = []
    seen: set[str] = set()
    for at, row in enumerate(raw):
        if not isinstance(row, Mapping) or (unknown := set(row) - {*_CASE, "sources"}):
            raise wrong(at, sorted(map(str, unknown))[0] if isinstance(row, Mapping) else "case")
        made: dict[str, Any] = {}
        for field, limit in _CASE.items():
            value = row.get(field, "")
            value = value.strip() if isinstance(value, str) and "\x00" not in value else None
            if value is None or len(value) > limit or not value and field in ("id", "group", "question"):
                raise wrong(at, field)
            made[field] = value
        if _CASE_ID.fullmatch(made["id"]) is None or made["id"] in seen:
            raise wrong(at, "id")
        seen.add(made["id"])
        sources = row.get("sources", [])
        if not isinstance(sources, list) or len(sources) > 10 or any(not isinstance(item, str) or not 0 < len(item.strip()) <= 300 for item in sources):
            raise wrong(at, "sources")
        out.append({**made, "sources": [item.strip() for item in sources]})
    return out


def _package(raw: Any) -> dict[str, str]:
    fields = ("project_id", "project_name", "work_package_id", "work_package_name")
    if not isinstance(raw, Mapping) or any(not isinstance(raw.get(field), str) or not 0 < len(raw[field]) <= 256 for field in fields):
        raise AnswerComparisonError("COMPARISON_PACKAGE_UNAVAILABLE", 409)
    return {field: raw[field] for field in fields}


# -- 결과를 적는 모양 -----------------------------------------------------------

def arm_record(run: ArmRun) -> dict[str, Any]:
    """저장할 한 갈래의 결과. 보낸 글은 담지 않고, 근거 본문은 판정에 쓸 만큼만 담는다."""
    left, cited = TEXT_ALL, []
    for text, (title, page) in zip(run.cited, run.sources or (("", 0),) * len(run.cited)):
        kept = text[:min(TEXT_EACH, left)]
        left -= len(kept)
        cited.append({"title": title[:300], "page": page, "text": kept, "cut": len(kept) < len(text), "rule": _is_rule(title)})
    return {"outcome": run.outcome, "answer": run.answer[:TEXT_ALL], "cited": cited, "seconds": run.seconds, "error": run.error,
            "calls": [{**asdict(call), "settings": [list(pair) for pair in call.settings]} for call in run.calls],
            "tools": [{"kind": kind, "tool": tool, "ok": ok, "count": count} for kind, tool, ok, count in run.used],
            "discarded": [dict(item) for item in run.discarded]}


def _is_rule(title: str) -> bool:
    from .question_external_evidence import UNPAGED_EVIDENCE

    return title.startswith(UNPAGED_EVIDENCE)


def guessable(run: ArmRun) -> bool:
    """읽는 사람이 어느 갈래인지 짐작할 수 있는 답인가: 모델이 답을 쓰지 않았거나, 되묻거나 정해진 안내로 끝났거나, 규칙·온톨로지 근거가 붙었다."""
    from .question_answerability import FAILED_NOTICE, GUARD_FAILED_NOTICE, MISSING_PREFIX, NO_BASIS_NOTICE

    if run.outcome in (ASKED, FAILED) or run.answer.startswith((MISSING_PREFIX, NO_BASIS_NOTICE, FAILED_NOTICE, GUARD_FAILED_NOTICE)):
        return True
    return not any(call.step == "answer" for call in run.calls) or any(_is_rule(title) for title, _page in run.sources)


def explained(result: Compared) -> tuple[str, ...]:
    """모델을 부르지 않고 정해진 안내로 답한 것을 「모델을 확인하지 못함」과 나눈다. 다시 돌려도 같다."""
    def confirmed(run: ArmRun) -> bool:
        return all(call.reported and not is_router_name(call.reported) for call in run.calls)

    runs = result.runs.values()
    fixed = all(map(confirmed, runs)) and any(not run.calls for run in runs)
    return tuple("NO_MODEL" if reason == "MODEL_UNKNOWN" and fixed else reason for reason in result.reasons)


def edition_digest(edition: Edition | None) -> str | None:
    """지식 판본의 요약값. 실행하는 동안 판본이 바뀌었는지 본다."""
    if edition is None:
        return None
    return sha256(json.dumps([sorted(map(list, edition.documents)), sorted(map(list, edition.knowledge))], ensure_ascii=False).encode()).hexdigest()


def neutral_answer(answer: str) -> str:
    """답에서 갈래가 드러나는 안내를 지운다. 답을 못 했다는 고정 안내들은 모두 같은 글로 바꾼다."""
    from .answer_comparison_run import neutral
    from .question_answerability import FAILED_DEFAULT_HINT, FAILED_HINTS, FAILED_NOTICE, GUARD_FAILED_NOTICE
    from .question_answering_service import QuestionAnsweringService

    hinted = (f"{FAILED_NOTICE} {hint}" for hint in (*FAILED_HINTS.values(), FAILED_DEFAULT_HINT))  # 뒤에 붙는 말에도 규칙 이야기가 있다
    for notice in (*hinted, FAILED_NOTICE, GUARD_FAILED_NOTICE, QuestionAnsweringService.NO_KNOWLEDGE_ANSWER):
        answer = answer.replace(notice, NOTHING)
    return neutral(answer)


def neutral_title(title: str) -> str:
    from .question_external_evidence import UNPAGED_EVIDENCE

    return next((title[len(mark):] for mark in UNPAGED_EVIDENCE if title.startswith(mark)), title)


def neutral_text(text: str) -> str:
    """규칙 근거의 본문에서 갈래가 드러나는 표지를 중립 글로 바꾼다. 내용은 그대로 둔다."""
    from .question_answerability import JUDGMENT_GUIDE
    from .question_external_evidence import JUDGMENT_MEANING

    meanings = ((f"결과: {said}", "결과: " + said.replace("이 규칙의 ", "").replace("규칙이 적용", "적용")) for said in JUDGMENT_MEANING.values())
    for mark, plain in (("GraphRAG 답: ", "내용: "), ("규칙 판정(참고 판정, 저장되지 않는 시뮬레이션): ", "내용: "), ("규칙: ", "내용: "), ("승인 규칙 판정: ", "내용: "), ("승인 판단 기준: ", "내용: "), ("질문에서 확인한 내용: ", "질문의 내용: "), ("규칙 목적: ", "목적: "), ("규칙이 정한 결과: ", "내용: "),
                        (JUDGMENT_GUIDE, ""), *meanings):
        text = text.replace(mark, plain)
    return text.strip()


# -- 셈 -----------------------------------------------------------------------

def check_marks(raw: Any) -> dict[str, dict[str, str]]:
    if not isinstance(raw, Mapping) or set(raw) != set(SIDES) or any(
            not isinstance(raw[side], Mapping) or set(raw[side]) != set(ITEMS) or any(value not in SCORE for value in raw[side].values()) for side in SIDES):
        raise AnswerComparisonError("COMPARISON_MARKS_INVALID")
    return {side: {item: raw[side][item] for item in ITEMS} for side in SIDES}


def sides_of(side_a: str) -> dict[str, str]:
    return {"가": side_a, "나": ONTOLOGY if side_a == DOCUMENTS else DOCUMENTS}


def pair_status(row: Mapping[str, Any]) -> str:
    """한 쌍의 결과: 견줄 수 없으면 그대로, 판정이 없으면 판정 안 됨, 있으면 나아짐·나빠짐·같음."""
    if row["status"] != COMPARABLE:
        return row["status"]
    if not row.get("marks"):
        return UNGRADED
    points = {arm: total(row["marks"][side]) for side, arm in sides_of(row["side_a"]).items()}
    before, after = points[DOCUMENTS], points[ONTOLOGY]
    return IMPROVED if after > before else WORSE if after < before else SAME_RIGHT if after == SCORE["right"] * len(ITEMS) else SAME_SHORT


def case_status(statuses: Sequence[str]) -> str:
    """여러 회차를 한 사례로 모은다. 같은 사례를 여러 번 센 것이 효과처럼 보이지 않게 한다. 판정이 남았으면 판정 안 됨이다."""
    kept = [status for status in statuses if status in _COUNTED]
    if UNGRADED in statuses:
        return UNGRADED
    if not kept:
        return NOT_COMPARABLE if NOT_COMPARABLE in statuses else UNMEASURED
    better, worse = kept.count(IMPROVED), kept.count(WORSE)
    return IMPROVED if better > worse else WORSE if worse > better else SAME_RIGHT if all(status == SAME_RIGHT for status in kept) else SAME_SHORT


def revealed(rows: Iterable[Mapping[str, Any]], rounds: int, state: str) -> set[str]:
    """갈래를 보여도 되는 사례: 더 돌 회차가 없고, 견줄 수 있는 회차를 모두 판정했다."""
    found: dict[str, list[Mapping[str, Any]]] = {}
    for row in rows:
        found.setdefault(row["case_id"], []).append(row)
    return {case for case, pairs in found.items()
            if (len(pairs) == rounds or state in ENDED) and all(row["status"] != COMPARABLE or row.get("marks") for row in pairs)}


def summarize(cases: Sequence[Mapping[str, str]], rows: Sequence[Mapping[str, Any]], rounds: int, state: str) -> dict[str, Any]:
    """유형마다 따로 센다. 전체 합계는 만들지 않는다. 갈래를 아직 보이지 않는 사례는 「판정 안 됨」으로만 나온다."""
    shown = revealed(rows, rounds, state)
    pairs: dict[str, list[Mapping[str, Any]]] = {}
    for row in rows:
        pairs.setdefault(row["case_id"], []).append(row)
    table, collapsed = [], []
    for case in cases:
        own = sorted(pairs.get(case["id"], []), key=lambda row: row["round"])
        statuses = [pair_status(row) for row in own]
        status = None if not own else case_status(statuses) if case["id"] in shown else UNGRADED
        table.append({"case_id": case["id"], "group": case["group"], "question": case["question"], "status": status,
                      "rounds": [{"round": row["round"], "status": value if case["id"] in shown or value in (NOT_COMPARABLE, UNMEASURED) else UNGRADED,
                                  "marked": bool(row.get("marks")), "reasons": [REASON_LABEL.get(reason, reason) for reason in row["reasons"]],
                                  "retryable": bool(set(row["reasons"]) & set(RETRYABLE))} for row, value in zip(own, statuses)]})
        if status is not None:
            counted = [row for row, value in zip(own, statuses) if value in _COUNTED]
            runs = {arm: ArmRun(arm, seconds=median(row["seconds"][arm] for row in counted) if counted else 0.0) for arm in (DOCUMENTS, ONTOLOGY)}
            collapsed.append(Compared(Case(case["id"], case["group"], case["question"]), runs, status))
    groups = []
    for group in dict.fromkeys(case["group"] for case in cases):
        mine = [row for row in collapsed if row.case.group == group]
        kept = [row for row in mine if row.status in _COUNTED]
        own = [row for case in cases if case["group"] == group for row in pairs.get(case["id"], [])]
        reasons = Counter(REASON_LABEL.get(reason, reason) for row in own for reason in row["reasons"])
        groups.append({"group": group, "cases": sum(case["group"] == group for case in cases),
                       **{status: sum(row.status == status for row in mine) for status in (*_COUNTED, UNGRADED, NOT_COMPARABLE, UNMEASURED)},
                       "seconds": {arm: median(row.runs[arm].seconds for row in kept) for arm in (DOCUMENTS, ONTOLOGY)} if kept else None,
                       "verdict": verdict(mine) if kept else None, "excluded": dict(reasons)})
    judged = [row for row in rows if row["case_id"] in shown and row.get("marks")]
    editions = Counter(row["edition"] for row in rows if row["edition"])
    return {"groups": groups, "cases": table,
            "blind": sum(not row["guessable"] and not row.get("unblinded") for row in judged), "guessable": sum(bool(row["guessable"]) for row in judged),
            "unblinded": sum(bool(row.get("unblinded")) for row in judged),
            "waiting": sum(row["status"] == COMPARABLE and not row.get("marks") for row in rows),
            "retryable": sum(bool(set(row["reasons"]) & set(RETRYABLE)) for row in rows),
            "editions": sorted(editions.values(), reverse=True)}


# -- 저장소 -------------------------------------------------------------------

_RUN = ("run_id,set_id,set_version,cases,package,model,rounds,state,reason,calls,call_limit,created_by,created_at,started_at,finished_at,"
        "(SELECT s.name FROM answer_comparison_sets s WHERE s.tenant_id=r.tenant_id AND s.workspace_id=r.workspace_id AND s.set_id=r.set_id AND s.version=r.set_version),"
        "(SELECT count(*) FROM answer_comparison_results x WHERE x.tenant_id=r.tenant_id AND x.workspace_id=r.workspace_id AND x.run_id=r.run_id),"
        "(SELECT count(DISTINCT (m.case_id,m.round)) FROM answer_comparison_marks m WHERE m.tenant_id=r.tenant_id AND m.workspace_id=r.workspace_id AND m.run_id=r.run_id),"
        "r.state='queued' AND r.updated_at<now()-interval '2 minutes',"
        # 쌍 하나에 걸릴 시간: 두 답을 만든 시간의 가운데 값에, 온톨로지를 부르기 전에 쉬는 1분을 더한다. 멈춰 있던 시간은 들어가지 않는다
        "(SELECT 60+percentile_cont(0.5) WITHIN GROUP (ORDER BY (x.documents_arm->>'seconds')::float+(x.ontology_arm->>'seconds')::float) FROM answer_comparison_results x "
        "WHERE x.tenant_id=r.tenant_id AND x.workspace_id=r.workspace_id AND x.run_id=r.run_id)")
_ROWS = ("SELECT x.case_id,x.round,x.status,x.reasons,x.side_a,x.guessable,x.edition,(x.documents_arm->>'seconds')::float,(x.ontology_arm->>'seconds')::float,m.marks,m.unblinded "
         "FROM answer_comparison_results x LEFT JOIN LATERAL (SELECT marks,unblinded FROM answer_comparison_marks m WHERE m.tenant_id=x.tenant_id AND m.workspace_id=x.workspace_id "
         "AND m.run_id=x.run_id AND m.case_id=x.case_id AND m.round=x.round ORDER BY created_at DESC LIMIT 1) m ON true WHERE x.tenant_id=%s AND x.workspace_id=%s AND x.run_id=%s")


def _when(value: Any) -> str | None:
    return None if value is None else value.isoformat()


def _id(prefix: str, *seed: str) -> str:
    """같은 사람이 같은 요청 키로 다시 보내면 같은 식별값이 나온다."""
    return prefix + sha256("\x00".join(seed).encode()).hexdigest()[:32]


def _json(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False).replace("\\u0000", "")


class AnswerComparisonStore:
    """시스템 관리자가 쓰는 쪽. 관리자인지는 부르는 쪽(라우트)이 먼저 확인한다."""

    def __init__(self, store: Any) -> None:
        self._store = store

    def _open(self, ctx: ComparisonContext) -> Any:
        return self._store._transaction(CloudAccessContext(ctx.tenant_id, ctx.workspace_id, ctx.actor_id, ADMIN))  # noqa: SLF001

    # 사례 세트
    def sets(self, ctx: ComparisonContext) -> list[dict[str, Any]]:
        with self._open(ctx) as db:
            rows = db.execute("SELECT DISTINCT ON (set_id) set_id,version,name,package,jsonb_array_length(cases),created_at FROM answer_comparison_sets "
                              "WHERE tenant_id=%s AND workspace_id=%s AND deleted_at IS NULL ORDER BY set_id,version DESC", (ctx.tenant_id, ctx.workspace_id)).fetchall()
        found = [{"set_id": r[0], "version": r[1], "name": r[2], "package": r[3], "case_count": r[4], "created_at": _when(r[5])} for r in rows]
        return sorted(found, key=lambda row: row["created_at"], reverse=True)

    @staticmethod
    def _latest(db: Any, ctx: ComparisonContext, set_id: str) -> Any:
        row = db.execute("SELECT version,name,package,cases FROM answer_comparison_sets WHERE tenant_id=%s AND workspace_id=%s AND set_id=%s AND deleted_at IS NULL "
                         "ORDER BY version DESC LIMIT 1", (ctx.tenant_id, ctx.workspace_id, set_id)).fetchone()
        if row is None:
            raise AnswerComparisonError("COMPARISON_NOT_FOUND", 404)
        return row

    def read_set(self, ctx: ComparisonContext, set_id: str) -> dict[str, Any]:
        with self._open(ctx) as db:
            version, name, package, cases = self._latest(db, ctx, set_id)
        return {"set_id": set_id, "version": version, "name": name, "package": package, "cases": cases, "case_count": len(cases)}

    def save_set(self, ctx: ComparisonContext, *, name: str, package: Any, cases: Any, key: str = "", set_id: str | None = None, version: int = 0) -> dict[str, Any]:
        """set_id가 없으면 새로 만들고, 있으면 version이 지금 판일 때만 새 판을 더한다."""
        name = name.strip()
        if not 1 <= len(name) <= 80 or "\x00" in name:
            raise AnswerComparisonError("COMPARISON_NAME_INVALID")
        rows, chosen = parse_cases(cases), _package(package)
        target = set_id or _id("acs-", ctx.tenant_id, ctx.workspace_id, ctx.actor_id, "set", key)
        with self._open(ctx) as db:
            if set_id is not None and self._latest(db, ctx, set_id)[0] != version:
                raise AnswerComparisonError("COMPARISON_VERSION_CONFLICT", 409)
            made = db.execute("INSERT INTO answer_comparison_sets(tenant_id,workspace_id,set_id,version,name,package,cases,created_by) VALUES(%s,%s,%s,%s,%s,%s::jsonb,%s::jsonb,%s) "
                              "ON CONFLICT DO NOTHING RETURNING version", (ctx.tenant_id, ctx.workspace_id, target, version + 1, name, _json(chosen), _json(rows), ctx.actor_id)).fetchone()
            if made is None and set_id is not None:
                raise AnswerComparisonError("COMPARISON_VERSION_CONFLICT", 409)
            if made is None:  # 같은 요청 키로 이미 만들었다. 내용이 다르면 바뀐 내용이 저장된 것처럼 답하지 않는다
                first = db.execute("SELECT name,package,cases FROM answer_comparison_sets WHERE tenant_id=%s AND workspace_id=%s AND set_id=%s AND version=1",
                                   (ctx.tenant_id, ctx.workspace_id, target)).fetchone()
                if first is None or (first[0], _target(first[1]), first[2]) != (name, _target(chosen), rows):
                    raise AnswerComparisonError("COMPARISON_REQUEST_REUSED", 409)
        return self.read_set(ctx, target)

    def delete_set(self, ctx: ComparisonContext, set_id: str) -> None:
        with self._open(ctx) as db:
            self._latest(db, ctx, set_id)
            db.execute("UPDATE answer_comparison_sets SET deleted_at=now() WHERE tenant_id=%s AND workspace_id=%s AND set_id=%s", (ctx.tenant_id, ctx.workspace_id, set_id))

    # 실행
    @staticmethod
    def _view(row: Sequence[Any]) -> dict[str, Any]:
        return {"run_id": row[0], "set_id": row[1], "set_version": row[2], "package": row[4], "model": row[5], "rounds": row[6], "state": row[7], "reason": row[8],
                "calls": row[9], "call_limit": row[10], "created_by": row[11], "created_at": _when(row[12]), "started_at": _when(row[13]), "finished_at": _when(row[14]),
                "name": row[15], "total": len(row[3]) * row[6], "done": row[16], "marked": row[17], "waiting_for_worker": bool(row[18]),
                "pair_seconds": None if row[19] is None else round(float(row[19]), 1)}

    def _run(self, db: Any, ctx: ComparisonContext, run_id: str) -> Any:
        row = db.execute(f"SELECT {_RUN} FROM answer_comparison_runs r WHERE tenant_id=%s AND workspace_id=%s AND run_id=%s", (ctx.tenant_id, ctx.workspace_id, run_id)).fetchone()
        if row is None:
            raise AnswerComparisonError("COMPARISON_NOT_FOUND", 404)
        return row

    def _rows(self, db: Any, ctx: ComparisonContext, run_id: str) -> list[dict[str, Any]]:
        return [{"case_id": r[0], "round": r[1], "status": r[2], "reasons": r[3], "side_a": r[4], "guessable": r[5], "edition": r[6],
                 "seconds": {DOCUMENTS: r[7] or 0.0, ONTOLOGY: r[8] or 0.0}, "marks": r[9], "unblinded": r[10]}
                for r in db.execute(_ROWS, (ctx.tenant_id, ctx.workspace_id, run_id)).fetchall()]

    def runs(self, ctx: ComparisonContext) -> list[dict[str, Any]]:
        with self._open(ctx) as db:
            rows = db.execute(f"SELECT {_RUN} FROM answer_comparison_runs r WHERE tenant_id=%s AND workspace_id=%s ORDER BY created_at DESC LIMIT %s",
                              (ctx.tenant_id, ctx.workspace_id, MAX_RUNS)).fetchall()
        return [self._view(row) for row in rows]

    def read_run(self, ctx: ComparisonContext, run_id: str) -> dict[str, Any]:
        with self._open(ctx) as db:
            run = self._run(db, ctx, run_id)
            rows = self._rows(db, ctx, run_id)
        return {**self._view(run), "summary": summarize(run[3], rows, run[6], run[7])}

    def start(self, ctx: ComparisonContext, *, key: str, set_id: str, model: Mapping[str, Any], rounds: int, call_limit: int | None) -> dict[str, Any]:
        if rounds not in (1, 2, 3):
            raise AnswerComparisonError("COMPARISON_LIMIT_INVALID")
        run_id = _id("acr-", ctx.tenant_id, ctx.workspace_id, ctx.actor_id, "run", key)
        with self._open(ctx) as db:
            made = db.execute("SELECT set_id,rounds,model,call_limit FROM answer_comparison_runs WHERE tenant_id=%s AND workspace_id=%s AND run_id=%s", (ctx.tenant_id, ctx.workspace_id, run_id)).fetchone()
            if made is not None and ((made[0], made[1], _wanted(made[2])) != (set_id, rounds, _wanted(model)) or call_limit not in (None, made[3])):
                raise AnswerComparisonError("COMPARISON_REQUEST_REUSED", 409)
            if made is None:
                version, _name, package, cases = self._latest(db, ctx, set_id)
                limit = _limit(call_limit, len(cases) * rounds)
                if db.execute("SELECT count(*) FROM answer_comparison_runs WHERE tenant_id=%s AND workspace_id=%s", (ctx.tenant_id, ctx.workspace_id)).fetchone()[0] >= MAX_RUNS:
                    raise AnswerComparisonError("COMPARISON_TOO_MANY_RUNS", 409)
                plain = [{field: case[field] for field in ("id", "group", "question")} for case in cases]  # 정답은 작업자에게 가지 않는다
                if db.execute("INSERT INTO answer_comparison_runs(tenant_id,workspace_id,run_id,set_id,set_version,cases,package,model,rounds,call_limit,created_by) "
                              "VALUES(%s,%s,%s,%s,%s,%s::jsonb,%s::jsonb,%s::jsonb,%s,%s,%s) ON CONFLICT DO NOTHING RETURNING run_id",
                              (ctx.tenant_id, ctx.workspace_id, run_id, set_id, version, _json(plain), _json(package), _json(dict(model)), rounds, limit, ctx.actor_id)).fetchone() is None:
                    raise AnswerComparisonError("COMPARISON_BUSY", 409)
            return self._view(self._run(db, ctx, run_id))

    def stop(self, ctx: ComparisonContext, run_id: str) -> dict[str, Any]:
        """아직 아무도 잡지 않았거나 잡은 작업자가 죽었으면 바로 멈춘다. 도는 중이면 작업자가 확인하고 멈춘다."""
        with self._open(ctx) as db:
            self._run(db, ctx, run_id)
            db.execute("UPDATE answer_comparison_runs SET state=CASE WHEN state='queued' OR lease_until<now() THEN 'stopped' ELSE 'stopping' END,"
                       "finished_at=CASE WHEN state='queued' OR lease_until<now() THEN now() ELSE finished_at END,reason=NULL,updated_at=now() "
                       "WHERE tenant_id=%s AND workspace_id=%s AND run_id=%s AND state IN ('queued','running','stopping')", (ctx.tenant_id, ctx.workspace_id, run_id))
            return self._view(self._run(db, ctx, run_id))

    def resume(self, ctx: ComparisonContext, run_id: str, *, call_limit: int | None = None, retry: bool = False) -> dict[str, Any]:
        """남은 쌍을 이어 돌린다. retry면 다시 돌리면 달라질 수 있는 쌍의 결과를 먼저 지운다."""
        try:
            with self._open(ctx) as db:
                run = self._run(db, ctx, run_id)
                if run[7] not in ENDED:
                    raise AnswerComparisonError("COMPARISON_STATE_INVALID", 409)
                done = run[16]
                rows = self._rows(db, ctx, run_id)  # 멈춘 동안에는 요약에도 결과가 나온다. 다시 가려지기 전에 적어 둔다
                self._saw(db, ctx, run_id, {row["case_id"] for row in rows if row.get("marks")} & revealed(rows, run[6], run[7]))
                if retry:
                    dropped = db.execute("DELETE FROM answer_comparison_results WHERE tenant_id=%s AND workspace_id=%s AND run_id=%s AND reasons ?| %s",
                                         (ctx.tenant_id, ctx.workspace_id, run_id, list(RETRYABLE))).rowcount
                    if not dropped:
                        raise AnswerComparisonError("COMPARISON_NOTHING_TO_RETRY", 409)
                    done -= dropped
                left = len(run[3]) * run[6] - done
                if not left:
                    raise AnswerComparisonError("COMPARISON_STATE_INVALID", 409)
                # 상한은 지금까지 쓴 수를 포함한 전체 수다.
                limit = _limit(call_limit, left, used=run[9]) if call_limit is not None or run[9] >= run[10] else run[10]
                db.execute("UPDATE answer_comparison_runs SET state='queued',reason=NULL,call_limit=%s,stalls=0,worker_id=NULL,lease_token=NULL,lease_until=NULL,finished_at=NULL,updated_at=now() "
                           "WHERE tenant_id=%s AND workspace_id=%s AND run_id=%s", (limit, ctx.tenant_id, ctx.workspace_id, run_id))
                return self._view(self._run(db, ctx, run_id))
        except CloudDatabaseError as error:
            if error.code == "DATABASE_CONSTRAINT_VIOLATION":  # 부분 유일 색인: 다른 비교가 돌고 있다
                raise AnswerComparisonError("COMPARISON_BUSY", 409) from None
            raise

    def delete_run(self, ctx: ComparisonContext, run_id: str) -> None:
        with self._open(ctx) as db:
            self._run(db, ctx, run_id)
            if not db.execute("DELETE FROM answer_comparison_runs WHERE tenant_id=%s AND workspace_id=%s AND run_id=%s AND state IN ('stopped','failed','done')",
                              (ctx.tenant_id, ctx.workspace_id, run_id)).rowcount:
                raise AnswerComparisonError("COMPARISON_STATE_INVALID", 409)

    # 판정
    @staticmethod
    def _saw(db: Any, ctx: ComparisonContext, run_id: str, cases: Iterable[str]) -> None:
        """갈래를 내보낸 사례를 적어 둔다. 이어 돌리거나 다시 돌린 뒤의 판정을 「가린 채 판정함」으로 세지 않기 위해서다."""
        if fresh := sorted(set(cases)):
            db.execute("UPDATE answer_comparison_runs SET opened=(SELECT jsonb_agg(DISTINCT v) FROM jsonb_array_elements(opened||%s::jsonb) AS e(v)) "
                       "WHERE tenant_id=%s AND workspace_id=%s AND run_id=%s AND NOT opened @> %s::jsonb", (_json(fresh), ctx.tenant_id, ctx.workspace_id, run_id, _json(fresh)))

    def _shown(self, db: Any, ctx: ComparisonContext, run: Any) -> set[str]:
        return revealed(self._rows(db, ctx, run[0]), run[6], run[7])

    def pair(self, ctx: ComparisonContext, run_id: str, case_id: str, number: int) -> dict[str, Any]:
        with self._open(ctx) as db:
            return self._seen_pair(db, ctx, self._run(db, ctx, run_id), case_id, number)

    def _seen_pair(self, db: Any, ctx: ComparisonContext, run: Any, case_id: str, number: int) -> dict[str, Any]:
        shown = case_id in self._shown(db, ctx, run)
        found = self._pair(db, ctx, run, case_id, number, shown)
        if shown:
            self._saw(db, ctx, run[0], [case_id])
        return found

    def _pair(self, db: Any, ctx: ComparisonContext, run: Any, case_id: str, number: int, shown: bool) -> dict[str, Any]:
        found = db.execute("SELECT status,reasons,side_a,guessable,first_arm,documents_arm,ontology_arm FROM answer_comparison_results "
                           "WHERE tenant_id=%s AND workspace_id=%s AND run_id=%s AND case_id=%s AND round=%s", (ctx.tenant_id, ctx.workspace_id, run[0], case_id, number)).fetchone()
        answers = db.execute("SELECT cases FROM answer_comparison_sets WHERE tenant_id=%s AND workspace_id=%s AND set_id=%s AND version=%s",
                             (ctx.tenant_id, ctx.workspace_id, run[1], run[2])).fetchone()
        case = next((row for row in (answers[0] if answers else []) if row["id"] == case_id), None)
        if found is None or case is None:
            raise AnswerComparisonError("COMPARISON_NOT_FOUND", 404)
        status, reasons, side_a, guess, first, documents, ontology = found
        last = db.execute("SELECT marks,note,unblinded,marked_by,created_at FROM answer_comparison_marks WHERE tenant_id=%s AND workspace_id=%s AND run_id=%s AND case_id=%s AND round=%s "
                          "ORDER BY created_at DESC LIMIT 1", (ctx.tenant_id, ctx.workspace_id, run[0], case_id, number)).fetchone()
        arms = {DOCUMENTS: documents, ONTOLOGY: ontology}
        out = {"case_id": case_id, "round": number, "group": case["group"], "question": case["question"], "answer": case["answer"], "condition": case["condition"], "sources": case["sources"],
               "status": status, "reasons": [REASON_LABEL.get(reason, reason) for reason in reasons], "revealed": shown and status == COMPARABLE,
               "marks": last[0] if last else None, "note": last[1] if last else "", "marked_by": last[3] if last else None, "marked_at": _when(last[4]) if last else None}
        if status != COMPARABLE:  # 같은 사례의 다른 회차를 아직 판정하지 않았으면 이유만 보인다. 답을 보이면 그 회차의 갈래가 짐작된다
            return {**out, **({"arms": arms, "first_arm": first} if shown else {})}
        out["sides"] = {side: {"answer": neutral_answer(arms[arm]["answer"]),
                               "cited": [{"title": neutral_title(item["title"]), "page": item["page"], "text": neutral_text(item["text"]), "cut": item["cut"]} for item in arms[arm]["cited"]]}
                        for side, arm in sides_of(side_a).items()}
        if shown:
            out |= {"arms": arms, "first_arm": first, "side_arms": sides_of(side_a), "guessable": guess, "unblinded": bool(last and last[2]),
                    "result": pair_status({"status": status, "marks": last[0] if last else None, "side_a": side_a})}
        return out

    def mark(self, ctx: ComparisonContext, run_id: str, case_id: str, number: int, marks: Any, note: str) -> dict[str, Any]:
        checked = check_marks(marks)
        note = note.strip().replace("\x00", "")
        if len(note) > 2000:
            raise AnswerComparisonError("COMPARISON_MARKS_INVALID")
        with self._open(ctx) as db:
            run = self._run(db, ctx, run_id)
            db.execute("SELECT 1 FROM answer_comparison_runs WHERE tenant_id=%s AND workspace_id=%s AND run_id=%s FOR UPDATE", (ctx.tenant_id, ctx.workspace_id, run_id))  # 판정과 공개의 차례를 지킨다
            seen = case_id in self._shown(db, ctx, run) or bool(db.execute("SELECT opened ? %s FROM answer_comparison_runs WHERE tenant_id=%s AND workspace_id=%s AND run_id=%s",
                                                                       (case_id, ctx.tenant_id, ctx.workspace_id, run_id)).fetchone()[0])
            row = db.execute("SELECT status FROM answer_comparison_results WHERE tenant_id=%s AND workspace_id=%s AND run_id=%s AND case_id=%s AND round=%s",
                             (ctx.tenant_id, ctx.workspace_id, run_id, case_id, number)).fetchone()
            if row is None:
                raise AnswerComparisonError("COMPARISON_NOT_FOUND", 404)
            if row[0] != COMPARABLE:
                raise AnswerComparisonError("COMPARISON_STATE_INVALID", 409)
            last = db.execute("SELECT marks,note FROM answer_comparison_marks WHERE tenant_id=%s AND workspace_id=%s AND run_id=%s AND case_id=%s AND round=%s ORDER BY created_at DESC LIMIT 1",
                              (ctx.tenant_id, ctx.workspace_id, run_id, case_id, number)).fetchone()
            if last is not None and (last[0], last[1]) == (checked, note):  # 저장된 줄 모르고 다시 누른 것이다
                return self._seen_pair(db, ctx, run, case_id, number)
            db.execute("INSERT INTO answer_comparison_marks(tenant_id,workspace_id,mark_id,run_id,case_id,round,marks,note,unblinded,marked_by) VALUES(%s,%s,%s,%s,%s,%s,%s::jsonb,%s,%s,%s)",
                       (ctx.tenant_id, ctx.workspace_id, "acm-" + secrets.token_hex(16), run_id, case_id, number, _json(checked), note, seen, ctx.actor_id))
            return self._seen_pair(db, ctx, run, case_id, number)

    # 앞 실행과 견주기, 내려받기
    def changes(self, ctx: ComparisonContext, run_id: str, before_id: str) -> dict[str, Any]:
        """같은 세트의 앞 실행과 사례별로 견준다. 질문이나 정답이 바뀐 사례는 견주지 않는다."""
        with self._open(ctx) as db:
            runs = [self._run(db, ctx, key) for key in (before_id, run_id)]
            if runs[0][1] != runs[1][1] or before_id == run_id:
                raise AnswerComparisonError("COMPARISON_NOT_COMPARABLE_SETS", 409)
            sides = []
            for run in runs:
                cases = db.execute("SELECT cases FROM answer_comparison_sets WHERE tenant_id=%s AND workspace_id=%s AND set_id=%s AND version=%s",
                                   (ctx.tenant_id, ctx.workspace_id, run[1], run[2])).fetchone()[0]
                table = summarize(run[3], self._rows(db, ctx, run[0]), run[6], run[7])["cases"]
                sides.append(({case["id"]: case for case in cases}, {row["case_id"]: row["status"] for row in table}))
        (old_cases, old), (new_cases, new) = sides
        rows = [{"case_id": key, "group": case["group"], "question": case["question"], "before": old.get(key), "after": new.get(key),
                 "changed_case": key in old_cases and {**old_cases[key], "group": ""} != {**case, "group": ""}} for key, case in new_cases.items() if key in old_cases]
        packages = [_target(run[4]) for run in runs]
        return {"rows": rows, "same_model": _settings(runs[0][5]) == _settings(runs[1][5]), "same_package": packages[0] == packages[1],
                "added": [key for key in new_cases if key not in old_cases], "removed": [key for key in old_cases if key not in new_cases]}

    def export(self, ctx: ComparisonContext, run_id: str) -> dict[str, Any]:
        """내려받을 한 파일. 아직 갈래를 보이지 않은 쌍은 화면과 똑같이 가린 채 담고, 정답표(정답·조건·근거)는 넣지 않는다."""
        with self._open(ctx) as db:
            run = self._run(db, ctx, run_id)
            rows = self._rows(db, ctx, run_id)
            shown = revealed(rows, run[6], run[7])
            pairs = [self._pair(db, ctx, run, row["case_id"], row["round"], row["case_id"] in shown) for row in sorted(rows, key=lambda row: (row["case_id"], row["round"]))]
            body = summarize(run[3], rows, run[6], run[7])
            self._saw(db, ctx, run_id, shown)  # 도는 작업자를 기다리게 하지 않게 맨 끝에 한 번만 적는다
        for pair in pairs:  # 근거는 제목·쪽만 담는다
            for field in ("answer", "condition", "sources"):
                del pair[field]
            for holder in (*pair.get("sides", {}).values(), *pair.get("arms", {}).values()):
                holder["cited"] = [{"title": item["title"], "page": item["page"]} for item in holder["cited"]]
        return {**self._view(run), "summary": body, "pairs": pairs}


def _settings(model: Mapping[str, Any]) -> dict[str, Any]:
    """이름표를 뺀 모델 설정. 연결 이름이 바뀌어도 같은 모델이다."""
    return {name: value for name, value in model.items() if name != "label"}


def _wanted(model: Mapping[str, Any]) -> dict[str, Any]:
    """사람이 고른 것. 기본 모델로 시작했으면 그사이 기본이 바뀌었어도 같은 요청이다."""
    return {"mode": "default"} if model.get("mode") == "default" else _settings(model)


def _target(package: Mapping[str, Any]) -> tuple[Any, Any]:
    """이름을 뺀 업무 패키지. 지식 서버에서 이름이 바뀌어도 같은 패키지다."""
    return package["project_id"], package["work_package_id"]


def _limit(given: int | None, pairs: int, used: int = 0) -> int:
    limit = min(MAX_CALLS, used + pairs * CALLS_PER_PAIR) if given is None else given
    if not used < limit <= MAX_CALLS:
        raise AnswerComparisonError("COMPARISON_LIMIT_INVALID")
    return limit


# -- 작업자 쪽 -----------------------------------------------------------------

@dataclass(frozen=True, slots=True)
class ComparisonJob:
    tenant_id: str
    workspace_id: str
    run_id: str
    token: str
    cases: tuple[Mapping[str, str], ...]
    package: Mapping[str, str]
    model: Mapping[str, Any]
    rounds: int
    actor_id: str


class AnswerComparisonQueue:
    """실행을 잡고, lease를 늘리고, 결과를 적는다. 토큰이 맞지 않으면 아무것도 바꾸지 못한다(남아 있던 옛 프로세스를 걸러낸다)."""

    _MINE = "tenant_id=%s AND workspace_id=%s AND run_id=%s AND lease_token=%s"

    def __init__(self, store: Any, worker_id: str) -> None:
        self._store, self._worker_id = store, worker_id

    def _open(self) -> Any:
        return self._store._transaction(CloudAccessContext("system", "system", self._worker_id, WORKER))  # noqa: SLF001

    @staticmethod
    def _key(job: ComparisonJob) -> tuple[str, str, str, str]:
        return job.tenant_id, job.workspace_id, job.run_id, job.token

    def release_own(self) -> None:
        """같은 작업자가 다시 시작했다. 앞 프로세스가 쥔 lease를 바로 끝낸다(혼자임을 확인한 때만 부른다)."""
        with self._open() as db:
            db.execute("UPDATE answer_comparison_runs SET lease_until=now()-interval '1 second' WHERE worker_id=%s AND state IN ('running','stopping')", (self._worker_id,))

    def claim(self) -> ComparisonJob | None:
        token = secrets.token_hex(16)
        with self._open() as db:
            db.execute("UPDATE answer_comparison_runs SET state='stopped',finished_at=now(),updated_at=now() WHERE state='stopping' AND lease_until<now()")
            db.execute("UPDATE answer_comparison_runs SET state='failed',reason='NO_PROGRESS',finished_at=now(),updated_at=now() WHERE state='running' AND lease_until<now() AND stalls>=%s", (MAX_STALLS,))
            row = db.execute(
                "UPDATE answer_comparison_runs r SET stalls=CASE WHEN r.state='running' THEN r.stalls+1 ELSE 0 END,state='running',worker_id=%s,lease_token=%s,"
                "lease_until=now()+make_interval(secs=>%s),started_at=coalesce(r.started_at,now()),updated_at=now() FROM (SELECT tenant_id,workspace_id,run_id FROM answer_comparison_runs "
                "WHERE state='queued' OR (state='running' AND lease_until<now()) ORDER BY created_at LIMIT 1 FOR UPDATE SKIP LOCKED) p "
                "WHERE r.tenant_id=p.tenant_id AND r.workspace_id=p.workspace_id AND r.run_id=p.run_id RETURNING r.tenant_id,r.workspace_id,r.run_id,r.cases,r.package,r.model,r.rounds,r.created_by",
                (self._worker_id, token, float(LEASE_SECONDS))).fetchone()
        return None if row is None else ComparisonJob(row[0], row[1], row[2], token, tuple(row[3]), row[4], row[5], row[6], row[7])

    def beat(self, job: ComparisonJob) -> str | None:
        """lease를 늘리고 지금 상태를 돌려준다. 잃었으면 None."""
        with self._open() as db:
            row = db.execute(f"UPDATE answer_comparison_runs SET lease_until=now()+make_interval(secs=>%s),updated_at=now() WHERE {self._MINE} AND state IN ('running','stopping') RETURNING state",
                             (float(LEASE_SECONDS), *self._key(job))).fetchone()
        return None if row is None else str(row[0])

    def charge(self, job: ComparisonJob) -> str | None:
        """모델을 부르기 직전에 한 번을 먼저 센다. 부를 수 없으면 이유(LOST·STOPPED·CALL_LIMIT)."""
        with self._open() as db:
            if db.execute(f"UPDATE answer_comparison_runs SET calls=calls+1 WHERE {self._MINE} AND state='running' AND calls<call_limit RETURNING calls", self._key(job)).fetchone():
                return None
            row = db.execute(f"SELECT state FROM answer_comparison_runs WHERE {self._MINE}", self._key(job)).fetchone()
        return "LOST" if row is None or row[0] not in ("running", "stopping") else "STOPPED" if row[0] == "stopping" else "CALL_LIMIT"

    def finished(self, job: ComparisonJob) -> set[tuple[str, int]]:
        with self._open() as db:
            rows = db.execute("SELECT case_id,round FROM answer_comparison_results WHERE tenant_id=%s AND workspace_id=%s AND run_id=%s", self._key(job)[:3]).fetchall()
        return {(str(row[0]), int(row[1])) for row in rows}

    def save(self, job: ComparisonJob, number: int, result: Compared, first: str, edition: Edition | None) -> bool:
        """한 쌍을 적는다. 토큰을 잃었으면 적지 않고 False."""
        documents, ontology = result.runs[DOCUMENTS], result.runs[ONTOLOGY]
        with self._open() as db:
            if db.execute(f"UPDATE answer_comparison_runs SET stalls=0,updated_at=now() WHERE {self._MINE} AND state IN ('running','stopping') RETURNING 1", self._key(job)).fetchone() is None:
                return False
            db.execute("INSERT INTO answer_comparison_results(tenant_id,workspace_id,run_id,case_id,round,status,reasons,documents_arm,ontology_arm,first_arm,side_a,guessable,edition) "
                       "VALUES(%s,%s,%s,%s,%s,%s,%s::jsonb,%s::jsonb,%s::jsonb,%s,%s,%s,%s) ON CONFLICT DO NOTHING",
                       (*self._key(job)[:3], result.case.case_id, number, result.status, _json(list(explained(result))), _json(arm_record(documents)), _json(arm_record(ontology)),
                        first, secrets.choice((DOCUMENTS, ONTOLOGY)), guessable(documents) or guessable(ontology), edition_digest(edition)))
        return True

    def finish(self, job: ComparisonJob, state: str, reason: str | None = None) -> None:
        """끝낸다. 그사이 멈춤을 눌렀으면 멈춤이 이긴다(할 일이 남지 않았으면 끝난 것이다)."""
        with self._open() as db:
            db.execute(f"UPDATE answer_comparison_runs SET state=CASE WHEN state='stopping' AND %s<>'done' THEN 'stopped' ELSE %s END,reason=CASE WHEN state='stopping' THEN NULL ELSE %s END,"
                       f"finished_at=now(),updated_at=now() WHERE {self._MINE} AND state IN ('running','stopping')", (state, state, reason, *self._key(job)))
