"""질문 하나가 검색·첫 답변·재작성에서 쓴 시간과 처음 난 오류. 질문·답·오류 글은 담지 않는다."""
from __future__ import annotations

from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from contextvars import ContextVar
from decimal import Decimal
import logging
import re
from threading import BoundedSemaphore
from typing import TypeVar

from .operations_telemetry import ReportedCost, reported_cost_from_usage

SEARCH, FIRST_ANSWER, REWRITE = "search", "first_answer", "rewrite"
_CODE = re.compile(r"[A-Z][A-Z0-9_]{2,79}")
T = TypeVar("T")


def error_code(error: BaseException) -> str:
    """정해진 오류 코드만 남긴다. 다른 글이면 오류 종류 이름만 남긴다."""
    for value in (getattr(error, "code", None), str(error)):
        if isinstance(value, str) and _CODE.fullmatch(value):
            return value
    return type(error).__name__


class BackgroundRecorder:
    """기록을 뒤에서 차례로 저장한다. 저장소가 느리거나 멈춰도 이미 만든 답은 바로 나간다."""

    def __init__(self, store: Callable[..., object], limit: int = 100) -> None:
        self._store = store
        self._room = BoundedSemaphore(limit)  # 저장소가 멈췄을 때 끝없이 쌓지 않는다
        self._worker = ThreadPoolExecutor(max_workers=1, thread_name_prefix="answer-timing")

    def __call__(self, *record: object) -> None:
        if not self._room.acquire(blocking=False):
            logging.getLogger(__name__).warning("answer_timing_dropped")
            return
        try:
            self._worker.submit(self._save, record)
        except BaseException:
            self._room.release()
            raise

    def _save(self, record: tuple[object, ...]) -> None:
        try:
            self._store(*record)
        except Exception as error:  # noqa: BLE001 — 진단 기록이라 실패해도 질문에는 영향을 주지 않는다
            logging.getLogger(__name__).warning("answer_timing_failed error=%s", type(error).__name__)
        finally:
            self._room.release()

    def close(self) -> None:
        self._worker.shutdown(wait=True)


_RUNNING: ContextVar[tuple["AnswerTiming", str] | None] = ContextVar("answer_stage", default=None)
_ASKED, _WROTE = ("prompt_tokens", "input_tokens", "prompt_eval_count"), ("completion_tokens", "output_tokens", "eval_count")


def _count(usage: dict[str, object], names: tuple[str, ...]) -> int | None:
    return next((value for name in names if type(value := usage.get(name)) is int and value >= 0), None)


class MeteredTransport:
    """모델에 보내는 요청을 세어, 지금 재고 있는 단계에 남긴다. 답을 버리거나 호출이 실패해도 센다. 요청과 응답은 바꾸지 않는다."""

    def __init__(self, transport: object) -> None:
        self._metered = transport

    def _send(self, name: str, options: dict[str, object]) -> object:
        running, response = _RUNNING.get(), None
        started = running[0]._clock() if running else 0.0
        try:
            response = getattr(self._metered, name)(**options)
            return response
        finally:
            if running:
                running[0]._note_call(running[1], running[0]._clock() - started, response)

    def post_json(self, **options: object) -> object:
        return self._send("post_json", options)

    def post_json_no_auth(self, **options: object) -> object:
        return self._send("post_json_no_auth", options)

    def post_json_headers(self, **options: object) -> object:
        return self._send("post_json_headers", options)

    def __getattr__(self, name: str) -> object:
        return getattr(self._metered, name)


