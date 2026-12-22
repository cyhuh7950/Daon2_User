"""WO-N12 작업 9: 작업 이어 걸기(chain) — 작업자·큐 거래·취소 전파."""
from __future__ import annotations

import unittest
from contextlib import contextmanager
from types import SimpleNamespace

from daon2_user_api.studio_v2_generation import GenerationResult, GeneratorRegistry, StudioCancelled
from daon2_user_api.studio_v2_postgres import opaque
from daon2_user_api.studio_v2_queue import PostgresStudioV2Queue, StudioV2Job, StudioV2QueueError
from daon2_user_api.studio_v2_worker import StudioV2Worker
from daon2_user_api.studio_workspace import StudioError

REQUEST = {"mode": "authoring", "type_id": "authored_document", "format_id": None, "settings": {"step": "generate"},
           "source_version_ids": [], "notebook_id": "notebook-1", "trace_id": "trace-1", "policy_version": "policy-1"}
JOB = StudioV2Job("tenant-1", "workspace-1", "svj-1", "sv2-1", "actor-1", 1, 3, 1, REQUEST)


TX = object()  # 큐 거래의 연결(가짜)


class ChainQueue:
    """test_studio_research.py의 FakeQueue 방식 + chain."""

    def __init__(self, chain_result=True, retry_result=True):
        self.finished, self.chained, self.retried = [], [], []
        self.chain_result, self.retry_result = chain_result, retry_result

    def start(self, job, worker):
        return job

    def heartbeat(self, job, worker, *, extend_seconds=900, progress_pct=None, note=None):
        return False

    def finish(self, job, worker, *, state, error_code=None, after=None):
        self.finished.append((state, error_code))
        if after is not None:  # 실제 큐처럼 같은 거래(연결)에서 부른다
            after(TX)

    def retry(self, job, worker, *, error_code):
        self.retried.append(error_code)
        return self.retry_result

    def chain(self, job, worker, *, settings, on_cancel=None):
        self.chained.append(dict(settings))
        if not self.chain_result and on_cancel is not None:
            on_cancel(TX)
        return self.chain_result


class Repo:
    def __init__(self):
        self.revisions, self.titles, self.paused, self.reasons = [], [], [], []

    def pause_authoring(self, connection, context, output_id, reason):
        self.paused.append(output_id)
        self.reasons.append((connection, reason))
        return True

    def require_scope(self, *a):
        return None

    def get_customization(self, context):
        return {"instruction": ""}

    def add_revision(self, context, output_id, kind, content, **kw):
        self.revisions.append((kind, content))

    def apply_generated_title(self, context, output_id, title):
        self.titles.append(title)
        return True


class _Cloud:
    @contextmanager
    def _transaction(self, scope):
        yield None


class Cancelling:
    type_id = "authored_document"

    def generate(self, ctx):
        raise StudioCancelled()


class Chaining:
    type_id = "authored_document"

    def __init__(self, next_step="generate"):
        self.next_step = next_step

    def generate(self, ctx):
        return GenerationResult(content={"state": "generating", "title": "긴 제안서", "language": "ko", "warnings": []},
                                generated_with={"prompt_version": "authoring-unit-v1"}, next_step=self.next_step)


def worker(queue, repo, generator, *, mode="authoring"):
    registry = GeneratorRegistry()
    registry.register(generator)
    job = StudioV2Job(
        JOB.tenant_id, JOB.workspace_id, JOB.job_id, JOB.output_id, JOB.actor_id, JOB.attempt, JOB.max_attempts, JOB.version,
        {**REQUEST, "mode": mode})
    StudioV2Worker(queue, repo, registry, _Cloud(), worker_id="w")._process(job)  # noqa: SLF001


class FakeConnection:
    def __init__(self, log, cancel_requested, job_found=True):
        self.log, self.cancel_requested, self.job_found = log, cancel_requested, job_found

    def execute(self, statement, params=()):
        self.log.append((statement, params))
        if "SELECT cancel_requested FROM studio_v2_jobs" in statement:
            row = (self.cancel_requested,) if self.job_found else None
        else:
            row = ("generating",)
        return SimpleNamespace(fetchone=lambda: row, fetchall=lambda: [])


class FakeCloud:
    def __init__(self, cancel_requested=False, job_found=True):
        self.log, self.transactions = [], 0
        self.cancel_requested, self.job_found = cancel_requested, job_found

    @contextmanager
    def _transaction(self, scope):
        self.transactions += 1
        yield FakeConnection(self.log, self.cancel_requested, self.job_found)


def statements(cloud):
    return [statement for statement, _ in cloud.log]


