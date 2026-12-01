"""문서 템플릿 저장소(WO-N11 ③-0 작업 3). 표 `document_templates`(0091)와 객체 저장소 영역 `template`.

- 조직 템플릿은 workspace_id 자리에 `org-templates`를 쓴다. 형식(pptx·docx)마다 조직 기본은 하나(부분 유일 색인).
- 학습 문서로 만든 템플릿은 (작업공간·형식·원본 sha256)마다 하나. 동시 저장은 유일 색인으로 하나만 남기고
  늦게 온 쪽은 방금 올린 객체를 지운 뒤 기존 것을 돌려준다.
- 파일 바이트는 객체 저장소에 두고 sha256·크기를 표에 적는다. 읽을 때 어긋나면 `TEMPLATE_UNAVAILABLE`.
- 제공된 템플릿은 원본 그대로 저장한다(옛 글자 지우기는 쓸 때 `make_template`으로 한다). 조직 템플릿 정보(info_json)는
  올릴 때 `make_template` 정보로 만든다(③ 개정, 실패하면 빈 정보).
- 권한 판단(시스템 관리자·작업공간 보기/편집)과 감사 기록은 경로 층이 맡는다. 여기서는 테넌트·작업공간 범위만 지킨다.
"""

from __future__ import annotations

import hashlib
import json
import re
import secrets
from dataclasses import dataclass
from typing import Any

from psycopg.types.json import Jsonb

from .authoring.template_maker import TemplateResult, make_template
from .authoring.templates import AuthoringError
from .cloud_storage import CloudAccessContext, CloudDatabaseError
from .object_queue import ObjectKeyPolicy, ObjectQueueError, ObjectStoragePort
from .office_package import OFFICE_MAX_BYTES, check_template_package
from .source_ingest import SourceRejected
from .studio_workspace import StudioContext

ORG_WORKSPACE = "org-templates"
OBJECT_AREA = "template"
TEMPLATE_MAX_BYTES = 25 * 1024 * 1024
NAME_MAX = 300  # 표 상한. 사용자가 바꾸는 이름(1~80자)은 경로 층이 줄인다.
_FORMATS = ("pptx", "docx")
_SHA256 = re.compile(r"^[0-9a-f]{64}$")
_CONTROL = re.compile(r"[\x00-\x1f\x7f]")
_READ, _WRITE = "document_template.read", "document_template.write"
_READER = "document-template-reader"
_CONTENT_TYPES = {
    ("pptx", False): "application/vnd.openxmlformats-officedocument.presentationml.presentation",
    ("pptx", True): "application/vnd.openxmlformats-officedocument.presentationml.template",
    ("docx", False): "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
    ("docx", True): "application/vnd.openxmlformats-officedocument.wordprocessingml.template",
}
_COLUMNS = ("template_id,scope,format,name,origin,source_version_id,source_sha256,sha256,byte_size,"
            "info_json,is_org_default,created_at,workspace_id,object_key")


@dataclass(frozen=True)
class DocumentTemplate:
    id: str
    scope: str
    format: str
    name: str
    origin: str
    source_version_id: str | None
    source_sha256: str | None
    sha256: str
    byte_size: int
    info: dict
    is_org_default: bool
    created_at: Any


@dataclass(frozen=True)
class _Row:
    template: DocumentTemplate
    workspace_id: str
    object_key: str


def _unavailable() -> AuthoringError:
    return AuthoringError("TEMPLATE_UNAVAILABLE", 503)


def _unknown() -> AuthoringError:
    return AuthoringError("TEMPLATE_UNKNOWN", 404)


def _invalid(reason: str) -> AuthoringError:
    return AuthoringError(f"DOCUMENT_TEMPLATE_INVALID:{reason}", 422)


def _format(fmt: str) -> str:
    if fmt not in _FORMATS:
        raise _invalid("format")
    return fmt


