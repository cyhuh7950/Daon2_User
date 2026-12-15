from contextlib import contextmanager
from datetime import datetime, timezone
import threading

import pytest

from daon2_user_api.cloud_storage import CloudDatabaseError
from daon2_user_api.notebook import NotebookContext, NotebookDeletionView, NotebookError
from daon2_user_api.notebook_deletion import NotebookDeletionWorker, PostgresNotebookDeletionStore
from daon2_user_api.object_queue import ObjectStorageError


class FakeStore:
    def __init__(self):
        self.requests = [NotebookDeletionView("request-1", "notebook-1", "accepted", "accepted", 0, None, datetime.now(timezone.utc), None)]
        self.deleted = []

    def load_pending(self, context):
        return tuple(self.requests)

    def delete_scoped(self, context, request_id):
        self.deleted.append(request_id)

    def mark_completed(self, context, request_id):
        return NotebookDeletionView(request_id, "notebook-1", "completed", "completed", 1, None, datetime.now(timezone.utc), datetime.now(timezone.utc))

    def mark_failed(self, context, request_id, code):
        return NotebookDeletionView(request_id, "notebook-1", "failed", "cleanup", 1, code, datetime.now(timezone.utc), None)


def test_worker_processes_scoped_request_and_resumes_pending():
    store = FakeStore(); worker = NotebookDeletionWorker(store)
    context = NotebookContext("tenant", "workspace", "actor", "trace", "policy")
    result = worker.process(context, "request-1")
    assert result.status == "completed"
    assert worker.resume_pending(context) == 1
    assert store.deleted == ["request-1", "request-1"]


class _Result:
    def __init__(self, rows):
        self._rows = rows

    def fetchone(self):
        return self._rows[0] if self._rows else None

    def fetchall(self):
        return list(self._rows)


class _CascadeConnection:
    """삭제 요청 한 건과 「지울 파일 목록」을 기억하는 가짜 DB. 실제 SQL은 test_notebook_deletion_retry_postgres.py가 확인한다."""

    def __init__(self):
        self.calls = []
        self.state, self.step, self.code = "accepted", "accepted", None
        self.files = []
        self.reused = set()
        self.scope_deletes = 0

    def _view(self):
        now = datetime.now(timezone.utc)
        return _Result([("request-1", "nb-1", self.state, self.step, 1, self.code, now, None)])

    def execute(self, sql, params=()):
        self.calls.append((sql, params))
        if sql.startswith("SELECT notebook_id,state,current_step FROM notebook_deletion_requests"):
            return _Result([("nb-1", self.state, self.step)])
        if sql.startswith("DELETE FROM document_templates"):
            return _Result([("t/ws/template/tpl-1",)])
        if "delete_notebook_scope" in sql:
            self.scope_deletes += 1
            return _Result([("t/ws/source/obj-1",)] * 2)  # 두 판이 같은 파일을 쓰면 같은 키가 두 번 온다
        if sql.startswith("INSERT INTO notebook_deletion_objects"):
            self.files = sorted(params[-1])
        elif sql.startswith("DELETE FROM notebook_deletion_objects") and "object_records" in sql:
            self.files = [key for key in self.files if key not in self.reused]
        elif sql.startswith("DELETE FROM notebook_deletion_objects"):
            self.files = [key for key in self.files if key not in params[-1]]
        elif sql.startswith("SELECT object_key FROM notebook_deletion_objects"):
            return _Result([(key,) for key in self.files])
        elif sql.startswith("UPDATE notebook_deletion_requests"):
            if "state='completed'" in sql:
                self.state, self.step, self.code = "completed", "completed", None
            elif "state='failed'" in sql:
                if self.state not in ("accepted", "deleting"):
                    return _Result([])
                self.state, self.step, self.code = "failed", "failed", params[0]
            elif "safe_error_code=%s" in sql:
                if self.step != "objects":
                    return _Result([])
                self.code = params[0]
            elif "current_step='objects'" in sql:
                self.state, self.step = "deleting", "objects"
            return self._view()
        return _Result([])


class _CascadeDb:
    def __init__(self):
        self.connection = _CascadeConnection()

    @contextmanager
    def _transaction(self, context):
        yield self.connection


class _Objects:
    def __init__(self):
        self.deleted = []

    def delete(self, key):
        self.deleted.append(key)