class AnswerTiming:
    def __init__(self, clock: Callable[[], float], approval_search: float | None = None, earlier: "AnswerTiming | None" = None) -> None:
        self._clock = clock
        self.started = clock()
        self.stages: dict[str, dict[str, object]] = {}
        self.first_error: dict[str, object] | None = None
        self.approval_search = approval_search
        self.context: object = None  # 답까지 가지 않은 질문을 나중에 남길 때 쓴다
        self._calls: list[tuple[str, float, dict[str, object] | None]] = [] if earlier is None else earlier._calls  # (단계, 초, 사용량). 응답이 없으면 None. 같은 질문의 승인 확인이 겹쳐도 빠지지 않게 함께 쓴다

    def run(self, stage: str, work: Callable[[], T]) -> T:
        """단계 하나를 재면서 실행한다. 한 단계를 여러 번 실행하면 시간을 더한다."""
        entry = self.stages.setdefault(stage, {"seconds": 0.0, "calls": 0, "error": None})
        entry["calls"] = int(entry["calls"]) + 1  # type: ignore[call-overload]
        started = self._clock()
        running = _RUNNING.set((self, stage))
        try:
            return work()
        except Exception as error:
            self.note_error(stage, error)
            raise
        finally:
            _RUNNING.reset(running)
            entry["seconds"] = float(entry["seconds"]) + self._clock() - started  # type: ignore[arg-type]

    def note_error(self, stage: str, error: BaseException) -> None:
        code = error_code(error)
        entry = self.stages.setdefault(stage, {"seconds": 0.0, "calls": 0, "error": None})
        entry["error"] = entry["error"] or code
        if self.first_error is None:
            self.first_error = {"stage": stage, "code": code, "timed_out": bool(getattr(error, "timed_out", False))}

    def _note_call(self, stage: str, seconds: float, response: object) -> None:
        usage = None
        if isinstance(response, dict):
            found = response.get("usage")
            usage = {**{name: response[name] for name in (_ASKED[2], _WROTE[2]) if name in response}, **(found if isinstance(found, dict) else {})}
        self._calls.append((stage, seconds, usage))

    def _model_calls(self) -> dict[str, dict[str, object]]:
        """단계마다 호출 수·실패 수·시간·입력과 출력 토큰. 공급자가 토큰을 알려 주지 않은 호출은 0으로 세지 않고 따로 센다."""
        shown: dict[str, dict[str, object]] = {}
        for stage in dict.fromkeys(stage for stage, _seconds, _usage in self._calls):
            usages = [usage for at, _seconds, usage in self._calls if at == stage]
            counts = [(_count(usage or {}, _ASKED), _count(usage or {}, _WROTE)) for usage in usages]
            known = [(asked, wrote) for asked, wrote in counts if asked is not None and wrote is not None]
            shown[stage] = {"calls": len(usages), "failed": sum(usage is None for usage in usages), "unmeasured": len(usages) - len(known),
                            "seconds": round(sum(seconds for at, seconds, _usage in self._calls if at == stage), 1),
                            "input_count": sum(asked for asked, _wrote in known) if known else None,
                            "output_count": sum(wrote for _asked, wrote in known) if known else None}
        return shown

    def answer_usage(self) -> tuple[dict[str, int], ReportedCost | None] | None:
        """첫 답변과 재작성에서 받은 토큰과 공급자가 알려 준 비용의 합. 잰 호출이 없으면 None. 한 호출이라도 비용을 모르면 비용은 모름이다."""
        usages = [usage for stage, _seconds, usage in self._calls if stage in (FIRST_ANSWER, REWRITE)]
        if not usages:
            return None
        total: dict[str, int] = {}
        for usage in usages:
            named = {name: value for name, value in (usage or {}).items() if name not in (_ASKED[2], _WROTE[2])}
            for names in (_ASKED, _WROTE):  # 공급자마다 다른 이름을 운영 집계가 읽는 이름으로도 남긴다
                named[names[0]] = _count(usage or {}, names)
            for name, value in named.items():
                if type(value) is int and name != "cost":  # 비용은 아래에서 따로 더한다
                    total[name] = total.get(name, 0) + value
        costs = [reported_cost_from_usage(usage) for usage in usages]
        if any(cost is None for cost in costs) or len({cost.currency for cost in costs if cost}) != 1:
            return total, None
        amount = sum((cost.amount for cost in costs if cost), Decimal(0))
        return total, reported_cost_from_usage({**total, "cost": format(amount, "f"), "currency": costs[0].currency})  # type: ignore[union-attr]

    def seconds(self, stage: str) -> float | None:
        entry = self.stages.get(stage)
        return None if entry is None else round(float(entry["seconds"]), 1)  # type: ignore[arg-type]

    def record(self, run_id: str, result: str) -> dict[str, object]:
        def shown(stage: str) -> dict[str, object] | None:
            entry = self.stages.get(stage)
            if entry is None:
                return None
            calls = {} if stage == SEARCH else {"calls": entry["calls"]}  # 검색은 여러 조회의 합이라 횟수가 뜻이 없다
            return {"seconds": self.seconds(stage), **calls, "error": entry["error"]}

        return {"run_id": run_id, "result": result, "total_seconds": round(self._clock() - self.started, 1), "first_error": self.first_error,
                **{stage: shown(stage) for stage in (SEARCH, FIRST_ANSWER, REWRITE)},
                **({"model_calls": self._model_calls()} if self._calls else {}),
                **({} if self.approval_search is None else {"approval_search_seconds": self.approval_search})}
