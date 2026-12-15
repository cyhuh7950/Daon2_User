"""Resumable Notebook deletion worker boundary.

The worker owns destructive cleanup; callers provide a scoped repository and
object deleter so the API never receives direct database/object-store access.
"""

from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Callable, Protocol

from .cloud_storage import CloudAccessContext, CloudDatabaseError, PostgresCloudStore
from .notebook import NotebookContext, NotebookDeletionView, NotebookError
from .object_queue import ObjectKeyPolicy, ObjectStorageError, ObjectStoragePort


class NotebookDeletionStore(Protocol):
    def load_pending(self, context: NotebookContext) -> tuple[NotebookDeletionView, ...]: ...
    def delete_scoped(self, context: NotebookContext, request_id: str) -> None: ...
    def mark_completed(self, context: NotebookContext, request_id: str) -> NotebookDeletionView: ...
    def mark_failed(self, context: NotebookContext, request_id: str, code: str) -> NotebookDeletionView: ...


@dataclass(frozen=True, slots=True)
class NotebookDeletionResult:
    request_id: str
    status: str
    safe_error_code: str | None = None


class NotebookDeletionWorker:
    def __init__(self, store: NotebookDeletionStore, *, object_delete: Callable[[str], None] | None = None, startup_context_factory: Callable[[str, str, str, str], NotebookContext] | None = None) -> None:
        self._store = store
        self._object_delete = object_delete
        self._startup_context_factory = startup_context_factory

    def process(self, context: NotebookContext, request_id: str) -> NotebookDeletionResult:
        try:
            self._store.delete_scoped(context, request_id)
            view = self._store.mark_completed(context, request_id)
            return NotebookDeletionResult(view.request_id, view.state, view.safe_error_code)
        except NotebookError as error:
            view = self._store.mark_failed(context, request_id, error.code)
            return NotebookDeletionResult(view.request_id, view.state, view.safe_error_code)

    def resume_pending(self, context: NotebookContext) -> int:
        count = 0
        for request in self._store.load_pending(context):
            self.process(context, request.request_id)
            count += 1
        return count

    def resume_startup(self) -> int:
        """Claim pending scopes with SKIP LOCKED when deployment supplies a context factory."""
        claim = getattr(self._store, "claim_pending_startup", None)
        if not callable(claim) or self._startup_context_factory is None:
            return 0
        count = 0
        for tenant_id, workspace_id, actor_id, request_id in claim():
            context = self._startup_context_factory(tenant_id, workspace_id, actor_id, request_id)
            self.process(context, request_id)
            count += 1
        return count


