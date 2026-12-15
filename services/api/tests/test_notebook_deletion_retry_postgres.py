"""0097: 노트북 삭제 때 못 지운 파일을 적어 두고 끝까지 다시 지운다(실제 DB).

이관 0097까지 적용한 일회용 DB에서만 실행한다. 앱 역할(daon_app) DSN과 관리자 DSN이 모두 있어야 한다.
"""
from __future__ import annotations

import os
from pathlib import Path
import uuid

import pytest

from daon2_user_api.cloud_storage import CloudAccessContext, PostgresCloudStore
from daon2_user_api.notebook import NotebookContext
from daon2_user_api.notebook_deletion import NotebookDeletionWorker, PostgresNotebookDeletionStore
from daon2_user_api.object_queue import ObjectStorageError

VERSIONS = Path(__file__).parents[1] / "migrations" / "versions"
DSN = os.environ.get("DAON_NBDEL_RETRY_TEST_DSN")
ADMIN = os.environ.get("DAON_NBDEL_RETRY_TEST_ADMIN_DSN")
real_db = pytest.mark.skipif(not (DSN and ADMIN), reason="DAON_NBDEL_RETRY_TEST_DSN / _ADMIN_DSN required")
DIGEST = "encode(sha256(convert_to('{}','UTF8')),'hex')"


def test_0097_chains_after_0096():
    migration = (VERSIONS / "0097_notebook_deletion_files.py").read_text(encoding="utf-8")
    assert "revision = '0097'" in migration and "down_revision = '0096'" in migration
    assert "0097_notebook_deletion_files_downgrade.sql" in migration


class _Storage:
    def __init__(self, *broken):
        self.broken, self.deleted = set(broken), []

    def delete(self, key):
        if key in self.broken:
            raise ObjectStorageError("OBJECT_STORAGE_UNAVAILABLE", retryable=True)
        self.deleted.append(key)


class _Killed(_Storage):
    def delete(self, key):
        raise KeyboardInterrupt


class _Case:
    """작업공간 하나에 소스 한 개짜리 노트북과 접수된 삭제 요청을 만든다."""

    def __init__(self, admin, store):
        self.admin, self.store = admin, store
        self.tenant = "qa-nbdel-0097-" + uuid.uuid4().hex[:10]
        self.request = "request-" + uuid.uuid4().hex[:10]
        self.final_file = f"{self.tenant}/qa-ws/source/qa-obj"
        self.files = sorted([self.final_file, "_staging/" + self.final_file])
        self.context = NotebookContext(self.tenant, "qa-ws", "qa-actor", "qa-trace", "qa-policy")
        admin.execute("INSERT INTO tenants (tenant_id,display_name) VALUES (%s,'QA 0097')", (self.tenant,))
        admin.execute("INSERT INTO workspaces (tenant_id,workspace_id,display_name) VALUES (%s,'qa-ws','QA')", (self.tenant,))
        admin.execute("INSERT INTO notebooks (tenant_id,workspace_id,notebook_id,created_by,created_at) "
                      "VALUES (%s,'qa-ws','qa-nb','qa-actor',now())", (self.tenant,))
        self.add_object()
        self.add_source("qa-src", "qa-sv")
        admin.execute("INSERT INTO notebook_bindings (tenant_id,workspace_id,notebook_id,binding_kind,record_id,version_id,"
                      "created_by,created_at) VALUES (%s,'qa-ws','qa-nb','source','qa-src','qa-sv','qa-actor',now())", (self.tenant,))
        with store._transaction(CloudAccessContext(self.tenant, "qa-ws", "qa-actor", "notebook.delete")) as connection:
            connection.execute(
                "INSERT INTO notebook_deletion_requests (request_id,tenant_id,workspace_id,notebook_id,actor_id,title_fingerprint,"
                "state,current_step,requested_at,idempotency_key,expected_version,request_fingerprint) VALUES "
                "(%s,%s,'qa-ws','qa-nb','qa-actor',repeat('a',64),'accepted','accepted',now(),'qa-idem',1,repeat('b',64))",
                (self.request, self.tenant))

    def add_object(self):
        self.admin.execute(
            "INSERT INTO object_records (tenant_id,workspace_id,object_id,area,staging_key,object_key,digest_sha256,byte_size,"
            "content_type,status,created_by,trace_id,idempotency_key,request_fingerprint,created_at) VALUES "
            f"(%s,'qa-ws','qa-obj','source',%s,%s,{DIGEST},2,'text/plain','completed','qa-actor','qa-trace','qa-obj-idem',"
            "repeat('a',64),now())", (self.tenant, "_staging/" + self.final_file, self.final_file))

    def add_source(self, source_id, version_id):
        self.admin.execute(
            "INSERT INTO sources (tenant_id,workspace_id,record_id,aggregate_id,digest_sha256,created_by,trace_id) "
            f"VALUES (%s,'qa-ws',%s,%s,{DIGEST},'qa-actor','qa-trace')", (self.tenant, source_id, source_id))
        self.admin.execute(
            "INSERT INTO source_versions (tenant_id,workspace_id,record_id,aggregate_id,version,source_id,object_id,"
            f"digest_sha256,created_by,trace_id) VALUES (%s,'qa-ws',%s,%s,1,%s,'qa-obj',{DIGEST},'qa-actor','qa-trace')",
            (self.tenant, version_id, version_id, source_id))

    def worker(self, storage):
        return NotebookDeletionWorker(PostgresNotebookDeletionStore(self.store, storage))

    def row(self):
        return self.admin.execute(
            "SELECT state,current_step,attempts,safe_error_code,completed_at IS NOT NULL,"
            "extract(epoch FROM next_attempt_at-now())::int FROM notebook_deletion_requests WHERE tenant_id=%s",
            (self.tenant,)).fetchone()

    def ledger(self):
        return [row[0] for row in self.admin.execute(
            "SELECT object_key FROM notebook_deletion_objects WHERE tenant_id=%s", (self.tenant,))]

    def notebooks(self):
        return self.admin.execute("SELECT count(*) FROM notebooks WHERE tenant_id=%s", (self.tenant,)).fetchone()[0]

    def make_due(self):
        self.admin.execute("UPDATE notebook_deletion_requests SET next_attempt_at=now()-interval '1 second' "
                           "WHERE tenant_id=%s", (self.tenant,))

    def is_due(self):
        return (self.tenant, "qa-ws", "qa-actor", self.request) in PostgresNotebookDeletionStore(self.store).due_requests()