class WorkerChainTests(unittest.TestCase):
    def test_worker_chain_enqueues_next_job_and_keeps_output_queued(self):
        queue, repo = ChainQueue(), Repo()
        worker(queue, repo, Chaining())
        self.assertEqual(queue.chained, [{"step": "generate"}])
        self.assertEqual(queue.finished, [])  # finish 대신 chain(출력은 queued로 남는다)
        self.assertEqual(repo.titles, [])  # 이어 걸 때 제목 갱신 건너뜀

    def test_chain_does_not_add_revision_over_checkpoint(self):
        """이어 걸 때는 마지막 체크포인트가 곧 내용이다. 같은 내용을 다시 쌓아 그 사이 저장된 pause_requested를 덮지 않는다."""
        queue, repo = ChainQueue(), Repo()
        worker(queue, repo, Chaining())
        self.assertEqual(repo.revisions, [])
        self.assertEqual(queue.chained, [{"step": "generate"}])

    def test_cancel_pauses_outline_session(self):
        queue, repo = ChainQueue(), Repo()
        worker(queue, repo, Cancelling())  # 작성 도중 취소
        self.assertEqual(queue.finished, [("cancelled", None)])
        self.assertEqual(repo.paused, [JOB.output_id])
        queue, repo = ChainQueue(chain_result=False), Repo()
        worker(queue, repo, Chaining())  # 이어 걸기 직전 취소
        self.assertEqual(repo.paused, [JOB.output_id])
        queue, repo = ChainQueue(), Repo()
        worker(queue, repo, Chaining(next_step=None), mode="create")
        self.assertEqual(repo.paused, [])

    def test_no_next_step_finishes_as_before(self):
        queue, repo = ChainQueue(), Repo()
        worker(queue, repo, Chaining(next_step=None), mode="create")
        self.assertEqual(queue.chained, [])
        self.assertEqual(queue.finished, [("completed", None)])

    def test_cancel_between_chained_jobs_stops_chain(self):
        queue, repo = ChainQueue(chain_result=False), Repo()
        worker(queue, repo, Chaining())
        self.assertEqual(queue.chained, [{"step": "generate"}])
        self.assertEqual(queue.finished, [])  # chain이 이미 취소로 끝냈다
        self.assertEqual(repo.paused, [JOB.output_id])  # 세션은 paused(cancelled)로 — 이어 쓰기 가능
        cloud = FakeCloud(cancel_requested=True)
        self.assertFalse(PostgresStudioV2Queue(cloud).chain(JOB, "w", settings={"step": "generate"}))
        sql = statements(cloud)
        self.assertEqual(cloud.transactions, 1)
        self.assertFalse(any("INSERT INTO studio_v2_jobs" in s for s in sql))  # 다음 작업 없음
        self.assertTrue(any("UPDATE studio_v2_jobs SET state='cancelled'" in s for s in sql))
        self.assertTrue(any("UPDATE studio_v2_outputs SET status=CASE WHEN %s='cancelled'" in s for s in sql))  # 출력 취소 동기화
        self.assertFalse(any("status='queued'" in s for s in sql))

    def test_queue_chain_sql(self):
        cloud = FakeCloud()
        settings = {"step": "generate", "language": "ko"}
        self.assertTrue(PostgresStudioV2Queue(cloud).chain(JOB, "w", settings=settings))
        sql = statements(cloud)
        self.assertEqual(cloud.transactions, 1)  # 한 거래
        self.assertIn("FOR UPDATE", sql[0])
        self.assertIn("studio_v2_outputs", sql[0])
        self.assertIn("SELECT cancel_requested FROM studio_v2_jobs", sql[1])
        self.assertIn("FOR UPDATE", sql[1])
        completed = [p for s, p in cloud.log if s.startswith("UPDATE studio_v2_jobs SET state='completed'")]
        self.assertEqual(len(completed), 1)
        insert = [p for s, p in cloud.log if "INSERT INTO studio_v2_jobs" in s]
        self.assertEqual(len(insert), 1)
        params = insert[0]
        self.assertIn(opaque("svj", JOB.job_id, "chain"), params)
        request = next(p for p in params if hasattr(p, "obj"))
        self.assertEqual(request.obj, {**REQUEST, "settings": settings})
        self.assertTrue(any("UPDATE studio_v2_outputs SET status='queued'" in s for s in sql))

    def test_chain_without_lease_is_lease_lost(self):
        cloud = FakeCloud(job_found=False)
        with self.assertRaises(StudioV2QueueError) as caught:
            PostgresStudioV2Queue(cloud).chain(JOB, "w", settings={"step": "generate"})
        self.assertEqual(caught.exception.code, "STUDIO_JOB_LEASE_LOST")
        self.assertFalse(any("INSERT INTO studio_v2_jobs" in s for s in statements(cloud)))


