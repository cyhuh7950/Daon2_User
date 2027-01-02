"""「답변 비교」 실행(WO-N18). 스튜디오 작업자 안의 스레드 하나가 한 쌍씩 처리하고 쌍마다 저장한다.

시작한 관리자의 권한으로 돈다. 모델과 지식 연결을 부르기 직전마다 멈춤·lease·호출 상한·마감을 본다. 결과에는 정답이 없고, 로그에는 질문도 답도 남기지 않는다."""

from __future__ import annotations

import logging
import os
import threading
import time
from collections.abc import Callable
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace
from typing import Any, Iterator

import psycopg

from .answer_comparison import DOCUMENTS, ONTOLOGY, Case, compare_one
from .answer_comparison_run import DEADLINE, Halted, OpenGate, Runner
from .answer_comparison_store import TRANSIENT, AnswerComparisonQueue, ComparisonJob, explained
from .cloud_storage import CloudDatabaseError
from .identity import IdentityError

_LOGGER = logging.getLogger(__name__)
NOTEBOOK = "answer-comparison"  # DB에 없는 노트북. 형식만 맞으면 된다
ARM_SECONDS, BEAT_SECONDS, POLL_SECONDS, MAX_STREAK = 900.0, 30.0, 5.0, 5
LOST, STOPPED, SHUTDOWN = "LOST", "STOPPED", "SHUTDOWN"


def enabled() -> bool:
    return all(os.environ.get(name, "false") == "true" for name in ("DAON_ANSWER_COMPARISON_ENABLED", "DAON_KNOWLEDGE_CONNECTORS_ENABLED"))


class JobGate(OpenGate):
    """한 실행의 문. 막히면 Halted를 던진다."""

    def __init__(self, queue: AnswerComparisonQueue, job: ComparisonJob, shutdown: threading.Event, clock: Callable[[], float] = time.monotonic) -> None:
        self._queue, self._job, self._shutdown, self._clock = queue, job, shutdown, clock
        self.halt: str | None = None  # 심장 박동 스레드가 적는다
        self._until = float("inf")

    def begin(self) -> None:
        self.check()
        self._until = self._clock() + ARM_SECONDS

    def check(self) -> None:
        if self._shutdown.is_set():
            raise Halted(SHUTDOWN)
        if self.halt is not None:
            raise Halted(self.halt)

    def knowledge(self) -> None:
        self.check()
        if self._clock() >= self._until:
            raise Halted(DEADLINE)

    def model(self) -> None:
        self.knowledge()
        code = self._queue.charge(self._job)  # 부르기 전에 먼저 센다
        if code is not None:
            raise Halted(code)

    def sleep(self, seconds: float) -> None:
        end = self._clock() + seconds
        while (left := end - self._clock()) > 0:
            self.check()
            self._shutdown.wait(min(left, 2.0))

    def heard(self, state: str | None) -> None:
        self.halt = LOST if state is None else STOPPED if state == "stopping" else self.halt


class AnswerComparisonWorker:
    def __init__(self, queue: AnswerComparisonQueue, runner: Callable[[ComparisonJob, JobGate], Any], allowed: Callable[[ComparisonJob], bool],
                 shutdown: threading.Event, *, beat_seconds: float = BEAT_SECONDS) -> None:
        self._queue, self._runner, self._allowed, self._shutdown, self._beat_seconds = queue, runner, allowed, shutdown, beat_seconds

    def run_forever(self) -> None:
        while not self._shutdown.is_set():
            worked = False
            try:
                worked = self.run_once()
            except Exception as error:  # noqa: BLE001 - DB가 잠시 닿지 않아도 스레드는 산다
                _LOGGER.warning("ANSWER_COMPARISON_WORKER_ERROR code=%s", getattr(error, "code", type(error).__name__))
            if not worked:
                self._shutdown.wait(POLL_SECONDS)

    def run_once(self) -> bool:
        job = self._queue.claim()
        if job is None:
            return False
        gate = JobGate(self._queue, job, self._shutdown)
        try:
            with self._heartbeat(job, gate):
                reason = self._process(job, gate)
        except Halted as halted:
            if halted.code in (LOST, SHUTDOWN):  # 저장할 자격이 없거나, 다시 켜지면 이어서 돈다
                return True
            self._queue.finish(job, "stopped" if halted.code == STOPPED else "failed", None if halted.code == STOPPED else halted.code)
        except CloudDatabaseError:  # lease가 끝나면 다시 잡는다. 나아가지 못하면 NO_PROGRESS로 끝난다
            _LOGGER.warning("ANSWER_COMPARISON_DATABASE_ERROR")
            self._shutdown.wait(POLL_SECONDS)
        except Exception as error:  # noqa: BLE001
            _LOGGER.warning("ANSWER_COMPARISON_RUN_ERROR type=%s", type(error).__name__)
            self._queue.finish(job, "failed", "RUN_ERROR")
        else:
            self._queue.finish(job, "done" if reason is None else "failed", reason)
        return True

    @contextmanager
    def _heartbeat(self, job: ComparisonJob, gate: JobGate) -> Iterator[None]:
        over = threading.Event()

        def beat() -> None:
            while not over.wait(self._beat_seconds):
                try:
                    gate.heard(self._queue.beat(job))
                except Exception:  # noqa: BLE001 - lease는 5분이라 한두 번 놓쳐도 된다
                    _LOGGER.warning("ANSWER_COMPARISON_HEARTBEAT_FAILED")

        thread = threading.Thread(target=beat, name="answer-comparison-heartbeat", daemon=True)
        thread.start()
        try:
            yield
        finally:
            over.set()

    def _process(self, job: ComparisonJob, gate: JobGate) -> str | None:
        """끝까지 돌았으면 None, 더 할 수 없으면 이유."""
        finished = self._queue.finished(job)
        if len(finished) >= job.rounds * len(job.cases):  # 마지막 쌍을 적고 끝내기 전에 끊겼다
            return None
        if not self._allowed(job):
            return "ADMIN_LOST"
        runner = self._runner(job, gate)
        blocked = runner.blocked()
        if blocked is not None:
            return blocked
        chosen = (job.model["connection_id"], job.model["model_id"])
        streak, last = 0, None
        for number in range(1, job.rounds + 1):
            for at, row in enumerate(job.cases):
                if (row["id"], number) in finished:
                    continue
                gate.check()
                if not self._allowed(job):
                    return "ADMIN_LOST"
                if (model := runner.model_in_use()) != chosen:
                    return "MODEL_UNAVAILABLE" if model is None else "MODEL_CHANGED"
                first = DOCUMENTS if (at + number) % 2 == 0 else ONTOLOGY
                result, seen = compare_one(Case(row["id"], row["group"], row["question"]), runner.ask, runner.edition, first, last)
                last = seen[-1]
                if not self._queue.save(job, number, result, first, last):
                    raise Halted(LOST)
                streak = streak + 1 if TRANSIENT & set(explained(result)) else 0
                if streak >= MAX_STREAK:
                    return "REPEATED_FAILURE"
        return None