@pytest.fixture
def case():
    import psycopg
    store = PostgresCloudStore(DSN)
    with psycopg.connect(ADMIN, autocommit=True) as admin:
        # 다른 데이터가 있는 DB에서는 아무것도 지우지 않는다.
        others = admin.execute("SELECT count(*) FROM tenants WHERE tenant_id NOT LIKE 'qa-nbdel-%'").fetchone()[0]
        assert others == 0, "일회용 시험 DB가 아닙니다"
        # 일회용 DB이므로 앞 시험이 남긴 요청이 이번 시험에 섞이지 않게 비운다.
        admin.execute("DELETE FROM notebook_deletion_objects")
        admin.execute("DELETE FROM notebook_deletion_requests")
        yield _Case(admin, store)
    store.close()


@real_db
def test_normal_deletion_leaves_nothing(case):
    storage = _Storage()
    assert case.worker(storage).process(case.context, case.request).status == "completed"
    assert sorted(storage.deleted) == case.files
    assert case.ledger() == [] and case.notebooks() == 0
    assert case.row() == ("completed", "completed", 1, None, True, None)


@real_db
def test_storage_failure_is_retried_until_the_file_is_gone(case):
    result = case.worker(_Storage(case.final_file)).process(case.context, case.request)
    assert (result.status, result.safe_error_code) == ("deleting", "OBJECT_STORAGE_UNAVAILABLE")
    assert case.ledger() == [case.final_file] and case.notebooks() == 0
    state = case.row()
    assert state[:5] == ("deleting", "objects", 1, "OBJECT_STORAGE_UNAVAILABLE", False) and 50 <= state[5] <= 60
    assert not case.is_due()  # 바로 되풀이하지 않는다

    case.make_due()
    assert case.is_due()
    assert case.worker(_Storage(case.final_file)).resume_due() == 1
    state = case.row()
    assert state[:3] == ("deleting", "objects", 2) and 110 <= state[5] <= 120  # 간격이 늘어난다

    case.make_due()
    fixed = _Storage()
    assert case.worker(fixed).resume_due() == 1
    assert fixed.deleted == [case.final_file] and case.ledger() == []
    assert case.row() == ("completed", "completed", 3, None, True, None)
    assert case.worker(_Storage()).resume_due() == 0


