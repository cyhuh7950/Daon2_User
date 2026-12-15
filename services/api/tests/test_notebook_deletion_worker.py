from contextlib import contextmanager
from datetime import datetime, timezone

import pytest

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


def test_startup_claim_contract_uses_scoped_skip_locked_query():
    sql = PostgresNotebookDeletionStore.STARTUP_CLAIM_SQL
    assert "FOR UPDATE SKIP LOCKED" in sql
    assert "tenant_id" in sql and "workspace_id" in sql
    assert "state IN ('accepted','deleting')" in sql


class _Result:
    def __init__(self, rows):
        self._rows = rows

    def fetchone(self):
        return self._rows[0] if self._rows else None

    def fetchall(self):
        return list(self._rows)


class _CascadeConnection:
    def __init__(self):
        self.calls = []

    def execute(self, sql, params=()):
        self.calls.append((sql, params))
        if "FROM notebook_deletion_requests" in sql and sql.startswith("SELECT"):
            return _Result([("nb-1", "accepted")])
        if sql.startswith("DELETE FROM document_templates"):
            return _Result([("t/ws/template/tpl-1",)])
        if "delete_notebook_scope" in sql:
            return _Result([("t/ws/source/obj-1",)] * 2)  # 두 판이 같은 파일을 쓰면 같은 키가 두 번 온다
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


def test_one_failed_object_does_not_leave_the_others_behind():
    """DB 기록이 먼저 사라지므로 하나가 실패해도 나머지 파일은 지우고, 실패는 그대로 알린다."""
    class FailsOnce(_Objects):
        def delete(self, key):
            if key == "t/ws/source/obj-1":
                raise ObjectStorageError("OBJECT_STORAGE_UNAVAILABLE", retryable=True)
            super().delete(key)

    objects = FailsOnce()
    with pytest.raises(NotebookError) as error:
        PostgresNotebookDeletionStore(_CascadeDb(), objects).delete_scoped(_CONTEXT, "request-1")
    assert error.value.code == "OBJECT_STORAGE_UNAVAILABLE"
    assert {"_staging/t/ws/source/obj-1", "t/ws/template/tpl-1"} <= set(objects.deleted)
