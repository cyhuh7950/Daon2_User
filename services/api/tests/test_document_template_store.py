"""문서 템플릿 저장소(WO-N11 ③-0 작업 3): 0091 마이그레이션, 조직 기본, 생성 템플릿 멱등, 읽기 확인, 범위.

DB는 가짜 연결(메모리 sqlite, 같은 표·부분 유일 색인)로, 객체 저장소는 메모리 가짜로 시험한다.
"""
from __future__ import annotations

import hashlib
import io
import json
import re
import sqlite3
import unittest
import zipfile
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path

from docx import Document
from pptx import Presentation
from psycopg.types.json import Jsonb

from daon2_user_api.authoring.template_maker import TemplateResult
from daon2_user_api.authoring.templates import AuthoringError
from daon2_user_api.document_template_store import DocumentTemplate, PostgresDocumentTemplateStore
from daon2_user_api.object_queue import ObjectKeyPolicy, ObjectStorageError, StagedObject, StoredObject
from daon2_user_api.cloud_storage import CloudAccessContext
from daon2_user_api.source_ingest import SourceRejected
from daon2_user_api.studio_workspace import StudioContext

VERSIONS = Path(__file__).resolve().parents[1] / "migrations" / "versions"
SQL = (VERSIONS / "0091_document_templates.sql").read_text(encoding="utf-8")
PY = (VERSIONS / "0091_document_templates.py").read_text(encoding="utf-8")

# sqlite용 같은 표(제약·부분 유일 색인은 0091과 같은 뜻).
_FAKE_DDL = """
CREATE TABLE document_templates (
  tenant_id text NOT NULL, workspace_id text NOT NULL, template_id text NOT NULL,
  scope text NOT NULL CHECK (scope IN ('org','workspace')), format text NOT NULL CHECK (format IN ('pptx','docx')),
  name text NOT NULL CHECK (length(name) BETWEEN 1 AND 200), origin text NOT NULL CHECK (origin IN ('upload','generated')),
  source_version_id text NULL, source_sha256 text NULL, object_key text NOT NULL, sha256 text NOT NULL,
  byte_size integer NOT NULL, info_json text NOT NULL DEFAULT '{}', is_org_default boolean NOT NULL DEFAULT false,
  created_by text NOT NULL, created_at text NOT NULL DEFAULT (now()), updated_at text NOT NULL DEFAULT (now()),
  deleted_at text NULL,
  PRIMARY KEY (tenant_id,template_id),
  CHECK ((scope='org')=(workspace_id='org-templates')),
  CHECK (NOT is_org_default OR (scope='org' AND deleted_at IS NULL)),
  CHECK (origin<>'generated' OR source_sha256 IS NOT NULL)
);
CREATE UNIQUE INDEX document_templates_org_default_uniq ON document_templates(tenant_id,format)
  WHERE scope='org' AND is_org_default AND deleted_at IS NULL;
CREATE UNIQUE INDEX document_templates_generated_uniq ON document_templates(tenant_id,workspace_id,format,source_sha256)
  WHERE origin='generated' AND deleted_at IS NULL;
"""


class _Connection:
    def __init__(self, raw: sqlite3.Connection) -> None:
        self._raw = raw

    def execute(self, sql, params=()):
        sql = sql.replace("%s", "?").replace(" FOR UPDATE", "")
        converted = []
        for value in params:
            if isinstance(value, Jsonb):
                value = json.dumps(value.obj, ensure_ascii=False)
            elif isinstance(value, datetime):
                value = value.isoformat()
            converted.append(value)
        return self._raw.execute(sql, converted)


class FakeCloudStore:
    """`PostgresCloudStore._transaction`과 같은 모양. 맥락(테넌트·작업공간·권한)을 기록한다."""

    def __init__(self) -> None:
        self.raw = sqlite3.connect(":memory:", isolation_level=None)
        self.raw.create_function("now", 0, lambda: datetime.now(timezone.utc).isoformat())
        self.raw.executescript(_FAKE_DDL)
        self.contexts: list[CloudAccessContext] = []

    @contextmanager
    def _transaction(self, context: CloudAccessContext):
        self.contexts.append(context)
        self.raw.execute("BEGIN")
        try:
            yield _Connection(self.raw)
        except BaseException:
            self.raw.execute("ROLLBACK")
            raise
        self.raw.execute("COMMIT")


