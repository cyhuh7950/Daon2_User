"""질문 하나가 검색·첫 답변·재작성에서 쓴 시간과 처음 난 오류. 질문·답·오류 글은 담지 않는다."""
from __future__ import annotations

from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
import logging
import re
from threading import BoundedSemaphore
from typing import TypeVar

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


class AnswerTiming:
    def __init__(self, clock: Callable[[], float], approval_search: float | None = None) -> None:
        self._clock = clock
        self.started = clock()
        self.stages: dict[str, dict[str, object]] = {}
        self.first_error: dict[str, object] | None = None
        self.approval_search = approval_search

    def run(self, stage: str, work: Callable[[], T]) -> T:
        """단계 하나를 재면서 실행한다. 한 단계를 여러 번 실행하면 시간을 더한다."""
        entry = self.stages.setdefault(stage, {"seconds": 0.0, "calls": 0, "error": None})
        entry["calls"] = int(entry["calls"]) + 1  # type: ignore[call-overload]
        started = self._clock()
        try:
            return work()
        except Exception as error:
            self.note_error(stage, error)
            raise
        finally:
            entry["seconds"] = float(entry["seconds"]) + self._clock() - started  # type: ignore[arg-type]

    def note_error(self, stage: str, error: BaseException) -> None:
        code = error_code(error)
        entry = self.stages.setdefault(stage, {"seconds": 0.0, "calls": 0, "error": None})
        entry["error"] = entry["error"] or code
        if self.first_error is None:
            self.first_error = {"stage": stage, "code": code, "timed_out": bool(getattr(error, "timed_out", False))}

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
                **({} if self.approval_search is None else {"approval_search_seconds": self.approval_search})}