def _admin_check(dsn: str) -> Callable[[ComparisonJob], bool]:
    """시작한 사람이 아직 시스템 관리자이고, 계정이 살아 있고, 그 작업공간을 쓸 수 있는가."""
    from .authorization import Action, AuthorizationError, AuthorizationService
    from .identity import IdentityPrincipal
    from .identity_postgres import PostgresIdentityRepository
    from .postgres_adapters import PostgresAuthorizationRepository

    admins = {"admin", *filter(None, map(str.strip, os.environ.get("DAON_SYSTEM_ADMIN_USER_IDS", "").split(",")))}  # RuntimeSettings와 같은 규칙
    users = PostgresIdentityRepository(dsn)
    # 같은 사람을 쌍마다 다시 확인하는 것이라 감사 기록은 시작할 때 한 번만 남긴다(라우트).
    service = AuthorizationService(repository=PostgresAuthorizationRepository(dsn), audit_store=SimpleNamespace(append=lambda _draft: None), clock=lambda: datetime.now(timezone.utc))

    def allowed(job: ComparisonJob) -> bool:
        if job.actor_id not in admins:
            return False
        try:
            with users.transaction() as connection:
                row = connection.execute("SELECT state FROM users WHERE user_id=?", (job.actor_id,)).fetchone()
            if row is None or str(row["state"]) != "active":
                return False
            service.authorize_action(principal=IdentityPrincipal(job.actor_id, NOTEBOOK, NOTEBOOK, job.tenant_id), workspace_id=job.workspace_id, action=Action.VIEW,
                                     trace_id=NOTEBOOK, policy_version=_policy_version())
        except AuthorizationError as error:
            if error.status >= 500:
                raise CloudDatabaseError("DATABASE_UNAVAILABLE", retryable=True) from None
            return False
        except (psycopg.Error, IdentityError):  # 확인하지 못한 것은 관리자가 아닌 것이 아니다
            raise CloudDatabaseError("DATABASE_UNAVAILABLE", retryable=True) from None
        return True

    return allowed


def _policy_version() -> str:
    return os.environ.get("DAON_POLICY_VERSION", "runtime-policy-v1")


def start(store: Any, *, worker_id: str, database_dsn: str, shutdown: threading.Event, exclusive: bool) -> threading.Thread | None:
    """기능이 켜져 있으면 스레드를 시작한다. 스튜디오 작업을 막지 않도록 무엇이 잘못돼도 예외를 내지 않는다."""
    if not enabled():
        return None
    try:
        settings = SimpleNamespace(provider_credential_key_file=Path(os.environ["DAON_PROVIDER_CREDENTIAL_KEY_FILE"]), cloud_database_dsn=database_dsn, policy_version=_policy_version())
    except Exception as error:  # noqa: BLE001
        _LOGGER.warning("ANSWER_COMPARISON_NOT_STARTED code=%s", getattr(error, "code", type(error).__name__))
        return None

    def runner(job: ComparisonJob, gate: JobGate) -> Runner:
        model = None if job.model["mode"] == "default" else {name: job.model.get(name) for name in ("connection_id", "model_id", "reasoning_level")}
        return Runner(job.workspace_id, NOTEBOOK, job.actor_id, job.tenant_id, store=store, package=job.package, model=model, gate=gate, settings=settings)

    def serve() -> None:
        """DB가 늦게 떠도 기다렸다 시작한다."""
        queue = AnswerComparisonQueue(store, worker_id)
        while not shutdown.is_set():
            try:
                worker = AnswerComparisonWorker(queue, runner, _admin_check(database_dsn), shutdown)
                if exclusive:
                    queue.release_own()
            except Exception as error:  # noqa: BLE001
                _LOGGER.warning("ANSWER_COMPARISON_START_DELAYED code=%s", getattr(error, "code", type(error).__name__))
                shutdown.wait(POLL_SECONDS)
            else:
                return worker.run_forever()

    thread = threading.Thread(target=serve, name="answer-comparison", daemon=True)
    thread.start()
    return thread
