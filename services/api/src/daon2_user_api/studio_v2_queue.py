"""Studio v2 작업 큐(studio_v2_jobs). 하트비트·sweeper·취소·동시 한도 포함. WO-F1 T1-07."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Callable, Mapping

from psycopg.types.json import Jsonb

from .cloud_storage import CloudAccessContext

WORKER_CAPABILITY = "studio_v2.worker"
CHAT_EDIT_MODE = "chat_edit"  # 대화 수정 작업. 큐만 쓰고 자료 상태는 바꾸지 않는다(WO-K5 §5.4)
_WORKER_SCOPE = CloudAccessContext("system", "system", "studio-v2-worker", WORKER_CAPABILITY)


class StudioV2QueueError(RuntimeError):
    def __init__(self, code: str, *, retryable: bool = False) -> None:
        super().__init__(code)
        self.code = code
        self.retryable = retryable


@dataclass(frozen=True, slots=True)
class StudioV2Job:
    tenant_id: str
    workspace_id: str
    job_id: str
    output_id: str
    actor_id: str
    attempt: int
    max_attempts: int
    version: int
    request_json: Mapping[str, object]


_RUNNING = "r.state IN ('leased','generating') AND r.lease_until>=now()"


class PostgresStudioV2Queue:
    def __init__(self, cloud_store, *, user_concurrency: int = 2, global_concurrency: int = 4) -> None:  # type: ignore[no-untyped-def]
        if user_concurrency < 1 or global_concurrency < 1:
            raise ValueError("STUDIO_V2_CONCURRENCY_INVALID")
        self._cloud_store = cloud_store
        self._user_limit = user_concurrency
        self._global_limit = global_concurrency

    @staticmethod
    def _holds_output(job: StudioV2Job) -> bool:
        return job.request_json.get("mode") != CHAT_EDIT_MODE

    @staticmethod
    def _scope(job: StudioV2Job) -> CloudAccessContext:
        return CloudAccessContext(job.tenant_id, job.workspace_id, job.actor_id, "studio.v2.write")

    def claim(self, worker_id: str, *, lease_seconds: int = 900) -> StudioV2Job | None:
        with self._cloud_store._transaction(_WORKER_SCOPE) as connection:
            row = connection.execute(
                "WITH cand AS (SELECT j.tenant_id,j.workspace_id,j.job_id FROM studio_v2_jobs j "
                "WHERE ((j.state='queued' AND j.next_attempt_at<=now()) "
                "OR (j.state IN ('leased','generating') AND j.lease_until<now() AND j.attempt<j.max_attempts)) "
                "AND j.cancel_requested=false "
                f"AND (SELECT count(*) FROM studio_v2_jobs r WHERE {_RUNNING} "
                "AND r.tenant_id=j.tenant_id AND r.owner_actor_id=j.owner_actor_id)<%s "
                f"AND (SELECT count(*) FROM studio_v2_jobs r WHERE {_RUNNING})<%s "
                "ORDER BY j.next_attempt_at,j.created_at FOR UPDATE OF j SKIP LOCKED LIMIT 1) "
                "UPDATE studio_v2_jobs j SET state='leased',attempt=j.attempt+1,lease_owner=%s,"
                "lease_until=now()+make_interval(secs=>%s),version=j.version+1,updated_at=now() FROM cand "
                "WHERE j.tenant_id=cand.tenant_id AND j.workspace_id=cand.workspace_id AND j.job_id=cand.job_id "
                "RETURNING j.tenant_id,j.workspace_id,j.job_id,j.output_id,j.owner_actor_id,j.attempt,j.max_attempts,j.version,j.request_json",
                (self._user_limit, self._global_limit, worker_id, float(lease_seconds))).fetchone()
        if row is None:
            return None
        return StudioV2Job(*[str(v) for v in row[:5]], int(row[5]), int(row[6]), int(row[7]), dict(row[8]))  # type: ignore[arg-type]

    def release_own_leases(self, worker_id: str) -> int:
        """작업자 시작 때 부른다(F8-04 T08). 같은 ID의 이전 프로세스가 강제 종료되며 남긴 점유를 지금 끝내
        다음 claim이 바로 다시 잡게 한다. 시도 횟수·상태는 그대로 두므로 횟수를 다 쓴 작업은 sweep이 종전대로 dead-letter로 끝낸다.
        같은 ID로 살아 있는 다른 프로세스가 없을 때만 불러야 한다(작업자의 advisory lock 확인)."""
        with self._cloud_store._transaction(_WORKER_SCOPE) as connection:
            rows = connection.execute(
                "UPDATE studio_v2_jobs SET lease_until=now(),updated_at=now() "
                "WHERE lease_owner=%s AND state IN ('leased','generating') AND lease_until>now() RETURNING job_id",
                (worker_id,)).fetchall()
        return len(rows)

    def start(self, job: StudioV2Job, worker_id: str) -> StudioV2Job:
        with self._cloud_store._transaction(self._scope(job)) as connection:
            row = connection.execute(
                "UPDATE studio_v2_jobs SET state='generating',version=version+1,updated_at=now() WHERE tenant_id=%s AND workspace_id=%s "
                "AND job_id=%s AND version=%s AND lease_owner=%s AND state='leased' RETURNING version",
                (job.tenant_id, job.workspace_id, job.job_id, job.version, worker_id)).fetchone()
            if row is None:
                raise StudioV2QueueError("STUDIO_JOB_LEASE_LOST")
            if self._holds_output(job):
                connection.execute(
                    "UPDATE studio_v2_outputs SET status='generating',error_code=NULL,updated_at=now() "
                    "WHERE tenant_id=%s AND workspace_id=%s AND output_id=%s", (job.tenant_id, job.workspace_id, job.output_id))
        return StudioV2Job(job.tenant_id, job.workspace_id, job.job_id, job.output_id, job.actor_id, job.attempt,
                           job.max_attempts, int(row[0]), job.request_json)

    def heartbeat(self, job: StudioV2Job, worker_id: str, *, extend_seconds: int = 900, progress_pct: int | None = None,
                  note: str | None = None) -> bool:
        """lease 연장·진행률 갱신. 반환값은 취소 요청 여부. lease를 잃으면 오류."""
        with self._cloud_store._transaction(self._scope(job)) as connection:
            row = connection.execute(
                "UPDATE studio_v2_jobs SET lease_until=now()+make_interval(secs=>%s),progress_pct=COALESCE(%s,progress_pct),"
                "progress_note=COALESCE(%s,progress_note),updated_at=now() WHERE tenant_id=%s AND workspace_id=%s AND job_id=%s "
                "AND lease_owner=%s AND state IN ('leased','generating') RETURNING cancel_requested",
                (float(extend_seconds), progress_pct, None if note is None else note[:200],
                 job.tenant_id, job.workspace_id, job.job_id, worker_id)).fetchone()
        if row is None:
            raise StudioV2QueueError("STUDIO_JOB_LEASE_LOST")
        return bool(row[0])

    def retry(self, job: StudioV2Job, worker_id: str, *, error_code: str, delay_seconds: float | None = None) -> bool:
        """재시도 예약. 시도 횟수를 다 썼으면 False(호출부가 finish(failed))."""
        if job.attempt >= job.max_attempts:
            return False
        delay = delay_seconds if delay_seconds is not None else 5.0 * (2 ** max(job.attempt - 1, 0))
        with self._cloud_store._transaction(self._scope(job)) as connection:
            row = connection.execute(
                "UPDATE studio_v2_jobs SET state='queued',lease_owner=NULL,lease_until=NULL,safe_error_code=%s,"
                "next_attempt_at=now()+make_interval(secs=>%s),version=version+1,updated_at=now() WHERE tenant_id=%s AND workspace_id=%s "
                "AND job_id=%s AND lease_owner=%s AND state IN ('leased','generating') RETURNING job_id",
                (error_code, float(delay), job.tenant_id, job.workspace_id, job.job_id, worker_id)).fetchone()
            if row is None:
                raise StudioV2QueueError("STUDIO_JOB_LEASE_LOST")
            if self._holds_output(job):
                connection.execute(
                    "UPDATE studio_v2_outputs SET status='queued',updated_at=now() WHERE tenant_id=%s AND workspace_id=%s AND output_id=%s",
                    (job.tenant_id, job.workspace_id, job.output_id))
        return True

    def finish(self, job: StudioV2Job, worker_id: str, *, state: str, error_code: str | None = None,
               after: Callable[[object], None] | None = None) -> None:
        """작업을 끝내고 출력 상태를 맞춘다. after(connection)는 같은 거래에서 부른다(목차 세션 멈춤, WO-N12 최종 검토 I1)."""
        if state not in {"completed", "failed", "cancelled"}:
            raise ValueError("STUDIO_V2_JOB_STATE_INVALID")
        with self._cloud_store._transaction(self._scope(job)) as connection:
            row = connection.execute(
                "UPDATE studio_v2_jobs SET state=%s,lease_owner=NULL,lease_until=NULL,safe_error_code=%s,"
                "progress_pct=CASE WHEN %s='completed' THEN 100 ELSE progress_pct END,completed_at=now(),version=version+1,updated_at=now() "
                "WHERE tenant_id=%s AND workspace_id=%s AND job_id=%s AND lease_owner=%s AND state IN ('leased','generating') RETURNING job_id",
                (state, error_code, state, job.tenant_id, job.workspace_id, job.job_id, worker_id)).fetchone()
            if row is None:
                raise StudioV2QueueError("STUDIO_JOB_LEASE_LOST")
            if self._holds_output(job):
                self._sync_output(connection, job.tenant_id, job.workspace_id, job.output_id, state, error_code)
                if after is not None:
                    after(connection)

    def chain(self, job: StudioV2Job, worker_id: str, *, settings: Mapping[str, object],
              on_cancel: Callable[[object], None] | None = None) -> bool:
        """작업 이어 걸기(WO-N12 작업 9). 한 거래에서 출력·작업 행을 잠그고, 취소 요청이 있으면 다음 작업 없이 취소로 끝낸다(False).
        아니면 지금 작업을 완료로 두고 같은 요청에 settings만 바꾼 다음 작업을 넣으며, 출력은 queued로 둔다(True).
        취소로 끝낼 때 on_cancel(connection)을 같은 거래에서 부른다(목차 세션 멈춤)."""
        from .studio_v2_postgres import opaque  # studio_v2_postgres → edit_turns → queue 순환을 피한다

        with self._cloud_store._transaction(self._scope(job)) as connection:
            connection.execute(
                "SELECT status FROM studio_v2_outputs WHERE tenant_id=%s AND workspace_id=%s AND output_id=%s FOR UPDATE",
                (job.tenant_id, job.workspace_id, job.output_id)).fetchone()
            row = connection.execute(
                "SELECT cancel_requested FROM studio_v2_jobs WHERE tenant_id=%s AND workspace_id=%s AND job_id=%s "
                "AND lease_owner=%s AND state IN ('leased','generating') FOR UPDATE",
                (job.tenant_id, job.workspace_id, job.job_id, worker_id)).fetchone()
            if row is None:
                raise StudioV2QueueError("STUDIO_JOB_LEASE_LOST")
            if bool(row[0]):
                connection.execute(
                    "UPDATE studio_v2_jobs SET state='cancelled',lease_owner=NULL,lease_until=NULL,completed_at=now(),version=version+1,"
                    "updated_at=now() WHERE tenant_id=%s AND workspace_id=%s AND job_id=%s",
                    (job.tenant_id, job.workspace_id, job.job_id))
                self._sync_output(connection, job.tenant_id, job.workspace_id, job.output_id, "cancelled", None)
                if on_cancel is not None:
                    on_cancel(connection)
                return False
            connection.execute(
                "UPDATE studio_v2_jobs SET state='completed',lease_owner=NULL,lease_until=NULL,safe_error_code=NULL,progress_pct=100,"
                "completed_at=now(),version=version+1,updated_at=now() WHERE tenant_id=%s AND workspace_id=%s AND job_id=%s",
                (job.tenant_id, job.workspace_id, job.job_id))
            connection.execute(
                "INSERT INTO studio_v2_jobs(tenant_id,workspace_id,job_id,output_id,owner_actor_id,state,request_json) "
                "VALUES (%s,%s,%s,%s,%s,'queued',%s)",
                (job.tenant_id, job.workspace_id, opaque("svj", job.job_id, "chain"), job.output_id, job.actor_id,
                 Jsonb({**dict(job.request_json), "settings": dict(settings)})))
            connection.execute(
                "UPDATE studio_v2_outputs SET status='queued',error_code=NULL,updated_at=now() "
                "WHERE tenant_id=%s AND workspace_id=%s AND output_id=%s", (job.tenant_id, job.workspace_id, job.output_id))
        return True

    @staticmethod
    def _sync_output(connection, tenant_id: str, workspace_id: str, output_id: str, state: str, error_code: str | None) -> None:
        status = {"completed": "completed", "failed": "failed", "cancelled": "cancelled"}[state]
        connection.execute(
            "UPDATE studio_v2_outputs SET status=CASE WHEN %s='cancelled' AND current_revision>0 THEN 'completed' ELSE %s END,"
            "error_code=%s,updated_at=now() WHERE tenant_id=%s AND workspace_id=%s AND output_id=%s",
            (status, status, error_code, tenant_id, workspace_id, output_id))

    def sweep(self, on_output: Callable[[object, str, str, str, str, str], None] | None = None) -> int:
        """lease가 끝났는데 더 시도할 수 없는 작업을 종결하고(기존 큐의 영구 고착 결함 방지) 출력 상태를 맞춘다.
        on_output(connection, tenant, workspace, actor, output_id, state)는 출력 상태를 맞춘 같은 거래에서 부른다
        (작업자가 목차 세션을 멈춘다, WO-N12 최종 검토 I1). 대화 수정 작업은 부르지 않는다."""
        with self._cloud_store._transaction(_WORKER_SCOPE) as connection:
            rows = connection.execute(
                "UPDATE studio_v2_jobs SET state=CASE WHEN cancel_requested THEN 'cancelled' ELSE 'failed' END,"
                "lease_owner=NULL,lease_until=NULL,safe_error_code=CASE WHEN cancel_requested THEN NULL ELSE 'STUDIO_DEAD_LETTER' END,"
                "completed_at=now(),version=version+1,updated_at=now() "
                "WHERE state IN ('leased','generating') AND lease_until<now() AND (attempt>=max_attempts OR cancel_requested) "
                "RETURNING tenant_id,workspace_id,output_id,owner_actor_id,state,safe_error_code,request_json->>'mode',job_id").fetchall()
        for tenant, workspace, output, actor, state, code, mode, job_id in rows:
            scope = CloudAccessContext(str(tenant), str(workspace), str(actor), "studio.v2.write")
            with self._cloud_store._transaction(scope) as connection:
                if mode == CHAT_EDIT_MODE:
                    connection.execute(
                        "UPDATE studio_v2_edit_turns SET state='failed',error_code=%s,updated_at=now() WHERE tenant_id=%s AND workspace_id=%s "
                        "AND job_id=%s AND state IN ('queued','working')", (code or "STUDIO_JOB_CANCELLED", str(tenant), str(workspace), str(job_id)))
                else:
                    self._sync_output(connection, str(tenant), str(workspace), str(output), str(state), code)
                    if on_output is not None:
                        on_output(connection, str(tenant), str(workspace), str(actor), str(output), str(state))
        return len(rows)

    def close(self) -> None:  # 풀은 cloud_store가 소유한다.
        return None