class FakeObjectStorage:
    def __init__(self) -> None:
        self.objects: dict[str, tuple[bytes, str]] = {}
        self.final_puts: list[str] = []
        self.deleted: list[str] = []

    def health(self) -> bool:
        return True

    def put_staged(self, key, content, content_type, digest):
        if hashlib.sha256(content).hexdigest() != digest:
            raise ObjectStorageError("OBJECT_CHECKSUM_MISMATCH")
        self.objects[key] = (content, content_type)
        return StagedObject(key, digest, len(content), content_type, "etag", None)

    def promote(self, staged, final_key, *, expected_digest, expected_size, content_type):
        content, _ = self.objects[staged.key]
        self.objects[final_key] = (content, content_type)
        self.final_puts.append(final_key)
        return StoredObject(final_key, expected_digest, expected_size, content_type, "etag", None)

    def get(self, key):
        return self.objects[key][0]

    def delete(self, key):
        self.deleted.append(key)
        self.objects.pop(key, None)

    def finals(self) -> dict[str, bytes]:
        return {k: v[0] for k, v in self.objects.items() if not k.startswith("_staging/")}


def _pptx(title: str = "덱") -> bytes:
    prs = Presentation()
    prs.core_properties.title = title
    buffer = io.BytesIO()
    prs.save(buffer)
    return buffer.getvalue()


def _docx() -> bytes:
    buffer = io.BytesIO()
    Document().save(buffer)
    return buffer.getvalue()


def _with_macro(content: bytes) -> bytes:
    source = zipfile.ZipFile(io.BytesIO(content))
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as target:
        for item in source.infolist():
            target.writestr(item, source.read(item.filename))
        target.writestr("ppt/vbaProject.bin", b"\x00" * 64)
    return out.getvalue()


def _context(tenant: str = "tenant-a", workspace: str = "ws-a") -> StudioContext:
    return StudioContext(tenant, workspace, "actor-1", "trace-1", "policy-1", "nb-1")


def _result(fmt: str = "pptx") -> TemplateResult:
    content = _pptx("생성") if fmt == "pptx" else _docx()
    return TemplateResult(content=content, format=fmt, info={"layouts": [], "removed_texts": [], "kept_pictures": 0})


class MigrationTests(unittest.TestCase):
    def test_migration_0091_creates_table_and_policies(self):
        self.assertIn("revision = '0091'", PY)
        self.assertIn("down_revision = '0090'", PY)
        self.assertIn("with_suffix('.sql')", PY)
        self.assertIn("DOCUMENT_TEMPLATES_FORWARD_RECOVERY_REQUIRED", PY)
        self.assertIn("<>'0090'", SQL)
        table = re.search(r"CREATE TABLE public\.document_templates \((.*?)\n\);", SQL, re.S)
        self.assertIsNotNone(table)
        body = table.group(1)
        for column in ("tenant_id text NOT NULL", "workspace_id text NOT NULL", "template_id text NOT NULL",
                       "scope text NOT NULL", "format text NOT NULL", "name text NOT NULL", "origin text NOT NULL",
                       "source_version_id text NULL", "source_sha256 text NULL", "object_key text NOT NULL",
                       "sha256 text NOT NULL", "byte_size bigint NOT NULL", "info_json jsonb NOT NULL",
                       "is_org_default boolean NOT NULL", "created_by text NOT NULL", "created_at timestamptz NOT NULL",
                       "updated_at timestamptz NOT NULL", "deleted_at timestamptz NULL"):
            self.assertIn(column, body)
        self.assertIn("scope IN ('org','workspace')", body)
        self.assertIn("format IN ('pptx','docx')", body)
        self.assertIn("origin IN ('upload','generated')", body)
        self.assertRegex(SQL, r"CREATE UNIQUE INDEX \w+ ON public\.document_templates\(tenant_id,format\)\s+"
                              r"WHERE scope='org' AND is_org_default AND deleted_at IS NULL;")
        self.assertRegex(SQL, r"CREATE UNIQUE INDEX \w+ ON public\.document_templates\(tenant_id,workspace_id,format,source_sha256\)\s+"
                              r"WHERE origin='generated' AND deleted_at IS NULL;")
        for text in ("ALTER TABLE public.document_templates OWNER TO daon_app",
                     "ALTER TABLE public.document_templates ENABLE ROW LEVEL SECURITY",
                     "ALTER TABLE public.document_templates FORCE ROW LEVEL SECURITY",
                     "CREATE POLICY document_templates_scope ON public.document_templates",
                     "CREATE POLICY document_templates_worker ON public.document_templates FOR SELECT",
                     "REVOKE ALL ON TABLE public.document_templates FROM PUBLIC",
                     "GRANT SELECT,INSERT,UPDATE ON public.document_templates TO daon_app"):
            self.assertIn(text, SQL)
        policy = re.search(r"CREATE POLICY document_templates_scope ON public\.document_templates(.*?);", SQL, re.S).group(1)
        self.assertEqual(policy.count("tenant_id=nullif(current_setting('app.tenant_id',true),'')"), 2)
        self.assertNotIn("DELETE", SQL.split("GRANT", 1)[1])

    def test_template_area_is_allowed_object_key_area(self):
        scope = CloudAccessContext("tenant-a", "org-templates", "actor-1", "document_template.write")
        self.assertEqual(ObjectKeyPolicy().final_key(scope, "template", "a" * 32), "tenant-a/org-templates/template/" + "a" * 32)