class PostgresNotebookDeletionStore:
    """Durable deletion store using the migration-owned scoped SQL function."""

    def __init__(self, store: PostgresCloudStore, object_storage: ObjectStoragePort | None = None) -> None:
        self._store = store
        self._object_storage = object_storage

    STARTUP_CLAIM_SQL = (
        "WITH candidates AS ("
        " SELECT request_id,tenant_id,workspace_id,actor_id FROM notebook_deletion_requests"
        " WHERE state IN ('accepted','deleting') ORDER BY requested_at,request_id"
        " FOR UPDATE SKIP LOCKED LIMIT 32)"
        " UPDATE notebook_deletion_requests d SET state='deleting',current_step='claimed',attempts=d.attempts+1"
        " FROM candidates c WHERE d.request_id=c.request_id AND d.tenant_id=c.tenant_id AND d.workspace_id=c.workspace_id"
        " RETURNING c.tenant_id,c.workspace_id,c.actor_id,c.request_id"
    )

    def claim_pending_startup(self) -> tuple[tuple[str, str, str, str], ...]:
        """Claim a bounded batch through the migration-owned privileged function."""
        context = CloudAccessContext(
            "startup-claim", "startup-claim", "startup-worker", "notebook.delete",
        )
        try:
            with self._store._transaction(context) as connection:
                rows = connection.execute(
                    "SELECT tenant_id,workspace_id,actor_id,request_id "
                    "FROM claim_notebook_deletion_startup()",
                ).fetchall()
            return tuple((str(row[0]), str(row[1]), str(row[2]), str(row[3])) for row in rows)
        except CloudDatabaseError as error:
            raise NotebookError("NOTEBOOK_UNAVAILABLE", 503) from error

    @staticmethod
    def _access(context: NotebookContext) -> CloudAccessContext:
        return CloudAccessContext(
            context.tenant_id, context.workspace_id, context.actor_id, "notebook.delete",
        )

    @staticmethod
    def _view(row) -> NotebookDeletionView:  # type: ignore[no-untyped-def]
        return NotebookDeletionView(
            str(row[0]), str(row[1]), str(row[2]), str(row[3]), int(row[4]),
            None if row[5] is None else str(row[5]), row[6], row[7],
        )

    def load_pending(self, context: NotebookContext) -> tuple[NotebookDeletionView, ...]:
        try:
            with self._store._transaction(self._access(context)) as connection:
                rows = connection.execute(
                    "SELECT request_id,notebook_id,state,current_step,attempts,safe_error_code,requested_at,completed_at "
                    "FROM notebook_deletion_requests WHERE tenant_id=%s AND workspace_id=%s "
                    "AND state IN ('accepted','deleting') ORDER BY requested_at,request_id",
                    (context.tenant_id, context.workspace_id),
                ).fetchall()
            return tuple(self._view(row) for row in rows)
        except CloudDatabaseError as error:
            raise NotebookError("NOTEBOOK_UNAVAILABLE", 503) from error

    def delete_scoped(self, context: NotebookContext, request_id: str) -> None:
        object_keys: list[str] = []
        try:
            with self._store._transaction(self._access(context)) as connection:
                request = connection.execute(
                    "SELECT notebook_id,state FROM notebook_deletion_requests "
                    "WHERE tenant_id=%s AND workspace_id=%s AND request_id=%s FOR UPDATE",
                    (context.tenant_id, context.workspace_id, request_id),
                ).fetchone()
                if request is None:
                    raise NotebookError("NOTEBOOK_DELETION_NOT_FOUND", 404)
                if str(request[1]) == "completed":
                    return
                connection.execute(
                    "UPDATE notebook_deletion_requests SET state='deleting',current_step='database',attempts=attempts+1 "
                    "WHERE tenant_id=%s AND workspace_id=%s AND request_id=%s",
                    (context.tenant_id, context.workspace_id, request_id),
                )
                # 이 노트북 소스로 만든 문서 템플릿은 소스 판이 사라지기 전에 같은 거래에서 지운다.
                # 다른 노트북도 연결한 Source는 남으므로(0092) 그 판으로 만든 템플릿도 남긴다.
                template_rows = connection.execute(
                    "DELETE FROM document_templates WHERE tenant_id=%s AND workspace_id=%s AND origin='generated' "
                    "AND source_version_id IN (SELECT b.version_id FROM notebook_bindings b WHERE b.tenant_id=%s "
                    "AND b.workspace_id=%s AND b.notebook_id=%s AND b.binding_kind='source' "
                    "AND NOT EXISTS (SELECT 1 FROM notebook_bindings other WHERE other.tenant_id=b.tenant_id "
                    "AND other.workspace_id=b.workspace_id AND other.binding_kind='source' "
                    "AND other.record_id=b.record_id AND other.notebook_id<>b.notebook_id)) RETURNING object_key",
                    (context.tenant_id, context.workspace_id, context.tenant_id, context.workspace_id, str(request[0])),
                ).fetchall()
                rows = connection.execute(
                    "SELECT object_key FROM delete_notebook_scope(%s,%s,%s) WHERE object_key IS NOT NULL",
                    (context.tenant_id, context.workspace_id, str(request[0])),
                ).fetchall()
                object_keys = [str(row[0]) for row in rows] + [str(row[0]) for row in template_rows]
                connection.execute(
                    "UPDATE notebook_deletion_requests SET current_step='objects' "
                    "WHERE tenant_id=%s AND workspace_id=%s AND request_id=%s",
                    (context.tenant_id, context.workspace_id, request_id),
                )
            self._delete_objects(object_keys)
        except NotebookError:
            raise
        except ObjectStorageError as error:
            raise NotebookError(error.code, 503 if error.retryable else 409) from error
        except CloudDatabaseError as error:
            raise NotebookError("NOTEBOOK_UNAVAILABLE", 503) from error

    def _delete_objects(self, final_keys: list[str]) -> None:
        """정식 사본과 올릴 때 만든 임시 사본을 모두 지운다.

        DB 기록은 이미 사라져 다시 찾을 수 없으므로, 하나가 실패해도 나머지를 지운 뒤 첫 실패를 알린다.
        """
        if self._object_storage is None:
            return
        failure: ObjectStorageError | None = None
        finals = list(dict.fromkeys(final_keys))
        for key in finals + [ObjectKeyPolicy.staging_of(key) for key in finals]:
            try:
                self._object_storage.delete(key)
            except ObjectStorageError as error:
                failure = failure or error
        if failure is not None:
            raise failure

    def mark_completed(self, context: NotebookContext, request_id: str) -> NotebookDeletionView:
        now = datetime.now(timezone.utc)
        try:
            with self._store._transaction(self._access(context)) as connection:
                row = connection.execute(
                    "UPDATE notebook_deletion_requests SET state='completed',current_step='completed',completed_at=%s "
                    "WHERE tenant_id=%s AND workspace_id=%s AND request_id=%s "
                    "RETURNING request_id,notebook_id,state,current_step,attempts,safe_error_code,requested_at,completed_at",
                    (now, context.tenant_id, context.workspace_id, request_id),
                ).fetchone()
                if row is None:
                    raise NotebookError("NOTEBOOK_DELETION_NOT_FOUND", 404)
                return self._view(row)
        except NotebookError:
            raise
        except CloudDatabaseError as error:
            raise NotebookError("NOTEBOOK_UNAVAILABLE", 503) from error

    def mark_failed(self, context: NotebookContext, request_id: str, code: str) -> NotebookDeletionView:
        try:
            with self._store._transaction(self._access(context)) as connection:
                row = connection.execute(
                    "UPDATE notebook_deletion_requests SET state='failed',current_step='failed',safe_error_code=%s "
                    "WHERE tenant_id=%s AND workspace_id=%s AND request_id=%s "
                    "RETURNING request_id,notebook_id,state,current_step,attempts,safe_error_code,requested_at,completed_at",
                    (code, context.tenant_id, context.workspace_id, request_id),
                ).fetchone()
                if row is None:
                    raise NotebookError("NOTEBOOK_DELETION_NOT_FOUND", 404)
                return self._view(row)
        except NotebookError:
            raise
        except CloudDatabaseError as error:
            raise NotebookError("NOTEBOOK_UNAVAILABLE", 503) from error