def _name(name: str) -> str:
    value = name.strip() if isinstance(name, str) else ""
    if not 1 <= len(value) <= NAME_MAX or _CONTROL.search(value):  # 제어 문자(줄바꿈·DEL 포함)는 받지 않는다
        raise _invalid("name")
    return value


def _row(values: Any) -> _Row:
    info = values[9]
    if isinstance(info, (str, bytes)):
        info = json.loads(info)
    template = DocumentTemplate(
        id=str(values[0]), scope=str(values[1]), format=str(values[2]), name=str(values[3]), origin=str(values[4]),
        source_version_id=None if values[5] is None else str(values[5]),
        source_sha256=None if values[6] is None else str(values[6]),
        sha256=str(values[7]), byte_size=int(values[8]), info=dict(info or {}),
        is_org_default=bool(values[10]), created_at=values[11])
    return _Row(template, str(values[12]), str(values[13]))


def _is_template_package(content: bytes, fmt: str) -> bool:
    """안전 검사(check_office_package)를 지나야 한다. 본 파트가 템플릿 형식(.potx·.dotx)이면 True, 일반 문서면 False."""
    try:
        check_template_package(content, fmt)
    except SourceRejected as error:
        if str(error) == "MIME_MISMATCH":  # 안전 검사는 지났고 본 파트가 일반 문서(.pptx·.docx) 형식
            return False
        raise
    return True


def _upload_info(content: bytes, fmt: str) -> dict:
    """올린 조직 템플릿의 정보(레이아웃·스타일 빈도, 패턴 슬라이드). 파일은 원본 그대로 저장하고 정보만 만든다.
    만들기에 실패하면 빈 정보(쓸 때 다시 만든다)."""
    try:
        return dict(make_template(content, fmt).info)
    except Exception:  # noqa: BLE001 — 정보는 부가 기능이라 올리기를 막지 않는다
        return {}


