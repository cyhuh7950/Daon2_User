"""F8-04 T08: 작업자가 생성 도중 강제 종료된 뒤 같은 ID로 다시 뜨면 자기 점유를 즉시 풀어 다음 claim에서 다시 잡히게 한다.

같은 작업자 ID로 살아 있는 다른 프로세스가 있으면(ID 겹침) 그 점유를 빼앗지 않도록 Postgres advisory lock으로 확인한다."""
from __future__ import annotations

import unittest
from contextlib import contextmanager
from types import SimpleNamespace

from daon2_user_api.cloud_storage import CloudDatabaseError
from daon2_user_api.studio_v2_generation import GeneratorRegistry
from daon2_user_api.studio_v2_queue import PostgresStudioV2Queue
from daon2_user_api.studio_v2_worker import StudioV2Worker, acquire_worker_identity


class FakeConnection:
    def __init__(self, log, rows):
        self.log, self.rows = log, rows

    def execute(self, statement, params=()):
        self.log.append((statement, params))
        return SimpleNamespace(fetchone=lambda: self.rows[0] if self.rows else None, fetchall=lambda: list(self.rows))


class FakeCloud:
    def __init__(self, rows=()):
        self.log, self.rows, self.scopes = [], list(rows), []

    @contextmanager
    def _transaction(self, scope):
        self.scopes.append(scope)
        yield FakeConnection(self.log, self.rows)


class QueueReleaseTests(unittest.TestCase):
    def test_release_expires_only_own_live_leases_now(self):
        cloud = FakeCloud(rows=[("svj-1",), ("svj-2",)])
        released = PostgresStudioV2Queue(cloud).release_own_leases("w-1")
        self.assertEqual(released, 2)
        self.assertEqual(len(cloud.log), 1)
        statement, params = cloud.log[0]
        self.assertTrue(statement.startswith("UPDATE studio_v2_jobs SET lease_until=now()"))
        self.assertIn("lease_owner=%s", statement)
        self.assertIn("state IN ('leased','generating')", statement)
        self.assertIn("lease_until>now()", statement)  # 이미 끝난 점유는 그대로(sweep·claim이 다룬다)
        self.assertEqual(params, ("w-1",))
        for untouched in ("attempt", "max_attempts", "state=", "lease_owner=NULL", "cancel_requested="):
            self.assertNotIn(untouched, statement.split("WHERE")[0])  # 횟수·상태·dead-letter 규칙은 그대로 둔다
        self.assertEqual(cloud.scopes[0].capability, "studio_v2.worker")  # 모든 테넌트를 보는 작업자 범위

    def test_release_without_rows_is_zero(self):
        self.assertEqual(PostgresStudioV2Queue(FakeCloud()).release_own_leases("w-1"), 0)


class RecordingQueue:
    def __init__(self, error=None):
        self.released, self.error = [], error

    def release_own_leases(self, worker_id):
        self.released.append(worker_id)
        if self.error is not None:
            raise self.error
        return 1


def make_worker(queue):
    return StudioV2Worker(queue, object(), GeneratorRegistry(), FakeCloud(), worker_id="w-1")


class WorkerStartupTests(unittest.TestCase):
    def test_exclusive_identity_releases_own_leases(self):
        queue = RecordingQueue()
        self.assertEqual(make_worker(queue).release_own_leases(exclusive=True), 1)
        self.assertEqual(queue.released, ["w-1"])

    def test_shared_identity_keeps_leases(self):
        queue = RecordingQueue()
        with self.assertLogs("daon2_user_api.studio_v2_worker", "WARNING") as logs:
            self.assertEqual(make_worker(queue).release_own_leases(exclusive=False), 0)
        self.assertEqual(queue.released, [])  # 살아 있는 같은 ID 작업자의 점유를 빼앗지 않는다
        self.assertIn("STUDIO_V2_WORKER_ID_IN_USE", logs.output[0])

    def test_release_failure_does_not_stop_worker(self):
        queue = RecordingQueue(error=CloudDatabaseError("DATABASE_UNAVAILABLE", retryable=True))
        with self.assertLogs("daon2_user_api.studio_v2_worker", "WARNING") as logs:
            self.assertEqual(make_worker(queue).release_own_leases(exclusive=True), 0)
        self.assertIn("STUDIO_V2_LEASE_RELEASE_FAILED", logs.output[0])


class LockConnection:
    def __init__(self, acquired, fail=False):
        self.acquired, self.fail, self.closed, self.log = acquired, fail, False, []

    def execute(self, statement, params=()):
        self.log.append((statement, params))
        if self.fail:
            raise OSError("down")
        return SimpleNamespace(fetchone=lambda: (self.acquired,))

    def close(self):
        self.closed = True


class IdentityLockTests(unittest.TestCase):
    def test_acquired_lock_keeps_connection_open(self):
        connection = LockConnection(True)
        held = acquire_worker_identity(lambda: connection, "w-1")
        self.assertIs(held, connection)
        self.assertFalse(connection.closed)  # 프로세스가 사는 동안 잠금을 쥔다
        statement, params = connection.log[0]
        self.assertIn("pg_try_advisory_lock(hashtextextended(%s,0))", statement)
        self.assertEqual(params, ("studio_v2_worker:w-1",))

    def test_lock_held_elsewhere_returns_none_and_closes(self):
        connection = LockConnection(False)
        self.assertIsNone(acquire_worker_identity(lambda: connection, "w-1"))
        self.assertTrue(connection.closed)

    def test_lock_error_returns_none(self):
        connection = LockConnection(True, fail=True)
        with self.assertLogs("daon2_user_api.studio_v2_worker", "WARNING"):
            self.assertIsNone(acquire_worker_identity(lambda: connection, "w-1"))
        self.assertTrue(connection.closed)

    def test_connect_error_returns_none(self):
        def connect():
            raise OSError("refused")

        with self.assertLogs("daon2_user_api.studio_v2_worker", "WARNING"):
            self.assertIsNone(acquire_worker_identity(connect, "w-1"))


if __name__ == "__main__":
    unittest.main()
