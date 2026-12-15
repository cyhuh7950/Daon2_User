"""Resumable Notebook deletion worker boundary.

The worker owns destructive cleanup; callers provide a scoped repository and
object deleter so the API never receives direct database/object-store access.
"""

from dataclasses import dataclass
from datetime import datetime, timezone
import logging
from threading import Event
from typing import Callable, Protocol

from .cloud_storage import CloudAccessContext, CloudDatabaseError, PostgresCloudStore
from .notebook import NotebookContext, NotebookDeletionView, NotebookError
from .object_queue import ObjectKeyPolicy, ObjectStorageError, ObjectStoragePort

_logger = logging.getLogger(__name__)


class NotebookDeletionStore(Protocol):
    def load_pending(self, context: NotebookContext) -> tuple[NotebookDeletionView, ...]: ...
    def delete_scoped(self, context: NotebookContext, request_id: str) -> None: ...
    def mark_completed(self, context: NotebookContext, request_id: str) -> NotebookDeletionView: ...
    def mark_failed(self, context: NotebookContext, request_id: str, code: str) -> NotebookDeletionView: ...
    def due_requests(self) -> tuple[tuple[str, str, str, str], ...]: ...


@dataclass(frozen=True, slots=True)
class NotebookDeletionResult:
    request_id: str
    status: str
    safe_error_code: str | None = None


class NotebookDeletionWorker:
    def __init__(self, store: NotebookDeletionStore, *, object_delete: Callable[[str], None] | None = None) -> None:
        self._store = store
        self._object_delete = object_delete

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

    def resume_due(self, stop: Event | None = None) -> int:
        """저장소 오류나 재시작으로 끝나지 않은 삭제를 이어 간다. 하나가 깨져도 나머지는 계속한다."""
        count = 0
        for tenant_id, workspace_id, actor_id, request_id in self._store.due_requests():
            if stop is not None and stop.is_set():
                break
            try:
                self.process(NotebookContext(
                    tenant_id, workspace_id, actor_id, request_id, "notebook-deletion-retry",
                ), request_id)
                count += 1
            except Exception:
                _logger.warning("노트북 삭제 재시도 실패 request=%s", request_id)
        return count


