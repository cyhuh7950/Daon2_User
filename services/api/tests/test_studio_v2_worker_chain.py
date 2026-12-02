"""WO-N12 작업 9: 작업 이어 걸기(chain) — 작업자·큐 거래·취소 전파."""
from __future__ import annotations

import unittest
from contextlib import contextmanager
from types import SimpleNamespace

from daon2_user_api.studio_v2_generation import GenerationResult, GeneratorRegistry, StudioCancelled
from daon2_user_api.studio_v2_postgres import opaque
from daon2_user_api.studio_v2_queue import PostgresStudioV2Queue, StudioV2Job, StudioV2QueueError
from daon2_user_api.studio_v2_worker import StudioV2Worker

REQUEST = {"mode": "authoring", "type_id": "authored_document", "format_id": None, "settings": {"step": "generate"},
           "source_version_ids": [], "notebook_id": "notebook-1", "trace_id": "trace-1", "policy_version": "policy-1"}
JOB = StudioV2Job("tenant-1", "workspace-1", "svj-1", "sv2-1", "actor-1", 1, 3, 1, REQUEST)


class ChainQueue:
    """test_studio_research.py의 FakeQueue 방식 + chain."""

    def __init__(self, chain_result=True):
        self.finished, self.chained, self.retried = [], [], []
        self.chain_result = chain_result

    def start(self, job, worker):
        return job

    def heartbeat(self, job, worker, *, extend_seconds=900, progress_pct=None, note=None):
        return False

    def finish(self, job, worker, *, state, error_code=None):
        self.finished.append((state, error_code))

    def retry(self, job, worker, *, error_code):
        self.retried.append(error_code)
        return True

    def chain(self, job, worker, *, settings):
        self.chained.append(dict(settings))
        return self.chain_result


class Repo:
    def __init__(self):
        self.revisions, self.titles, self.paused = [], [], []

    def pause_cancelled_authoring(self, context, output_id):
        self.paused.append(output_id)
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


if __name__ == "__main__":
    unittest.main()
