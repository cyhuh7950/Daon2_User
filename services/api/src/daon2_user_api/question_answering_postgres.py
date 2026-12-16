"""Workspace-scoped source and Citation content access for question answering."""

from __future__ import annotations

from .open_law_source_access import OpenLawAccessError,require_open_law_source_access
from .open_law_source_import import OpenLawImportError
from .authorization import Action

import hashlib
import json
import re
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Mapping, cast

from psycopg.types.json import Jsonb

from .cloud_storage import CloudAccessContext, CloudDatabaseError, PostgresCloudStore
from .object_queue import ObjectKeyPolicy, ObjectQueueError, ObjectStorageError, ObjectStoragePort
from .answer_process import safe_answer_process
from .data_canon import canonical_json_bytes
from .document_index_postgres import IndexedEvidenceChunk, _source_access_allowed
from .document_processing import text_source_format
from .template_source import is_template_filename
from .text_document_understanding import TEXT_UNDERSTANDING_MAX_BYTES as TEXT_SOURCE_MAX_BYTES  # 텍스트 소스 원문 상한(NB4-F1b, 2 MiB)
from .document_understanding_adapter import DocumentUnderstandingError
from .question_answering import GroundedTextResult, TextModelSelection
from .question_external_evidence import MCP_ORIGIN, RAG_ORIGIN, external_origin
from .schema_revisions import since
from .operations_telemetry import make_cost_receipt, TelemetryUnavailable
from .operations_telemetry_postgres import record_cost_in_transaction


_SAFE_ID = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:-]{0,255}$")


class QuestionRepositoryError(RuntimeError):
    def __init__(self, code: str, *, status: int = 400, retryable: bool = False) -> None:
        self.code = code
        self.status = status
        self.retryable = retryable
        super().__init__(code)


class OpenLawQuestionAccessError(QuestionRepositoryError):
    """현재 연결이 철회된 법령은 일반 응답 fallback으로 소비하지 않는다."""


@dataclass(frozen=True, slots=True)
class QuestionContext:
    tenant_id: str
    workspace_id: str
    actor_id: str
    trace_id: str
    policy_version: str
    notebook_id: str | None = None

    def __post_init__(self) -> None:
        if any(not isinstance(value, str) or not _SAFE_ID.fullmatch(value) for value in (
            self.tenant_id, self.workspace_id, self.actor_id,
            self.trace_id, self.policy_version,
        )) or (self.notebook_id is not None and not _SAFE_ID.fullmatch(self.notebook_id)):
            raise QuestionRepositoryError("QUESTION_CONTEXT_INVALID")


@dataclass(frozen=True, slots=True)
class ReadyQuestionSource:
    source_id: str
    source_version_id: str
    filename: str
    # WO-N9: 질문 색인 한도를 넘어 근거 없이 완료된 XLSX(데이터 집계에만 쓴다).
    aggregation_only: bool = False


@dataclass(frozen=True, slots=True)
class CitationPdfContent:
    source_id: str
    source_version_id: str
    filename: str
    content: bytes
    page_count_hint: int


@dataclass(frozen=True, slots=True)
class CitationContent:
    source_id: str
    source_version_id: str
    filename: str
    content: bytes
    media_type: str


EXTERNAL_RAG_ORIGIN = RAG_ORIGIN


@dataclass(frozen=True, slots=True)
class StoredCitation:
    citation_id: str
    source_id: str
    source_version_id: str
    evidence_span_id: str
    page: int
    origin: str = "raw_source"
    context_item_id: str = ""
    locator: Mapping[str, str] | None = None
    document_name: str | None = field(default=None, metadata={"omit_none": True})


@dataclass(frozen=True, slots=True)
class StoredQuestionAnswer:
    run_id: str
    run_result_id: str
    answer: str
    insufficient: bool
    citations: tuple[StoredCitation, ...]
    provider_kind: str | None = None
    egress_scope: Mapping[str, object] | None = None
    process: Mapping[str, object] | None = None  # 답변 과정(N1-1). 없으면 None