class PostgresNotebookDeletionStore:
    """Durable deletion store using the migration-owned scoped SQL function."""

    def __init__(self, store: PostgresCloudStore, object_storage: ObjectStoragePort | None = None) -> None:
        self._store = store
        self._object_storage = object_storage

    def due_requests(self) -> tuple[tuple[str, str, str, str], ...]:
        """다시 시도할 때가 된 요청을 작업공간에 상관없이 찾는다(0097의 좁은 함수만 쓴다)."""
        context = CloudAccessContext(
            "notebook-deletion-retry", "notebook-deletion-retry", "notebook-deletion-retry", "notebook.delete",
        )
        with self._store._transaction(context) as connection:
            rows = connection.execute(
                "SELECT tenant_id,workspace_id,actor_id,request_id FROM due_notebook_deletions(32)",
            ).fetchall()
        return tuple((str(row[0]), str(row[1]), str(row[2]), str(row[3])) for row in rows)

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
        """DB 기록을 지우면서 지울 파일을 같은 거래로 적어 두고, 적어 둔 파일을 지운다.

        current_step='objects'는 「DB는 끝났고 파일만 남음」이다. 그 뒤로는 몇 번을 불러도 파일 단계만 이어 간다.
        """
        scope = (context.tenant_id, context.workspace_id, request_id)
        try:
            with self._store._transaction(self._access(context)) as connection:
                request = connection.execute(
                    "SELECT notebook_id,state,current_step FROM notebook_deletion_requests "
                    "WHERE tenant_id=%s AND workspace_id=%s AND request_id=%s FOR UPDATE", scope,
                ).fetchone()
                if request is None:
                    raise NotebookError("NOTEBOOK_DELETION_NOT_FOUND", 404)
                if str(request[1]) == "completed":
                    return
                if str(request[1]) == "failed":  # 실패로 알린 노트북은 사용자가 다시 요청할 때만 지운다
                    raise NotebookError("NOTEBOOK_DELETION_ENDED", 409)
                if str(request[2]) != "objects":
                    self._delete_records(connection, context, request_id, str(request[0]))
                # 지우다가 서버가 꺼져도 이 시각이 지나면 다시 시도한다.
                connection.execute(
                    "UPDATE notebook_deletion_requests SET attempts=attempts+1,next_attempt_at=now()+interval '1 minute' "
                    "WHERE tenant_id=%s AND workspace_id=%s AND request_id=%s", scope,
                )
                # 미뤄 둔 사이 같은 키로 새 파일이 올라왔으면 그 파일은 지우지 않는다.
                connection.execute(
                    "DELETE FROM notebook_deletion_objects o WHERE o.tenant_id=%s AND o.workspace_id=%s AND o.request_id=%s "
                    "AND EXISTS (SELECT 1 FROM object_records r WHERE r.tenant_id=o.tenant_id "
                    "AND r.workspace_id=o.workspace_id AND o.object_key IN (r.object_key,r.staging_key))", scope,
                )
                keys = [str(row[0]) for row in connection.execute(
                    "SELECT object_key FROM notebook_deletion_objects "
                    "WHERE tenant_id=%s AND workspace_id=%s AND request_id=%s ORDER BY object_key", scope,
                ).fetchall()]
            removed, failure = self._delete_objects(keys)
            if removed:
                with self._store._transaction(self._access(context)) as connection:
                    connection.execute(
                        "DELETE FROM notebook_deletion_objects "
                        "WHERE tenant_id=%s AND workspace_id=%s AND request_id=%s AND object_key=ANY(%s)",
                        (*scope, removed),
                    )
        except CloudDatabaseError as error:
            raise NotebookError("NOTEBOOK_UNAVAILABLE", 503) from error
        if failure is not None:
            raise NotebookError(failure.code, 503 if failure.retryable else 409) from failure

    def _delete_records(self, connection, context: NotebookContext, request_id: str, notebook_id: str) -> None:  # type: ignore[no-untyped-def]
        scope = (context.tenant_id, context.workspace_id, request_id)
        connection.execute(
            "UPDATE notebook_deletion_requests SET state='deleting',current_step='database' "
            "WHERE tenant_id=%s AND workspace_id=%s AND request_id=%s", scope,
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
            (context.tenant_id, context.workspace_id, context.tenant_id, context.workspace_id, notebook_id),
        ).fetchall()
        rows = connection.execute(
            "SELECT object_key FROM delete_notebook_scope(%s,%s,%s) WHERE object_key IS NOT NULL",
            (context.tenant_id, context.workspace_id, notebook_id),
        ).fetchall()
        # 정식 사본과 올릴 때 만든 임시 사본을 모두 적는다.
        finals = {str(row[0]) for row in [*rows, *template_rows]}
        connection.execute(
            "INSERT INTO notebook_deletion_objects (tenant_id,workspace_id,request_id,object_key) "
            "SELECT %s,%s,%s,unnest(%s::text[])",
            (*scope, sorted(finals | {ObjectKeyPolicy.staging_of(key) for key in finals})),
        )
        connection.execute(
            "UPDATE notebook_deletion_requests SET current_step='objects' "
            "WHERE tenant_id=%s AND workspace_id=%s AND request_id=%s", scope,
        )

    def _delete_objects(self, keys: list[str]) -> tuple[list[str], ObjectStorageError | None]:
        """하나가 실패해도 나머지를 지우고, 지운 키와 첫 실패를 돌려준다. 저장소가 멈췄으면 남기고 일찍 끝낸다."""
        removed: list[str] = []
        failure: ObjectStorageError | None = None
        unavailable = 0
        for key in keys:
            try:
                if self._object_storage is None:
                    raise ObjectStorageError("OBJECT_STORAGE_UNAVAILABLE", retryable=True)
                self._object_storage.delete(key)
            except ObjectStorageError as error:
                if error.code != "OBJECT_NOT_FOUND":
                    failure = failure or error
                    unavailable = unavailable + 1 if error.retryable else 0
                    if unavailable == 3:
                        break
                    continue
            unavailable = 0
            removed.append(key)
        return removed, failure

    def mark_completed(self, context: NotebookContext, request_id: str) -> NotebookDeletionView:
        now = datetime.now(timezone.utc)
        return self._mark(context, request_id, (
            "UPDATE notebook_deletion_requests SET state='completed',current_step='completed',"
            "completed_at=coalesce(completed_at,%s),safe_error_code=NULL,next_attempt_at=NULL ", (now,), "",
        ))

    def mark_failed(self, context: NotebookContext, request_id: str, code: str) -> NotebookDeletionView:
        """노트북이 남아 있으면 실패로 끝내고, 이미 지워졌으면 파일을 다시 지우도록 남겨 둔다."""
        view = self._mark(context, request_id, (
            # 1분, 2분, 4분 … 최대 1시간 간격
            "UPDATE notebook_deletion_requests SET safe_error_code=%s,"
            "next_attempt_at=now()+least(interval '1 hour',interval '1 minute'*power(2,least(attempts,7)-1)) ",
            (code,), " AND current_step='objects'",
        ), (
            "UPDATE notebook_deletion_requests SET state='failed',current_step='failed',safe_error_code=%s ",
            (code,), " AND state IN ('accepted','deleting')",
        ), (
            # 같은 요청을 동시에 처리한 다른 쪽이 이미 끝냈거나 전에 실패로 알린 요청이면 그 결과를 그대로 알린다.
            "UPDATE notebook_deletion_requests SET next_attempt_at=next_attempt_at ", (), "",
        ))
        if view.state == "deleting":
            _logger.warning("노트북 삭제 파일 정리 보류 request=%s code=%s attempts=%s", request_id, code, view.attempts)
        return view

    def _mark(self, context: NotebookContext, request_id: str, *updates: tuple[str, tuple, str]) -> NotebookDeletionView:
        """조건에 맞는 첫 갱신만 적용하고 요청의 새 상태를 돌려준다."""
        try:
            with self._store._transaction(self._access(context)) as connection:
                for update, params, condition in updates:
                    row = connection.execute(
                        update + "WHERE tenant_id=%s AND workspace_id=%s AND request_id=%s" + condition +
                        " RETURNING request_id,notebook_id,state,current_step,attempts,safe_error_code,requested_at,completed_at",
                        (*params, context.tenant_id, context.workspace_id, request_id),
                    ).fetchone()
                    if row is not None:
                        return self._view(row)
                raise NotebookError("NOTEBOOK_DELETION_NOT_FOUND", 404)
        except CloudDatabaseError as error:
            raise NotebookError("NOTEBOOK_UNAVAILABLE", 503) from error
