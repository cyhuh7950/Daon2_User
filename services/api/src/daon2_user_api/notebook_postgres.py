"""PostgreSQL Notebook repository with transaction-bound license enforcement."""

from __future__ import annotations

import hashlib
import logging
from dataclasses import replace
from typing import Mapping, cast

from psycopg import Error as PostgresError
from psycopg.types.json import Jsonb

from .cloud_storage import CloudAccessContext, CloudDatabaseError, PostgresCloudStore
from .notebook import (
    NotebookBinding,
    NotebookBindingChangeView,
    NotebookConversationCitation,
    NotebookConversationView,
    NotebookContext,
    NotebookDeletionView,
    NotebookError,
    NotebookHomeView,
    NotebookSelectedContext,
    NotebookSourceDeletionView,
    _selected_context,
)
from .question_external_evidence import external_origin


LOGGER = logging.getLogger(__name__)


def _enforce_creation_if_configured(
    creation_enforcer, connection, tenant_id: str, action: str, quantities: Mapping[str, int],
) -> None:  # type: ignore[no-untyped-def]
    if creation_enforcer is not None:
        creation_enforcer(connection, tenant_id, action, quantities)


class PostgresNotebookRepository:
    _TARGET_QUERIES = {
        "knowledge_context": "SELECT 1 FROM scope_snapshots WHERE tenant_id=%s AND workspace_id=%s AND record_id=%s",
        "conversation_thread": "SELECT 1 FROM conversations WHERE tenant_id=%s AND workspace_id=%s AND record_id=%s",
        "studio_output": "SELECT 1 FROM studio_outputs WHERE tenant_id=%s AND workspace_id=%s AND record_id=%s",
        "output_version": "SELECT 1 FROM output_versions WHERE tenant_id=%s AND workspace_id=%s AND record_id=%s",
        "generation_settings": "SELECT 1 FROM generation_settings_snapshots WHERE tenant_id=%s AND workspace_id=%s AND record_id=%s",
    }
    def __init__(self, store: PostgresCloudStore, *, creation_enforcer=None) -> None:  # type: ignore[no-untyped-def]
        self._store = store
        self._creation_enforcer = creation_enforcer

    @property
    def creation_license_authoritative(self) -> bool:
        return self._creation_enforcer is not None

    @staticmethod
    def _context(context: NotebookContext) -> CloudAccessContext:
        return CloudAccessContext(
            context.tenant_id, context.workspace_id, context.actor_id, "notebook.read_or_write",
        )

    @staticmethod
    def _view(row) -> NotebookHomeView:  # type: ignore[no-untyped-def]
        source_count, output_count = int(row[3]), int(row[4])
        return NotebookHomeView(
            notebook_id=str(row[0]), title=str(row[1]),
            source_count=source_count, output_count=output_count,
            updated_at=row[2].isoformat().replace("+00:00", "Z"),
            status="empty" if source_count == 0 and output_count == 0 else "active",
            etag=f'"notebook:{int(row[5])}"',
        )

    @staticmethod
    def _select(*, current_only: bool = True) -> str:
        return (
            "SELECT n.notebook_id,m.title,m.updated_at,"
            "(SELECT count(*) FROM notebook_bindings b WHERE b.tenant_id=n.tenant_id AND b.workspace_id=n.workspace_id AND b.notebook_id=n.notebook_id AND b.binding_kind='source'),"
            # 산출물 = 예전 스튜디오(연결 기록) + 지금 스튜디오(studio_v2_outputs, 스튜디오 목록과 같은 조건). v2는 연결 기록을 남기지 않는다
            "(SELECT count(*) FROM notebook_bindings b WHERE b.tenant_id=n.tenant_id AND b.workspace_id=n.workspace_id AND b.notebook_id=n.notebook_id AND b.binding_kind='studio_output')"
            "+(SELECT count(*) FROM studio_v2_outputs o WHERE o.tenant_id=n.tenant_id AND o.workspace_id=n.workspace_id AND o.notebook_id=n.notebook_id AND o.deleted_at IS NULL),m.version "
            "FROM notebooks n JOIN notebook_metadata_versions m ON m.tenant_id=n.tenant_id AND m.workspace_id=n.workspace_id AND m.notebook_id=n.notebook_id "
            + ("AND m.is_current=true " if current_only else "")
        )

    def _replay(self, connection, context: NotebookContext, idempotency_key: str, request_fingerprint: str):  # type: ignore[no-untyped-def]
        row = connection.execute(
            "SELECT request_fingerprint,notebook_id,metadata_version FROM notebook_idempotency "
            "WHERE tenant_id=%s AND workspace_id=%s AND actor_id=%s AND idempotency_key=%s",
            (context.tenant_id, context.workspace_id, context.actor_id, idempotency_key),
        ).fetchone()
        if row is None:
            return None
        if str(row[0]) != request_fingerprint:
            raise NotebookError("IDEMPOTENCY_KEY_REUSED", 409)
        result = connection.execute(
            self._select(current_only=False) + "WHERE n.tenant_id=%s AND n.workspace_id=%s AND n.notebook_id=%s AND m.version=%s",
            (context.tenant_id, context.workspace_id, str(row[1]), int(row[2])),
        ).fetchone()
        if result is None:
            raise NotebookError("NOTEBOOK_STATE_INVALID", 503)
        return self._view(result)

    @staticmethod
    def _deletion_view(row) -> NotebookDeletionView:  # type: ignore[no-untyped-def]
        return NotebookDeletionView(str(row[0]), str(row[1]), str(row[2]), str(row[3]), int(row[4]), None if row[5] is None else str(row[5]), row[6], row[7])

    def request_deletion(self, context: NotebookContext, notebook_id: str, *, title_confirmation: str, expected_etag: str, idempotency_key: str, request_fingerprint: str, now) -> tuple[NotebookDeletionView, bool]:  # type: ignore[no-untyped-def]
        try:
            with self._store._transaction(self._context(context)) as connection:
                connection.execute("SELECT pg_advisory_xact_lock(hashtextextended(%s,0))", (f"notebook-delete|{context.tenant_id}|{context.workspace_id}|{notebook_id}",))
                replay = connection.execute("SELECT request_fingerprint,request_id,notebook_id,state,current_step,attempts,safe_error_code,requested_at,completed_at FROM notebook_deletion_requests WHERE tenant_id=%s AND workspace_id=%s AND actor_id=%s AND idempotency_key=%s", (context.tenant_id, context.workspace_id, context.actor_id, idempotency_key)).fetchone()
                if replay is not None:
                    if str(replay[0]) != request_fingerprint: raise NotebookError("IDEMPOTENCY_KEY_REUSED", 409)
                    return self._deletion_view(replay[1:]), True
                row = connection.execute("SELECT m.version,m.title FROM notebooks n JOIN notebook_metadata_versions m ON m.tenant_id=n.tenant_id AND m.workspace_id=n.workspace_id AND m.notebook_id=n.notebook_id AND m.is_current=true WHERE n.tenant_id=%s AND n.workspace_id=%s AND n.notebook_id=%s", (context.tenant_id, context.workspace_id, notebook_id)).fetchone()
                if row is None: raise NotebookError("NOTEBOOK_NOT_FOUND", 404)
                if str(row[1]) != title_confirmation: raise NotebookError("NOTEBOOK_TITLE_CONFIRMATION_MISMATCH", 409)
                if expected_etag != f'"notebook:{int(row[0])}"': raise NotebookError("NOTEBOOK_ETAG_MISMATCH", 412)
                active = connection.execute("SELECT 1 FROM notebook_deletion_requests WHERE tenant_id=%s AND workspace_id=%s AND notebook_id=%s AND state IN ('accepted','deleting')", (context.tenant_id, context.workspace_id, notebook_id)).fetchone()
                if active is not None: raise NotebookError("NOTEBOOK_DELETION_IN_PROGRESS", 409)
                request_id = "notebook-deletion-" + hashlib.sha256(f"{context.tenant_id}|{context.workspace_id}|{notebook_id}|{idempotency_key}".encode()).hexdigest()[:32]
                try:
                    inserted = connection.execute("INSERT INTO notebook_deletion_requests (request_id,tenant_id,workspace_id,notebook_id,actor_id,title_fingerprint,state,current_step,attempts,safe_error_code,requested_at,idempotency_key,expected_version,request_fingerprint) VALUES (%s,%s,%s,%s,%s,%s,'accepted','accepted',0,NULL,%s,%s,%s,%s) RETURNING request_id,notebook_id,state,current_step,attempts,safe_error_code,requested_at,completed_at", (request_id, context.tenant_id, context.workspace_id, notebook_id, context.actor_id, hashlib.sha256(title_confirmation.encode()).hexdigest(), now, idempotency_key, int(row[0]), request_fingerprint)).fetchone()
                except PostgresError as error:
                    if error.sqlstate == "55000" and error.diag.message_primary == "NOTEBOOK_DELETION_IN_PROGRESS":
                        raise NotebookError("NOTEBOOK_DELETION_IN_PROGRESS", 409) from None
                    raise
                connection.execute("INSERT INTO audit_events (event_id,tenant_id,workspace_id,actor_id,action,target_type,target_id,outcome,trace_id,policy_version,after_value,metadata) VALUES (%s,%s,%s,%s,'notebook.deletion_requested','notebook',%s,'succeeded',%s,%s,%s,%s)", ("notebook-audit-" + hashlib.sha256(request_id.encode()).hexdigest()[:24], context.tenant_id, context.workspace_id, context.actor_id, notebook_id, context.trace_id, context.policy_version, Jsonb({"request_id": request_id}), Jsonb({"reason_code": "NOTEBOOK_DELETION_REQUESTED"})))
                return self._deletion_view(inserted), False
        except NotebookError: raise
        except CloudDatabaseError as error: raise NotebookError("NOTEBOOK_UNAVAILABLE", 503) from error

    def get_deletion(self, context: NotebookContext, notebook_id: str, request_id: str) -> NotebookDeletionView:
        try:
            with self._store._transaction(self._context(context)) as connection:
                row = connection.execute("SELECT request_id,notebook_id,state,current_step,attempts,safe_error_code,requested_at,completed_at FROM notebook_deletion_requests WHERE tenant_id=%s AND workspace_id=%s AND notebook_id=%s AND request_id=%s", (context.tenant_id, context.workspace_id, notebook_id, request_id)).fetchone()
                if row is None: raise NotebookError("NOTEBOOK_DELETION_NOT_FOUND", 404)
                return self._deletion_view(row)
        except NotebookError: raise
        except CloudDatabaseError as error: raise NotebookError("NOTEBOOK_UNAVAILABLE", 503) from error

    def create(self, context: NotebookContext, *, title: str, description: str | None, idempotency_key: str, request_fingerprint: str, now) -> tuple[NotebookHomeView, bool]:  # type: ignore[no-untyped-def]
        try:
            with self._store._transaction(self._context(context)) as connection:
                connection.execute(
                    "SELECT pg_advisory_xact_lock(hashtextextended(%s,0))",
                    (f"{context.tenant_id}|{context.workspace_id}|{context.actor_id}|{idempotency_key}",),
                )
                replay = self._replay(connection, context, idempotency_key, request_fingerprint)
                if replay is not None:
                    return replay, True
                _enforce_creation_if_configured(
                    self._creation_enforcer, connection, context.tenant_id,
                    "notebook.create", {"notebooks": 1},
                )
                notebook_id = "notebook-" + hashlib.sha256(
                    f"{context.tenant_id}|{context.workspace_id}|{context.actor_id}|{idempotency_key}".encode()
                ).hexdigest()[:32]
                connection.execute(
                    "INSERT INTO notebooks (tenant_id,workspace_id,notebook_id,created_by,created_at) VALUES (%s,%s,%s,%s,%s)",
                    (context.tenant_id, context.workspace_id, notebook_id, context.actor_id, now),
                )
                connection.execute(
                    "INSERT INTO notebook_metadata_versions (tenant_id,workspace_id,notebook_id,version,title,description,is_current,updated_by,updated_at) VALUES (%s,%s,%s,1,%s,%s,true,%s,%s)",
                    (context.tenant_id, context.workspace_id, notebook_id, title, description, context.actor_id, now),
                )
                connection.execute(
                    "INSERT INTO notebook_activities (tenant_id,workspace_id,notebook_id,sequence,activity_kind,actor_id,occurred_at) VALUES (%s,%s,%s,1,'created',%s,%s)",
                    (context.tenant_id, context.workspace_id, notebook_id, context.actor_id, now),
                )
                connection.execute(
                    "INSERT INTO notebook_idempotency (tenant_id,workspace_id,actor_id,idempotency_key,action,request_fingerprint,notebook_id,metadata_version,created_at) VALUES (%s,%s,%s,%s,'create',%s,%s,1,%s)",
                    (context.tenant_id, context.workspace_id, context.actor_id, idempotency_key, request_fingerprint, notebook_id, now),
                )
                connection.execute(
                    "INSERT INTO audit_events (event_id,tenant_id,workspace_id,actor_id,action,target_type,target_id,outcome,trace_id,policy_version,after_value,metadata) VALUES (%s,%s,%s,%s,'notebook.created','notebook',%s,'succeeded',%s,%s,%s,%s)",
                    (
                        "notebook-audit-" + hashlib.sha256(f"create|{context.tenant_id}|{context.actor_id}|{idempotency_key}".encode()).hexdigest()[:24],
                        context.tenant_id, context.workspace_id, context.actor_id, notebook_id,
                        context.trace_id, context.policy_version,
                        Jsonb({"status": "empty", "metadata_version": 1}),
                        Jsonb({"reason_code": "NOTEBOOK_CREATED"}),
                    ),
                )
                result = connection.execute(
                    self._select() + "WHERE n.tenant_id=%s AND n.workspace_id=%s AND n.notebook_id=%s",
                    (context.tenant_id, context.workspace_id, notebook_id),
                ).fetchone()
                return self._view(result), False
        except NotebookError:
            raise
        except CloudDatabaseError as error:
            LOGGER.error("notebook_create_database_failure code=%s", error.code)
            raise NotebookError("NOTEBOOK_UNAVAILABLE", 503) from error

    def list(self, context: NotebookContext) -> tuple[NotebookHomeView, ...]:
        try:
            with self._store._transaction(self._context(context)) as connection:
                rows = connection.execute(
                    self._select() + "WHERE n.tenant_id=%s AND n.workspace_id=%s ORDER BY m.updated_at DESC,n.notebook_id",
                    (context.tenant_id, context.workspace_id),
                ).fetchall()
            return tuple(self._view(row) for row in rows)
        except CloudDatabaseError as error:
            raise NotebookError("NOTEBOOK_UNAVAILABLE", 503) from error

    def get(self, context: NotebookContext, notebook_id: str) -> NotebookHomeView:
        try:
            with self._store._transaction(self._context(context)) as connection:
                row = connection.execute(
                    self._select() + "WHERE n.tenant_id=%s AND n.workspace_id=%s AND n.notebook_id=%s",
                    (context.tenant_id, context.workspace_id, notebook_id),
                ).fetchone()
            if row is None:
                raise NotebookError("NOTEBOOK_NOT_FOUND", 404)
            return self._view(row)
        except NotebookError:
            raise
        except CloudDatabaseError as error:
            raise NotebookError("NOTEBOOK_UNAVAILABLE", 503) from error

    def bind_verified(self, context: NotebookContext, notebook_id: str, *, binding_kind: str, record_id: str, version_id: str | None, now) -> bool:  # type: ignore[no-untyped-def]
        try:
            with self._store._transaction(self._context(context)) as connection:
                connection.execute(
                    "SELECT pg_advisory_xact_lock(hashtextextended(%s,0))",
                    (f"{context.tenant_id}|{context.workspace_id}|{notebook_id}|binding",),
                )
                notebook = connection.execute(
                    "SELECT 1 FROM notebooks WHERE tenant_id=%s AND workspace_id=%s AND notebook_id=%s",
                    (context.tenant_id, context.workspace_id, notebook_id),
                ).fetchone()
                if notebook is None:
                    raise NotebookError("NOTEBOOK_NOT_FOUND", 404)
                if binding_kind == "source":
                    if version_id is None:
                        raise NotebookError("NOTEBOOK_BINDING_VERSION_ID_INVALID")
                    target = connection.execute(
                        "SELECT 1 FROM sources s JOIN source_versions sv ON sv.tenant_id=s.tenant_id AND sv.workspace_id=s.workspace_id AND sv.source_id=s.record_id "
                        "WHERE s.tenant_id=%s AND s.workspace_id=%s AND s.record_id=%s AND sv.record_id=%s",
                        (context.tenant_id, context.workspace_id, record_id, version_id),
                    ).fetchone()
                else:
                    query = self._TARGET_QUERIES.get(binding_kind)
                    if query is None or version_id is not None:
                        raise NotebookError("NOTEBOOK_BINDING_KIND_INVALID")
                    target = connection.execute(
                        query, (context.tenant_id, context.workspace_id, record_id),
                    ).fetchone()
                if target is None:
                    raise NotebookError("NOTEBOOK_BINDING_TARGET_NOT_FOUND", 404)
                inserted = connection.execute(
                    "INSERT INTO notebook_bindings (tenant_id,workspace_id,notebook_id,binding_kind,record_id,version_id,created_by,created_at) "
                    "VALUES (%s,%s,%s,%s,%s,%s,%s,%s) ON CONFLICT DO NOTHING RETURNING 1",
                    (
                        context.tenant_id, context.workspace_id, notebook_id, binding_kind,
                        record_id, version_id, context.actor_id, now,
                    ),
                ).fetchone()
                if inserted is None:
                    return True
                sequence = int(connection.execute(
                    "SELECT coalesce(max(sequence),0)+1 FROM notebook_activities WHERE tenant_id=%s AND workspace_id=%s AND notebook_id=%s",
                    (context.tenant_id, context.workspace_id, notebook_id),
                ).fetchone()[0])
                connection.execute(
                    "INSERT INTO notebook_activities (tenant_id,workspace_id,notebook_id,sequence,activity_kind,actor_id,occurred_at) VALUES (%s,%s,%s,%s,'context_bound',%s,%s)",
                    (context.tenant_id, context.workspace_id, notebook_id, sequence, context.actor_id, now),
                )
                return False
        except NotebookError:
            raise
        except CloudDatabaseError as error:
            raise NotebookError("NOTEBOOK_UNAVAILABLE", 503) from error

    def _read_exact_context(self, context, notebook_id, *, run_id=None, studio_job_id=None):
        """새 선택 경로만 실제 원장에 결속한다. 기본 조회와 공유 Job GET 정책은 유지한다."""
        from types import SimpleNamespace
        from .notification import NotificationError, _checked_id
        from .notification_events import _completed_event_access, _snapshot_read_scope
        from .question_answering_postgres import PostgresQuestionAnsweringRepository, QuestionContext, QuestionRepositoryError
        from .studio_workspace import StudioContext, StudioError
        from .studio_workspace_postgres import PostgresStudioWorkspaceRepository
        from .authorization import Action

        if run_id is not None and studio_job_id is not None:
            raise NotebookError('INVALID_REQUEST')
        try:
            _checked_id(run_id if run_id is not None else studio_job_id)
        except NotificationError:
            raise NotebookError('INVALID_REQUEST') from None
        conversation = None
        failed_fingerprint = None
        try:
            with self._store._transaction(self._context(context)) as connection:
                active = connection.execute('SELECT 1 FROM notebooks n WHERE tenant_id=%s AND workspace_id=%s '
                    'AND notebook_id=%s AND NOT EXISTS(SELECT 1 FROM notebook_deletion_requests d '
                    'WHERE d.tenant_id=n.tenant_id AND d.workspace_id=n.workspace_id AND d.notebook_id=n.notebook_id '
                    "AND d.state IN ('accepted','deleting','completed'))",
                    (context.tenant_id, context.workspace_id, notebook_id)).fetchone()
                if active is None:
                    raise NotebookError('NOTEBOOK_NOT_FOUND', 404)
                if studio_job_id is not None:
                    job = connection.execute('SELECT request_json FROM studio_generation_jobs WHERE tenant_id=%s '
                        'AND workspace_id=%s AND job_id=%s AND actor_id=%s',
                        (context.tenant_id, context.workspace_id, studio_job_id, context.actor_id)).fetchone()
                    if job is None or not isinstance(job[0], Mapping) or job[0].get('notebook_id') != notebook_id:
                        raise NotebookError('NOTEBOOK_NOT_FOUND', 404)
                    studio_context = StudioContext(context.tenant_id, context.workspace_id, context.actor_id,
                        context.trace_id, context.policy_version, notebook_id=notebook_id)
                    PostgresStudioWorkspaceRepository(self._store)._require_generation_scope(connection, studio_context,
                        tuple(job[0].get('source_version_ids', ())), action=Action.VIEW)
                else:
                    run = connection.execute('SELECT r.state,r.conversation_id,r.canonical_json,r.trace_id '
                        'FROM runs r JOIN notebook_bindings b ON b.tenant_id=r.tenant_id AND b.workspace_id=r.workspace_id '
                        "AND b.binding_kind='conversation_thread' AND b.record_id=r.conversation_id "
                        'AND b.notebook_id=%s WHERE r.tenant_id=%s AND r.workspace_id=%s AND r.record_id=%s AND r.created_by=%s '
                        "AND r.created_at>COALESCE((SELECT k.cleared_at FROM notebook_chat_clears k WHERE k.tenant_id=r.tenant_id AND k.workspace_id=r.workspace_id AND k.notebook_id=%s AND k.user_id=%s),'-infinity'::timestamptz) ",
                        (notebook_id, context.tenant_id, context.workspace_id, run_id, context.actor_id, notebook_id, context.actor_id)).fetchone()
                    if run is None or run[0] not in {'completed', 'failed'}:
                        raise NotebookError('NOTEBOOK_NOT_FOUND', 404)
                    if run[0] == 'failed':
                        failed_fingerprint = run[2].get('request_fingerprint') if isinstance(run[2], Mapping) else None
                        if not isinstance(failed_fingerprint, str):
                            raise NotebookError('NOTEBOOK_NOT_FOUND', 404)
                    else:
                        scope = SimpleNamespace(tenant_id=context.tenant_id, workspace_id=context.workspace_id,
                            actor_id=context.actor_id, trace_id=context.trace_id, policy_version=context.policy_version,
                            notebook_id=notebook_id)
                        with _snapshot_read_scope(connection, scope):
                            target = _completed_event_access(connection, scope,
                                origin_event_id=PostgresQuestionAnsweringRepository._opaque_id('audit', run_id),
                                notebook_id=notebook_id)
                        if target is None or target.actor_id != context.actor_id:
                            raise NotebookError('NOTEBOOK_NOT_FOUND', 404)
                        rows = connection.execute('SELECT rr.record_id,rr.canonical_json,c.record_id,c.canonical_json '
                            'FROM run_results rr LEFT JOIN citations c ON c.tenant_id=rr.tenant_id AND c.workspace_id=rr.workspace_id '
                            'AND c.run_result_id=rr.record_id WHERE rr.tenant_id=%s AND rr.workspace_id=%s AND rr.run_id=%s '
                            'ORDER BY c.record_id', (context.tenant_id, context.workspace_id, run_id)).fetchall()
                        if not rows:
                            raise NotebookError('NOTEBOOK_NOT_FOUND', 404)
                        payload = rows[0][1]
                        citations = tuple(NotebookConversationCitation(str(row[2]), item['source_id'], item['source_version_id'],
                            item['evidence_span_id'], item['page'], item.get('origin', 'raw_source'),
                            item.get('context_item_id', item['source_version_id']),
                            item.get('locator', {'kind':'page','value':str(item['page'])}))
                            for row in rows if row[2] is not None for item in (row[3],))
                        conversation = NotebookConversationView(run[1], run_id, rows[0][0], payload['answer'],
                            payload['insufficient'], citations)
            if failed_fingerprint is not None:
                question_context = QuestionContext(context.tenant_id, context.workspace_id, context.actor_id,
                    context.trace_id, context.policy_version, notebook_id=notebook_id)
                # 기존 엄격 실패 원장 검증을 재사용한다. Object/Provider 호출·쓰기 경로는 없다.
                repository = PostgresQuestionAnsweringRepository(self._store, None)
                if not repository.load_failed_for_replay(question_context, run_id, failed_fingerprint):
                    raise NotebookError('NOTEBOOK_NOT_FOUND', 404)
                raise NotebookError('QUESTION_FAILED', 409)
        except (NotificationError, QuestionRepositoryError, StudioError) as error:
            status = error.http_status if isinstance(error, NotificationError) else error.status
            if status >= 500:
                raise NotebookError('NOTEBOOK_UNAVAILABLE', 503) from None
            raise NotebookError('NOTEBOOK_NOT_FOUND', 404) from None
        except CloudDatabaseError:
            raise NotebookError('NOTEBOOK_UNAVAILABLE', 503) from None
        selected = self.read_selected_context(context, notebook_id)
        if conversation is None:
            return selected
        return replace(selected, conversation=conversation,
            conversation_thread_ids=(conversation.conversation_thread_id,))

    def read_selected_context(self, context: NotebookContext, notebook_id: str, *,
        run_id: str | None = None, studio_job_id: str | None = None,
    ) -> NotebookSelectedContext:
        if run_id is not None or studio_job_id is not None:
            return self._read_exact_context(context, notebook_id, run_id=run_id, studio_job_id=studio_job_id)
        try:
            with self._store._transaction(self._context(context)) as connection:
                notebook = connection.execute(
                    "SELECT 1 FROM notebooks WHERE tenant_id=%s AND workspace_id=%s AND notebook_id=%s",
                    (context.tenant_id, context.workspace_id, notebook_id),
                ).fetchone()
                if notebook is None:
                    raise NotebookError("NOTEBOOK_NOT_FOUND", 404)
                rows = connection.execute(
                    "SELECT binding_kind,record_id,version_id FROM notebook_bindings "
                    "WHERE tenant_id=%s AND workspace_id=%s AND notebook_id=%s "
                    "AND NOT (binding_kind='source' AND EXISTS (SELECT 1 FROM notebook_source_unbindings u "
                    "WHERE u.tenant_id=notebook_bindings.tenant_id AND u.workspace_id=notebook_bindings.workspace_id "
                    "AND u.notebook_id=notebook_bindings.notebook_id AND u.source_id=notebook_bindings.record_id "
                    "AND u.source_version_id=notebook_bindings.version_id)) "
                    "AND NOT (binding_kind='source' AND EXISTS (SELECT 1 FROM deletion_requests dr "
                    "WHERE dr.tenant_id=notebook_bindings.tenant_id AND dr.workspace_id=notebook_bindings.workspace_id "
                    "AND dr.source_id=notebook_bindings.record_id AND dr.source_active=false)) "
                    "AND NOT (binding_kind='source' AND EXISTS (SELECT 1 FROM identity_auth_source_access a "
                    "WHERE a.tenant_id=notebook_bindings.tenant_id AND a.workspace_id=notebook_bindings.workspace_id "
                    "AND a.user_id=%s AND a.source_version_id=notebook_bindings.version_id AND a.allowed=0)) "
                    "ORDER BY binding_kind,created_at,record_id",
                    (context.tenant_id, context.workspace_id, notebook_id, context.actor_id),
                ).fetchall()
                # 최신 완료 대화의 현재 접근 거부/결과 누락을 과거 답변으로 우회하지 않는다.
                # failed/nonterminal binding만 최신 완료 판정에서 제외한다.
                conversation_rows = connection.execute(
                    "SELECT nb.record_id,r.record_id,rr.record_id,rr.canonical_json,c.record_id,c.canonical_json "
                    "FROM notebook_bindings nb JOIN conversations cv ON cv.tenant_id=nb.tenant_id "
                    "AND cv.workspace_id=nb.workspace_id AND cv.record_id=nb.record_id "
                    "JOIN runs r ON r.tenant_id=cv.tenant_id AND r.workspace_id=cv.workspace_id "
                    "AND r.conversation_id=cv.record_id AND r.state='completed' "
                    "JOIN run_results rr ON rr.tenant_id=r.tenant_id AND rr.workspace_id=r.workspace_id "
                    "AND rr.run_id=r.record_id LEFT JOIN citations c ON c.tenant_id=rr.tenant_id "
                    "AND c.workspace_id=rr.workspace_id AND c.run_result_id=rr.record_id "
                    "WHERE nb.tenant_id=%s AND nb.workspace_id=%s AND nb.notebook_id=%s "
                    "AND nb.binding_kind='conversation_thread' AND NOT EXISTS (SELECT 1 "
                    "FROM notebook_bindings newer WHERE newer.tenant_id=nb.tenant_id "
                    "AND newer.workspace_id=nb.workspace_id AND newer.notebook_id=nb.notebook_id "
                    "AND EXISTS (SELECT 1 FROM runs newer_run WHERE newer_run.tenant_id=newer.tenant_id "
                    "AND newer_run.workspace_id=newer.workspace_id AND newer_run.conversation_id=newer.record_id "
                    "AND newer_run.state='completed') "
                    "AND newer.binding_kind='conversation_thread' AND (newer.created_at>nb.created_at "
                    "OR (newer.created_at=nb.created_at AND newer.record_id>nb.record_id))) "
                    "AND NOT EXISTS (SELECT 1 FROM citations blocked_citation JOIN deletion_requests dr ON "
                    "dr.tenant_id=blocked_citation.tenant_id AND dr.workspace_id=blocked_citation.workspace_id "
                    "AND dr.source_id=blocked_citation.canonical_json->>'source_id' AND dr.source_active=false "
                    "WHERE blocked_citation.tenant_id=rr.tenant_id AND blocked_citation.workspace_id=rr.workspace_id "
                    "AND blocked_citation.run_result_id=rr.record_id) "
                    "AND NOT EXISTS (SELECT 1 FROM identity_auth_source_access a "
                    "WHERE a.tenant_id=r.tenant_id AND a.workspace_id=r.workspace_id AND a.user_id=%s AND a.allowed=0 "
                    "AND (a.source_version_id=r.canonical_json->>'source_version_id' "
                    "OR EXISTS (SELECT 1 FROM citations denied_citation WHERE denied_citation.tenant_id=rr.tenant_id "
                    "AND denied_citation.workspace_id=rr.workspace_id AND denied_citation.run_result_id=rr.record_id "
                    "AND denied_citation.source_version_id=a.source_version_id) "
                    "OR EXISTS (SELECT 1 FROM run_snapshots rs JOIN scope_snapshots ss ON ss.tenant_id=rs.tenant_id "
                    "AND ss.workspace_id=rs.workspace_id AND ss.record_id=rs.scope_snapshot_id "
                    "WHERE rs.tenant_id=r.tenant_id AND rs.workspace_id=r.workspace_id AND rs.run_id=r.record_id "
                    "AND (ss.canonical_json->'source_version_ids') ? a.source_version_id))) "
                    "AND r.created_at>COALESCE((SELECT k.cleared_at FROM notebook_chat_clears k WHERE k.tenant_id=r.tenant_id AND k.workspace_id=r.workspace_id AND k.notebook_id=%s AND k.user_id=%s),'-infinity'::timestamptz) "
                    "ORDER BY c.record_id",
                    (context.tenant_id, context.workspace_id, notebook_id, context.actor_id, notebook_id, context.actor_id),
                ).fetchall()
                external_rows = connection.execute(
                    "SELECT citation_id,document_id,document_version_id,block_id,page,work_package_id,document_name FROM question_external_citations "
                    "WHERE tenant_id=%s AND workspace_id=%s AND run_result_id=%s ORDER BY citation_id",
                    (context.tenant_id, context.workspace_id, str(conversation_rows[0][2]))).fetchall() if conversation_rows else []
                binding_version = 1 + int(connection.execute(
                    "SELECT count(*) FROM notebook_source_unbindings WHERE tenant_id=%s AND workspace_id=%s AND notebook_id=%s",
                    (context.tenant_id, context.workspace_id, notebook_id),
                ).fetchone()[0])
                cleanup_scope = ""
                deletion_params = (context.tenant_id, context.workspace_id, notebook_id)
                if connection.execute("SELECT to_regclass('public.source_cleanup_requests')").fetchone()[0] is not None:
                    cleanup_scope = (
                        " OR EXISTS(SELECT 1 FROM source_cleanup_requests c WHERE c.tenant_id=dr.tenant_id "
                        "AND c.workspace_id=dr.workspace_id AND c.request_id=dr.request_id AND c.actor_id=%s AND c.notebook_id=%s "
                        "AND NOT EXISTS(SELECT 1 FROM identity_auth_source_access a WHERE a.tenant_id=c.tenant_id "
                        "AND a.workspace_id=c.workspace_id AND a.user_id=c.actor_id AND a.allowed=0 "
                        "AND a.source_version_id=ANY(c.source_version_ids)))"
                    )
                    deletion_params += (context.actor_id, notebook_id)
                deletion_rows = connection.execute(
                    "SELECT dr.request_id,dr.source_id,dr.state,dr.version,dr.grace_until,"
                    "EXISTS (SELECT 1 FROM legal_holds h WHERE h.tenant_id=dr.tenant_id "
                    "AND h.workspace_id=dr.workspace_id AND h.source_id=dr.source_id AND h.state='active') "
                    "FROM deletion_requests dr WHERE dr.tenant_id=%s AND dr.workspace_id=%s "
                    "AND dr.source_active=false AND (EXISTS (SELECT 1 FROM notebook_bindings b "
                    "WHERE b.tenant_id=dr.tenant_id AND b.workspace_id=dr.workspace_id "
                    "AND b.notebook_id=%s AND b.binding_kind='source' AND b.record_id=dr.source_id "
                    "AND NOT EXISTS (SELECT 1 FROM notebook_source_unbindings u WHERE u.tenant_id=b.tenant_id "
                    "AND u.workspace_id=b.workspace_id AND u.notebook_id=b.notebook_id "
                    "AND u.source_id=b.record_id AND u.source_version_id=b.version_id))" + cleanup_scope + ") ORDER BY dr.request_id",
                    deletion_params,
                ).fetchall()
            bindings = tuple(NotebookBinding(
                context.tenant_id, context.workspace_id, notebook_id,
                str(row[0]), str(row[1]), None if row[2] is None else str(row[2]),
            ) for row in rows)
            conversation = None
            if conversation_rows:
                result_payload = cast(Mapping[str, object], conversation_rows[0][3])
                citations = tuple(
                    NotebookConversationCitation(
                        str(row[4]), str(payload["source_id"]),
                        str(payload["source_version_id"]), str(payload["evidence_span_id"]),
                        int(payload["page"]), str(payload.get("origin", "raw_source")),
                        str(payload.get("context_item_id", payload["source_version_id"])),
                        dict(cast(Mapping[str, str], payload.get(
                            "locator", {"kind": "page", "value": str(payload["page"])},
                        ))),
                    )
                    for row in conversation_rows if row[4] is not None
                    for payload in (cast(Mapping[str, object], row[5]),)
                ) + tuple(
                    NotebookConversationCitation(str(row[0]), str(row[1]), str(row[2]), str(row[3]), int(row[4]), external_origin(row[5]), str(row[5]),
                                                 {"kind": "section", "value": str(row[3])}, str(row[6])[:1024] if row[6] else None)
                    for row in external_rows
                )
                conversation = NotebookConversationView(
                    str(conversation_rows[0][0]), str(conversation_rows[0][1]),
                    str(conversation_rows[0][2]), str(result_payload["answer"]),
                    bool(result_payload["insufficient"]), citations,
                )
                active_sources = {
                    (binding.record_id, binding.version_id)
                    for binding in bindings if binding.binding_kind == "source"
                }
                if any(citation.origin == "raw_source" and
                       (citation.source_id, citation.source_version_id) not in active_sources
                       for citation in citations):
                    conversation = None
            selected = _selected_context(notebook_id, bindings, conversation, binding_version)
            return NotebookSelectedContext(
                notebook_id=selected.notebook_id, sources=selected.sources,
                knowledge_context_ids=selected.knowledge_context_ids,
                conversation_thread_ids=selected.conversation_thread_ids,
                studio_output_ids=selected.studio_output_ids,
                output_version_ids=selected.output_version_ids,
                generation_settings_ids=selected.generation_settings_ids,
                source_deletion_requests=tuple(NotebookSourceDeletionView(
                    str(row[0]), str(row[1]), str(row[2]), int(row[3]), row[4], bool(row[5]),
                ) for row in deletion_rows),
                conversation=selected.conversation, etag=selected.etag,
            )
        except NotebookError:
            raise
        except CloudDatabaseError as error:
            raise NotebookError("NOTEBOOK_UNAVAILABLE", 503) from error

    def unbind_source(self, context: NotebookContext, notebook_id: str, *, source_id: str, source_version_id: str, expected_etag: str, idempotency_key: str, request_fingerprint: str, now) -> tuple[NotebookBindingChangeView, bool]:  # type: ignore[no-untyped-def]
        try:
            with self._store._transaction(self._context(context)) as connection:
                connection.execute("SELECT pg_advisory_xact_lock(hashtextextended(%s,0))", (f"unbind|{context.tenant_id}|{context.workspace_id}|{context.actor_id}|{idempotency_key}",))
                connection.execute("SELECT pg_advisory_xact_lock(hashtextextended(%s,0))", (f"unbind-notebook|{context.tenant_id}|{context.workspace_id}|{notebook_id}",))
                replay = connection.execute(
                    "SELECT request_fingerprint,notebook_id,source_id,source_version_id,binding_version FROM notebook_source_unbinding_idempotency "
                    "WHERE tenant_id=%s AND workspace_id=%s AND actor_id=%s AND idempotency_key=%s",
                    (context.tenant_id, context.workspace_id, context.actor_id, idempotency_key),
                ).fetchone()
                if replay is not None:
                    if str(replay[0]) != request_fingerprint:
                        raise NotebookError("IDEMPOTENCY_KEY_REUSED", 409)
                    return NotebookBindingChangeView(str(replay[1]), str(replay[2]), str(replay[3]), "unbound", f'"notebook-binding:{int(replay[4])}"'), True
                notebook = connection.execute(
                    "SELECT 1 FROM notebooks WHERE tenant_id=%s AND workspace_id=%s AND notebook_id=%s",
                    (context.tenant_id, context.workspace_id, notebook_id),
                ).fetchone()
                if notebook is None:
                    raise NotebookError("NOTEBOOK_NOT_FOUND", 404)
                current_version = 1 + int(connection.execute(
                    "SELECT count(*) FROM notebook_source_unbindings WHERE tenant_id=%s AND workspace_id=%s AND notebook_id=%s",
                    (context.tenant_id, context.workspace_id, notebook_id),
                ).fetchone()[0])
                if expected_etag != f'"notebook-binding:{current_version}"':
                    raise NotebookError("NOTEBOOK_BINDING_ETAG_MISMATCH", 412)
                binding = connection.execute(
                    "SELECT 1 FROM notebook_bindings b WHERE b.tenant_id=%s AND b.workspace_id=%s AND b.notebook_id=%s "
                    "AND b.binding_kind='source' AND b.record_id=%s AND b.version_id=%s "
                    "AND NOT EXISTS (SELECT 1 FROM notebook_source_unbindings u WHERE u.tenant_id=b.tenant_id AND u.workspace_id=b.workspace_id "
                    "AND u.notebook_id=b.notebook_id AND u.source_id=b.record_id AND u.source_version_id=b.version_id)",
                    (context.tenant_id, context.workspace_id, notebook_id, source_id, source_version_id),
                ).fetchone()
                if binding is None:
                    raise NotebookError("NOTEBOOK_BINDING_NOT_FOUND", 404)
                next_version = current_version + 1
                connection.execute(
                    "INSERT INTO notebook_source_unbindings (tenant_id,workspace_id,notebook_id,source_id,source_version_id,binding_version,actor_id,occurred_at) VALUES (%s,%s,%s,%s,%s,%s,%s,%s)",
                    (context.tenant_id, context.workspace_id, notebook_id, source_id, source_version_id, next_version, context.actor_id, now),
                )
                sequence = int(connection.execute(
                    "SELECT coalesce(max(sequence),0)+1 FROM notebook_activities WHERE tenant_id=%s AND workspace_id=%s AND notebook_id=%s",
                    (context.tenant_id, context.workspace_id, notebook_id),
                ).fetchone()[0])
                connection.execute(
                    "INSERT INTO notebook_activities (tenant_id,workspace_id,notebook_id,sequence,activity_kind,actor_id,occurred_at) VALUES (%s,%s,%s,%s,'context_unbound',%s,%s)",
                    (context.tenant_id, context.workspace_id, notebook_id, sequence, context.actor_id, now),
                )
                connection.execute(
                    "INSERT INTO notebook_source_unbinding_idempotency (tenant_id,workspace_id,actor_id,idempotency_key,request_fingerprint,notebook_id,source_id,source_version_id,binding_version,created_at) VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)",
                    (context.tenant_id, context.workspace_id, context.actor_id, idempotency_key, request_fingerprint, notebook_id, source_id, source_version_id, next_version, now),
                )
                connection.execute(
                    "INSERT INTO audit_events (event_id,tenant_id,workspace_id,actor_id,action,target_type,target_id,outcome,trace_id,policy_version,after_value,metadata) VALUES (%s,%s,%s,%s,'notebook.source_unbound','notebook',%s,'succeeded',%s,%s,%s,%s)",
                    ("notebook-audit-" + hashlib.sha256(f"unbind|{context.tenant_id}|{context.actor_id}|{idempotency_key}".encode()).hexdigest()[:24], context.tenant_id, context.workspace_id, context.actor_id, notebook_id, context.trace_id, context.policy_version, Jsonb({"binding_version": next_version}), Jsonb({"reason_code": "NOTEBOOK_SOURCE_UNBOUND"})),
                )
                return NotebookBindingChangeView(notebook_id, source_id, source_version_id, "unbound", f'"notebook-binding:{next_version}"'), False
        except NotebookError:
            raise
        except CloudDatabaseError as error:
            raise NotebookError("NOTEBOOK_UNAVAILABLE", 503) from error

    def update_title(self, context: NotebookContext, notebook_id: str, *, title: str, expected_etag: str, idempotency_key: str, request_fingerprint: str, now) -> tuple[NotebookHomeView, bool]:  # type: ignore[no-untyped-def]
        try:
            with self._store._transaction(self._context(context)) as connection:
                connection.execute(
                    "SELECT pg_advisory_xact_lock(hashtextextended(%s,0))",
                    (f"{context.tenant_id}|{context.workspace_id}|{context.actor_id}|{idempotency_key}",),
                )
                replay = self._replay(connection, context, idempotency_key, request_fingerprint)
                if replay is not None:
                    return replay, True
                row = connection.execute(
                    "SELECT version,description FROM notebook_metadata_versions WHERE tenant_id=%s AND workspace_id=%s AND notebook_id=%s AND is_current=true FOR UPDATE",
                    (context.tenant_id, context.workspace_id, notebook_id),
                ).fetchone()
                if row is None:
                    raise NotebookError("NOTEBOOK_NOT_FOUND", 404)
                version = int(row[0])
                if expected_etag != f'"notebook:{version}"':
                    raise NotebookError("NOTEBOOK_ETAG_MISMATCH", 412)
                connection.execute(
                    "UPDATE notebook_metadata_versions SET is_current=false WHERE tenant_id=%s AND workspace_id=%s AND notebook_id=%s AND version=%s",
                    (context.tenant_id, context.workspace_id, notebook_id, version),
                )
                next_version = version + 1
                connection.execute(
                    "INSERT INTO notebook_metadata_versions (tenant_id,workspace_id,notebook_id,version,title,description,is_current,updated_by,updated_at) VALUES (%s,%s,%s,%s,%s,%s,true,%s,%s)",
                    (context.tenant_id, context.workspace_id, notebook_id, next_version, title, row[1], context.actor_id, now),
                )
                sequence = int(connection.execute(
                    "SELECT coalesce(max(sequence),0)+1 FROM notebook_activities WHERE tenant_id=%s AND workspace_id=%s AND notebook_id=%s",
                    (context.tenant_id, context.workspace_id, notebook_id),
                ).fetchone()[0])
                connection.execute(
                    "INSERT INTO notebook_activities (tenant_id,workspace_id,notebook_id,sequence,activity_kind,actor_id,occurred_at) VALUES (%s,%s,%s,%s,'title_updated',%s,%s)",
                    (context.tenant_id, context.workspace_id, notebook_id, sequence, context.actor_id, now),
                )
                connection.execute(
                    "INSERT INTO notebook_idempotency (tenant_id,workspace_id,actor_id,idempotency_key,action,request_fingerprint,notebook_id,metadata_version,created_at) VALUES (%s,%s,%s,%s,'update_title',%s,%s,%s,%s)",
                    (context.tenant_id, context.workspace_id, context.actor_id, idempotency_key, request_fingerprint, notebook_id, next_version, now),
                )
                connection.execute(
                    "INSERT INTO audit_events (event_id,tenant_id,workspace_id,actor_id,action,target_type,target_id,outcome,trace_id,policy_version,after_value,metadata) "
                    "VALUES (%s,%s,%s,%s,'notebook.title_updated','notebook',%s,'succeeded',%s,%s,%s,%s)",
                    (
                        "notebook-audit-" + hashlib.sha256(
                            f"title|{context.tenant_id}|{context.actor_id}|{idempotency_key}".encode()
                        ).hexdigest()[:24],
                        context.tenant_id, context.workspace_id, context.actor_id, notebook_id,
                        context.trace_id, context.policy_version,
                        Jsonb({"metadata_version": next_version}),
                        Jsonb({"reason_code": "NOTEBOOK_TITLE_UPDATED"}),
                    ),
                )
                result = connection.execute(
                    self._select() + "WHERE n.tenant_id=%s AND n.workspace_id=%s AND n.notebook_id=%s",
                    (context.tenant_id, context.workspace_id, notebook_id),
                ).fetchone()
                return self._view(result), False
        except NotebookError:
            raise
        except CloudDatabaseError as error:
            raise NotebookError("NOTEBOOK_UNAVAILABLE", 503) from error