class PostgresDocumentTemplateStore:
    def __init__(self, cloud_store: Any, object_storage: ObjectStoragePort) -> None:
        self._store = cloud_store
        self._objects = object_storage
        self._keys = ObjectKeyPolicy()

    # ------------------------------------------------------------ 맥락·객체
    @staticmethod
    def _org(tenant_id: str, actor_id: str, capability: str) -> CloudAccessContext:
        return CloudAccessContext(tenant_id, ORG_WORKSPACE, actor_id, capability)

    @staticmethod
    def _workspace(tenant_id: str, workspace_id: str, actor_id: str, capability: str) -> CloudAccessContext:
        if workspace_id == ORG_WORKSPACE:
            raise _invalid("workspace")
        return CloudAccessContext(tenant_id, workspace_id, actor_id, capability)

    def _put(self, scope: CloudAccessContext, content: bytes, content_type: str) -> tuple[str, str]:
        """객체를 staging에 올려 최종 키로 옮긴다. (최종 키, sha256)."""
        digest = hashlib.sha256(content).hexdigest()
        object_id = secrets.token_hex(16)
        staging_key = self._keys.staging_key(scope, OBJECT_AREA, object_id)
        final_key = self._keys.final_key(scope, OBJECT_AREA, object_id)
        try:
            staged = self._objects.put_staged(staging_key, content, content_type, digest)
            stored = self._objects.promote(staged, final_key, expected_digest=digest, expected_size=len(content),
                                           content_type=content_type)
        except (ObjectQueueError, OSError):
            # 복사 뒤 확인이 실패했을 수 있으므로 최종 키도 지운다(최선 노력).
            self._discard(staging_key)
            self._discard(final_key)
            raise _unavailable() from None
        self._discard(staging_key)
        return stored.key, digest

    def _discard(self, key: str) -> None:
        try:
            self._objects.delete(key)
        except Exception:  # 지우기는 최선 노력(남은 객체는 표가 가리키지 않는다)
            pass

    @staticmethod
    def _lock_org_format(connection: Any, tenant_id: str, fmt: str) -> set[str]:
        """같은 형식의 조직 행을 template_id 순서로 잠근다(기본 바꾸기끼리 교착 없음). 잠근 id 집합."""
        rows = connection.execute(
            "SELECT template_id FROM document_templates WHERE tenant_id=%s AND scope='org' AND format=%s "
            "AND deleted_at IS NULL ORDER BY template_id FOR UPDATE", (tenant_id, fmt)).fetchall()
        return {str(row[0]) for row in rows}

    @staticmethod
    def _select(connection: Any, where: str, params: tuple) -> _Row | None:
        found = connection.execute(f"SELECT {_COLUMNS} FROM document_templates WHERE {where}", params).fetchone()
        return None if found is None else _row(found)

    # ------------------------------------------------------------ 조직 템플릿(관리자)
    def upload_org(self, tenant_id: str, actor_id: str, *, fmt: str, name: str, content: bytes) -> DocumentTemplate:
        _format(fmt)
        clean_name = _name(name)
        if not isinstance(content, bytes) or not content:
            raise SourceRejected("CORRUPTED_SOURCE")
        if len(content) > min(TEMPLATE_MAX_BYTES, OFFICE_MAX_BYTES):
            raise SourceRejected("LIMIT_EXCEEDED")
        is_template = _is_template_package(content, fmt)
        info = _upload_info(content, fmt)
        scope = self._org(tenant_id, actor_id, _WRITE)
        key, digest = self._put(scope, content, _CONTENT_TYPES[(fmt, is_template)])
        template_id = "dt-" + secrets.token_hex(16)
        try:
            with self._store._transaction(scope) as connection:
                connection.execute(
                    "INSERT INTO document_templates(tenant_id,workspace_id,template_id,scope,format,name,origin,object_key,"
                    "sha256,byte_size,info_json,is_org_default,created_by) VALUES (%s,%s,%s,'org',%s,%s,'upload',%s,%s,%s,%s,false,%s)",
                    (tenant_id, ORG_WORKSPACE, template_id, fmt, clean_name, key, digest, len(content), Jsonb(info), actor_id))
        except CloudDatabaseError:
            self._discard(key)
            raise _unavailable() from None
        except BaseException:
            self._discard(key)
            raise
        # 올리기는 끝났다. 그 형식의 첫 조직 템플릿이면 따로 기본으로 한다. 다른 관리자가 같은 형식 첫 기본을
        # 먼저 넣어 유일 색인에 걸리면 올린 템플릿은 기본이 아닌 채로 둔다.
        try:
            with self._store._transaction(scope) as connection:
                connection.execute(
                    "UPDATE document_templates SET is_org_default=true WHERE tenant_id=%s AND template_id=%s AND deleted_at IS NULL AND NOT EXISTS("
                    "SELECT 1 FROM document_templates d WHERE d.tenant_id=%s AND d.format=%s AND d.scope='org' "
                    "AND d.is_org_default AND d.deleted_at IS NULL)", (tenant_id, template_id, tenant_id, fmt))
        except CloudDatabaseError as error:
            if error.code != "DATABASE_CONSTRAINT_VIOLATION":
                raise _unavailable() from None
        # 두 거래 사이에 다른 관리자가 지웠으면 성공으로 돌려주지 않는다.
        try:
            with self._store._transaction(self._org(tenant_id, actor_id, _READ)) as connection:
                row = self._select(connection, "tenant_id=%s AND template_id=%s AND deleted_at IS NULL", (tenant_id, template_id))
        except CloudDatabaseError:
            raise _unavailable() from None
        if row is None:
            raise _unavailable()
        return row.template

    def set_org_default(self, tenant_id: str, actor_id: str, template_id: str) -> DocumentTemplate:
        try:
            with self._store._transaction(self._org(tenant_id, actor_id, _WRITE)) as connection:
                target = self._select(connection, "tenant_id=%s AND template_id=%s AND scope='org' AND deleted_at IS NULL",
                                      (tenant_id, template_id))
                if target is None:
                    raise _unknown()
                fmt = target.template.format
                if template_id not in self._lock_org_format(connection, tenant_id, fmt):
                    raise _unknown()  # 잠그기 전에 지워졌다
                connection.execute(
                    "UPDATE document_templates SET is_org_default=false, updated_at=now() WHERE tenant_id=%s AND scope='org' "
                    "AND format=%s AND is_org_default AND template_id<>%s", (tenant_id, fmt, template_id))
                connection.execute(
                    "UPDATE document_templates SET is_org_default=true, updated_at=now() WHERE tenant_id=%s AND template_id=%s",
                    (tenant_id, template_id))
                row = self._select(connection, "tenant_id=%s AND template_id=%s", (tenant_id, template_id))
        except CloudDatabaseError:
            raise _unavailable() from None
        if row is None:
            raise _unavailable()
        return row.template

    def org_default(self, tenant_id: str, fmt: str) -> DocumentTemplate | None:
        _format(fmt)
        try:
            with self._store._transaction(self._org(tenant_id, _READER, _READ)) as connection:
                row = self._select(connection, "tenant_id=%s AND scope='org' AND format=%s AND is_org_default AND deleted_at IS NULL",
                                   (tenant_id, fmt))
        except CloudDatabaseError:
            raise _unavailable() from None
        return None if row is None else row.template

    def list_org(self, tenant_id: str) -> list[DocumentTemplate]:
        """관리자 목록: 그 테넌트의 조직 템플릿(지운 것 제외)."""
        try:
            with self._store._transaction(self._org(tenant_id, _READER, _READ)) as connection:
                rows = connection.execute(
                    f"SELECT {_COLUMNS} FROM document_templates WHERE tenant_id=%s AND scope='org' AND deleted_at IS NULL "
                    "ORDER BY created_at, template_id", (tenant_id,)).fetchall()
        except CloudDatabaseError:
            raise _unavailable() from None
        return [_row(values).template for values in rows]

    # ------------------------------------------------------------ 학습 문서로 만든 템플릿
    def find_generated(self, context: StudioContext, fmt: str, source_sha256: str) -> DocumentTemplate | None:
        _format(fmt)
        try:
            with self._store._transaction(self._workspace(context.tenant_id, context.workspace_id, context.actor_id, _READ)) as connection:
                row = self._select(connection, "tenant_id=%s AND workspace_id=%s AND format=%s AND origin='generated' "
                                   "AND source_sha256=%s AND deleted_at IS NULL",
                                   (context.tenant_id, context.workspace_id, fmt, source_sha256))
        except CloudDatabaseError:
            raise _unavailable() from None
        return None if row is None else row.template

    def save_generated(self, context: StudioContext, *, fmt: str, name: str, source_version_id: str | None,
                       source_sha256: str, result: TemplateResult) -> DocumentTemplate:
        _format(fmt)
        if not isinstance(source_sha256, str) or not _SHA256.fullmatch(source_sha256):
            raise _invalid("source_sha256")
        if result.format != fmt or not isinstance(result.content, bytes) or not result.content:
            raise _invalid("result")
        if len(result.content) > TEMPLATE_MAX_BYTES:
            raise SourceRejected("LIMIT_EXCEEDED")
        clean_name = _name(name)
        existing = self.find_generated(context, fmt, source_sha256)
        if existing is not None:
            return existing
        scope = self._workspace(context.tenant_id, context.workspace_id, context.actor_id, _WRITE)
        key, digest = self._put(scope, result.content, _CONTENT_TYPES[(fmt, False)])
        template_id = "dt-" + secrets.token_hex(16)
        try:
            with self._store._transaction(scope) as connection:
                inserted = connection.execute(
                    "INSERT INTO document_templates(tenant_id,workspace_id,template_id,scope,format,name,origin,source_version_id,"
                    "source_sha256,object_key,sha256,byte_size,info_json,is_org_default,created_by) "
                    "VALUES (%s,%s,%s,'workspace',%s,%s,'generated',%s,%s,%s,%s,%s,%s,false,%s) "
                    "ON CONFLICT (tenant_id,workspace_id,format,source_sha256) WHERE origin='generated' AND deleted_at IS NULL "
                    "DO NOTHING RETURNING template_id",
                    (context.tenant_id, context.workspace_id, template_id, fmt, clean_name, source_version_id, source_sha256,
                     key, digest, len(result.content), Jsonb(dict(result.info)), context.actor_id)).fetchone()
                conflict = inserted is None
                if conflict:
                    # 동시에 같은 학습 문서로 저장한 쪽이 먼저 남았다: 이 넣기는 하지 않고 기존 것을 돌려준다.
                    row = self._select(connection, "tenant_id=%s AND workspace_id=%s AND format=%s AND origin='generated' "
                                       "AND source_sha256=%s AND deleted_at IS NULL",
                                       (context.tenant_id, context.workspace_id, fmt, source_sha256))
                else:
                    row = self._select(connection, "tenant_id=%s AND template_id=%s", (context.tenant_id, template_id))
        except CloudDatabaseError:
            self._discard(key)
            raise _unavailable() from None
        except BaseException:
            self._discard(key)
            raise
        if conflict:
            self._discard(key)  # 이 넣기는 하지 않았으므로 방금 올린 객체는 아무도 가리키지 않는다
        if row is None:
            raise _unavailable()  # 넣기가 됐으면 객체는 표가 가리키므로 지우지 않는다
        return row.template

    # ------------------------------------------------------------ 읽기(조직 + 작업공간)
    def list_for_workspace(self, tenant_id: str, workspace_id: str) -> list[DocumentTemplate]:
        try:
            with self._store._transaction(self._workspace(tenant_id, workspace_id, _READER, _READ)) as connection:
                rows = connection.execute(
                    f"SELECT {_COLUMNS} FROM document_templates WHERE tenant_id=%s AND deleted_at IS NULL "
                    "AND (workspace_id=%s OR scope='org') "
                    "ORDER BY CASE scope WHEN 'org' THEN 0 ELSE 1 END, created_at, template_id",
                    (tenant_id, workspace_id)).fetchall()
        except CloudDatabaseError:
            raise _unavailable() from None
        return [_row(values).template for values in rows]

    def _visible(self, tenant_id: str, workspace_id: str, template_id: str) -> _Row | None:
        if not isinstance(template_id, str) or not template_id:
            return None
        try:
            with self._store._transaction(self._workspace(tenant_id, workspace_id, _READER, _READ)) as connection:
                return self._select(connection, "tenant_id=%s AND template_id=%s AND deleted_at IS NULL "
                                    "AND (workspace_id=%s OR scope='org')", (tenant_id, template_id, workspace_id))
        except CloudDatabaseError:
            raise _unavailable() from None

    def get(self, tenant_id: str, workspace_id: str, template_id: str) -> DocumentTemplate | None:
        row = self._visible(tenant_id, workspace_id, template_id)
        return None if row is None else row.template

    def _read_row(self, tenant_id: str, row: _Row) -> bytes:
        expected_prefix = f"{tenant_id}/{row.workspace_id}/{OBJECT_AREA}/"
        if not row.object_key.startswith(expected_prefix):
            raise _unavailable()
        try:
            content = self._objects.get(row.object_key)
        except Exception:
            raise _unavailable() from None
        if (not isinstance(content, bytes) or len(content) != row.template.byte_size
                or hashlib.sha256(content).hexdigest() != row.template.sha256):
            raise _unavailable()
        return content

    def read_bytes(self, tenant_id: str, workspace_id: str, template_id: str) -> bytes:
        row = self._visible(tenant_id, workspace_id, template_id)
        if row is None:
            raise _unknown()
        return self._read_row(tenant_id, row)

    # ------------------------------------------------------------ 바꾸기(workspace_id None = 조직 템플릿)
    def _write_scope(self, tenant_id: str, actor_id: str, workspace_id: str | None) -> CloudAccessContext:
        if workspace_id is None:
            return self._org(tenant_id, actor_id, _WRITE)
        return self._workspace(tenant_id, workspace_id, actor_id, _WRITE)

    def rename(self, tenant_id: str, actor_id: str, workspace_id: str | None, template_id: str, name: str) -> DocumentTemplate:
        clean_name = _name(name)
        scope = self._write_scope(tenant_id, actor_id, workspace_id)
        try:
            with self._store._transaction(scope) as connection:
                changed = connection.execute(
                    "UPDATE document_templates SET name=%s, updated_at=now() WHERE tenant_id=%s AND workspace_id=%s "
                    "AND template_id=%s AND deleted_at IS NULL", (clean_name, tenant_id, scope.workspace_id, template_id)).rowcount
                if changed != 1:
                    raise _unknown()
                row = self._select(connection, "tenant_id=%s AND template_id=%s", (tenant_id, template_id))
        except CloudDatabaseError:
            raise _unavailable() from None
        if row is None:
            raise _unavailable()
        return row.template

    def delete(self, tenant_id: str, actor_id: str, workspace_id: str | None, template_id: str) -> None:
        """완전 지우기. 행을 지우고(조직 기본이면 기본도 함께 사라진다) 커밋 뒤 객체를 최선 노력으로 지운다."""
        scope = self._write_scope(tenant_id, actor_id, workspace_id)
        try:
            with self._store._transaction(scope) as connection:
                row = connection.execute(
                    "DELETE FROM document_templates WHERE tenant_id=%s AND workspace_id=%s AND template_id=%s "
                    "RETURNING object_key", (tenant_id, scope.workspace_id, template_id)).fetchone()
        except CloudDatabaseError:
            raise _unavailable() from None
        if row is None:
            raise _unknown()
        self._discard(str(row[0]))

    def promote(self, tenant_id: str, actor_id: str, workspace_id: str, template_id: str) -> DocumentTemplate:
        """작업공간 템플릿을 새 객체로 복사해 조직 템플릿으로 만들고 그 형식의 조직 기본으로 한다."""
        try:
            with self._store._transaction(self._workspace(tenant_id, workspace_id, actor_id, _READ)) as connection:
                source = self._select(connection, "tenant_id=%s AND workspace_id=%s AND template_id=%s AND scope='workspace' "
                                      "AND deleted_at IS NULL", (tenant_id, workspace_id, template_id))
        except CloudDatabaseError:
            raise _unavailable() from None
        if source is None:
            raise _unknown()
        content = self._read_row(tenant_id, source)
        original = source.template
        scope = self._org(tenant_id, actor_id, _WRITE)
        key, digest = self._put(scope, content, _CONTENT_TYPES[(original.format, False)])
        new_id = "dt-" + secrets.token_hex(16)
        try:
            with self._store._transaction(scope) as connection:
                self._lock_org_format(connection, tenant_id, original.format)
                connection.execute(
                    "UPDATE document_templates SET is_org_default=false, updated_at=now() WHERE tenant_id=%s AND scope='org' "
                    "AND format=%s AND is_org_default", (tenant_id, original.format))
                # 복사본은 올린 조직 템플릿으로 다룬다(origin 'upload'). 원래 학습 문서 정보는 출처로 남긴다.
                connection.execute(
                    "INSERT INTO document_templates(tenant_id,workspace_id,template_id,scope,format,name,origin,source_version_id,"
                    "source_sha256,object_key,sha256,byte_size,info_json,is_org_default,created_by) "
                    "VALUES (%s,%s,%s,'org',%s,%s,'upload',%s,%s,%s,%s,%s,%s,true,%s)",
                    (tenant_id, ORG_WORKSPACE, new_id, original.format, original.name, original.source_version_id,
                     original.source_sha256, key, digest, len(content), Jsonb(dict(original.info)), actor_id))
                row = self._select(connection, "tenant_id=%s AND template_id=%s", (tenant_id, new_id))
        except CloudDatabaseError:
            self._discard(key)
            raise _unavailable() from None
        except BaseException:
            self._discard(key)
            raise
        if row is None:
            raise _unavailable()
        return row.template