def test_notebook_deletion_removes_generated_templates():
    db = _CascadeDb(); objects = _Objects()
    store = PostgresNotebookDeletionStore(db, objects)
    store.delete_scoped(NotebookContext("tenant", "workspace", "actor", "trace", "policy"), "request-1")
    sqls = [sql for sql, _ in db.connection.calls]
    template_index = next(i for i, sql in enumerate(sqls) if sql.startswith("DELETE FROM document_templates"))
    scope_index = next(i for i, sql in enumerate(sqls) if "delete_notebook_scope" in sql)
    assert template_index < scope_index  # 같은 거래 안에서 소스 판을 지우기 전에 템플릿부터
    sql, params = db.connection.calls[template_index]
    assert "origin='generated'" in sql and "RETURNING object_key" in sql  # 업로드·조직 템플릿은 조건에서 빠진다
    assert "tenant_id=%s AND workspace_id=%s AND origin='generated'" in sql  # 같은 테넌트·작업공간만
    assert "b.notebook_id=%s" in sql and "b.tenant_id=%s" in sql and "b.workspace_id=%s" in sql  # 다른 노트북 소스는 제외
    assert sql.count("%s") == len(params) == 5
    assert "notebook_bindings" in sql and "binding_kind='source'" in sql and "version_id" in sql
    assert params == ("tenant", "workspace", "tenant", "workspace", "nb-1")
    # 템플릿 객체도 기존 소스 객체와 함께 지운다
    assert sorted(objects.deleted) == ["_staging/t/ws/source/obj-1", "_staging/t/ws/template/tpl-1",
                                       "t/ws/source/obj-1", "t/ws/template/tpl-1"]


_CONTEXT = NotebookContext("tenant", "workspace", "actor", "trace", "policy")


def test_notebook_deletion_removes_staged_copies_of_uploaded_originals():
    """올릴 때 만든 임시 사본(_staging/…)이 남으면 「영구 삭제」 뒤에도 원문이 저장소에 남는다."""
    objects = _Objects()
    PostgresNotebookDeletionStore(_CascadeDb(), objects).delete_scoped(_CONTEXT, "request-1")
    assert "_staging/t/ws/source/obj-1" in objects.deleted
    assert len(objects.deleted) == len(set(objects.deleted))


class _Broken(_Objects):
    """정한 키만 실패하는 저장소. 고치면 다시 지워진다."""

    def __init__(self, *broken):
        super().__init__()
        self.broken = set(broken)

    def delete(self, key):
        if key in self.broken:
            raise ObjectStorageError("OBJECT_STORAGE_UNAVAILABLE", retryable=True)
        super().delete(key)


def test_failed_file_is_remembered_and_removed_on_the_next_try():
    """DB 기록이 먼저 사라지므로, 못 지운 파일은 목록에 남겨 다음에 그 파일만 다시 지운다."""
    db = _CascadeDb(); objects = _Broken("t/ws/source/obj-1")
    worker = NotebookDeletionWorker(PostgresNotebookDeletionStore(db, objects))

    first = worker.process(_CONTEXT, "request-1")
    assert (first.status, first.safe_error_code) == ("deleting", "OBJECT_STORAGE_UNAVAILABLE")
    assert db.connection.files == ["t/ws/source/obj-1"]
    assert {"_staging/t/ws/source/obj-1", "t/ws/template/tpl-1"} <= set(objects.deleted)

    objects.broken.clear(); objects.deleted.clear()
    second = worker.process(_CONTEXT, "request-1")
    assert (second.status, second.safe_error_code) == ("completed", None)
    assert objects.deleted == ["t/ws/source/obj-1"]
    assert db.connection.files == []
    assert db.connection.scope_deletes == 1  # 이미 지운 노트북을 다시 지우려다 실패로 바뀌지 않는다


def test_restart_after_database_step_still_removes_the_files():
    """DB를 지운 직후 서버가 꺼져도, 다시 켜진 서버가 적어 둔 목록으로 파일을 지운다."""
    class Killed(_Objects):
        def delete(self, key):
            raise KeyboardInterrupt

    db = _CascadeDb()
    with pytest.raises(KeyboardInterrupt):
        NotebookDeletionWorker(PostgresNotebookDeletionStore(db, Killed())).process(_CONTEXT, "request-1")
    assert db.connection.step == "objects" and len(db.connection.files) == 4

    objects = _Objects()
    result = NotebookDeletionWorker(PostgresNotebookDeletionStore(db, objects)).process(_CONTEXT, "request-1")
    assert result.status == "completed" and len(objects.deleted) == 4


