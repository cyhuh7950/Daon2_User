"""작성 작업의 모델 호출 기록(WO-N17): 목적(스키마 이름)마다 횟수·실패·토큰·시간·다시 부른 까닭.

작업 하나는 `ctx.context` 객체 하나를 끝까지 쓰므로 그것으로 작업을 가린다. 본문 글자는 남기지 않는다."""

from __future__ import annotations

import threading
import time
from collections.abc import Mapping
from contextlib import nullcontext
from typing import Any

PARALLEL = 4  # 작업 하나가 한꺼번에 부르는 수. 뜻 확인과 전제 확인이 겹쳐도 장표 확인(`slide_check`)이 쓰던 수를 넘지 않는다
_COUNTS = ("calls", "failed", "prompt_tokens", "completion_tokens", "seconds")


class CallLog:
    """생성기를 감싸 호출을 센다. 다른 속성은 감싼 생성기의 것을 그대로 쓴다."""

    def __init__(self, llm: Any) -> None:
        self._inner = llm
        self._lock = threading.Lock()
        self._jobs: dict[int, dict[str, dict[str, Any]]] = {}
        self._slots: dict[int, threading.Semaphore] = {}

    def __getattr__(self, name: str) -> Any:
        return getattr(self._inner, name)

    def start(self, context: Any) -> None:
        with self._lock:
            self._jobs[id(context)] = {}
            self._slots[id(context)] = threading.Semaphore(PARALLEL)

    def peek(self, context: Any) -> dict[str, dict[str, Any]]:
        with self._lock:
            return {name: {**row, "reasons": dict(row["reasons"])} for name, row in self._jobs.get(id(context), {}).items()}

    def take(self, context: Any) -> dict[str, dict[str, Any]]:
        with self._lock:
            self._slots.pop(id(context), None)
            return self._jobs.pop(id(context), {})

    def generate(self, context: Any, prompt: Any, **more: Any) -> Any:
        with self._lock:
            slot = self._slots.get(id(context))
        with slot or nullcontext():
            return self._counted(context, prompt, **more)

    def _counted(self, context: Any, prompt: Any, **more: Any) -> Any:
        began, usage, failure = time.monotonic(), {}, ""
        try:
            made = self._inner.generate(context, prompt, **more)
            usage = getattr(made, "usage", None) or {}
            return made
        except Exception as error:
            failure = str(getattr(error, "code", type(error).__name__))
            raise
        finally:
            with self._lock:
                if (job := self._jobs.get(id(context))) is not None:
                    row = job.setdefault(str(getattr(prompt, "schema_name", "")), _empty())
                    row["calls"] += 1
                    row["failed"] += bool(failure)
                    row["seconds"] += time.monotonic() - began
                    for key in ("prompt_tokens", "completion_tokens"):
                        row[key] += int(usage.get(key) or 0)
                    if failure:
                        row["reasons"][failure] = row["reasons"].get(failure, 0) + 1

    def note(self, context: Any, name: str, reasons: Mapping[str, int]) -> None:
        with self._lock:
            if (job := self._jobs.get(id(context))) is not None:
                kept = job.setdefault(name, _empty())["reasons"]
                for reason, count in reasons.items():
                    kept[reason] = kept.get(reason, 0) + count


def _empty() -> dict[str, Any]:
    return {**dict.fromkeys(_COUNTS, 0), "reasons": {}}


def note(llm: Any, context: Any, name: str, reasons: Mapping[str, int]) -> None:
    """다시 부르는 까닭을 남긴다. 기록하지 않는 생성기(시험·장표)면 아무 일도 하지 않는다."""
    if reasons and isinstance(llm, CallLog):
        llm.note(context, name, reasons)


def merged(before: Mapping[str, Any] | None, now: Mapping[str, Mapping[str, Any]]) -> dict[str, Any]:
    """이어 쓰기로 나뉜 작업들의 기록을 더한다."""
    out = {str(name): {**_empty(), **row, "reasons": dict(row.get("reasons") or {})} for name, row in (before or {}).items()}
    for name, row in now.items():
        kept = out.setdefault(name, _empty())
        for key in _COUNTS:
            kept[key] = round(kept[key] + row[key], 2)
        for reason, count in row["reasons"].items():
            kept["reasons"][reason] = kept["reasons"].get(reason, 0) + count
    return out


def total(rows: Mapping[str, Mapping[str, Any]]) -> dict[str, Any]:
    return {key: round(sum(row[key] for row in rows.values()), 1) for key in _COUNTS}