@real_db
def test_retry_interval_stops_growing_at_one_hour(case):
    case.worker(_Storage(case.final_file)).process(case.context, case.request)
    case.admin.execute("UPDATE notebook_deletion_requests SET attempts=500 WHERE tenant_id=%s", (case.tenant,))
    case.make_due()
    case.worker(_Storage(case.final_file)).resume_due()
    assert 3590 <= case.row()[5] <= 3600


@real_db
def test_server_killed_after_database_step_resumes_from_the_files(case):
    with pytest.raises(KeyboardInterrupt):
        case.worker(_Killed()).process(case.context, case.request)
    assert case.notebooks() == 0 and sorted(case.ledger()) == case.files
    case.make_due()
    storage = _Storage()
    assert case.worker(storage).resume_due() == 1
    assert sorted(storage.deleted) == case.files and case.row()[0] == "completed"


@real_db
def test_server_killed_before_the_work_began_is_resumed(case):
    assert not case.is_due()  # 방금 접수한 요청은 처리 중일 수 있으니 기다린다
    case.admin.execute("UPDATE notebook_deletion_requests SET requested_at=now()-interval '61 seconds' WHERE tenant_id=%s",
                       (case.tenant,))
    storage = _Storage()
    assert case.worker(storage).resume_due() == 1
    assert sorted(storage.deleted) == case.files and case.notebooks() == 0 and case.row()[0] == "completed"


@real_db
def test_file_uploaded_again_under_the_same_key_is_kept(case):
    case.worker(_Storage(*case.files)).process(case.context, case.request)
    case.add_object()
    case.make_due()
    storage = _Storage()
    assert case.worker(storage).resume_due() == 1
    assert storage.deleted == [] and case.ledger() == [] and case.row()[0] == "completed"


@real_db
def test_blocked_deletion_fails_and_keeps_notebook_and_files(case):
    case.add_source("qa-other", "qa-sv2")  # 다른 소스가 같은 파일을 쓰면 DB 단계가 막힌다
    storage = _Storage()
    assert case.worker(storage).process(case.context, case.request).status == "failed"
    assert storage.deleted == [] and case.ledger() == [] and case.notebooks() == 1
    case.make_due()
    assert not case.is_due()


@real_db
def test_late_failure_does_not_reopen_a_finished_request(case):
    worker = case.worker(_Storage())
    worker.process(case.context, case.request)
    view = PostgresNotebookDeletionStore(case.store).mark_failed(case.context, case.request, "OBJECT_STORAGE_UNAVAILABLE")
    assert view.state == "completed" and case.row()[:4] == ("completed", "completed", 1, None)
    assert worker.process(case.context, case.request).status == "completed"


@real_db
def test_file_list_is_isolated_by_workspace_and_discovery_is_narrow(case):
    import psycopg
    case.worker(_Storage(case.final_file)).process(case.context, case.request)
    for tenant, workspace, expected in ((case.tenant, "qa-ws", 1), ("other", "qa-ws", 0), (case.tenant, "other", 0)):
        with case.store._transaction(CloudAccessContext(tenant, workspace, "qa-actor", "notebook.delete")) as connection:
            assert connection.execute("SELECT count(*) FROM notebook_deletion_objects").fetchone()[0] == expected
    with psycopg.connect(DSN) as app:
        for limit in (0, 101, None):
            with pytest.raises(psycopg.errors.InvalidParameterValue):
                app.execute("SELECT * FROM due_notebook_deletions(%s)", (limit,))
            app.rollback()
        with pytest.raises(psycopg.errors.InsufficientPrivilege):
            app.execute("UPDATE notebook_deletion_objects SET object_key='x'")
        app.rollback()


@real_db
def test_two_workers_on_the_same_request_remove_the_notebook_once(case):
    """요청 처리와 주기 실행이 겹쳐도 노트북은 한 번만 지우고 실패로 바뀌지 않는다."""
    from concurrent.futures import ThreadPoolExecutor
    storage = _Storage()
    with ThreadPoolExecutor(4) as pool:
        results = list(pool.map(lambda _: case.worker(storage).process(case.context, case.request), range(4)))
    assert {result.status for result in results} == {"completed"}
    assert set(storage.deleted) == set(case.files)
    assert case.ledger() == [] and case.notebooks() == 0 and case.row()[:2] == ("completed", "completed")