def test_file_used_again_by_a_new_record_is_kept():
    """미뤄 둔 사이 같은 키로 새 파일이 올라왔으면 그 파일은 지우지 않는다."""
    db = _CascadeDb(); db.connection.reused = {"t/ws/source/obj-1", "_staging/t/ws/source/obj-1"}
    objects = _Objects()
    result = NotebookDeletionWorker(PostgresNotebookDeletionStore(db, objects)).process(_CONTEXT, "request-1")
    assert result.status == "completed"
    assert sorted(objects.deleted) == ["_staging/t/ws/template/tpl-1", "t/ws/template/tpl-1"]


def test_file_already_gone_counts_as_removed():
    class Gone(_Objects):
        def delete(self, key):
            raise ObjectStorageError("OBJECT_NOT_FOUND", retryable=False)

    result = NotebookDeletionWorker(PostgresNotebookDeletionStore(_CascadeDb(), Gone())).process(_CONTEXT, "request-1")
    assert result.status == "completed"


def test_missing_storage_does_not_pretend_the_files_are_gone():
    db = _CascadeDb()
    result = NotebookDeletionWorker(PostgresNotebookDeletionStore(db)).process(_CONTEXT, "request-1")
    assert result.status == "deleting" and len(db.connection.files) == 4


def test_database_failure_before_removal_still_reports_failure():
    class Blocked(_CascadeConnection):
        def execute(self, sql, params=()):
            if "delete_notebook_scope" in sql:
                raise CloudDatabaseError("DATABASE_CONFLICT", retryable=False)
            return super().execute(sql, params)

    db = _CascadeDb(); db.connection = Blocked(); objects = _Objects()
    result = NotebookDeletionWorker(PostgresNotebookDeletionStore(db, objects)).process(_CONTEXT, "request-1")
    assert (result.status, result.safe_error_code) == ("failed", "NOTEBOOK_UNAVAILABLE")
    assert objects.deleted == []


def test_resume_due_continues_after_one_request_breaks():
    class Due(FakeStore):
        def due_requests(self):
            return (("tenant-1", "ws-1", "actor-1", "request-bad"), ("tenant-2", "ws-2", "actor-2", "request-good"))

        def delete_scoped(self, context, request_id):
            if request_id == "request-bad":
                raise RuntimeError("boom")
            self.deleted.append((context.tenant_id, context.workspace_id, context.actor_id, request_id))

    store = Due()
    assert NotebookDeletionWorker(store).resume_due() == 1
    assert store.deleted == [("tenant-2", "ws-2", "actor-2", "request-good")]


def test_resume_due_stops_between_requests_when_the_server_shuts_down():
    class Due(FakeStore):
        def due_requests(self):
            return (("tenant-1", "ws-1", "actor-1", "request-1"),)

    stop = threading.Event(); stop.set(); store = Due()
    assert NotebookDeletionWorker(store).resume_due(stop) == 0
    assert store.deleted == []


def test_stopped_storage_ends_the_round_early():
    """저장소가 통째로 멈췄으면 파일마다 기다리지 않고 이번 회차를 끝낸다. 목록은 그대로 남는다."""
    class Down(_Objects):
        def delete(self, key):
            self.deleted.append(key)
            raise ObjectStorageError("OBJECT_STORAGE_UNAVAILABLE", retryable=True)

    db = _CascadeDb(); objects = Down()
    result = NotebookDeletionWorker(PostgresNotebookDeletionStore(db, objects)).process(_CONTEXT, "request-1")
    assert result.status == "deleting"
    assert len(objects.deleted) == 3 and len(db.connection.files) == 4


def test_request_already_reported_as_failed_is_not_run_again():
    """실패로 알린 노트북은 사용자가 다시 요청할 때만 지운다."""
    db = _CascadeDb(); db.connection.state = db.connection.step = "failed"; db.connection.code = "RETENTION_HOLD"
    objects = _Objects()
    result = NotebookDeletionWorker(PostgresNotebookDeletionStore(db, objects)).process(_CONTEXT, "request-1")
    assert (result.status, result.safe_error_code) == ("failed", "RETENTION_HOLD")
    assert db.connection.scope_deletes == 0 and objects.deleted == []