class StoreTests(unittest.TestCase):
    def setUp(self) -> None:
        self.db = FakeCloudStore()
        self.objects = FakeObjectStorage()
        self.store = PostgresDocumentTemplateStore(self.db, self.objects)

    def test_one_org_default_per_format(self):
        first = self.store.upload_org("tenant-a", "admin", fmt="pptx", name="첫째", content=_pptx("1"))
        self.assertTrue(first.is_org_default)  # 그 형식 첫 템플릿은 기본
        second = self.store.upload_org("tenant-a", "admin", fmt="pptx", name="둘째", content=_pptx("2"))
        self.assertFalse(second.is_org_default)
        docx = self.store.upload_org("tenant-a", "admin", fmt="docx", name="워드", content=_docx())
        self.assertTrue(docx.is_org_default)  # 형식마다 하나
        changed = self.store.set_org_default("tenant-a", "admin", second.id)
        self.assertTrue(changed.is_org_default)
        self.assertEqual(self.store.org_default("tenant-a", "pptx").id, second.id)
        self.assertFalse(self.store.get("tenant-a", "ws-a", first.id).is_org_default)
        self.assertEqual(self.store.org_default("tenant-a", "docx").id, docx.id)
        self.assertTrue(first.id.startswith("dt-"))
        self.assertEqual(first.scope, "org")
        self.assertTrue(all(key.startswith("tenant-a/org-templates/template/") for key in self.objects.finals()))

    def test_save_generated_is_idempotent_by_digest(self):
        context = _context()
        digest = "c" * 64
        first = self.store.save_generated(context, fmt="pptx", name="보고서 기반 템플릿", source_version_id="sv-1",
                                          source_sha256=digest, result=_result())
        self.assertEqual((first.scope, first.origin, first.source_sha256), ("workspace", "generated", digest))
        again = self.store.save_generated(context, fmt="pptx", name="보고서 기반 템플릿", source_version_id="sv-1",
                                          source_sha256=digest, result=_result())
        self.assertEqual(again.id, first.id)
        self.assertEqual(len(self.objects.final_puts), 1)  # 두 번째는 객체를 다시 저장하지 않는다
        # 동시 저장 흉내: 앞선 조회가 못 본 채 저장하면 유일 색인 충돌로 기존 것을 돌려주고 방금 올린 객체는 지운다.
        self.store.find_generated = lambda *args, **kwargs: None  # type: ignore[method-assign]
        raced = self.store.save_generated(context, fmt="pptx", name="보고서 기반 템플릿", source_version_id="sv-1",
                                          source_sha256=digest, result=_result())
        self.assertEqual(raced.id, first.id)
        self.assertEqual(len(self.objects.final_puts), 2)
        self.assertEqual(self.objects.deleted[-1], self.objects.final_puts[-1])
        self.assertEqual(len(self.objects.finals()), 1)  # 객체는 하나만 남는다
        count = self.db.raw.execute("SELECT count(*) FROM document_templates").fetchone()[0]
        self.assertEqual(count, 1)
        found = PostgresDocumentTemplateStore(self.db, self.objects).find_generated(context, "pptx", digest)
        self.assertEqual(found.id, first.id)
        self.assertIsNone(PostgresDocumentTemplateStore(self.db, self.objects).find_generated(context, "docx", digest))

    def test_read_bytes_checks_digest(self):
        template = self.store.save_generated(_context(), fmt="pptx", name="t", source_version_id="sv-1",
                                             source_sha256="d" * 64, result=_result())
        self.assertEqual(self.store.read_bytes("tenant-a", "ws-a", template.id), _result().content)
        key = next(iter(self.objects.finals()))
        self.objects.objects[key] = (b"tampered" + self.objects.objects[key][0][8:], "x")
        with self.assertRaises(AuthoringError) as raised:
            self.store.read_bytes("tenant-a", "ws-a", template.id)
        self.assertEqual(raised.exception.code, "TEMPLATE_UNAVAILABLE")
        self.objects.objects[key] = (self.objects.objects[key][0] + b"x", "x")  # 크기 어긋남
        with self.assertRaises(AuthoringError) as size:
            self.store.read_bytes("tenant-a", "ws-a", template.id)
        self.assertEqual(size.exception.code, "TEMPLATE_UNAVAILABLE")

    def test_templates_scoped_by_tenant_and_workspace(self):
        org_a = self.store.upload_org("tenant-a", "admin", fmt="pptx", name="A 조직", content=_pptx())
        org_b = self.store.upload_org("tenant-b", "admin", fmt="pptx", name="B 조직", content=_pptx())
        ws_a = self.store.save_generated(_context("tenant-a", "ws-a"), fmt="pptx", name="A 작업", source_version_id="sv-1",
                                         source_sha256="e" * 64, result=_result())
        ws_other = self.store.save_generated(_context("tenant-a", "ws-other"), fmt="pptx", name="다른 작업", source_version_id="sv-2",
                                             source_sha256="e" * 64, result=_result())
        listed = {t.id for t in self.store.list_for_workspace("tenant-a", "ws-a")}
        self.assertEqual(listed, {org_a.id, ws_a.id})
        self.assertIsNone(self.store.get("tenant-a", "ws-a", ws_other.id))
        self.assertIsNone(self.store.get("tenant-a", "ws-a", org_b.id))
        self.assertIsNone(self.store.get("tenant-b", "ws-a", ws_a.id))
        with self.assertRaises(AuthoringError) as raised:
            self.store.read_bytes("tenant-a", "ws-a", ws_other.id)
        self.assertEqual(raised.exception.status, 404)
        self.assertEqual(self.store.org_default("tenant-b", "pptx").id, org_b.id)
        self.assertEqual({t.id for t in self.store.list_for_workspace("tenant-b", "ws-a")}, {org_b.id})
        # 작업공간 맥락에서 다른 작업공간 템플릿은 이름 바꾸기·지우기 대상이 아니다.
        with self.assertRaises(AuthoringError) as rename:
            self.store.rename("tenant-a", "actor-1", "ws-a", ws_other.id, "바꿈")
        self.assertEqual(rename.exception.status, 404)
        with self.assertRaises(AuthoringError) as delete:
            self.store.delete("tenant-a", "actor-1", "ws-a", org_a.id)  # 조직 템플릿은 작업공간 쓰기로 못 지움
        self.assertEqual(delete.exception.status, 404)
        # 모든 거래는 그 테넌트 맥락으로 열린다(RLS 설정).
        self.assertTrue(all(c.tenant_id in ("tenant-a", "tenant-b") for c in self.db.contexts))

    def test_delete_clears_default(self):
        org = self.store.upload_org("tenant-a", "admin", fmt="docx", name="워드", content=_docx())
        self.assertEqual(self.store.org_default("tenant-a", "docx").id, org.id)
        self.store.delete("tenant-a", "admin", None, org.id)
        self.assertIsNone(self.store.org_default("tenant-a", "docx"))
        self.assertIsNone(self.store.get("tenant-a", "ws-a", org.id))
        row = self.db.raw.execute("SELECT is_org_default, deleted_at FROM document_templates WHERE template_id=?", (org.id,)).fetchone()
        self.assertEqual(row[0], 0)
        self.assertIsNotNone(row[1])
        again = self.store.upload_org("tenant-a", "admin", fmt="docx", name="새 워드", content=_docx())
        self.assertTrue(again.is_org_default)  # 지운 뒤 다시 올리면 첫 템플릿처럼 기본

    def test_org_template_upload_runs_package_check(self):
        with self.assertRaises(SourceRejected) as raised:
            self.store.upload_org("tenant-a", "admin", fmt="pptx", name="매크로", content=_with_macro(_pptx()))
        self.assertEqual(str(raised.exception), "MACRO_NOT_ALLOWED")
        with self.assertRaises(SourceRejected):
            self.store.upload_org("tenant-a", "admin", fmt="docx", name="잘못", content=_pptx())
        self.assertEqual(self.objects.objects, {})
        self.assertEqual(self.db.raw.execute("SELECT count(*) FROM document_templates").fetchone()[0], 0)

    def test_rename_and_promote(self):
        ws = self.store.save_generated(_context(), fmt="pptx", name="원래", source_version_id="sv-1",
                                       source_sha256="f" * 64, result=_result())
        renamed = self.store.rename("tenant-a", "actor-1", "ws-a", ws.id, "바뀐 이름")
        self.assertEqual(renamed.name, "바뀐 이름")
        with self.assertRaises(AuthoringError):
            self.store.rename("tenant-a", "actor-1", "ws-a", ws.id, "  ")
        promoted = self.store.promote("tenant-a", "admin", "ws-a", ws.id)
        self.assertNotEqual(promoted.id, ws.id)
        self.assertEqual((promoted.scope, promoted.is_org_default, promoted.name), ("org", True, "바뀐 이름"))
        self.assertEqual(self.store.org_default("tenant-a", "pptx").id, promoted.id)
        self.assertEqual(self.store.read_bytes("tenant-a", "ws-z", promoted.id), _result().content)
        self.assertEqual(len(self.objects.finals()), 2)  # 새 객체로 복사
        self.assertIsInstance(promoted, DocumentTemplate)


if __name__ == "__main__":
    unittest.main()