class Failing:
    type_id = "authored_document"

    def __init__(self, code):
        self.code = code

    def generate(self, ctx):
        raise StudioError(self.code, 503)


class SweepConnection:
    def __init__(self, log, rows):
        self.log, self.rows = log, rows

    def execute(self, statement, params=()):
        self.log.append((statement, params, self))
        rows = self.rows if statement.startswith("UPDATE studio_v2_jobs SET state=CASE") else []
        return SimpleNamespace(fetchone=lambda: None, fetchall=lambda: rows)


class SweepCloud:
    def __init__(self, rows):
        self.log, self.rows, self.connections = [], rows, []

    @contextmanager
    def _transaction(self, scope):
        connection = SweepConnection(self.log, self.rows)
        self.connections.append(connection)
        yield connection


class FinalFailureTests(unittest.TestCase):
    """최종 검토 I1: 작업이 끝내 실패하거나 sweep이 정리하면 목차 세션을 같은 거래에서 paused로 둔다."""

    def quota(self, retry_after=None, *, attempt=1, retry_result=True):
        """한도 초과로 실패하는 작업을 한 번 처리하고 (예약한 대기 시간, 끝낸 상태)를 돌려준다."""
        delays = []

        class Queue(ChainQueue):
            def retry(self, job, worker, *, error_code, delay_seconds=None):
                delays.append((error_code, delay_seconds))
                return self.retry_result
        error = StudioError("STUDIO_QUOTA_EXCEEDED", 429)
        error.retry_after = retry_after

        class Limited:
            type_id = "authored_document"

            def generate(self, ctx):
                raise error
        queue, registry = Queue(retry_result=retry_result), GeneratorRegistry()
        registry.register(Limited())
        job = StudioV2Job("tenant-1", "workspace-1", "svj-1", "sv2-1", "actor-1", attempt, 3, 1, REQUEST)
        StudioV2Worker(queue, Repo(), registry, _Cloud(), worker_id="w")._process(job)  # noqa: SLF001
        return delays, queue.finished

    def test_quota_waits_longer_before_retry(self):
        """F1-15: 한도 초과는 5초 뒤 바로 다시 부르지 않고 20초·40초, 또는 Provider가 알려 준 시간만큼 기다린다."""
        self.assertEqual(self.quota(), ([("STUDIO_QUOTA_EXCEEDED", 20.0)], []))
        self.assertEqual(self.quota(attempt=2), ([("STUDIO_QUOTA_EXCEEDED", 40.0)], []))
        self.assertEqual(self.quota(60.0), ([("STUDIO_QUOTA_EXCEEDED", 60.0)], []))
        self.assertEqual(self.quota(0.0), ([("STUDIO_QUOTA_EXCEEDED", 20.0)], []))

    def test_quota_failure_keeps_its_own_code(self):
        failed = [("failed", "STUDIO_QUOTA_EXCEEDED")]
        self.assertEqual(self.quota(attempt=3, retry_result=False)[1], failed)
        self.assertEqual(self.quota(3600.0), ([], failed))  # 오래 기다려야 하면 다시 부르지 않고 바로 알린다

    def test_policy_block_is_not_retried(self):
        """F1-14: 정책 차단은 다시 해도 같으므로 재시도 없이 그 코드로 끝낸다."""
        queue = ChainQueue()
        worker(queue, Repo(), Failing("STUDIO_EGRESS_BLOCKED"))
        self.assertEqual((queue.retried, queue.finished), ([], [("failed", "STUDIO_EGRESS_BLOCKED")]))

    def test_final_failure_pauses_outline_session_in_finish_transaction(self):
        queue, repo = ChainQueue(retry_result=False), Repo()
        worker(queue, repo, Failing("PROVIDER_UNAVAILABLE"))  # 재시도를 다 썼다
        self.assertEqual(queue.finished, [("failed", "STUDIO_DEAD_LETTER")])
        self.assertEqual(repo.reasons, [(TX, "unit_failed")])
        queue, repo = ChainQueue(), Repo()
        worker(queue, repo, Failing("STUDIO_VALIDATION_FAILED"))  # 다시 시도하지 않는 오류
        self.assertEqual(queue.finished, [("failed", "STUDIO_VALIDATION_FAILED")])
        self.assertEqual(repo.reasons, [(TX, "unit_failed")])

    def test_retry_does_not_pause(self):
        queue, repo = ChainQueue(retry_result=True), Repo()
        worker(queue, repo, Failing("PROVIDER_UNAVAILABLE"))
        self.assertEqual((queue.retried, queue.finished, repo.reasons), (["PROVIDER_UNAVAILABLE"], [], []))

    def test_revision_too_large_pauses_with_size_limit(self):
        queue, repo = ChainQueue(), Repo()
        worker(queue, repo, Failing("STUDIO_REVISION_TOO_LARGE"))
        self.assertEqual(queue.finished, [("failed", "STUDIO_REVISION_TOO_LARGE")])
        self.assertEqual(repo.reasons, [(TX, "size_limit")])

    def test_cancel_pause_shares_finish_and_chain_transaction(self):
        queue, repo = ChainQueue(), Repo()
        worker(queue, repo, Cancelling())
        self.assertEqual(repo.reasons, [(TX, "cancelled")])
        queue, repo = ChainQueue(chain_result=False), Repo()
        worker(queue, repo, Chaining())
        self.assertEqual(repo.reasons, [(TX, "cancelled")])

    def test_queue_finish_runs_after_in_same_transaction(self):
        cloud, seen = FakeCloud(), []
        PostgresStudioV2Queue(cloud).finish(JOB, "w", state="failed", error_code="X", after=seen.append)
        self.assertEqual(cloud.transactions, 1)
        self.assertEqual(len(seen), 1)
        self.assertTrue(any("UPDATE studio_v2_outputs" in s for s in statements(cloud)))

    def test_queue_chain_cancel_runs_on_cancel_in_same_transaction(self):
        cloud, seen = FakeCloud(cancel_requested=True), []
        self.assertFalse(PostgresStudioV2Queue(cloud).chain(JOB, "w", settings={"step": "generate"}, on_cancel=seen.append))
        self.assertEqual((cloud.transactions, len(seen)), (1, 1))
        cloud, seen = FakeCloud(), []
        self.assertTrue(PostgresStudioV2Queue(cloud).chain(JOB, "w", settings={"step": "generate"}, on_cancel=seen.append))
        self.assertEqual(seen, [])

    def test_sweep_pauses_outline_sessions_with_output_sync(self):
        rows = [("tenant-1", "workspace-1", "sv2-a", "actor-1", "cancelled", None, "authoring", "svj-a"),
                ("tenant-1", "workspace-1", "sv2-b", "actor-1", "failed", "STUDIO_DEAD_LETTER", "create", "svj-b"),
                ("tenant-1", "workspace-1", "sv2-c", "actor-1", "failed", "STUDIO_DEAD_LETTER", "chat_edit", "svj-c")]
        cloud, calls = SweepCloud(rows), []

        def on_output(connection, tenant, workspace, actor, output, state):
            calls.append((connection, output, state))

        count = PostgresStudioV2Queue(cloud).sweep(on_output=on_output)
        self.assertEqual(count, 3)
        self.assertEqual([(output, state) for _, output, state in calls], [("sv2-a", "cancelled"), ("sv2-b", "failed")])  # 대화 수정 제외
        for connection, output, _ in calls:  # 출력 상태 맞추기와 같은 거래
            synced = [c for s, p, c in cloud.log if s.startswith("UPDATE studio_v2_outputs") and output in p]
            self.assertEqual(synced, [connection])
        # 작업자는 sweep 결과로 목차 세션을 멈춘다(취소 → cancelled, dead-letter → unit_failed)
        repo = Repo()

        class SweepQueue:
            def sweep(self, on_output=None):
                for row in rows[:2]:
                    on_output(TX, row[0], row[1], row[3], row[2], row[4])
                return 2

        StudioV2Worker(SweepQueue(), repo, GeneratorRegistry(), _Cloud(), worker_id="w")._sweep_if_due()  # noqa: SLF001
        self.assertEqual(repo.paused, ["sv2-a", "sv2-b"])
        self.assertEqual(repo.reasons, [(TX, "cancelled"), (TX, "unit_failed")])

    def test_pause_failure_does_not_undo_finish(self):
        """멈춤 저장이 실패해도 작업 종결은 남는다(같은 거래 안 저장점으로 되돌림)."""
        queue, repo = ChainQueue(retry_result=False), Repo()

        def broken(*args):
            raise RuntimeError("boom")

        repo.pause_authoring = broken
        worker(queue, repo, Failing("PROVIDER_UNAVAILABLE"))
        self.assertEqual(queue.finished, [("failed", "STUDIO_DEAD_LETTER")])


if __name__ == "__main__":
    unittest.main()