class PostgresQuestionAnsweringRepository:
    @staticmethod
    def bind_knowledge_selections(
        connection, context: QuestionContext, context_sources: tuple[object, ...],
    ) -> tuple[Mapping[str, str | None], ...]:
        """accepted owner의 같은 연결에서만 선택을 결속한다. 연결 commit/close와 원 body 변경은 하지 않는다."""
        return PostgresQuestionAnsweringRepository._knowledge_selections(connection,context,context_sources,write=True)

    @staticmethod
    def _knowledge_selections(
        connection, context: QuestionContext, context_sources: tuple[object, ...], *, write: bool,
    ) -> tuple[Mapping[str, str | None], ...]:
        """replay는 같은 검증을 읽기로만 수행한다. 원 선택을 새 등록/새 Snapshot으로 바꾸지 않는다."""
        from .open_law_source_access import _current_auth_grant
        from .notification_events import _snapshot_read_scope, _website_snapshot_current
        from psycopg import Error
        from psycopg.pq import TransactionStatus
        if (context.notebook_id is None or not isinstance(context_sources,tuple) or len(context_sources)>8):
            raise QuestionRepositoryError('QUESTION_CONTEXT_INVALID')
        identity=connection.execute("SELECT 1 FROM public.identity_memberships m JOIN public.identity_users u ON u.user_id=m.user_id "
            'JOIN public.user_accounts a ON a.tenant_id=m.tenant_id AND a.user_id=m.user_id '
            "WHERE m.tenant_id=%s AND m.user_id=%s AND u.state='active' AND NOT EXISTS("
            'SELECT 1 FROM public.identity_org_tenant_memberships o WHERE o.tenant_id=m.tenant_id '
            "AND o.user_id=m.user_id AND o.state<>'active')",(context.tenant_id,context.actor_id)).fetchone()
        if identity is None:
            raise QuestionRepositoryError('QUESTION_SOURCE_UNAVAILABLE',status=404)
        for prefix in ('notebook-delete','unbind-notebook'):
            connection.execute('SELECT pg_advisory_xact_lock(hashtextextended(%s,0))',
                (f'{prefix}|{context.tenant_id}|{context.workspace_id}|{context.notebook_id}',))
        connection.execute('SELECT pg_advisory_xact_lock(hashtextextended(%s,0))',
            (f'{context.tenant_id}|{context.workspace_id}|{context.notebook_id}|binding',))
        notebook=connection.execute('SELECT 1 FROM public.notebooks n WHERE n.tenant_id=%s AND n.workspace_id=%s AND n.notebook_id=%s '
            'AND NOT EXISTS(SELECT 1 FROM public.notebook_deletion_requests d WHERE d.tenant_id=n.tenant_id '
            "AND d.workspace_id=n.workspace_id AND d.notebook_id=n.notebook_id AND d.state IN ('accepted','deleting','completed'))",
            (context.tenant_id,context.workspace_id,context.notebook_id)).fetchone()
        if notebook is None:
            raise QuestionRepositoryError('QUESTION_SOURCE_UNAVAILABLE',status=404)
        result=[]
        seen=set()
        try:
            _current_auth_grant(context,connection,Action.QUERY)
            _current_auth_grant(context,connection,Action.VIEW)
            for selected in context_sources:
                item={name:getattr(selected,name,None) for name in
                    ('origin','context_item_id','source_id','source_version_id','digest_sha256')}
                if (item['origin'] not in {'raw_source','daon_knowledge'}
                    or any(not isinstance(item[name],str) or not _SAFE_ID.fullmatch(item[name])
                        for name in ('context_item_id','source_id','source_version_id'))):
                    raise QuestionRepositoryError('QUESTION_CONTEXT_INVALID')
                token=(item['origin'],item['context_item_id'],item['source_version_id'])
                if token in seen:
                    raise QuestionRepositoryError('QUESTION_CONTEXT_INVALID')
                seen.add(token)
                connection.execute('SELECT pg_advisory_xact_lock(hashtextextended(%s,0))',
                    (f"retention-source|{context.tenant_id}|{context.workspace_id}|{item['source_id']}",))
                registration=getattr(selected,'knowledge_registration_id',None)
                if item['origin']=='raw_source':
                    if item['context_item_id']!=item['source_id'] or item['digest_sha256'] is not None or registration is not None:
                        raise QuestionRepositoryError('QUESTION_CONTEXT_INVALID')
                    bound=connection.execute('SELECT 1 FROM public.notebook_bindings WHERE tenant_id=%s AND workspace_id=%s '
                        "AND notebook_id=%s AND binding_kind='source' AND record_id=%s AND version_id=%s",
                        (context.tenant_id,context.workspace_id,context.notebook_id,item['source_id'],item['source_version_id'])).fetchone()
                    if bound is None:
                        raise QuestionRepositoryError('QUESTION_SOURCE_UNAVAILABLE',status=404)
                else:
                    if (not isinstance(registration,str) or not _SAFE_ID.fullmatch(registration)
                        or not isinstance(item['digest_sha256'],str) or re.fullmatch('[0-9a-f]{64}',item['digest_sha256']) is None):
                        raise QuestionRepositoryError('QUESTION_CONTEXT_INVALID')
                    if write:
                        locked=connection.execute(
                            'SELECT public.lock_question_knowledge_selection(%s,%s,%s,%s,%s,%s)',
                            (context.tenant_id,context.workspace_id,context.notebook_id,context.actor_id,
                             registration,item['source_version_id'])).fetchone()
                        if locked is None or len(locked)!=1 or type(locked[0]) is not bool:
                            raise QuestionRepositoryError('QUESTION_DATABASE_UNAVAILABLE',status=503,retryable=True)
                        if not locked[0]:
                            raise QuestionRepositoryError('QUESTION_SOURCE_UNAVAILABLE',status=404)
                        # True는 잠금 결과뿐이다. 대기 뒤에도 caller의 동적 QUERY/VIEW를 다시 판정한다.
                        _current_auth_grant(context,connection,Action.QUERY)
                        _current_auth_grant(context,connection,Action.VIEW)
                    # 적격 등록 전체를 먼저 읽는다. ACL/ready 필터로 복수 등록을 단일처럼 숨기지 않는다.
                    rows=connection.execute("""SELECT kr.record_id,sv.source_id,kr.registered_source_version_id,
                      kr.canonical_json->>'package_digest' FROM public.knowledge_registrations kr
                      JOIN public.output_versions ov ON ov.tenant_id=kr.tenant_id AND ov.workspace_id=kr.workspace_id AND ov.record_id=kr.output_version_id
                      JOIN public.source_versions sv ON sv.tenant_id=kr.tenant_id AND sv.workspace_id=kr.workspace_id AND sv.record_id=kr.registered_source_version_id
                      JOIN public.sources s ON s.tenant_id=sv.tenant_id AND s.workspace_id=sv.workspace_id AND s.record_id=sv.source_id
                      WHERE kr.tenant_id=%s AND kr.workspace_id=%s AND kr.canonical_json->>'package_id'=%s
                        AND kr.state='registered' AND ov.state='approved' AND kr.canonical_json->>'authority'='approved'
                        AND kr.canonical_json->>'producer' IN ('daon2','daon2_5','daon3')
                        AND (kr.canonical_json->>'effective_at')::timestamptz<=CURRENT_TIMESTAMP
                        AND (kr.canonical_json->>'expires_at')::timestamptz>CURRENT_TIMESTAMP""",
                        (context.tenant_id,context.workspace_id,item['context_item_id'])).fetchall()
                    if rows!=[(registration,item['source_id'],item['source_version_id'],item['digest_sha256'])]:
                        raise QuestionRepositoryError('QUESTION_SOURCE_UNAVAILABLE',status=404)
                current=connection.execute('SELECT 1 FROM public.source_versions sv JOIN public.sources s '
                    'ON s.tenant_id=sv.tenant_id AND s.workspace_id=sv.workspace_id AND s.record_id=sv.source_id '
                    'WHERE sv.tenant_id=%s AND sv.workspace_id=%s AND sv.source_id=%s AND sv.record_id=%s '
                    'AND NOT EXISTS(SELECT 1 FROM public.deletion_requests d WHERE d.tenant_id=s.tenant_id '
                    'AND d.workspace_id=s.workspace_id AND d.source_id=s.record_id AND d.source_active=false) '
                    'AND NOT EXISTS(SELECT 1 FROM public.notebook_source_unbindings u WHERE u.tenant_id=sv.tenant_id '
                    'AND u.workspace_id=sv.workspace_id AND u.notebook_id=%s AND u.source_id=sv.source_id AND u.source_version_id=sv.record_id)',
                    (context.tenant_id,context.workspace_id,item['source_id'],item['source_version_id'],context.notebook_id)).fetchone()
                if current is None:
                    raise QuestionRepositoryError('QUESTION_SOURCE_UNAVAILABLE',status=404)
                # 미사용 raw 선택의 ready를 새로 강제하지 않는다. 현재 자료 권한과 특별 자료 보호는 그대로 확인한다.
                with _snapshot_read_scope(connection,context):
                    require_open_law_source_access(context,item['source_version_id'],connection,action=Action.QUERY)
                PostgresQuestionAnsweringRepository._require_source_access(connection,context,item['source_version_id'])
                if not _website_snapshot_current(connection,context,item['source_version_id']):
                    raise QuestionRepositoryError('QUESTION_SOURCE_UNAVAILABLE',status=404)
                snapshot_id=None
                if registration is not None:
                    identity_bytes=json.dumps([context.tenant_id,context.workspace_id,context.notebook_id,context.actor_id,registration,item],
                        ensure_ascii=False,sort_keys=True,separators=(',',':'),allow_nan=False).encode('utf-8')
                    suffix=hashlib.sha256(identity_bytes).hexdigest()[:32]
                    scope_id='scope-knowledge-'+suffix
                    snapshot_id='scope-snapshot-knowledge-'+suffix
                    scope_payload={'mode':'daon_priority','source_version_ids':[item['source_version_id']],'items':[item]}
                    for table,record,payload,columns,values in (
                        ('knowledge_scopes',scope_id,scope_payload,(),()),
                        ('scope_snapshots',snapshot_id,{**scope_payload,'knowledge_scope_id':scope_id},('knowledge_scope_id',),(scope_id,))):
                        if write:
                            PostgresQuestionAnsweringRepository._insert_canon(connection,context,table,record,payload,
                                extra_columns=columns,extra_values=values)
                        text,digest=PostgresQuestionAnsweringRepository._snapshot(payload)
                        stored=connection.execute(f'SELECT aggregate_id,version,schema_version,canonical_json,canonical_text,digest_sha256,created_by'
                            +( ',knowledge_scope_id' if table=='scope_snapshots' else '')+f' FROM public.{table} '
                            'WHERE tenant_id=%s AND workspace_id=%s AND record_id=%s',
                            (context.tenant_id,context.workspace_id,record)).fetchone()
                        if stored!=(record,1,1,payload,text,digest,context.actor_id,*values):
                            raise QuestionRepositoryError('IDEMPOTENCY_KEY_REUSED',status=409)
                    inserted=None
                    if write:
                        inserted=connection.execute('INSERT INTO public.notebook_bindings '
                            '(tenant_id,workspace_id,notebook_id,binding_kind,record_id,version_id,created_by,created_at) '
                            "VALUES(%s,%s,%s,'knowledge_context',%s,NULL,%s,CURRENT_TIMESTAMP) ON CONFLICT DO NOTHING RETURNING 1",
                            (context.tenant_id,context.workspace_id,context.notebook_id,snapshot_id,context.actor_id)).fetchone()
                    bound=connection.execute('SELECT created_by,version_id FROM public.notebook_bindings WHERE tenant_id=%s '
                        "AND workspace_id=%s AND notebook_id=%s AND binding_kind='knowledge_context' AND record_id=%s",
                        (context.tenant_id,context.workspace_id,context.notebook_id,snapshot_id)).fetchall()
                    if bound!=[(context.actor_id,None)]:
                        raise QuestionRepositoryError('IDEMPOTENCY_KEY_REUSED',status=409)
                    if inserted is not None:
                        connection.execute('INSERT INTO public.notebook_activities '
                            '(tenant_id,workspace_id,notebook_id,sequence,activity_kind,actor_id,occurred_at) '
                            "SELECT %s,%s,%s,coalesce(max(sequence),0)+1,'context_bound',%s,CURRENT_TIMESTAMP FROM public.notebook_activities "
                            'WHERE tenant_id=%s AND workspace_id=%s AND notebook_id=%s',
                            (context.tenant_id,context.workspace_id,context.notebook_id,context.actor_id,
                             context.tenant_id,context.workspace_id,context.notebook_id))
                result.append({**item,'knowledge_registration_id':registration,'notebook_scope_snapshot_id':snapshot_id})
        except OpenLawAccessError as error:
            cause=error
            visited=set()
            while cause is not None and id(cause) not in visited:
                visited.add(id(cause))
                if isinstance(cause,Error):
                    raise cause from None
                cause=cause.__cause__ or cause.__context__
            if connection.info.transaction_status==TransactionStatus.INERROR:
                raise QuestionRepositoryError('QUESTION_DATABASE_UNAVAILABLE',status=503)
            raise OpenLawQuestionAccessError('QUESTION_SOURCE_UNAVAILABLE',status=404) from None
        return tuple(result)

    @staticmethod
    def _require_source_access(connection, context, source_version_id):
        if not _source_access_allowed(connection, context, source_version_id):
            raise QuestionRepositoryError('QUESTION_SOURCE_UNAVAILABLE', status=404)

    def revalidate_open_law_sources(self, context, versions):
        try:
            with self._cloud_store._transaction(self._cloud_context(context,'question.read')) as connection:
                for version in versions:
                    require_open_law_source_access(context,version,connection,action=Action.QUERY)
                    self._require_source_access(connection,context,version)
        except OpenLawAccessError:raise QuestionRepositoryError('QUESTION_SOURCE_UNAVAILABLE',status=404) from None
        except CloudDatabaseError as error:
            raise QuestionRepositoryError('QUESTION_DATABASE_UNAVAILABLE',status=503,retryable=error.retryable) from None

    def __init__(self, cloud_store: PostgresCloudStore, object_storage: ObjectStoragePort, *, open_law_text_reader=None) -> None:
        self._cloud_store = cloud_store
        self._object_storage = object_storage
        self._open_law_text_reader = open_law_text_reader

    def _read_open_law_text(self, context, version_id, original, evidence):
        try:
            with self._cloud_store._transaction(self._cloud_context(context, 'citation.read')) as connection:
                row = connection.execute('SELECT canonical_json FROM source_versions WHERE tenant_id=%s AND workspace_id=%s AND record_id=%s',
                    (context.tenant_id, context.workspace_id, version_id)).fetchone()
                if row is None or not isinstance(row[0], dict):
                    raise QuestionRepositoryError('CITATION_CONTENT_UNAVAILABLE', status=404)
                if row[0].get('origin_kind') != 'mcp_open_law':
                    return None
                require_open_law_source_access(context, version_id, connection)
                if not callable(self._open_law_text_reader):
                    raise QuestionRepositoryError('CITATION_CONTENT_UNAVAILABLE', status=503)
                raw = self._open_law_text_reader(context, str(original[5]), str(original[6]), int(original[7]))
                if (not isinstance(raw, bytes) or not 0 < len(raw) <= 524288
                        or len(raw) != int(original[7]) or hashlib.sha256(raw).hexdigest() != str(original[6])):
                    raise ValueError
                text = raw.decode('utf-8', errors='strict')
                start, end = evidence.get('start'), evidence.get('end')
                if (type(start) is not int or type(end) is not int or not 0 <= start < end <= len(text)
                        or text[start:end] != evidence.get('text') or evidence.get('page') != 1):
                    raise ValueError
                require_open_law_source_access(context, version_id, connection)
                return raw
        except OpenLawAccessError:
            raise QuestionRepositoryError('CITATION_CONTENT_UNAVAILABLE', status=404) from None
        except OpenLawImportError:
            raise QuestionRepositoryError('CITATION_CONTENT_UNAVAILABLE', status=503) from None
        except (ValueError, UnicodeError):
            raise QuestionRepositoryError('CITATION_CONTENT_UNAVAILABLE', status=409) from None

    @staticmethod
    def _cloud_context(context: QuestionContext, capability: str) -> CloudAccessContext:
        return CloudAccessContext(
            context.tenant_id, context.workspace_id, context.actor_id, capability,
        )

    @staticmethod
    def _opaque_id(prefix: str, *values: str) -> str:
        digest = hashlib.sha256("|".join(values).encode("utf-8")).hexdigest()[:32]
        return f"{prefix}-{digest}"

    @staticmethod
    def _snapshot(payload: Mapping[str, object]) -> tuple[str, str]:
        text = canonical_json_bytes(payload).decode("utf-8")
        return text, hashlib.sha256(text.encode("utf-8")).hexdigest()

    @staticmethod
    def _replay_egress_scope(
        selection: TextModelSelection, frozen_scope: object,
    ) -> Mapping[str, object] | None:
        if selection.provider_kind != "external_api" or not isinstance(frozen_scope, Mapping):
            return None
        return {
            "classification": frozen_scope.get("classification"),
            "destination": frozen_scope.get("destination"),
            "masking_required": frozen_scope.get("masking_required"),
            "max_bytes": frozen_scope.get("payload_bytes"),
            "redaction_required": frozen_scope.get("redaction_required"),
        }

    @staticmethod
    def _run_canonical_payload(
        *, question: str, source_id: str | None, source_version_id: str | None,
        context_mode: str, request_fingerprint: str | None,
        selection: TextModelSelection, frozen_scope: object,
    ) -> Mapping[str, object]:
        return {
            "question": question,
            "source_id": source_id,
            "source_version_id": source_version_id,
            "context_mode": context_mode,
            "request_fingerprint": request_fingerprint,
            "provider_kind": selection.provider_kind,
            "connection_id": selection.connection_id,
            "provider_code": selection.provider_code,
            "model_id": selection.model_id,
            "credential_version": selection.credential_version,
            "default_version": selection.binding_version,
            "catalog_version": selection.catalog_version,
            "routing_owner": selection.routing_owner,
            "daon_fallback_allowed": selection.daon_fallback_allowed,
            "egress_scope": PostgresQuestionAnsweringRepository._replay_egress_scope(
                selection, frozen_scope,
            ),
            "frozen_routing_context": frozen_scope,
        }

    @staticmethod
    def _insert_canon(
        connection, context: QuestionContext, table: str, record_id: str,
        payload: Mapping[str, object], *, extra_columns: tuple[str, ...] = (),
        extra_values: tuple[object, ...] = (), state: str | None = None,
    ) -> None:
        text, digest = PostgresQuestionAnsweringRepository._snapshot(payload)
        columns = (
            "tenant_id", "workspace_id", "record_id", "aggregate_id", "version",
            "schema_version", "canonical_json", "canonical_text", "digest_sha256",
            *(("state",) if state is not None else ()), "created_by", "trace_id",
            *extra_columns,
        )
        values: tuple[object, ...] = (
            context.tenant_id, context.workspace_id, record_id, record_id, 1, 1,
            Jsonb(dict(payload)), text, digest,
            *((state,) if state is not None else ()), context.actor_id, context.trace_id,
            *extra_values,
        )
        placeholders = ",".join(("%s",) * len(columns))
        connection.execute(
            f"INSERT INTO {table} ({','.join(columns)}) VALUES ({placeholders}) "
            "ON CONFLICT (tenant_id,workspace_id,record_id) DO NOTHING",
            values,
        )

    @staticmethod
    def _transition(
        connection, context: QuestionContext, run_id: str,
        version: int, target: str,
    ) -> int:
        transition_id = PostgresQuestionAnsweringRepository._opaque_id(
            "tr", run_id, target, str(version),
        )
        row = connection.execute(
            "SELECT state,version,outcome,error_code FROM transition_canon_state"
            "(%s,%s,%s,%s,%s,%s,%s,%s)",
            (
                "Run", run_id, version, target, transition_id,
                f"QUESTION_{target.upper()}", context.trace_id, context.policy_version,
            ),
        ).fetchone()
        if row is None or str(row[2]) != "succeeded" or row[1] is None:
            raise QuestionRepositoryError("QUESTION_CANON_TRANSITION_INVALID", status=409)
        return int(row[1])

    def _row(
        self, context: QuestionContext, source_id: str, source_version_id: str,
        capability: str, *, require_notebook_binding: bool = False,
    ) -> tuple[object, ...]:
        if not _SAFE_ID.fullmatch(source_id) or not _SAFE_ID.fullmatch(source_version_id):
            raise QuestionRepositoryError("QUESTION_SOURCE_UNAVAILABLE", status=404)
        try:
            with self._cloud_store._transaction(
                self._cloud_context(context, capability),
            ) as connection:
                notebook_clause = (
                    " AND EXISTS (SELECT 1 FROM notebook_bindings nb WHERE "
                    "nb.tenant_id=sv.tenant_id AND nb.workspace_id=sv.workspace_id "
                    "AND nb.notebook_id=%s AND nb.binding_kind='source' "
                    "AND nb.record_id=sv.source_id AND nb.version_id=sv.record_id "
                    "AND NOT EXISTS (SELECT 1 FROM notebook_source_unbindings u WHERE "
                    "u.tenant_id=nb.tenant_id AND u.workspace_id=nb.workspace_id "
                    "AND u.notebook_id=nb.notebook_id AND u.source_id=nb.record_id "
                    "AND u.source_version_id=nb.version_id))"
                    if require_notebook_binding and context.notebook_id is not None else ""
                )
                row = connection.execute(
                    "SELECT s.record_id,sv.record_id,s.state,sv.canonical_json->>'filename',"
                    "o.object_id,o.object_key,o.digest_sha256,o.byte_size,o.content_type,o.status "
                    "FROM sources s JOIN source_versions sv ON "
                    "sv.tenant_id=s.tenant_id AND sv.workspace_id=s.workspace_id "
                    "AND sv.source_id=s.record_id JOIN object_records o ON "
                    "o.tenant_id=sv.tenant_id AND o.workspace_id=sv.workspace_id "
                    "AND o.object_id=sv.object_id WHERE s.record_id=%s AND sv.record_id=%s "
                    "AND s.state='ready' AND o.status='completed' "
                    "AND EXISTS (SELECT 1 FROM index_versions iv WHERE "
                    "iv.tenant_id=sv.tenant_id AND iv.workspace_id=sv.workspace_id "
                    "AND iv.source_version_id=sv.record_id) AND NOT EXISTS ("
                    "SELECT 1 FROM source_versions newer WHERE newer.tenant_id=sv.tenant_id "
                    "AND newer.workspace_id=sv.workspace_id AND newer.source_id=sv.source_id "
                    "AND newer.version>sv.version) AND NOT EXISTS (SELECT 1 FROM deletion_requests dr "
                    "WHERE dr.tenant_id=s.tenant_id AND dr.workspace_id=s.workspace_id "
                    "AND dr.source_id=s.record_id AND dr.source_active=false)" + notebook_clause,
                    (source_id, source_version_id, context.notebook_id)
                    if notebook_clause else (source_id, source_version_id),
                ).fetchone()
                if row is not None:
                    require_open_law_source_access(context,source_version_id,connection,action=Action.QUERY if capability=='question.read' else Action.VIEW)
                    self._require_source_access(connection,context,source_version_id)
        except OpenLawAccessError:
            raise OpenLawQuestionAccessError('QUESTION_SOURCE_UNAVAILABLE',status=404) from None
        except CloudDatabaseError as error:
            raise QuestionRepositoryError(
                "QUESTION_DATABASE_UNAVAILABLE", status=503, retryable=error.retryable,
            ) from None
        if row is None:
            raise QuestionRepositoryError("QUESTION_SOURCE_UNAVAILABLE", status=404)
        return cast(tuple[object, ...], row)

    @staticmethod
    def _external_citations(connection, context: QuestionContext, run_result_ids: list[str]) -> dict[str, tuple[StoredCitation, ...]]:
        rows = connection.execute(
            "SELECT run_result_id,citation_id,document_id,document_version_id,block_id,page,work_package_id,document_name FROM question_external_citations "
            "WHERE tenant_id=%s AND workspace_id=%s AND run_result_id=ANY(%s) ORDER BY citation_id",
            (context.tenant_id, context.workspace_id, run_result_ids)).fetchall()
        grouped: dict[str, list[StoredCitation]] = {}
        for row in rows:
            grouped.setdefault(str(row[0]), []).append(StoredCitation(
                str(row[1]), str(row[2]), str(row[3]), str(row[4]), int(row[5]), external_origin(row[6]), str(row[6]), {"kind": "section", "value": str(row[4])}, str(row[7])[:1024] if row[7] else None))
        return {key: tuple(value) for key, value in grouped.items()}

    def _read_external_citation(self, context: QuestionContext, citation_id: str) -> tuple[CitationContent, dict[str, str]]:
        try:
            with self._cloud_store._transaction(self._cloud_context(context, "citation.read")) as connection:
                row = connection.execute(
                    "SELECT project_name,work_package_name,document_name,page,body,block_id,document_id,document_version_id,work_package_id,retrieved_at FROM question_external_citations "
                    "WHERE tenant_id=%s AND workspace_id=%s AND citation_id=%s AND notebook_id=%s",
                    (context.tenant_id, context.workspace_id, citation_id, context.notebook_id)).fetchone()
        except CloudDatabaseError as error:
            raise QuestionRepositoryError("CITATION_CONTENT_UNAVAILABLE", status=503, retryable=error.retryable) from None
        if row is None:
            raise QuestionRepositoryError("CITATION_CONTENT_UNAVAILABLE", status=404)
        if external_origin(row[8]) == MCP_ORIGIN:
            heading = f"MCP: {row[0]}\n도구: {str(row[2] or '').rpartition(' · ')[2]}\n받은 시각: {row[9].isoformat(timespec='seconds')}\n\n"
            return (CitationContent(str(row[6]), str(row[7]), "mcp-result.txt", (heading + str(row[4])).encode("utf-8"), "text/plain"),
                    {"kind": "section", "value": str(row[5])})
        heading = f"프로젝트: {row[0]}\n업무 패키지: {row[1]}\n문서: {row[2] or row[6]}\n페이지: {row[3]}\n\n"
        return (CitationContent(str(row[6]), str(row[7]), "approved-knowledge.txt", (heading + str(row[4])).encode("utf-8"), "text/plain"),
                {"kind": "section", "value": str(row[5])})

    def load_completed(
        self, context: QuestionContext, run_id: str,
    ) -> StoredQuestionAnswer | None:
        if not _SAFE_ID.fullmatch(run_id):
            raise QuestionRepositoryError("QUESTION_RESULT_INVALID")
        try:
            with self._cloud_store._transaction(
                self._cloud_context(context, "question.read"),
            ) as connection:
                notebook_clause = (
                    " AND EXISTS (SELECT 1 FROM notebook_bindings nb WHERE "
                    "nb.tenant_id=r.tenant_id AND nb.workspace_id=r.workspace_id "
                    "AND nb.notebook_id=%s AND nb.binding_kind='conversation_thread' "
                    "AND nb.record_id=r.conversation_id)"
                    if context.notebook_id is not None else ""
                )
                params: tuple[object, ...] = (
                    (run_id, context.notebook_id)
                    if context.notebook_id is not None else (run_id,)
                )
                rows = connection.execute(
                    "SELECT rr.record_id,rr.canonical_json,c.record_id,c.canonical_json,"
                    "r.canonical_json->>'provider_kind',r.canonical_json->'egress_scope' "
                    "FROM runs r JOIN run_results rr ON rr.tenant_id=r.tenant_id "
                    "AND rr.workspace_id=r.workspace_id AND rr.run_id=r.record_id "
                    "LEFT JOIN citations c ON c.tenant_id=rr.tenant_id "
                    "AND c.workspace_id=rr.workspace_id AND c.run_result_id=rr.record_id "
                    "WHERE r.record_id=%s AND r.state='completed' AND NOT EXISTS (SELECT 1 FROM citations blocked_citation "
                    "JOIN deletion_requests dr ON dr.tenant_id=blocked_citation.tenant_id "
                    "AND dr.workspace_id=blocked_citation.workspace_id "
                    "AND dr.source_id=blocked_citation.canonical_json->>'source_id' AND dr.source_active=false "
                    "WHERE blocked_citation.tenant_id=rr.tenant_id AND blocked_citation.workspace_id=rr.workspace_id "
                    "AND blocked_citation.run_result_id=rr.record_id)" + notebook_clause
                    + " ORDER BY c.record_id",
                    params,
                ).fetchall()
                external = (self._external_citations(connection, context, [str(rows[0][0])])
                            if rows and context.notebook_id is not None else {})
        except CloudDatabaseError as error:
            raise QuestionRepositoryError(
                "QUESTION_DATABASE_UNAVAILABLE", status=503, retryable=error.retryable,
            ) from None
        if not rows:
            return None
        try:
            result_payload = cast(Mapping[str, object], rows[0][1])
            citations = tuple(
                StoredCitation(
                    str(row[2]), str(cast(Mapping[str, object], row[3])["source_id"]),
                    str(cast(Mapping[str, object], row[3])["source_version_id"]),
                    str(cast(Mapping[str, object], row[3])["evidence_span_id"]),
                    int(cast(Mapping[str, object], row[3])["page"]),
                    str(cast(Mapping[str, object], row[3]).get("origin", "raw_source")),
                    str(cast(Mapping[str, object], row[3]).get(
                        "context_item_id",
                        cast(Mapping[str, object], row[3])["source_version_id"],
                    )),
                    cast(
                        Mapping[str, str],
                        cast(Mapping[str, object], row[3]).get(
                            "locator",
                            {"kind": "page", "value": str(
                                cast(Mapping[str, object], row[3])["page"]
                            )},
                        ),
                    ),
                )
                for row in rows if row[2] is not None and row[3] is not None
            )
            return StoredQuestionAnswer(
                run_id, str(rows[0][0]), str(result_payload["answer"]),
                bool(result_payload["insufficient"]), (*citations, *external.get(str(rows[0][0]), ())),
                str(rows[0][4]) if rows[0][4] is not None else None,
                cast(Mapping[str, object], rows[0][5]) if rows[0][5] is not None else None,
                safe_answer_process(result_payload.get("process")),
            )
        except (KeyError, TypeError, ValueError):
            raise QuestionRepositoryError("QUESTION_RESULT_INVALID", status=500) from None

    def load_completed_for_replay(
        self, context: QuestionContext, run_id: str, request_fingerprint: str,
    ) -> StoredQuestionAnswer | None:
        if not _SAFE_ID.fullmatch(run_id) or not re.fullmatch(r"sha256:[0-9a-f]{64}", request_fingerprint):
            raise QuestionRepositoryError("QUESTION_RESULT_INVALID")
        try:
            with self._cloud_store._transaction(
                self._cloud_context(context, "question.read"),
            ) as connection:
                row = connection.execute(
                    "SELECT r.canonical_json->>'request_fingerprint',EXISTS ("
                    "SELECT 1 FROM notebook_bindings nb WHERE nb.tenant_id=r.tenant_id "
                    "AND nb.workspace_id=r.workspace_id AND nb.notebook_id=%s "
                    "AND nb.binding_kind='conversation_thread' AND nb.record_id=r.conversation_id) "
                    "FROM runs r WHERE r.record_id=%s AND r.state='completed'",
                    (context.notebook_id, run_id),
                ).fetchone()
        except CloudDatabaseError as error:
            raise QuestionRepositoryError(
                "QUESTION_DATABASE_UNAVAILABLE", status=503, retryable=error.retryable,
            ) from None
        if row is None:
            return None
        if row[1] is not True:
            raise QuestionRepositoryError("NOTEBOOK_NOT_FOUND", status=404)
        stored_fingerprint = row[0]
        if not isinstance(stored_fingerprint, str):
            raise QuestionRepositoryError("QUESTION_REPLAY_UNAVAILABLE", status=409)
        if stored_fingerprint != request_fingerprint:
            raise QuestionRepositoryError("IDEMPOTENCY_KEY_REUSED", status=409)
        result = self.load_completed(context, run_id)
        if result is None:
            raise QuestionRepositoryError("QUESTION_RESULT_INVALID", status=500)
        if result.provider_kind not in {"external_api", "server_internal", "local_runtime"}:
            raise QuestionRepositoryError("QUESTION_REPLAY_UNAVAILABLE", status=409)
        if result.provider_kind == "external_api" and not isinstance(result.egress_scope, Mapping):
            raise QuestionRepositoryError("QUESTION_REPLAY_UNAVAILABLE", status=409)
        return result

    def load_failed_for_replay(
        self, context: QuestionContext, run_id: str, request_fingerprint: str,
    ) -> bool:
        """확정 failed 원장의 결속과 현재 접근을 같은 읽기 Tx에서 확인한다. 쓰기/재실행은 없다."""
        from .open_law_source_access import _current_auth_grant
        from .notification_events import _completed_event_access, _snapshot_read_scope
        from .notification import NotificationError
        from psycopg import Error
        from psycopg.pq import TransactionStatus

        if (not isinstance(run_id,str) or not _SAFE_ID.fullmatch(run_id)
            or not isinstance(request_fingerprint,str) or not re.fullmatch(r'sha256:[0-9a-f]{64}',request_fingerprint)):
            raise QuestionRepositoryError('QUESTION_RESULT_INVALID')
        try:
            with self._cloud_store._transaction(self._cloud_context(context,'question.read')) as connection:
                run=connection.execute('SELECT state,version,created_by,trace_id,canonical_json,conversation_id '
                    'FROM runs WHERE tenant_id=%s AND workspace_id=%s AND record_id=%s',
                    (context.tenant_id,context.workspace_id,run_id)).fetchone()
                if run is None:
                    return False
                if run[2]!=context.actor_id:
                    raise QuestionRepositoryError('QUESTION_SOURCE_UNAVAILABLE',status=404)
                payload=run[4]
                if not isinstance(payload,Mapping) or not isinstance(payload.get('request_fingerprint'),str):
                    raise QuestionRepositoryError('QUESTION_REPLAY_UNAVAILABLE',status=409)
                if payload['request_fingerprint']!=request_fingerprint:
                    raise QuestionRepositoryError('IDEMPOTENCY_KEY_REUSED',status=409)
                if run[0]!='failed':
                    return False
                mode=payload.get('context_mode')
                general=mode=='general_ungrounded'
                source,version=payload.get('source_id'),payload.get('source_version_id')
                frozen=payload.get('frozen_routing_context')
                if (not isinstance(mode,str) or mode not in {'raw_only','general_ungrounded'} or int(run[1])<2
                    or (general and (source is not None or version is not None
                        or 'source_id' not in payload or 'source_version_id' not in payload))
                    or (not general and any(not isinstance(v,str) or not _SAFE_ID.fullmatch(v) for v in (source,version)))
                    or not isinstance(frozen,Mapping)
                    or any(not isinstance(frozen.get(k),str) or not re.fullmatch(r'sha256:[0-9a-f]{64}',frozen[k])
                        for k in ('fingerprint','payload_fingerprint'))
                    or any(payload.get(k)!=frozen.get(k) for k in (
                        'provider_kind','connection_id','provider_code','model_id','credential_version',
                        'default_version','catalog_version','routing_owner','daon_fallback_allowed'))):
                    raise QuestionRepositoryError('QUESTION_REPLAY_UNAVAILABLE',status=409)
                conversation=self._opaque_id('conversation',run_id)
                bound=connection.execute('SELECT 1 FROM conversations c JOIN notebook_bindings b '
                    'ON b.tenant_id=c.tenant_id AND b.workspace_id=c.workspace_id AND b.record_id=c.record_id '
                    "AND b.binding_kind='conversation_thread' WHERE c.tenant_id=%s AND c.workspace_id=%s "
                    'AND c.record_id=%s AND c.created_by=%s AND c.trace_id=%s AND b.created_by=c.created_by '
                    'AND b.notebook_id=%s AND c.canonical_json=%s',
                    (context.tenant_id,context.workspace_id,conversation,context.actor_id,run[3],context.notebook_id,
                     Jsonb({'current_run_id':run_id,'current_run_result_id':self._opaque_id('run-result',run_id)}))).fetchone()
                if bound is None or run[5]!=conversation:
                    raise QuestionRepositoryError('NOTEBOOK_NOT_FOUND',status=404)
                origin=self._opaque_id('tr',run_id,'failed',str(int(run[1])-1))
                # 원사건의 trace/policy/버전끼리 대조한다. 현재 trace/xmin을 과거 사건에 요구하지 않는다.
                transition=connection.execute('SELECT t.policy_version FROM canon_state_transitions t '
                    'JOIN canon_transition_attempts p ON p.tenant_id=t.tenant_id AND p.workspace_id=t.workspace_id '
                    "AND p.entity_type='Run' AND p.record_id=t.record_id AND p.attempt_id=t.transition_id "
                    'JOIN audit_events a ON a.tenant_id=t.tenant_id AND a.workspace_id=t.workspace_id AND a.event_id=t.transition_id '
                    "WHERE t.tenant_id=%s AND t.workspace_id=%s AND t.entity_type='Run' AND t.record_id=%s "
                    "AND t.transition_id=%s AND t.transition_version=%s AND t.actor_id=%s AND t.trace_id=%s "
                    "AND t.target_state='failed' AND t.source_state IN ('accepted','planning','retrieving','generating','validating') "
                    "AND t.reason_code='QUESTION_FAILED' AND p.actor_id=t.actor_id AND p.trace_id=t.trace_id "
                    'AND p.policy_version=t.policy_version AND p.source_state=t.source_state '
                    "AND p.target_state='failed' AND p.reason_code=t.reason_code AND p.safe_error_code IS NULL "
                    "AND p.outcome='succeeded' AND p.result_state='failed' AND p.result_version=t.transition_version "
                    'AND p.expected_version=t.transition_version-1 AND p.current_version=p.expected_version '
                    "AND a.actor_id=t.actor_id AND a.action='canon.transition' AND a.target_type='Run' "
                    "AND a.target_id=t.record_id AND a.outcome='succeeded' AND a.trace_id=t.trace_id AND a.policy_version=t.policy_version "
                    "AND a.before_value=jsonb_build_object('state',t.source_state,'version',t.transition_version-1) "
                    "AND a.after_value=jsonb_build_object('state','failed','version',t.transition_version) "
                    "AND a.metadata=jsonb_build_object('attempt_id',t.transition_id,'reason_code','QUESTION_FAILED')",
                    (context.tenant_id,context.workspace_id,run_id,origin,run[1],context.actor_id,run[3])).fetchone()
                if transition is None:
                    raise QuestionRepositoryError('QUESTION_REPLAY_UNAVAILABLE',status=409)
                snapshot=connection.execute('SELECT rs.record_id,rs.scope_snapshot_id,rs.routing_policy_version_id,'
                    'rs.created_by,rs.trace_id,rs.canonical_json,s.knowledge_scope_id,s.created_by,s.trace_id,'
                    's.canonical_json,k.canonical_json FROM run_snapshots rs JOIN scope_snapshots s '
                    'ON s.tenant_id=rs.tenant_id AND s.workspace_id=rs.workspace_id AND s.record_id=rs.scope_snapshot_id '
                    'JOIN knowledge_scopes k ON k.tenant_id=s.tenant_id AND k.workspace_id=s.workspace_id '
                    'AND k.record_id=s.knowledge_scope_id WHERE rs.tenant_id=%s AND rs.workspace_id=%s AND rs.run_id=%s',
                    (context.tenant_id,context.workspace_id,run_id)).fetchone()
                scope=snapshot[9] if snapshot is not None else None
                items=scope.get('items') if isinstance(scope,Mapping) else None
                if not isinstance(items,list) or (general and items) or (not general and not 1<=len(items)<=8):
                    raise QuestionRepositoryError('QUESTION_REPLAY_UNAVAILABLE',status=409)
                for item in items:
                    if (not isinstance(item,Mapping) or set(item)!={'origin','context_item_id','source_id','source_version_id','digest_sha256'}
                        or item.get('origin')!='raw_source' or item.get('context_item_id')!=item.get('source_id')
                        or item.get('digest_sha256') is not None
                        or any(not isinstance(item.get(k),str) or not _SAFE_ID.fullmatch(item[k]) for k in ('source_id','source_version_id'))):
                        raise QuestionRepositoryError('QUESTION_REPLAY_UNAVAILABLE',status=409)
                if not general and ((items[0]['source_id'],items[0]['source_version_id'])!=(source,version)
                    or len({(item['source_id'],item['source_version_id']) for item in items})!=len(items)):
                    raise QuestionRepositoryError('QUESTION_REPLAY_UNAVAILABLE',status=409)
                versions=[item['source_version_id'] for item in items]
                scope_id=self._opaque_id('scope',mode,*versions)
                scope_payload={'mode':mode,'source_version_ids':versions,'items':items}
                if (snapshot is None or snapshot[:2]!=(self._opaque_id('run-snapshot',run_id),self._opaque_id('scope-snapshot',run_id))
                    or snapshot[3:5]!=(context.actor_id,run[3]) or snapshot[6:9]!=(scope_id,context.actor_id,run[3])
                    or snapshot[9]!={'knowledge_scope_id':scope_id,**scope_payload} or snapshot[10]!=scope_payload
                    or not isinstance(snapshot[5],Mapping)):
                    raise QuestionRepositoryError('QUESTION_REPLAY_UNAVAILABLE',status=409)
                saved=snapshot[5]
                egress_id=self._opaque_id('egress',run_id,frozen['fingerprint'],frozen['payload_fingerprint'])
                if any(saved.get(k)!=v for k,v in {
                    'knowledge_scope_id':scope_id,'source_version_ids':versions,'authority':[] if general else ['source'],
                    'routing_policy_version_id':snapshot[2],'egress_decision_id':egress_id,
                    'egress_policy_fingerprint':frozen['fingerprint'],'frozen_routing_context':dict(frozen),
                    'user_policy_version':transition[0],'organization_policy_version':transition[0],
                    'prompt_version':'general-conversation-v1' if general else 'cp3-grounded-question-v1',
                    'tool_version':'provider-chat-v1' if general else 'document-index-v1',
                }.items()):
                    raise QuestionRepositoryError('QUESTION_REPLAY_UNAVAILABLE',status=409)
                egress=connection.execute('SELECT e.canonical_json,d.canonical_json,d.routing_policy_version_id '
                    'FROM egress_decisions e JOIN routing_decisions d ON d.tenant_id=e.tenant_id AND d.workspace_id=e.workspace_id '
                    'AND d.egress_decision_id=e.record_id JOIN audit_events a ON a.tenant_id=e.tenant_id '
                    'AND a.workspace_id=e.workspace_id AND a.event_id=%s WHERE e.tenant_id=%s AND e.workspace_id=%s '
                    'AND e.run_id=%s AND e.record_id=%s AND d.run_id=e.run_id AND d.record_id=%s '
                    'AND e.created_by=%s AND d.created_by=e.created_by AND e.trace_id=%s AND d.trace_id=e.trace_id '
                    "AND a.actor_id=e.created_by AND a.action='question.egress.authorize' AND a.target_type='Run' "
                    "AND a.target_id=e.run_id AND a.outcome='succeeded' AND a.trace_id=e.trace_id AND a.policy_version=%s",
                    (self._opaque_id('audit-egress',run_id,egress_id),context.tenant_id,context.workspace_id,run_id,
                     egress_id,self._opaque_id('routing',run_id),context.actor_id,run[3],transition[0])).fetchone()
                if (egress is None or not isinstance(egress[0],Mapping) or not isinstance(egress[1],Mapping)
                    or egress[0].get('run_id')!=run_id or egress[0].get('allowed') is not True
                    or egress[0].get('frozen_routing_context')!=frozen or egress[1].get('run_id')!=run_id
                    or egress[1].get('routing_status')!='selected' or egress[2]!=snapshot[2]
                    or not isinstance(egress[1].get('selected_deployment_id'),str)
                    or snapshot[2]!=self._opaque_id('routing-policy',str(payload.get('default_version')),egress[1]['selected_deployment_id'])
                    or saved.get('candidate_order')!=[self._opaque_id('deployment',egress[1]['selected_deployment_id'],str(payload.get('default_version')))]):
                    raise QuestionRepositoryError('QUESTION_REPLAY_UNAVAILABLE',status=409)
                try:
                    _current_auth_grant(context,connection,Action.QUERY)
                    recipient=_completed_event_access(connection,context,origin_event_id=origin,notebook_id=context.notebook_id)
                    if recipient is None or recipient.actor_id!=context.actor_id:
                        raise QuestionRepositoryError('QUESTION_SOURCE_UNAVAILABLE',status=404)
                    if not general:
                        with _snapshot_read_scope(connection,context):
                            for selected_version in versions:
                                require_open_law_source_access(context,selected_version,connection,action=Action.QUERY)
                except OpenLawAccessError as error:
                    cause=error
                    seen=set()
                    while cause is not None and id(cause) not in seen:
                        seen.add(id(cause))
                        if isinstance(cause,Error):
                            raise cause from None
                        cause=cause.__cause__ or cause.__context__
                    if connection.info.transaction_status==TransactionStatus.INERROR:
                        raise CloudDatabaseError('DATABASE_UNAVAILABLE',retryable=True) from None
                    raise QuestionRepositoryError('QUESTION_SOURCE_UNAVAILABLE',status=404) from None
                return True
        except NotificationError as error:
            if error.http_status>=500:
                raise QuestionRepositoryError('QUESTION_DATABASE_UNAVAILABLE',status=503,retryable=True) from None
            raise QuestionRepositoryError('QUESTION_REPLAY_UNAVAILABLE',status=409) from None
        except CloudDatabaseError as error:
            raise QuestionRepositoryError('QUESTION_DATABASE_UNAVAILABLE',status=503,retryable=error.retryable) from None

    def load_ready_source(
        self, context: QuestionContext, source_id: str, source_version_id: str,
    ) -> ReadyQuestionSource:
        if not _SAFE_ID.fullmatch(source_id) or not _SAFE_ID.fullmatch(source_version_id):
            raise QuestionRepositoryError("QUESTION_SOURCE_UNAVAILABLE", status=404)
        try:
            with self._cloud_store._transaction(
                self._cloud_context(context, "question.read"),
            ) as connection:
                notebook_clause = (
                    " AND (s.canonical_json->>'kind'='studio_output' OR EXISTS ("
                    "SELECT 1 FROM notebook_bindings nb WHERE nb.tenant_id=sv.tenant_id "
                    "AND nb.workspace_id=sv.workspace_id AND nb.notebook_id=%s "
                    "AND nb.binding_kind='source' AND nb.record_id=sv.source_id "
                    "AND nb.version_id=sv.record_id AND NOT EXISTS ("
                    "SELECT 1 FROM notebook_source_unbindings u WHERE "
                    "u.tenant_id=nb.tenant_id AND u.workspace_id=nb.workspace_id "
                    "AND u.notebook_id=nb.notebook_id AND u.source_id=nb.record_id "
                    "AND u.source_version_id=nb.version_id)))"
                    if context.notebook_id is not None else ""
                )
                row = connection.execute(
                    "SELECT s.record_id,sv.record_id,s.state,"
                    "COALESCE(sv.canonical_json->>'filename',s.canonical_json->>'filename',sv.record_id),"
                    "s.canonical_json->>'kind',o.content_type,o.status,"
                    "EXISTS (SELECT 1 FROM index_versions agg WHERE agg.tenant_id=sv.tenant_id "
                    "AND agg.workspace_id=sv.workspace_id AND agg.source_version_id=sv.record_id "
                    "AND agg.canonical_json->'lineage'->>'aggregation_only'='true') "
                    "FROM sources s JOIN source_versions sv ON "
                    "sv.tenant_id=s.tenant_id AND sv.workspace_id=s.workspace_id "
                    "AND sv.source_id=s.record_id LEFT JOIN object_records o ON "
                    "o.tenant_id=sv.tenant_id AND o.workspace_id=sv.workspace_id "
                    "AND o.object_id=sv.object_id WHERE s.record_id=%s AND sv.record_id=%s "
                    "AND s.state='ready' AND EXISTS (SELECT 1 FROM index_versions iv WHERE "
                    "iv.tenant_id=sv.tenant_id AND iv.workspace_id=sv.workspace_id "
                    "AND iv.source_version_id=sv.record_id) AND NOT EXISTS ("
                    "SELECT 1 FROM source_versions newer WHERE newer.tenant_id=sv.tenant_id "
                    "AND newer.workspace_id=sv.workspace_id AND newer.source_id=sv.source_id "
                    "AND newer.version>sv.version) AND NOT EXISTS (SELECT 1 FROM deletion_requests dr "
                    "WHERE dr.tenant_id=s.tenant_id AND dr.workspace_id=s.workspace_id "
                    "AND dr.source_id=s.record_id AND dr.source_active=false)" + notebook_clause,
                    (source_id, source_version_id, context.notebook_id)
                    if notebook_clause else (source_id, source_version_id),
                ).fetchone()
                if row is not None:
                    require_open_law_source_access(context,source_version_id,connection,action=Action.QUERY)
                    self._require_source_access(connection,context,source_version_id)
        except OpenLawAccessError:
            raise OpenLawQuestionAccessError('QUESTION_SOURCE_UNAVAILABLE',status=404) from None
        except CloudDatabaseError as error:
            raise QuestionRepositoryError(
                "QUESTION_DATABASE_UNAVAILABLE", status=503, retryable=error.retryable,
            ) from None
        if row is None:
            raise QuestionRepositoryError("QUESTION_SOURCE_UNAVAILABLE", status=404)
        filename = str(row[3])
        xlsx_ready = (filename.lower().endswith('.xlsx') and len(row) >= 7
            and str(row[5]) == 'application/vnd.openxmlformats-officedocument.spreadsheetml.sheet'
            and str(row[6]) == 'completed')
        docx_ready = (filename.lower().endswith('.docx') and len(row) >= 7
            and str(row[5]) == 'application/vnd.openxmlformats-officedocument.wordprocessingml.document'
            and str(row[6]) == 'completed')
        pptx_ready = (filename.lower().endswith('.pptx') and len(row) >= 7
            and str(row[5]) == 'application/vnd.openxmlformats-officedocument.presentationml.presentation'
            and str(row[6]) == 'completed')
        audio_ready = (filename.lower().endswith('.wav') and len(row) >= 7
            and str(row[5]) == 'audio/wav' and str(row[6]) == 'completed')
        if is_template_filename(filename):
            # WO-N11 ③-0: 템플릿 파일(.potx·.dotx)은 준비 완료여도 질문 근거로 쓰지 않는다(선택 묶음에서는 빠진다).
            raise QuestionRepositoryError("QUESTION_SOURCE_UNAVAILABLE", status=404)
        if str(row[2]) != "ready" or (
            str(row[4]) != "studio_output"
            and not (filename.lower().endswith((".pdf", ".txt", ".md", ".csv", ".png", ".jpg", ".jpeg")) or xlsx_ready or docx_ready or pptx_ready or audio_ready)
        ):
            raise QuestionRepositoryError("QUESTION_SOURCE_UNAVAILABLE", status=404)
        return ReadyQuestionSource(str(row[0]), str(row[1]), filename,
                                   aggregation_only=xlsx_ready and len(row) >= 8 and row[7] is True)

    def read_notebook_source_preview(
        self, context: QuestionContext, source_id: str, source_version_id: str,
    ) -> CitationContent:
        if context.notebook_id is None:
            raise QuestionRepositoryError("CITATION_CONTENT_UNAVAILABLE", status=404)
        row = self._row(context, source_id, source_version_id, "citation.read", require_notebook_binding=True)
        filename, object_key, media_type = str(row[3]), str(row[5]), str(row[8])
        size = int(row[7])
        is_pdf = media_type == "application/pdf"
        if is_pdf and not (5 <= size <= 25 * 1024 * 1024):
            raise QuestionRepositoryError("CITATION_CONTENT_UNAVAILABLE", status=409)
        if not is_pdf and (text_source_format(filename, media_type) is None or not 1 <= size <= TEXT_SOURCE_MAX_BYTES):
            raise QuestionRepositoryError("CITATION_CONTENT_UNAVAILABLE", status=415)
        try:
            ObjectKeyPolicy().validate_final(self._cloud_context(context, "object.read"), "source", object_key)
            content = self._object_storage.get(object_key)
        except (ObjectQueueError, ObjectStorageError):
            raise QuestionRepositoryError("CITATION_CONTENT_UNAVAILABLE", status=503) from None
        if len(content) != size or hashlib.sha256(content).hexdigest() != str(row[6]):
            raise QuestionRepositoryError("CITATION_CONTENT_UNAVAILABLE", status=409)
        if is_pdf:
            if not content.startswith(b"%PDF-"):
                raise QuestionRepositoryError("CITATION_CONTENT_UNAVAILABLE", status=409)
        else:
            try:
                content.decode("utf-8", errors="strict")
            except UnicodeDecodeError:
                raise QuestionRepositoryError("CITATION_CONTENT_UNAVAILABLE", status=409) from None
        return CitationContent(source_id, source_version_id, filename, content,
                               "application/pdf" if is_pdf else "text/plain; charset=utf-8")

    def read_current_pdf(
        self, context: QuestionContext, source_id: str, source_version_id: str,
    ) -> CitationPdfContent:
        row = self._row(context, source_id, source_version_id, "citation.read")
        filename, object_key = str(row[3]), str(row[5])
        if str(row[8]) != "application/pdf" or str(row[9]) != "completed":
            raise QuestionRepositoryError("CITATION_CONTENT_UNAVAILABLE", status=404)
        scope = self._cloud_context(context, "object.read")
        try:
            ObjectKeyPolicy().validate_final(scope, "source", object_key)
            content = self._object_storage.get(object_key)
        except (ObjectQueueError, ObjectStorageError):
            raise QuestionRepositoryError("CITATION_CONTENT_UNAVAILABLE", status=503) from None
        if (
            not content.startswith(b"%PDF-") or len(content) != int(row[7])
            or hashlib.sha256(content).hexdigest() != str(row[6])
        ):
            raise QuestionRepositoryError("CITATION_CONTENT_UNAVAILABLE", status=409)
        return CitationPdfContent(
            str(row[0]), str(row[1]), filename, content, content.count(b"\f") + 1,
        )

    def read_citation_pdf(
        self, context: QuestionContext, citation_id: str,
    ) -> tuple[CitationPdfContent, int]:
        if not _SAFE_ID.fullmatch(citation_id):
            raise QuestionRepositoryError("CITATION_CONTENT_UNAVAILABLE", status=404)
        try:
            with self._cloud_store._transaction(
                self._cloud_context(context, "citation.read"),
            ) as connection:
                notebook_clause = (
                    " AND EXISTS (SELECT 1 FROM run_results rr JOIN runs r ON "
                    "r.tenant_id=rr.tenant_id AND r.workspace_id=rr.workspace_id "
                    "AND r.record_id=rr.run_id JOIN notebook_bindings nb ON "
                    "nb.tenant_id=r.tenant_id AND nb.workspace_id=r.workspace_id "
                    "AND nb.binding_kind='conversation_thread' AND nb.record_id=r.conversation_id "
                    "WHERE rr.tenant_id=c.tenant_id AND rr.workspace_id=c.workspace_id "
                    "AND rr.record_id=c.run_result_id AND nb.notebook_id=%s)"
                    if context.notebook_id is not None else ""
                )
                row = connection.execute(
                    "SELECT c.canonical_json->>'source_id',c.source_version_id,"
                    "c.canonical_json->>'page',es.canonical_json->>'page' "
                    "FROM citations c JOIN evidence_spans es ON "
                    "es.tenant_id=c.tenant_id AND es.workspace_id=c.workspace_id "
                    "AND es.record_id=c.evidence_span_id WHERE c.record_id=%s "
                    "AND NOT EXISTS (SELECT 1 FROM deletion_requests dr WHERE dr.tenant_id=c.tenant_id "
                    "AND dr.workspace_id=c.workspace_id AND dr.source_id=c.canonical_json->>'source_id' "
                    "AND dr.source_active=false)" + notebook_clause,
                    (citation_id, context.notebook_id)
                    if context.notebook_id is not None else (citation_id,),
                ).fetchone()
        except CloudDatabaseError as error:
            raise QuestionRepositoryError(
                "QUESTION_DATABASE_UNAVAILABLE", status=503, retryable=error.retryable,
            ) from None
        if row is None:
            raise QuestionRepositoryError("CITATION_CONTENT_UNAVAILABLE", status=404)
        try:
            source_id, source_version_id, page = str(row[0]), str(row[1]), int(row[2])
            evidence_page = int(row[3])
        except (TypeError, ValueError):
            raise QuestionRepositoryError("CITATION_CONTENT_UNAVAILABLE", status=404) from None
        content = self.read_current_pdf(context, source_id, source_version_id)
        if page < 1 or page != evidence_page:
            raise QuestionRepositoryError("CITATION_CONTENT_UNAVAILABLE", status=404)
        return content, page

    def read_citation_content(
        self, context: QuestionContext, citation_id: str,
        *, representation: str | None = None,
    ) -> tuple[CitationContent, dict[str, str]]:
        if representation not in {None, 'audio'}:
            raise QuestionRepositoryError("CITATION_CONTENT_UNAVAILABLE", status=422)
        if not _SAFE_ID.fullmatch(citation_id):
            raise QuestionRepositoryError("CITATION_CONTENT_UNAVAILABLE", status=404)
        if citation_id.startswith("extcit-"):
            return self._read_external_citation(context, citation_id)
        try:
            with self._cloud_store._transaction(
                self._cloud_context(context, "citation.read"),
            ) as connection:
                notebook_clause = (
                    " AND EXISTS (SELECT 1 FROM run_results rr JOIN runs r ON "
                    "r.tenant_id=rr.tenant_id AND r.workspace_id=rr.workspace_id "
                    "AND r.record_id=rr.run_id JOIN notebook_bindings nb ON "
                    "nb.tenant_id=r.tenant_id AND nb.workspace_id=r.workspace_id "
                    "AND nb.binding_kind='conversation_thread' AND nb.record_id=r.conversation_id "
                    "WHERE rr.tenant_id=c.tenant_id AND rr.workspace_id=c.workspace_id "
                    "AND rr.record_id=c.run_result_id AND nb.notebook_id=%s)"
                    if context.notebook_id is not None else ""
                )
                row = connection.execute(
                    "SELECT c.canonical_json->>'source_id',c.source_version_id,"
                    "c.canonical_json->>'page',es.canonical_json->>'page',"
                    "es.canonical_json,s.canonical_json->>'kind',"
                    "COALESCE(sv.canonical_json->>'filename',s.canonical_json->>'filename',sv.record_id),"
                    "s.state,es.record_id,c.canonical_json->'locator' FROM citations c JOIN evidence_spans es ON "
                    "es.tenant_id=c.tenant_id AND es.workspace_id=c.workspace_id "
                    "AND es.record_id=c.evidence_span_id AND es.source_version_id=c.source_version_id JOIN source_versions sv ON "
                    "sv.tenant_id=c.tenant_id AND sv.workspace_id=c.workspace_id "
                    "AND sv.record_id=c.source_version_id JOIN sources s ON "
                    "s.tenant_id=sv.tenant_id AND s.workspace_id=sv.workspace_id "
                    "AND s.record_id=sv.source_id WHERE c.record_id=%s AND s.state='ready' "
                    "AND EXISTS (SELECT 1 FROM index_versions iv WHERE "
                    "iv.tenant_id=sv.tenant_id AND iv.workspace_id=sv.workspace_id "
                    "AND iv.source_version_id=sv.record_id) AND NOT EXISTS ("
                    "SELECT 1 FROM source_versions newer WHERE newer.tenant_id=sv.tenant_id "
                    "AND newer.workspace_id=sv.workspace_id AND newer.source_id=sv.source_id "
                    "AND newer.version>sv.version) AND NOT EXISTS (SELECT 1 FROM deletion_requests dr "
                    "WHERE dr.tenant_id=s.tenant_id AND dr.workspace_id=s.workspace_id "
                    "AND dr.source_id=s.record_id AND dr.source_active=false)" + notebook_clause,
                    (citation_id, context.notebook_id)
                    if context.notebook_id is not None else (citation_id,),
                ).fetchone()
        except CloudDatabaseError as error:
            raise QuestionRepositoryError(
                "QUESTION_DATABASE_UNAVAILABLE", status=503, retryable=error.retryable,
            ) from None
        if row is None:
            raise QuestionRepositoryError("CITATION_CONTENT_UNAVAILABLE", status=404)
        try:
            source_id = str(row[0])
            source_version_id = str(row[1])
            page = int(row[2])
            evidence_page = int(row[3])
            evidence = cast(Mapping[str, object], row[4])
            source_kind = str(row[5])
            filename = str(row[6])
            source_state = str(row[7])
            evidence_span_id = str(row[8])
        except (TypeError, ValueError):
            raise QuestionRepositoryError("CITATION_CONTENT_UNAVAILABLE", status=404) from None
        if page < 1 or page != evidence_page or source_state != "ready":
            raise QuestionRepositoryError("CITATION_CONTENT_UNAVAILABLE", status=404)
        stored_locator = row[9] if len(row) > 9 else None
        if representation == 'audio' and not (isinstance(stored_locator, dict) and stored_locator.get('kind') == 'audio_segment'):
            raise QuestionRepositoryError("CITATION_CONTENT_UNAVAILABLE", status=422)
        if evidence.get('kind') == 'audio_segment_fact' or isinstance(stored_locator, dict) and stored_locator.get('kind') == 'audio_segment':
            from .audio_source import read_wav, read_audio_transcript_view
            from .audio_document_understanding import read_audio_result_transcript
            from .document_processing import StoredSourceDocument
            from .document_understanding_adapter import DocumentUnderstandingResult, ParserValidation, SemanticUnderstanding
            from .source_ingest import SourceRejected
            locator = evidence.get('locator')
            understanding_id = evidence.get('understanding_result_id')
            if (context.notebook_id is None or evidence.get('kind') != 'audio_segment_fact'
                or evidence.get('source_id') != source_id or evidence.get('source_version_id') != source_version_id
                or not isinstance(locator, dict) or set(locator) != {'kind', 'value'} or locator.get('kind') != 'audio_segment'
                or locator != stored_locator or page != 1 or not isinstance(understanding_id, str) or not _SAFE_ID.fullmatch(understanding_id)):
                raise QuestionRepositoryError('CITATION_CONTENT_UNAVAILABLE', status=404)
            try:
                with self._cloud_store._transaction(self._cloud_context(context, 'citation.read')) as connection:
                    allowed = connection.execute(
                        'SELECT NOT EXISTS (SELECT 1 FROM identity_auth_source_access '
                        'WHERE tenant_id=%s AND workspace_id=%s AND user_id=%s '
                        'AND source_version_id=%s AND allowed=0)',
                        (context.tenant_id, context.workspace_id, context.actor_id, source_version_id),
                    ).fetchone()
            except CloudDatabaseError:
                raise QuestionRepositoryError('CITATION_CONTENT_UNAVAILABLE', status=503) from None
            if allowed is None or not allowed[0]:
                raise QuestionRepositoryError('CITATION_CONTENT_UNAVAILABLE', status=404)
            original = self._row(context, source_id, source_version_id, 'citation.read', require_notebook_binding=True)
            if str(original[3]) != filename or not filename.lower().endswith('.wav') or str(original[8]) != 'audio/wav' or str(original[9]) != 'completed':
                raise QuestionRepositoryError('CITATION_CONTENT_UNAVAILABLE', status=404)
            try:
                with self._cloud_store._transaction(self._cloud_context(context, 'citation.read')) as connection:
                    stored = connection.execute('SELECT record_id,canonical_json FROM understanding_results WHERE record_id=%s AND source_version_id=%s',
                        (understanding_id, source_version_id)).fetchone()
                if stored is None or str(stored[0]) != understanding_id or not isinstance(stored[1], dict):
                    raise QuestionRepositoryError('CITATION_CONTENT_UNAVAILABLE', status=404)
                payload = stored[1];parser = payload.get('parser_validation');semantic = payload.get('semantic')
                if (payload.get('source_id') != source_id or payload.get('source_version_id') != source_version_id
                    or payload.get('status') != 'ready' or payload.get('conflict') is not None
                    or not isinstance(parser, dict) or set(parser) != {'text', 'markdown', 'html', 'pages', 'page_texts', 'role', 'regions', 'audio_evidence'}
                    or not isinstance(semantic, dict) or set(semantic) != {'title', 'summary', 'key_facts'}
                    or not isinstance(semantic['key_facts'], list) or not all(isinstance(v, str) for v in semantic['key_facts'])
                    or not isinstance(parser['audio_evidence'], list) or not isinstance(payload.get('lineage'), dict)):
                    raise QuestionRepositoryError('CITATION_CONTENT_UNAVAILABLE', status=409)
                ObjectKeyPolicy().validate_final(self._cloud_context(context, 'object.read'), 'source', str(original[5]))
                content = self._object_storage.get(str(original[5]))
                if len(content) != int(original[7]) or hashlib.sha256(content).hexdigest() != str(original[6]).removeprefix('sha256:'):
                    raise QuestionRepositoryError('CITATION_CONTENT_UNAVAILABLE', status=409)
                understanding = DocumentUnderstandingResult(source_id, source_version_id, 'ready', (),
                    SemanticUnderstanding(semantic['title'], semantic['summary'], tuple(semantic['key_facts'])),
                    ParserValidation(parser['text'], parser['markdown'], parser['html'], tuple(parser['pages']), tuple(parser['page_texts']),
                        role=parser['role'], regions=tuple(parser['regions']), audio_evidence=tuple(parser['audio_evidence'])), payload['lineage'])
                transcript = read_audio_result_transcript(StoredSourceDocument(source_id, source_version_id, filename, content, 'audio/wav'), understanding)
                if payload['lineage']['transcript_sha256'] != evidence.get('transcript_sha256'):
                    raise QuestionRepositoryError('CITATION_CONTENT_UNAVAILABLE', status=409)
                view = read_audio_transcript_view(read_wav(content), transcript, locator['value'])
                selected = next(s for s in view['segments'] if s['segment_id'] == view['selected_segment_id'])
                if selected['text'][view['selected_start']:view['selected_end']] != evidence.get('text'):
                    raise QuestionRepositoryError('CITATION_CONTENT_UNAVAILABLE', status=409)
                if representation == 'audio':
                    return CitationContent(source_id, source_version_id, filename, content, 'audio/wav'), locator
                view['source_version_id'] = source_version_id
                body = canonical_json_bytes(view)
                if len(body) > 32768: raise QuestionRepositoryError('CITATION_CONTENT_UNAVAILABLE', status=409)
                return CitationContent(source_id, source_version_id, filename, body, 'application/json'), locator
            except (SourceRejected, DocumentUnderstandingError, ValueError, TypeError, KeyError, StopIteration):
                raise QuestionRepositoryError('CITATION_CONTENT_UNAVAILABLE', status=409) from None
            except (CloudDatabaseError, ObjectQueueError, ObjectStorageError):
                raise QuestionRepositoryError('CITATION_CONTENT_UNAVAILABLE', status=503) from None
        if (evidence.get('kind') in {'pptx_slide_text', 'docx_part_text'}
                or isinstance(stored_locator, dict) and stored_locator.get('kind') in {'pptx_slide', 'docx_part'}):
            # WO-N11 ⓪ 오피스 글자층 근거: 원본을 다시 읽어 그 슬라이드·부분의 블록 전부를 돌려준다(256KiB 상한).
            from .source_ingest import SourceRejected
            from .office_text_understanding import decode_office_locator, office_page_blocks, office_page_text, office_page_view
            locator = evidence.get('locator')
            office_kind = 'pptx_slide' if evidence.get('kind') == 'pptx_slide_text' else 'docx_part' if evidence.get('kind') == 'docx_part_text' else None
            pptx = office_kind == 'pptx_slide'
            try:
                number = decode_office_locator(str(office_kind), locator.get('value') if isinstance(locator, dict) else None)
            except ValueError:
                raise QuestionRepositoryError('CITATION_CONTENT_UNAVAILABLE', status=404) from None
            if (context.notebook_id is None or evidence.get('source_id') != source_id or evidence.get('source_version_id') != source_version_id
                or not isinstance(locator, dict) or set(locator) != {'kind', 'value'} or locator.get('kind') != office_kind
                or locator != stored_locator or page != number or evidence.get('page') != number or not isinstance(evidence.get('text'), str)):
                raise QuestionRepositoryError('CITATION_CONTENT_UNAVAILABLE', status=404)
            original = self._row(context, source_id, source_version_id, 'citation.read', require_notebook_binding=True)
            if (str(original[3]) != filename or not filename.lower().endswith('.pptx' if pptx else '.docx')
                or str(original[8]) != ('application/vnd.openxmlformats-officedocument.presentationml.presentation' if pptx
                                        else 'application/vnd.openxmlformats-officedocument.wordprocessingml.document')
                or str(original[9]) != 'completed'):
                raise QuestionRepositoryError('CITATION_CONTENT_UNAVAILABLE', status=404)
            try:
                ObjectKeyPolicy().validate_final(self._cloud_context(context, 'object.read'), 'source', str(original[5]))
                content = self._object_storage.get(str(original[5]))
                if len(content) != int(original[7]) or hashlib.sha256(content).hexdigest() != str(original[6]).removeprefix('sha256:'):
                    raise QuestionRepositoryError('CITATION_CONTENT_UNAVAILABLE', status=409)
                if pptx:
                    from .pptx_source import read_pptx
                    document = read_pptx(content)
                else:
                    from .docx_source import read_docx
                    document = read_docx(content)
                # 근거 조각이 지금 원본의 그 장·부분 글자 안에 그대로 있는지 확인한다(원본·해석기가 바뀌었으면 열지 않는다).
                if not evidence['text'].strip() or evidence['text'] not in office_page_text(office_page_blocks(office_kind, document, number)):
                    raise QuestionRepositoryError('CITATION_CONTENT_UNAVAILABLE', status=409)
                view = office_page_view(office_kind, document, number, source_version_id)
            except (SourceRejected, ValueError):
                raise QuestionRepositoryError('CITATION_CONTENT_UNAVAILABLE', status=409) from None
            except (ObjectQueueError, ObjectStorageError):
                raise QuestionRepositoryError('CITATION_CONTENT_UNAVAILABLE', status=503) from None
            return CitationContent(source_id, source_version_id, filename, canonical_json_bytes(view), 'application/json'), locator
        if evidence.get('kind') == 'docx_block_fact' or isinstance(stored_locator, dict) and stored_locator.get('kind') == 'docx_block':
            from .source_ingest import SourceRejected
            from .docx_source import read_docx, read_docx_block_view
            locator = evidence.get('locator')
            if (context.notebook_id is None or evidence.get('kind') != 'docx_block_fact'
                or evidence.get('source_id') != source_id or evidence.get('source_version_id') != source_version_id
                or not isinstance(locator, dict) or set(locator) != {'kind', 'value'}
                or locator.get('kind') != 'docx_block' or locator != stored_locator or page != 1):
                raise QuestionRepositoryError('CITATION_CONTENT_UNAVAILABLE', status=404)
            original = self._row(context, source_id, source_version_id, 'citation.read', require_notebook_binding=True)
            if (str(original[3]) != filename or not filename.lower().endswith('.docx')
                or str(original[8]) != 'application/vnd.openxmlformats-officedocument.wordprocessingml.document'
                or str(original[9]) != 'completed'):
                raise QuestionRepositoryError('CITATION_CONTENT_UNAVAILABLE', status=404)
            try:
                ObjectKeyPolicy().validate_final(self._cloud_context(context, 'object.read'), 'source', str(original[5]))
                content = self._object_storage.get(str(original[5]))
                if len(content) != int(original[7]) or hashlib.sha256(content).hexdigest() != str(original[6]).removeprefix('sha256:'):
                    raise QuestionRepositoryError('CITATION_CONTENT_UNAVAILABLE', status=409)
                view = read_docx_block_view(read_docx(content), locator['value'])
                selected = next(b for b in view['blocks'] if b['block_id'] == view['selected_block_id'])
                if selected['text'][view['selected_start']:view['selected_end']] != evidence.get('text'):
                    raise QuestionRepositoryError('CITATION_CONTENT_UNAVAILABLE', status=409)
                view['source_version_id'] = source_version_id
            except SourceRejected:
                raise QuestionRepositoryError('CITATION_CONTENT_UNAVAILABLE', status=409) from None
            except (ObjectQueueError, ObjectStorageError):
                raise QuestionRepositoryError('CITATION_CONTENT_UNAVAILABLE', status=503) from None
            body = canonical_json_bytes(view)
            if len(body) > 32 * 1024:
                raise QuestionRepositoryError('CITATION_CONTENT_UNAVAILABLE', status=409)
            return CitationContent(source_id, source_version_id, filename, body, 'application/json'), locator
        if evidence.get('kind') == 'pptx_block_fact' or isinstance(stored_locator, dict) and stored_locator.get('kind') == 'pptx_block':
            from .source_ingest import SourceRejected
            from .pptx_source import read_pptx, read_pptx_block_view
            locator = evidence.get('locator')
            if (context.notebook_id is None or evidence.get('kind') != 'pptx_block_fact'
                or evidence.get('source_id') != source_id or evidence.get('source_version_id') != source_version_id
                or not isinstance(locator, dict) or set(locator) != {'kind', 'value'}
                or locator.get('kind') != 'pptx_block' or locator != stored_locator or page != 1):
                raise QuestionRepositoryError('CITATION_CONTENT_UNAVAILABLE', status=404)
            original = self._row(context, source_id, source_version_id, 'citation.read', require_notebook_binding=True)
            if (str(original[3]) != filename or not filename.lower().endswith('.pptx')
                or str(original[8]) != 'application/vnd.openxmlformats-officedocument.presentationml.presentation'
                or str(original[9]) != 'completed'):
                raise QuestionRepositoryError('CITATION_CONTENT_UNAVAILABLE', status=404)
            try:
                ObjectKeyPolicy().validate_final(self._cloud_context(context, 'object.read'), 'source', str(original[5]))
                content = self._object_storage.get(str(original[5]))
                if len(content) != int(original[7]) or hashlib.sha256(content).hexdigest() != str(original[6]).removeprefix('sha256:'):
                    raise QuestionRepositoryError('CITATION_CONTENT_UNAVAILABLE', status=409)
                view = read_pptx_block_view(read_pptx(content), locator['value'])
                selected = next(b for b in view['blocks'] if b['block_id'] == view['selected_block_id'])
                if selected['text'][view['selected_start']:view['selected_end']] != evidence.get('text'):
                    raise QuestionRepositoryError('CITATION_CONTENT_UNAVAILABLE', status=409)
                view['source_version_id'] = source_version_id
            except SourceRejected:
                raise QuestionRepositoryError('CITATION_CONTENT_UNAVAILABLE', status=409) from None
            except (ObjectQueueError, ObjectStorageError):
                raise QuestionRepositoryError('CITATION_CONTENT_UNAVAILABLE', status=503) from None
            body = canonical_json_bytes(view)
            if len(body) > 32 * 1024:
                raise QuestionRepositoryError('CITATION_CONTENT_UNAVAILABLE', status=409)
            return CitationContent(source_id, source_version_id, filename, body, 'application/json'), locator
        if evidence.get("kind") == "xlsx_cell_fact" or isinstance(stored_locator, dict) and stored_locator.get("kind") == "sheet_cell":
            from .source_ingest import SourceRejected
            from .xlsx_source import read_xlsx, read_sheet_cell_view
            locator = evidence.get("locator")
            if (
                context.notebook_id is None or evidence.get("kind") != "xlsx_cell_fact"
                or evidence.get("source_id") != source_id
                or evidence.get("source_version_id") != source_version_id
                or not isinstance(locator, dict) or set(locator) != {"kind", "value"}
                or locator.get("kind") != "sheet_cell" or locator != stored_locator
            ):
                raise QuestionRepositoryError("CITATION_CONTENT_UNAVAILABLE", status=404)
            original = self._row(context, source_id, source_version_id, "citation.read", require_notebook_binding=True)
            if (
                str(original[3]) != filename or not filename.lower().endswith(".xlsx")
                or str(original[8]) != "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
                or str(original[9]) != "completed"
            ):
                raise QuestionRepositoryError("CITATION_CONTENT_UNAVAILABLE", status=404)
            try:
                ObjectKeyPolicy().validate_final(self._cloud_context(context, "object.read"), "source", str(original[5]))
                content = self._object_storage.get(str(original[5]))
                if len(content) != int(original[7]) or hashlib.sha256(content).hexdigest() != str(original[6]):
                    raise QuestionRepositoryError("CITATION_CONTENT_UNAVAILABLE", status=409)
                view = read_sheet_cell_view(read_xlsx(content), locator["value"])
                view["source_version_id"] = source_version_id
            except SourceRejected:
                raise QuestionRepositoryError("CITATION_CONTENT_UNAVAILABLE", status=409) from None
            except (ObjectQueueError, ObjectStorageError):
                raise QuestionRepositoryError("CITATION_CONTENT_UNAVAILABLE", status=503) from None
            return CitationContent(source_id, source_version_id, filename, canonical_json_bytes(view), "application/json"), locator
        if evidence.get("kind") == "image_region_fact":
            from .image_document_understanding import normalize_image, validate_image_region
            if context.notebook_id is None or evidence.get("source_id") != source_id or evidence.get("source_version_id") != source_version_id:
                raise QuestionRepositoryError("CITATION_CONTENT_UNAVAILABLE", status=404)
            locator = evidence.get("locator")
            if not isinstance(locator, dict) or set(locator) != {"kind", "value"} or locator.get("kind") != "image_region" or len(row) < 10 or row[9] != locator:
                raise QuestionRepositoryError("CITATION_CONTENT_UNAVAILABLE", status=409)
            original = self._row(context, source_id, source_version_id, "citation.read", require_notebook_binding=True)
            if original[3] != filename or str(original[8]) not in {"image/png", "image/jpeg"} or str(original[9]) != "completed":
                raise QuestionRepositoryError("CITATION_CONTENT_UNAVAILABLE", status=404)
            try:
                ObjectKeyPolicy().validate_final(self._cloud_context(context, "object.read"), "source", str(original[5]))
                content = self._object_storage.get(str(original[5]))
                if len(content) != int(original[7]) or hashlib.sha256(content).hexdigest() != str(original[6]):
                    raise QuestionRepositoryError("CITATION_CONTENT_UNAVAILABLE", status=409)
                image = normalize_image(content, str(original[8]))
                coordinates = validate_image_region(locator["value"])
                if coordinates[4:] != (image.width, image.height):
                    raise QuestionRepositoryError("CITATION_CONTENT_UNAVAILABLE", status=409)
            except DocumentUnderstandingError:
                raise QuestionRepositoryError("CITATION_CONTENT_UNAVAILABLE", status=409) from None
            except (ObjectQueueError, ObjectStorageError):
                raise QuestionRepositoryError("CITATION_CONTENT_UNAVAILABLE", status=503) from None
            return CitationContent(source_id, source_version_id, filename, content, str(original[8])), locator
        if source_kind == "studio_output":
            if evidence.get("kind") != "approved_knowledge_snapshot":
                raise QuestionRepositoryError("CITATION_CONTENT_UNAVAILABLE", status=409)
            text = evidence.get("text")
            if not isinstance(text, str) or not text.strip():
                raise QuestionRepositoryError("CITATION_CONTENT_UNAVAILABLE", status=409)
            content = text.encode("utf-8")
            if len(content) > 1024 * 1024:
                raise QuestionRepositoryError("CITATION_CONTENT_UNAVAILABLE", status=409)
            return CitationContent(
                source_id, source_version_id, filename, content,
                "text/plain; charset=utf-8",
            ), {"kind": "section", "value": evidence_span_id}
        if evidence.get("kind") == "text_source_verbatim_fact":
            if context.notebook_id is None:
                raise QuestionRepositoryError("CITATION_CONTENT_UNAVAILABLE", status=404)
            original = self._row(
                context, source_id, source_version_id, "citation.read",
                require_notebook_binding=True,
            )
            if str(original[3]) != filename or text_source_format(filename, str(original[8])) is None or str(original[9]) != "completed":
                raise QuestionRepositoryError("CITATION_CONTENT_UNAVAILABLE", status=404)
            try:
                ObjectKeyPolicy().validate_final(
                    self._cloud_context(context, "object.read"), "source", str(original[5]),
                )
                content = self._read_open_law_text(context, source_version_id, original, evidence)
                if content is None:
                    content = self._object_storage.get(str(original[5]))
            except (ObjectQueueError, ObjectStorageError):
                raise QuestionRepositoryError("CITATION_CONTENT_UNAVAILABLE", status=503) from None
            if (
                len(content) > TEXT_SOURCE_MAX_BYTES or len(content) != int(original[7])
                or hashlib.sha256(content).hexdigest() != str(original[6])
            ):
                raise QuestionRepositoryError("CITATION_CONTENT_UNAVAILABLE", status=409)
            try:
                text = content.decode("utf-8", errors="strict")
            except UnicodeDecodeError:
                raise QuestionRepositoryError("CITATION_CONTENT_UNAVAILABLE", status=409) from None
            if not text.strip() or not isinstance(evidence.get("text"), str) or evidence["text"] not in text:
                raise QuestionRepositoryError("CITATION_CONTENT_UNAVAILABLE", status=409)
            return CitationContent(
                source_id, source_version_id, filename, content, "text/plain; charset=utf-8",
            ), {"kind": "section", "value": evidence_span_id}
        pdf, pdf_page = self.read_citation_pdf(context, citation_id)
        return CitationContent(
            pdf.source_id, pdf.source_version_id, pdf.filename,
            pdf.content, "application/pdf",
        ), {"kind": "page", "value": str(pdf_page)}

    @staticmethod
    def _record_run_cost(connection, context, run_id, selection, *, result=None, model_attempt_id=None):
        # 0071 적용 전 기존 질문 저장은 보존. 미래/불명 revision은 성공으로 숨기지 않는다.
        rows=connection.execute('SELECT version_num FROM public.alembic_version').fetchall()
        if len(rows)!=1:
            raise QuestionRepositoryError('QUESTION_DATABASE_UNAVAILABLE',status=503)
        revision=rows[0][0]
        if revision in {'0062','0063','0064','0066','0067','0068','0069','0070'}:return
        if revision not in since("0071"):
            raise QuestionRepositoryError('QUESTION_DATABASE_UNAVAILABLE',status=503)
        try:
            receipt=None if result is None else result.price_card_receipt
            if receipt is not None:
                if (revision not in since("0073") or selection.provider_code!='UPSTAGE'
                    or selection.base_url!='https://api.upstage.ai/v1' or selection.model_id!='solar-pro4'
                    or receipt.provider_connection_id!=selection.connection_id or receipt.basis!='price_card'
                    or model_attempt_id is None):raise ValueError('RUN_COST_RECEIPT_BINDING_INVALID')
            else:
                receipt=make_cost_receipt(result.reported_cost if result is not None else None,
                    result.usage if result is not None else {},provider_connection_id=selection.connection_id,
                    outcome='succeeded' if result is not None else 'failed',observed_at=datetime.now(timezone.utc))
            record_cost_in_transaction(connection,context,run_id,receipt,model_attempt_id=model_attempt_id)
        except (TelemetryUnavailable,ValueError,TypeError):
            raise QuestionRepositoryError('QUESTION_DATABASE_UNAVAILABLE',status=503) from None

    def persist_failed(
        self, context: QuestionContext, *, run_id: str, request_fingerprint: str,
        context_sources: tuple[object, ...], selection: TextModelSelection,
        egress_authorization: Mapping[str, object], request_payload: Mapping[str, object],
        idempotency_key: str, question: str | None = None, actual_context_mode: str | None = None,
        resolved_context_sources: tuple[object, ...] | None = None,
    ) -> None:
        """원 논리 요청의 확정 실패만 저장한다. 정상 결과/Run JSON/Provider 호출은 만들지 않는다."""
        from .question_answering_service import question_request_fingerprint
        from .open_law_source_access import _current_auth_grant
        from .notification_events import _snapshot_read_scope, _website_snapshot_current
        from .notification import NotificationError
        from psycopg import Error
        from psycopg.pq import TransactionStatus

        if (not isinstance(run_id,str) or not _SAFE_ID.fullmatch(run_id)
            or not isinstance(idempotency_key,str) or not _SAFE_ID.fullmatch(idempotency_key)
            or not isinstance(request_fingerprint,str) or not re.fullmatch(r'sha256:[0-9a-f]{64}',request_fingerprint)
            or not isinstance(request_payload,Mapping) or not isinstance(context_sources,tuple)
            or not isinstance(egress_authorization,Mapping) or context.notebook_id is None):
            raise QuestionRepositoryError('QUESTION_RESULT_INVALID')
        payload=dict(request_payload)
        if (set(payload)-{'question','source_id','source_version_id','context_mode','notebook_id','knowledge_context'}
            or not isinstance(payload.get('question'),str) or not payload['question'].strip()):
            raise QuestionRepositoryError('QUESTION_RESULT_INVALID')
        actual_question=payload['question'] if question is None else question
        # legacy 지문의 strip만 허용한다. 역방향 정규화/다른 질문은 원 선택으로 취급하지 않는다.
        if (not isinstance(actual_question,str) or not (
            actual_question==payload['question']
            or payload['question']==payload['question'].strip() and actual_question.strip()==payload['question'])):
            raise QuestionRepositoryError('QUESTION_RESULT_INVALID')
        if (payload.get('notebook_id',context.notebook_id)!=context.notebook_id
            or question_request_fingerprint(context,run_id=run_id,idempotency_key=idempotency_key,
                request_payload=payload)!=request_fingerprint):
            raise QuestionRepositoryError('IDEMPOTENCY_KEY_REUSED',status=409)
        # 실효 mode는 내부에서 명시 전달한다. 미전달 legacy raw 호출의 원 body 해석은 유지한다.
        mode=payload.get('context_mode','raw_only') if actual_context_mode is None else actual_context_mode
        if not isinstance(mode,str) or mode not in {'raw_only','general_ungrounded'}:
            raise QuestionRepositoryError('QUESTION_RESULT_INVALID')
        source_id,source_version_id=payload.get('source_id'),payload.get('source_version_id')
        knowledge=payload.get('knowledge_context')
        if knowledge is not None:
            if (mode!='raw_only' or not isinstance(knowledge,Mapping) or set(knowledge)!={'mode','resources'}
                or knowledge.get('mode')!='raw_only' or {'source_id','source_version_id','context_mode'} & set(payload)
                or not isinstance(knowledge.get('resources'),list) or not 1<=len(knowledge['resources'])<=8):
                raise QuestionRepositoryError('QUESTION_RESULT_INVALID')
            resources=[]
            for item in knowledge['resources']:
                if (not isinstance(item,Mapping) or set(item)!={'resource_kind','resource_id','version_id'}
                    or item.get('resource_kind')!='source'
                    or any(not isinstance(item.get(key),str) or not _SAFE_ID.fullmatch(item[key])
                        for key in ('resource_id','version_id'))):
                    raise QuestionRepositoryError('QUESTION_RESULT_INVALID')
                resources.append((item['resource_id'],item['version_id']))
            if len(set(resources))!=len(resources):
                raise QuestionRepositoryError('QUESTION_RESULT_INVALID')
            source_id,source_version_id=resources[0]
        elif mode=='general_ungrounded':
            if (source_id is not None or source_version_id is not None or context_sources
                or payload.get('context_mode','raw_only') not in ('raw_only','general_ungrounded')):
                raise QuestionRepositoryError('QUESTION_RESULT_INVALID')
            resources=[]
        else:
            resources=[(source_id,source_version_id)]
            if (payload.get('context_mode','raw_only')!='raw_only'
                or any(not isinstance(value,str) or not _SAFE_ID.fullmatch(value) for pair in resources for value in pair)):
                raise QuestionRepositoryError('QUESTION_RESULT_INVALID')
        items=[{'origin':'raw_source','context_item_id':source,'source_id':source,'source_version_id':version,
            'digest_sha256':None} for source,version in resources]
        actual_items=[{name:getattr(item,name,None) for name in ('origin','context_item_id','source_id','source_version_id','digest_sha256')}
            for item in context_sources]
        if actual_items!=items and (knowledge is None or resolved_context_sources is None):
            raise QuestionRepositoryError('QUESTION_RESULT_INVALID')
        if resolved_context_sources is not None:
            if not isinstance(resolved_context_sources,tuple) or [
                {name:getattr(item,name,None) for name in ('origin','context_item_id','source_id','source_version_id','digest_sha256')}
                for item in resolved_context_sources]!=items:
                raise QuestionRepositoryError('QUESTION_RESULT_INVALID')
        if knowledge is not None:
            # 원 body/resolved는 그대로 검증하고, 실제 사용한 순서 보존 부분집합만 snapshot/primary로 삼는다.
            if not actual_items or [item for item in items if item in actual_items]!=actual_items:
                raise QuestionRepositoryError('QUESTION_RESULT_INVALID')
            items=actual_items
            resources=[(item['source_id'],item['source_version_id']) for item in items]
            source_id,source_version_id=resources[0]
        authorization=dict(egress_authorization)
        frozen=authorization.get('frozen_routing_context')
        if authorization.get('provider_owner') is not True:
            raise QuestionRepositoryError('QUESTION_NEW_RUN_REQUIRED',status=409)
        if (not isinstance(frozen,Mapping) or frozen.get('fingerprint')!=authorization.get('policy_fingerprint')
            or not isinstance(authorization.get('policy_fingerprint'),str)
            or not re.fullmatch(r'sha256:[0-9a-f]{64}',authorization['policy_fingerprint'])
            or not isinstance(frozen.get('payload_fingerprint'),str)
            or not re.fullmatch(r'sha256:[0-9a-f]{64}',frozen['payload_fingerprint'])):
            raise QuestionRepositoryError('QUESTION_RESULT_INVALID')
        egress_id=self._opaque_id('egress',run_id,str(authorization['policy_fingerprint']),frozen['payload_fingerprint'])
        routing_id=self._opaque_id('routing',run_id)
        routing_policy_id=self._opaque_id('routing-policy',str(selection.binding_version),selection.deployment_id)
        if (authorization.get('egress_decision_id')!=egress_id or authorization.get('routing_decision_id')!=routing_id
            or authorization.get('routing_policy_version_id')!=routing_policy_id):
            raise QuestionRepositoryError('QUESTION_RESULT_INVALID')
        expected_run=self._run_canonical_payload(question=actual_question,source_id=source_id,
            source_version_id=source_version_id,context_mode=mode,request_fingerprint=request_fingerprint,
            selection=selection,frozen_scope=frozen)
        versions=[version for _,version in resources]
        scope_id=self._opaque_id('scope',mode,*versions)
        scope_snapshot_id=self._opaque_id('scope-snapshot',run_id)
        run_snapshot_id=self._opaque_id('run-snapshot',run_id)
        conversation_id=self._opaque_id('conversation',run_id)
        try:
            with self._cloud_store._transaction(self._cloud_context(context,'question.execute')) as connection:
                connection.execute('SELECT pg_advisory_xact_lock(hashtextextended(%s,0))',
                    ('question-egress|'+context.tenant_id+'|'+context.workspace_id+'|'+run_id,))
                current=connection.execute('SELECT state,version,created_by,trace_id,canonical_json,conversation_id FROM runs '
                    'WHERE tenant_id=%s AND workspace_id=%s AND record_id=%s FOR UPDATE',
                    (context.tenant_id,context.workspace_id,run_id)).fetchone()
                if (current is None or current[2]!=context.actor_id or current[3]!=context.trace_id
                    or current[4]!=expected_run or current[5]!=conversation_id):
                    raise QuestionRepositoryError('IDEMPOTENCY_KEY_REUSED',status=409)
                if current[0] not in {'accepted','planning','retrieving','generating','validating'}:
                    raise QuestionRepositoryError('QUESTION_NEW_RUN_REQUIRED',status=409)
                stored=connection.execute('SELECT e.canonical_json,d.canonical_json,d.routing_policy_version_id,'
                    'a.actor_id,a.outcome,a.trace_id,a.policy_version FROM egress_decisions e '
                    'JOIN routing_decisions d ON d.tenant_id=e.tenant_id AND d.workspace_id=e.workspace_id AND d.egress_decision_id=e.record_id '
                    'JOIN audit_events a ON a.tenant_id=e.tenant_id AND a.workspace_id=e.workspace_id '
                    "AND a.target_id=e.run_id AND a.action='question.egress.authorize' AND a.event_id=%s "
                    'WHERE e.tenant_id=%s AND e.workspace_id=%s AND e.run_id=%s AND e.record_id=%s AND d.record_id=%s',
                    (self._opaque_id('audit-egress',run_id,egress_id),context.tenant_id,context.workspace_id,run_id,egress_id,routing_id)).fetchone()
                if (stored is None or stored[0].get('allowed') is not True or stored[0].get('run_id')!=run_id
                    or stored[0].get('frozen_routing_context')!=frozen or stored[1].get('run_id')!=run_id
                    or stored[1].get('routing_status')!='selected' or stored[1].get('selected_deployment_id')!=selection.deployment_id
                    or stored[2:]!=(routing_policy_id,context.actor_id,'succeeded',context.trace_id,context.policy_version)):
                    raise QuestionRepositoryError('QUESTION_RESULT_INVALID')
                for prefix in ('notebook-delete','unbind-notebook'):
                    connection.execute('SELECT pg_advisory_xact_lock(hashtextextended(%s,0))',
                        (f'{prefix}|{context.tenant_id}|{context.workspace_id}|{context.notebook_id}',))
                identity=connection.execute('SELECT 1 FROM identity_memberships m JOIN identity_users u ON u.user_id=m.user_id '
                    'JOIN user_accounts a ON a.tenant_id=m.tenant_id AND a.user_id=m.user_id '
                    "WHERE m.tenant_id=%s AND m.user_id=%s AND u.state='active' "
                    'AND NOT EXISTS(SELECT 1 FROM identity_org_tenant_memberships o WHERE o.tenant_id=m.tenant_id '
                    "AND o.user_id=m.user_id AND o.state<>'active')",(context.tenant_id,context.actor_id)).fetchone()
                if identity is None:
                    raise QuestionRepositoryError('QUESTION_SOURCE_UNAVAILABLE',status=404)
                # 빈 선택도 현재 Notebook의 존재/폐기를 확인한다. 일반 공유 Notebook을 owner 전용으로 바꾸지 않는다.
                notebook=connection.execute('SELECT 1 FROM notebooks n WHERE n.tenant_id=%s AND n.workspace_id=%s '
                    'AND n.notebook_id=%s AND NOT EXISTS(SELECT 1 FROM notebook_deletion_requests d '
                    'WHERE d.tenant_id=n.tenant_id AND d.workspace_id=n.workspace_id AND d.notebook_id=n.notebook_id '
                    "AND d.state IN ('accepted','deleting','completed'))",
                    (context.tenant_id,context.workspace_id,context.notebook_id)).fetchone()
                if notebook is None:
                    raise QuestionRepositoryError('NOTEBOOK_SCOPE_MISMATCH',status=409)
                try:
                    _current_auth_grant(context,connection,Action.QUERY)
                    _current_auth_grant(context,connection,Action.VIEW)
                    for source,version in resources:
                        connection.execute('SELECT pg_advisory_xact_lock(hashtextextended(%s,0))',
                            (f'retention-source|{context.tenant_id}|{context.workspace_id}|{source}',))
                        selected=connection.execute('SELECT 1 FROM notebooks n JOIN notebook_bindings b ON b.tenant_id=n.tenant_id '
                            'AND b.workspace_id=n.workspace_id AND b.notebook_id=n.notebook_id JOIN source_versions sv '
                            'ON sv.tenant_id=b.tenant_id AND sv.workspace_id=b.workspace_id AND sv.source_id=b.record_id AND sv.record_id=b.version_id '
                            'JOIN sources s ON s.tenant_id=sv.tenant_id AND s.workspace_id=sv.workspace_id AND s.record_id=sv.source_id '
                            'WHERE n.tenant_id=%s AND n.workspace_id=%s AND n.notebook_id=%s '
                            "AND b.binding_kind='source' AND b.record_id=%s AND b.version_id=%s AND s.state='ready' "
                            'AND NOT EXISTS(SELECT 1 FROM source_versions newer WHERE newer.tenant_id=sv.tenant_id '
                            'AND newer.workspace_id=sv.workspace_id AND newer.source_id=sv.source_id AND newer.version>sv.version) '
                            'AND NOT EXISTS(SELECT 1 FROM notebook_source_unbindings u WHERE u.tenant_id=b.tenant_id '
                            'AND u.workspace_id=b.workspace_id AND u.notebook_id=b.notebook_id AND u.source_id=b.record_id AND u.source_version_id=b.version_id) '
                            'AND NOT EXISTS(SELECT 1 FROM deletion_requests d WHERE d.tenant_id=s.tenant_id AND d.workspace_id=s.workspace_id '
                            'AND d.source_id=s.record_id AND d.source_active=false) '
                            'AND NOT EXISTS(SELECT 1 FROM notebook_deletion_requests d WHERE d.tenant_id=n.tenant_id '
                            "AND d.workspace_id=n.workspace_id AND d.notebook_id=n.notebook_id AND d.state IN ('accepted','deleting','completed')) "
                            'AND NOT EXISTS(SELECT 1 FROM identity_auth_source_access a WHERE a.tenant_id=sv.tenant_id AND a.workspace_id=sv.workspace_id '
                            'AND a.source_version_id=sv.record_id AND a.user_id=%s AND a.allowed=0)',
                            (context.tenant_id,context.workspace_id,context.notebook_id,source,version,context.actor_id)).fetchone()
                        if selected is None:
                            raise QuestionRepositoryError('NOTEBOOK_SCOPE_MISMATCH',status=409)
                        with _snapshot_read_scope(connection,context):
                            require_open_law_source_access(context,version,connection,action=Action.QUERY)
                        if not _website_snapshot_current(connection,context,version):
                            raise QuestionRepositoryError('QUESTION_SOURCE_UNAVAILABLE',status=404)
                except OpenLawAccessError as error:
                    cause=error
                    seen=set()
                    while cause is not None and id(cause) not in seen:
                        seen.add(id(cause))
                        if isinstance(cause,Error):
                            raise cause from None
                        cause=cause.__cause__ or cause.__context__
                    if connection.info.transaction_status==TransactionStatus.INERROR:
                        raise CloudDatabaseError('DATABASE_UNAVAILABLE',retryable=True) from None
                    raise QuestionRepositoryError('QUESTION_SOURCE_UNAVAILABLE',status=404) from None
                # 기존 INSERT helper의 충돌 무시를 실패 경로에서는 그대로 신뢰하지 않는다.
                def insert_exact(table,record_id,value,*,extra_columns=(),extra_values=()):
                    self._insert_canon(connection,context,table,record_id,value,
                        extra_columns=extra_columns,extra_values=extra_values)
                    columns=','.join(('canonical_json','created_by','trace_id',*extra_columns))
                    actual=connection.execute(f'SELECT {columns} FROM {table} WHERE tenant_id=%s AND workspace_id=%s AND record_id=%s',
                        (context.tenant_id,context.workspace_id,record_id)).fetchone()
                    # knowledge_scopes는 같은 범위/자료의 기존 공유 불변 scope일 수 있다.
                    exact=(actual is not None and actual[0]==dict(value) and actual[3:]==extra_values
                        and (table=='knowledge_scopes' or actual[1:3]==(context.actor_id,context.trace_id)))
                    if not exact:
                        raise QuestionRepositoryError('IDEMPOTENCY_KEY_REUSED',status=409)
                scope_payload={'source_version_ids':versions,'mode':mode,'items':items}
                insert_exact('knowledge_scopes',scope_id,scope_payload)
                insert_exact('scope_snapshots',scope_snapshot_id,{'knowledge_scope_id':scope_id,**scope_payload},
                    extra_columns=('knowledge_scope_id',),extra_values=(scope_id,))
                insert_exact('run_snapshots',run_snapshot_id,{
                    'source_version_ids':versions,'knowledge_scope_id':scope_id,'authority':['source'] if resources else [],
                    'weights_requested':{},'weights_effective':{},'weight_clamps':[],'ruleset_snapshot_ids':[],
                    'routing_policy_version_id':routing_policy_id,'candidate_order':[
                        self._opaque_id('deployment',selection.deployment_id,str(selection.binding_version))],
                    'data_area':'workspace','data_classification':'workspace_private','egress_decision_id':egress_id,
                    'egress_policy_fingerprint':authorization['policy_fingerprint'],'frozen_routing_context':dict(frozen),
                    'user_policy_version':context.policy_version,'organization_policy_version':context.policy_version,
                    'cost_limit':0,'currency':'USD',
                    'prompt_version':'general-conversation-v1' if mode=='general_ungrounded' else 'cp3-grounded-question-v1',
                    'tool_version':'provider-chat-v1' if mode=='general_ungrounded' else 'document-index-v1'},
                    extra_columns=('run_id','scope_snapshot_id','routing_policy_version_id'),
                    extra_values=(run_id,scope_snapshot_id,routing_policy_id))
                connection.execute('WITH inserted AS (INSERT INTO notebook_bindings '
                    '(tenant_id,workspace_id,notebook_id,binding_kind,record_id,version_id,created_by,created_at) '
                    "VALUES(%s,%s,%s,'conversation_thread',%s,NULL,%s,now()) ON CONFLICT DO NOTHING RETURNING 1) "
                    'INSERT INTO notebook_activities(tenant_id,workspace_id,notebook_id,sequence,activity_kind,actor_id,occurred_at) '
                    'SELECT %s,%s,%s,coalesce((SELECT max(sequence) FROM notebook_activities WHERE tenant_id=%s '
                    "AND workspace_id=%s AND notebook_id=%s),0)+1,'context_bound',%s,now() FROM inserted",
                    (context.tenant_id,context.workspace_id,context.notebook_id,conversation_id,context.actor_id,
                     context.tenant_id,context.workspace_id,context.notebook_id,context.tenant_id,context.workspace_id,
                     context.notebook_id,context.actor_id))
                bound=connection.execute('SELECT created_by FROM notebook_bindings WHERE tenant_id=%s AND workspace_id=%s '
                    "AND notebook_id=%s AND binding_kind='conversation_thread' AND record_id=%s",
                    (context.tenant_id,context.workspace_id,context.notebook_id,conversation_id)).fetchone()
                if bound!=(context.actor_id,):
                    raise QuestionRepositoryError('NOTEBOOK_SCOPE_MISMATCH',status=409)
                self._transition(connection,context,run_id,int(current[1]),'failed')
                self._record_run_cost(connection,context,run_id,selection)
                if getattr(self._cloud_store,'_notification_inbox_enabled',False):
                    from .notification_events import enqueue_completed_event
                    enqueue_completed_event(connection,context,
                        origin_event_id=self._opaque_id('tr',run_id,'failed',str(current[1])),notebook_id=context.notebook_id)
        except QuestionRepositoryError:
            raise
        except NotificationError as error:
            raise QuestionRepositoryError('QUESTION_DATABASE_UNAVAILABLE',status=503,
                retryable=error.http_status>=500) from None
        except CloudDatabaseError as error:
            raise QuestionRepositoryError('QUESTION_DATABASE_UNAVAILABLE',status=503,retryable=error.retryable) from None

    def persist_completed(
        self, context: QuestionContext, *, run_id: str, source_id: str | None,
        source_version_id: str | None, question: str, selection: TextModelSelection,
        evidence: tuple[IndexedEvidenceChunk, ...], result: GroundedTextResult,
        provider_called: bool = True,
        egress_authorization: Mapping[str, object] | None = None,
        context_mode: str = "raw_only",
        context_sources: tuple[object, ...] | None = None,
        request_fingerprint: str | None = None,
        access_source_version_ids: tuple[str, ...] = (),
        external_citations: tuple[object, ...] = (),
        process: Mapping[str, object] | None = None,
    ) -> StoredQuestionAnswer:
        # 답변 과정은 허용 목록 검사를 통과한 값만 결과 정규화 JSON에 함께 남긴다(digest 포함).
        process = safe_answer_process(process)
        if external_citations and context.notebook_id is None:
            raise QuestionRepositoryError("QUESTION_RESULT_INVALID")
        if (
            not _SAFE_ID.fullmatch(run_id) or not question.strip()
            or request_fingerprint is not None
            and not re.fullmatch(r"sha256:[0-9a-f]{64}", request_fingerprint)
        ):
            raise QuestionRepositoryError("QUESTION_RESULT_INVALID")
        evidence_by_id = {item.chunk_id: item for item in evidence}
        if any(chunk_id not in evidence_by_id for chunk_id in result.cited_chunk_ids):
            raise QuestionRepositoryError("QUESTION_RESULT_INVALID")

        context_items = tuple(context_sources or ())
        general = context_mode == "general_ungrounded"
        if general:
            if context_items or source_id is not None or source_version_id is not None or evidence or result.cited_chunk_ids:
                raise QuestionRepositoryError("QUESTION_RESULT_INVALID")
        elif not context_items:
            if source_id is None or source_version_id is None:
                raise QuestionRepositoryError("QUESTION_RESULT_INVALID")
            context_items = (type("LegacyQuestionSource", (), {
                "origin": "raw_source", "context_item_id": source_id,
                "source_id": source_id, "source_version_id": source_version_id,
                "digest_sha256": None,
            })(),)
        source_versions = [str(item.source_version_id) for item in context_items]
        if context_mode not in {"raw_only", "daon_priority", "mixed", "general_ungrounded"}:
            raise QuestionRepositoryError("QUESTION_RESULT_INVALID")
        source_context = {
            (str(item.source_id), str(item.source_version_id)): item for item in context_items
        }
        if len(source_context) != len(context_items):
            raise QuestionRepositoryError("QUESTION_RESULT_INVALID")
        if any(
            (item.source_id, item.source_version_id) not in source_context
            for item in evidence
        ):
            raise QuestionRepositoryError("QUESTION_RESULT_INVALID")
        scope_id = self._opaque_id("scope", context_mode, *source_versions)
        scope_snapshot_id = self._opaque_id("scope-snapshot", run_id)
        provider_id = self._opaque_id(
            "provider", selection.profile_id, str(selection.binding_version),
        )
        artifact_id = self._opaque_id("artifact", selection.provider_code, selection.model_id)
        deployment_id = self._opaque_id(
            "deployment", selection.deployment_id, str(selection.binding_version),
        )
        authorization = dict(egress_authorization or {})
        routing_policy_id = authorization.get("routing_policy_version_id") or self._opaque_id(
            "routing-policy", str(selection.binding_version), selection.deployment_id,
        )
        routing_decision_id = authorization.get("routing_decision_id") or self._opaque_id("routing", run_id)
        egress_decision_id = authorization.get("egress_decision_id")
        attempt_id = self._opaque_id("attempt", run_id, selection.deployment_id)
        run_snapshot_id = self._opaque_id("run-snapshot", run_id)
        run_result_id = self._opaque_id("run-result", run_id)
        conversation_id = self._opaque_id("conversation", run_id)

        citations = tuple(
            StoredCitation(
                self._opaque_id("citation", run_result_id, chunk_id),
                evidence_by_id[chunk_id].source_id,
                evidence_by_id[chunk_id].source_version_id,
                evidence_by_id[chunk_id].evidence_span_id,
                evidence_by_id[chunk_id].page,
                str(source_context[(
                    evidence_by_id[chunk_id].source_id,
                    evidence_by_id[chunk_id].source_version_id,
                )].origin),
                str(source_context[(
                    evidence_by_id[chunk_id].source_id,
                    evidence_by_id[chunk_id].source_version_id,
                )].context_item_id),
                {
                    "kind": evidence_by_id[chunk_id].locator_kind if evidence_by_id[chunk_id].locator_kind in {'image_region', 'sheet_cell', 'docx_block', 'pptx_block', 'audio_segment', 'pptx_slide', 'docx_part'} else "section" if evidence_by_id[chunk_id].locator_kind == "section" or str(source_context[(
                        evidence_by_id[chunk_id].source_id,
                        evidence_by_id[chunk_id].source_version_id,
                    )].origin) == "daon_knowledge" else "page",
                    "value": evidence_by_id[chunk_id].locator_value if evidence_by_id[chunk_id].locator_kind in {'image_region', 'sheet_cell', 'docx_block', 'pptx_block', 'audio_segment', 'pptx_slide', 'docx_part'} else evidence_by_id[chunk_id].evidence_span_id
                    if evidence_by_id[chunk_id].locator_kind == "section" or str(source_context[(
                        evidence_by_id[chunk_id].source_id,
                        evidence_by_id[chunk_id].source_version_id,
                    )].origin) == "daon_knowledge"
                    else str(evidence_by_id[chunk_id].page),
                },
            )
            for chunk_id in result.cited_chunk_ids
        )
        external_rows = tuple(
            (StoredCitation(self._opaque_id("extcit", run_result_id, item.chunk.chunk_id), item.document_id, item.document_version_id, item.block_id, item.page,
                            item.origin, item.work_package_id, {"kind": "section", "value": item.block_id}, item.document_name[:1024] if item.document_name else None), item)
            for item in external_citations
        )
        try:
            with self._cloud_store._transaction(
                self._cloud_context(context, "question.execute"),
            ) as connection:
                # Hold the connector SHARE lock until this result transaction
                # commits. A separate preflight cannot close the revocation gap.
                for version_id in dict.fromkeys((
                    *(str(item.source_version_id) for item in context_items
                      if str(item.origin) == 'raw_source'),
                    *access_source_version_ids,
                )):
                    require_open_law_source_access(context, version_id, connection, action=Action.QUERY)
                for version_id in dict.fromkeys((*source_versions, *access_source_version_ids)):
                    self._require_source_access(connection, context, version_id)
                if context.notebook_id is not None:
                    for item in context_items:
                        binding_kind = (
                            "knowledge_context"
                            if str(item.origin) == "daon_knowledge" else "source"
                        )
                        record_id = (
                            str(item.context_item_id)
                            if binding_kind == "knowledge_context" else str(item.source_id)
                        )
                        version_id = (
                            None if binding_kind == "knowledge_context"
                            else str(item.source_version_id)
                        )
                        selected = connection.execute(
                            "SELECT 1 FROM notebooks n WHERE n.tenant_id=%s AND n.workspace_id=%s "
                            "AND n.notebook_id=%s AND EXISTS (SELECT 1 FROM notebook_bindings nb "
                            "WHERE nb.tenant_id=n.tenant_id AND nb.workspace_id=n.workspace_id "
                            "AND nb.notebook_id=n.notebook_id AND nb.binding_kind=%s "
                            "AND nb.record_id=%s AND nb.version_id IS NOT DISTINCT FROM %s)",
                            (
                                context.tenant_id, context.workspace_id, context.notebook_id,
                                binding_kind, record_id, version_id,
                            ),
                        ).fetchone()
                        if selected is None:
                            raise QuestionRepositoryError(
                                "NOTEBOOK_SCOPE_MISMATCH", status=409,
                            )
                self._insert_canon(connection, context, "knowledge_scopes", scope_id, {
                    "source_version_ids": source_versions,
                    "mode": context_mode,
                    "items": [{
                        "origin": str(item.origin),
                        "context_item_id": str(item.context_item_id),
                        "source_id": str(item.source_id),
                        "source_version_id": str(item.source_version_id),
                        "digest_sha256": item.digest_sha256,
                    } for item in context_items],
                })
                self._insert_canon(connection, context, "scope_snapshots", scope_snapshot_id, {
                    "knowledge_scope_id": scope_id, "source_version_ids": source_versions,
                    "mode": context_mode,
                    "items": [{
                        "origin": str(item.origin),
                        "context_item_id": str(item.context_item_id),
                        "source_id": str(item.source_id),
                        "source_version_id": str(item.source_version_id),
                        "digest_sha256": item.digest_sha256,
                    } for item in context_items],
                }, extra_columns=("knowledge_scope_id",), extra_values=(scope_id,))
                self._insert_canon(connection, context, "provider_profiles", provider_id, {
                    "configured_profile_id": selection.profile_id,
                    "provider_code": selection.provider_code,
                    "binding_version": selection.binding_version,
                })
                self._insert_canon(connection, context, "model_artifacts", artifact_id, {
                    "provider_code": selection.provider_code, "model_id": selection.model_id,
                })
                self._insert_canon(connection, context, "model_deployments", deployment_id, {
                    "configured_deployment_id": selection.deployment_id,
                    "model_id": selection.model_id, "role": "text",
                    "binding_version": selection.binding_version,
                }, extra_columns=("provider_profile_id", "model_artifact_id"),
                    extra_values=(provider_id, artifact_id))
                self._insert_canon(connection, context, "routing_policy_versions", routing_policy_id, {
                    "binding_version": selection.binding_version,
                    "candidate_order": [deployment_id], "role": "text",
                })
                self._insert_canon(connection, context, "conversations", conversation_id, {
                    "current_run_id": run_id, "current_run_result_id": run_result_id,
                })
                frozen_scope = authorization.get("frozen_routing_context")
                replay_egress_scope = self._replay_egress_scope(selection, frozen_scope)
                self._insert_canon(connection, context, "runs", run_id,
                    self._run_canonical_payload(
                        question=question, source_id=source_id,
                        source_version_id=source_version_id, context_mode=context_mode,
                        request_fingerprint=request_fingerprint, selection=selection,
                        frozen_scope=frozen_scope,
                    ), state="accepted", extra_columns=("conversation_id",),
                    extra_values=(conversation_id,))
                version = self._transition(connection, context, run_id, 1, "planning")
                run_snapshot_payload: dict[str, object] = {
                    "source_version_ids": source_versions,
                    "knowledge_scope_id": scope_id, "authority": [] if general else ["source"],
                    "weights_requested": {}, "weights_effective": {}, "weight_clamps": [],
                    "ruleset_snapshot_ids": [], "routing_policy_version_id": routing_policy_id,
                    "candidate_order": [deployment_id], "data_area": "workspace",
                    "data_classification": "workspace_private",
                    "egress_decision_id": egress_decision_id,
                    "egress_policy_fingerprint": authorization.get("policy_fingerprint"),
                    "frozen_routing_context": authorization.get("frozen_routing_context"),
                    "user_policy_version": context.policy_version,
                    "organization_policy_version": context.policy_version,
                    "cost_limit": 0, "currency": "USD",
                    "prompt_version": "general-conversation-v1" if general else "cp3-grounded-question-v1",
                    "tool_version": "provider-chat-v1" if general else "document-index-v1",
                }
                self._insert_canon(connection, context, "run_snapshots", run_snapshot_id,
                    run_snapshot_payload,
                    extra_columns=("run_id", "scope_snapshot_id", "routing_policy_version_id"),
                    extra_values=(run_id, scope_snapshot_id, routing_policy_id))
                version = self._transition(connection, context, run_id, version, "retrieving")
                version = self._transition(connection, context, run_id, version, "generating")
                if provider_called:
                    self._insert_canon(connection, context, "routing_decisions", routing_decision_id, {
                        "run_id": run_id, "selected_deployment_id": deployment_id,
                        "candidate_order": [deployment_id], "reason": "selected_text_role_binding",
                        "egress_decision_id": egress_decision_id,
                    }, extra_columns=("run_id", "routing_policy_version_id", "egress_decision_id"),
                        extra_values=(run_id, routing_policy_id, egress_decision_id))
                    self._insert_canon(connection, context, "model_attempts", attempt_id, {
                        "run_id": run_id, "deployment_id": deployment_id,
                        "model_artifact_id": artifact_id, "outcome": "succeeded",
                        "usage": dict(result.usage),
                    }, extra_columns=(
                        "routing_decision_id", "model_deployment_id", "model_artifact_id",
                        "candidate_order", "started_at", "finished_at", "usage_json",
                    ), extra_values=(
                        routing_decision_id, deployment_id, artifact_id, 1,
                        datetime.now(timezone.utc), datetime.now(timezone.utc),
                        Jsonb(dict(result.usage)),
                    ))
                version = self._transition(connection, context, run_id, version, "validating")
                self._insert_canon(connection, context, "run_results", run_result_id, {
                    "run_id": run_id, "answer": result.answer,
                    "insufficient": result.insufficient,
                    "citation_ids": [item.citation_id for item in citations],
                    **({"process": process} if process is not None else {}),
                }, extra_columns=("run_id", "routing_decision_id", "selected_model_attempt_id"),
                    extra_values=(
                        run_id,
                        routing_decision_id if provider_called else None,
                        attempt_id if provider_called else None,
                    ))
                for citation in citations:
                    self._insert_canon(connection, context, "citations", citation.citation_id, {
                        "run_result_id": run_result_id, "source_id": citation.source_id,
                        "source_version_id": citation.source_version_id,
                        "evidence_span_id": citation.evidence_span_id, "page": citation.page,
                        "origin": citation.origin,
                        "context_item_id": citation.context_item_id,
                        "locator": dict(citation.locator or {
                            "kind": "page", "value": str(citation.page),
                        }),
                    }, extra_columns=("run_result_id", "source_version_id", "evidence_span_id"),
                        extra_values=(run_result_id, citation.source_version_id, citation.evidence_span_id))
                for citation, item in external_rows:
                    connection.execute(
                        "INSERT INTO question_external_citations(tenant_id,workspace_id,notebook_id,citation_id,run_result_id,connector_id,project_id,project_name,"
                        "work_package_id,work_package_name,document_id,document_version_id,understanding_run_id,block_id,page,document_name,body,body_sha256,created_by) "
                        "VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s) ON CONFLICT DO NOTHING",
                        (context.tenant_id, context.workspace_id, context.notebook_id, citation.citation_id, run_result_id, item.connector_id, item.project_id, item.project_name,
                         item.work_package_id, item.work_package_name, item.document_id, item.document_version_id, item.understanding_run_id, item.block_id, item.page,
                         item.document_name, item.text, hashlib.sha256(item.text.encode("utf-8")).hexdigest(), context.actor_id))
                self._transition(connection, context, run_id, version, "completed")
                if provider_called:
                    self._record_run_cost(connection,context,run_id,selection,result=result,model_attempt_id=attempt_id)
                if context.notebook_id is not None:
                    connection.execute(
                        "WITH inserted AS (INSERT INTO notebook_bindings "
                        "(tenant_id,workspace_id,notebook_id,binding_kind,record_id,version_id,created_by,created_at) "
                        "VALUES (%s,%s,%s,'conversation_thread',%s,NULL,%s,%s) "
                        "ON CONFLICT DO NOTHING RETURNING 1) "
                        "INSERT INTO notebook_activities "
                        "(tenant_id,workspace_id,notebook_id,sequence,activity_kind,actor_id,occurred_at) "
                        "SELECT %s,%s,%s,coalesce((SELECT max(sequence) FROM notebook_activities "
                        "WHERE tenant_id=%s AND workspace_id=%s AND notebook_id=%s),0)+1,"
                        "'context_bound',%s,%s FROM inserted",
                        (
                            context.tenant_id, context.workspace_id, context.notebook_id,
                            conversation_id, context.actor_id, datetime.now(timezone.utc),
                            context.tenant_id, context.workspace_id, context.notebook_id,
                            context.tenant_id, context.workspace_id, context.notebook_id,
                            context.actor_id, datetime.now(timezone.utc),
                        ),
                    )
                connection.execute(
                    "INSERT INTO audit_events (event_id,tenant_id,workspace_id,actor_id,action,"
                    "target_type,target_id,outcome,trace_id,policy_version,metadata) "
                    "VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)",
                    (
                        self._opaque_id("audit", run_id), context.tenant_id,
                        context.workspace_id, context.actor_id, "question.answer",
                        "Run", run_id, "succeeded", context.trace_id,
                        context.policy_version, json.dumps({
                            "source_id": source_id, "source_version_id": source_version_id,
                            "context_mode": context_mode,
                            "source_version_ids": source_versions,
                            "citation_count": len(citations),
                        }),
                    ),
                )
                if getattr(self._cloud_store, '_notification_inbox_enabled', False):
                    from .notification_events import enqueue_completed_event
                    enqueue_completed_event(connection, context, origin_event_id=self._opaque_id('audit', run_id),
                        notebook_id=context.notebook_id)
        except OpenLawAccessError:
            raise QuestionRepositoryError('QUESTION_SOURCE_UNAVAILABLE', status=404) from None
        except QuestionRepositoryError:
            raise
        except CloudDatabaseError as error:
            raise QuestionRepositoryError(
                "QUESTION_DATABASE_UNAVAILABLE", status=503, retryable=error.retryable,
            ) from None
        return StoredQuestionAnswer(
            run_id, run_result_id, result.answer, result.insufficient, (*citations, *(row[0] for row in external_rows)),
            selection.provider_kind, replay_egress_scope, process,
        )
