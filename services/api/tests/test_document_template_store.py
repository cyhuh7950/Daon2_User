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

from daon2_user_api.authoring.template_maker import TemplateResult, _fit_info, template_info_bytes
from daon2_user_api.authoring.templates import AuthoringError
from daon2_user_api.document_template_store import DocumentTemplate, PostgresDocumentTemplateStore
from daon2_user_api.object_queue import ObjectKeyPolicy, ObjectStorageError, StagedObject, StoredObject
from daon2_user_api.cloud_storage import CloudAccessContext, CloudDatabaseError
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
  name text NOT NULL CHECK (length(name) BETWEEN 1 AND __NAME_MAX__), origin text NOT NULL CHECK (origin IN ('upload','generated')),
  source_version_id text NULL, source_sha256 text NULL, object_key text NOT NULL, sha256 text NOT NULL,
  byte_size integer NOT NULL, info_json text NOT NULL DEFAULT '{}' CHECK (pg_jsonb_text_octets(info_json)<=__INFO_MAX__),
  is_org_default boolean NOT NULL DEFAULT false,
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


# 가짜 DDL의 상한은 0091 SQL에서 그대로 읽는다(마이그레이션 상한과 가짜가 어긋나지 않게).
_INFO_MAX = int(re.search(r"octet_length\(info_json::text\)<=(\d+)", SQL).group(1))
_NAME_MAX = int(re.search(r"char_length\(name\) BETWEEN 1 AND (\d+)", SQL).group(1))
_FAKE_DDL = _FAKE_DDL.replace("__INFO_MAX__", str(_INFO_MAX)).replace("__NAME_MAX__", str(_NAME_MAX))


def _pg_jsonb_text(value) -> str:
    """PostgreSQL jsonb의 text 출력처럼 쉼표·콜론 뒤에 공백을 둔 직렬화."""
    return json.dumps(value, ensure_ascii=False, separators=(", ", ": "))


def _pg_jsonb_text_octets(raw: str) -> int:
    return len(_pg_jsonb_text(json.loads(raw)).encode("utf-8"))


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
        self.raw.create_function("pg_jsonb_text_octets", 1, _pg_jsonb_text_octets)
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

    def test_migration_0092_grants_delete(self):
        py = (VERSIONS / "0092_document_templates_delete.py").read_text(encoding="utf-8")
        sql = (VERSIONS / "0092_document_templates_delete.sql").read_text(encoding="utf-8")
        self.assertIn("revision = '0092'", py)
        self.assertIn("down_revision = '0091'", py)
        self.assertIn("with_suffix('.sql')", py)
        self.assertIn("REVOKE DELETE ON TABLE public.document_templates FROM daon_app", py)
        self.assertIn("<>'0091'", sql)
        self.assertIn("GRANT DELETE ON TABLE public.document_templates TO daon_app", sql)

    def test_template_area_is_allowed_object_key_area(self):
        scope = CloudAccessContext("tenant-a", "org-templates", "actor-1", "document_template.write")
        self.assertEqual(ObjectKeyPolicy().final_key(scope, "template", "a" * 32), "tenant-a/org-templates/template/" + "a" * 32)


class StoreTests(unittest.TestCase):
    def setUp(self) -> None:
        self.db = FakeCloudStore()
        self.objects = FakeObjectStorage()
        self.store = PostgresDocumentTemplateStore(self.db, self.objects)

    def test_upload_org_stores_info(self):
        from test_pptx_patterns import add_cards, add_text, save

        prs = Presentation()
        add_cards(prs)
        add_text(prs)
        uploaded = self.store.upload_org("tenant-a", "admin", fmt="pptx", name="패턴 덱", content=save(prs))
        self.assertEqual(uploaded.info["pattern_version"], 1)
        self.assertEqual(uploaded.info["patterns"], [{"slide": 1, "type": "cards", "count": 1}])
        self.assertEqual(self.store.get("tenant-a", "ws-a", uploaded.id).info, uploaded.info)
        docx = self.store.upload_org("tenant-a", "admin", fmt="docx", name="워드", content=_docx())
        self.assertIn("styles", docx.info)
        self.assertNotIn("pattern_version", docx.info)

    def test_upload_org_info_failure_stores_empty(self):
        from unittest import mock

        with mock.patch("daon2_user_api.document_template_store.make_template", side_effect=RuntimeError("깨짐")):
            uploaded = self.store.upload_org("tenant-a", "admin", fmt="pptx", name="덱", content=_pptx())
        self.assertEqual(uploaded.info, {})
        self.assertEqual(len(self.store.read_bytes("tenant-a", "ws-a", uploaded.id)), uploaded.byte_size)  # 원본 그대로 저장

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
        again = self.store.upload_org("tenant-a", "admin", fmt="docx", name="새 워드", content=_docx())
        self.assertTrue(again.is_org_default)  # 지운 뒤 다시 올리면 첫 템플릿처럼 기본

    def test_delete_removes_row_and_object(self):
        org = self.store.upload_org("tenant-a", "admin", fmt="pptx", name="덱", content=_pptx())
        key = self.db.raw.execute("SELECT object_key FROM document_templates WHERE template_id=?", (org.id,)).fetchone()[0]
        self.assertIn(key, self.objects.objects)
        self.store.delete("tenant-a", "admin", None, org.id)
        # 행 자체가 없고(deleted_at 표시가 아님) 그 키의 객체가 지워졌다
        self.assertEqual(self.db.raw.execute("SELECT count(*) FROM document_templates WHERE template_id=?", (org.id,)).fetchone()[0], 0)
        self.assertIn(key, self.objects.deleted)
        self.assertNotIn(key, self.objects.objects)
        with self.assertRaises(AuthoringError) as again:
            self.store.delete("tenant-a", "admin", None, org.id)
        self.assertEqual(again.exception.status, 404)

    def test_delete_object_failure_does_not_fail_after_commit(self):
        org = self.store.upload_org("tenant-a", "admin", fmt="pptx", name="덱", content=_pptx())

        def boom(key):
            raise OSError("down")
        self.objects.delete = boom  # type: ignore[method-assign]
        self.store.delete("tenant-a", "admin", None, org.id)  # 커밋 뒤 최선 노력이라 실패하지 않는다
        self.assertEqual(self.db.raw.execute("SELECT count(*) FROM document_templates").fetchone()[0], 0)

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


    def test_max_size_info_fits_db_check_with_pg_spacing(self):
        # 압축 직렬화 8KiB에 맞춘 info도 jsonb text 출력(쉼표·콜론 뒤 공백)으로는 더 길다.
        many = _fit_info({"layouts": [{"name": "L", "used": 1} for _ in range(2000)], "removed_texts": [], "kept_pictures": 0})
        hangul = _fit_info({"layouts": [{"name": f"레이아웃{i}", "used": i} for i in range(11)],
                            "removed_texts": ["가" * 120] * 21 + ["가" * 11], "kept_pictures": 3})
        for info in (many, hangul):
            self.assertLessEqual(template_info_bytes(info), 8192)
            self.assertLessEqual(len(_pg_jsonb_text(info).encode("utf-8")), 16384)
            self.assertLessEqual(len(_pg_jsonb_text(info).encode("utf-8")), _INFO_MAX)
        self.assertGreater(len(_pg_jsonb_text(many).encode("utf-8")), 8192)  # 예전 8192 상한이면 거부됐을 크기
        for index, info in enumerate((many, hangul)):
            result = TemplateResult(content=_pptx(str(index)), format="pptx", info=info)
            saved = self.store.save_generated(_context(), fmt="pptx", name="큰 정보", source_version_id="sv-1",
                                              source_sha256=f"{index}" * 64, result=result)
            self.assertEqual(saved.info, info)

    def test_generated_name_kept_exactly_up_to_300(self):
        name = "가" * 290 + " 기반 템플릿"
        self.assertEqual(len(name), 297)
        saved = self.store.save_generated(_context(), fmt="pptx", name=name, source_version_id="sv-1",
                                          source_sha256="a" * 64, result=_result())
        self.assertEqual(saved.name, name)  # 자르지 않는다
        with self.assertRaises(AuthoringError):
            self.store.save_generated(_context(), fmt="pptx", name="가" * 301, source_version_id="sv-1",
                                      source_sha256="b" * 64, result=_result())

    def test_first_default_race_keeps_upload_non_default(self):
        original = self.db._transaction

        @contextmanager
        def racing(context):
            with original(context) as connection:
                execute = connection.execute

                def guarded(sql, params=()):
                    if sql.startswith("UPDATE document_templates SET is_org_default=true") and "NOT EXISTS" in sql:
                        # 다른 관리자가 같은 형식 첫 기본을 먼저 넣은 경우(유일 색인 위반)
                        raise CloudDatabaseError("DATABASE_CONSTRAINT_VIOLATION", retryable=False)
                    return execute(sql, params)
                connection.execute = guarded
                yield connection
        self.db._transaction = racing  # type: ignore[method-assign]
        content = _pptx()
        uploaded = self.store.upload_org("tenant-a", "admin", fmt="pptx", name="경합", content=content)
        self.assertFalse(uploaded.is_org_default)
        self.assertEqual(self.store.read_bytes("tenant-a", "ws-a", uploaded.id), content)
        self.assertTrue(all(key.startswith("_staging/") for key in self.objects.deleted))

    def test_upload_deleted_between_transactions_is_not_success(self):
        original = self.db._transaction

        @contextmanager
        def racing(context):
            with original(context) as connection:
                execute = connection.execute

                def guarded(sql, params=()):
                    if sql.startswith("UPDATE document_templates SET is_org_default=true") and "NOT EXISTS" in sql:
                        # 두 거래 사이에 다른 관리자가 방금 올린 템플릿을 지웠다
                        execute("UPDATE document_templates SET deleted_at=now() WHERE tenant_id=%s AND template_id=%s", (params[0], params[1]))
                    return execute(sql, params)
                connection.execute = guarded
                yield connection
        self.db._transaction = racing  # type: ignore[method-assign]
        with self.assertRaises(AuthoringError) as raised:
            self.store.upload_org("tenant-a", "admin", fmt="pptx", name="지워짐", content=_pptx())
        self.assertEqual(raised.exception.code, "TEMPLATE_UNAVAILABLE")
        self.db._transaction = original  # type: ignore[method-assign]
        self.assertIsNone(self.store.org_default("tenant-a", "pptx"))

    def test_failed_promote_removes_final_object(self):
        def broken(staged, final_key, **kwargs):
            self.objects.objects[final_key] = self.objects.objects[staged.key]  # 복사 뒤 확인 실패
            raise ObjectStorageError("OBJECT_CHECKSUM_MISMATCH")
        self.objects.promote = broken  # type: ignore[method-assign]
        with self.assertRaises(AuthoringError) as raised:
            self.store.upload_org("tenant-a", "admin", fmt="pptx", name="실패", content=_pptx())
        self.assertEqual(raised.exception.code, "TEMPLATE_UNAVAILABLE")
        self.assertEqual(self.objects.objects, {})

    def test_successful_insert_never_deletes_object(self):
        real_select = PostgresDocumentTemplateStore._select

        def flaky(connection, where, params):
            if where == "tenant_id=%s AND template_id=%s":
                return None  # 넣기는 됐는데 다시 읽기만 못 한 경우
            return real_select(connection, where, params)
        self.store._select = flaky  # type: ignore[method-assign]
        with self.assertRaises(AuthoringError):
            self.store.save_generated(_context(), fmt="pptx", name="t", source_version_id="sv-1",
                                      source_sha256="9" * 64, result=_result())
        self.assertEqual(len(self.objects.finals()), 1)  # 표가 가리키는 객체는 지우지 않는다
        self.assertNotIn(self.objects.final_puts[0], self.objects.deleted)

    def test_set_org_default_locks_format_rows_in_order(self):
        seen = []
        original = self.db._transaction

        @contextmanager
        def recording(context):
            with original(context) as connection:
                execute = connection.execute

                def record(sql, params=()):
                    seen.append(sql)
                    return execute(sql, params)
                connection.execute = record
                yield connection
        first = self.store.upload_org("tenant-a", "admin", fmt="pptx", name="1", content=_pptx("1"))
        second = self.store.upload_org("tenant-a", "admin", fmt="pptx", name="2", content=_pptx("2"))
        ws = self.store.save_generated(_context(), fmt="pptx", name="w", source_version_id="sv-1",
                                       source_sha256="8" * 64, result=_result())
        self.db._transaction = recording  # type: ignore[method-assign]
        self.store.set_org_default("tenant-a", "admin", second.id)
        self.store.promote("tenant-a", "admin", "ws-a", ws.id)
        locks = [sql for sql in seen if "FOR UPDATE" in sql]
        self.assertEqual(len(locks), 2)  # 형식 전체 잠금만, 대상 하나를 따로 먼저 잠그지 않는다
        for sql in locks:
            self.assertIn("ORDER BY template_id FOR UPDATE", sql)
            self.assertIn("scope='org' AND format=%s AND deleted_at IS NULL", sql)
        first_change = next(i for i, sql in enumerate(seen) if sql.startswith("UPDATE"))
        self.assertLess(seen.index(locks[0]), first_change)  # 잠근 뒤 바꾼다
        self.assertFalse(self.store.get("tenant-a", "ws-a", first.id).is_org_default)

if __name__ == "__main__":
    unittest.main()
