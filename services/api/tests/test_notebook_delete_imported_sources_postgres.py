"""0098: 웹·법령을 가져온 기록이 있는 노트북도 지우고, 가져온 원문 파일까지 지운다(실제 DB).

이관 0098까지 적용한 일회용 DB에서만 실행한다. 앱 역할(daon_app) DSN과 관리자 DSN이 모두 있어야 한다.
"""
from __future__ import annotations

from dataclasses import replace
import os
from pathlib import Path
import uuid

import pytest

from daon2_user_api.cloud_storage import CloudAccessContext, PostgresCloudStore
from daon2_user_api.notebook import NotebookContext
from daon2_user_api.notebook_deletion import NotebookDeletionWorker, PostgresNotebookDeletionStore
import test_open_law_source_postgres as law
import test_website_source_postgres as web

VERSIONS = Path(__file__).parents[1] / "migrations" / "versions"
DSN = os.environ.get("DAON_NBDEL_IMPORT_TEST_DSN")
ADMIN = os.environ.get("DAON_NBDEL_IMPORT_TEST_ADMIN_DSN")
real_db = pytest.mark.skipif(not (DSN and ADMIN), reason="DAON_NBDEL_IMPORT_TEST_DSN / _ADMIN_DSN required")
REQUESTS = {"web": "website_import_requests", "law": "open_law_import_requests"}
SNAPSHOTS = {"web": "website_source_snapshots", "law": "open_law_source_snapshots"}
FAILURES = {"web": "WEBSITE_FETCH_TIMEOUT", "law": "OPEN_LAW_TIMEOUT"}
KINDS = pytest.mark.parametrize("kind", ["web", "law"])


def test_0098_chains_after_0097():
    migration = (VERSIONS / "0098_notebook_delete_imported_sources.py").read_text(encoding="utf-8")
    assert "revision = '0098'" in migration and "down_revision = '0097'" in migration
    assert "0098_notebook_delete_imported_sources_downgrade.sql" in migration


def test_0098_downgrade_restores_previous_functions():
    down = (VERSIONS / "0098_notebook_delete_imported_sources_downgrade.sql").read_text(encoding="utf-8")
    original = (VERSIONS / "0094_notebook_delete_leftovers.sql").read_text(encoding="utf-8")
    assert original[original.index("CREATE OR REPLACE FUNCTION"):].strip() in down
    guard = (VERSIONS / "0063_source_deletion_cleanup.sql").read_text(encoding="utf-8")
    start = guard.index("CREATE FUNCTION public.guard_source_cleanup_delete()")
    body = guard[start:guard.index("END $$;", start)].replace("CREATE FUNCTION", "CREATE OR REPLACE FUNCTION")
    # 0064가 이 규칙에 더한 한 줄도 남아야 한다.
    line = "IF TG_TABLE_NAME='notebook_bindings' THEN k:=v->>'record_id'; END IF;"
    body = body.replace(line, line + "\n  IF TG_TABLE_NAME='object_outbox_events' THEN k:=v->>'event_id'; END IF;")
    assert body in down


class _Storage:
    def __init__(self):
        self.deleted = set()

    def delete(self, key):
        self.deleted.add(key)


class _Case:
    def __init__(self, kind, admin, store, monkeypatch):
        self.kind, self.admin, self.store = kind, admin, store
        self.ctx = (web if kind == "web" else law).seed(ADMIN)
        if kind == "law":
            monkeypatch.setenv("DAON_OPEN_LAW_ENABLED", "true")
            monkeypatch.setenv("DAON_OPEN_LAW_QA_WORKSPACE_ID", self.ctx.workspace_id)
            self.repo = law.repository(DSN)
        else:
            self.repo = web.api().PostgresWebsiteSourceRepository(DSN, policy_fingerprint=lambda _: "qa-policy")

    def claim(self, key="request-1", ctx=None):
        ctx = ctx or self.ctx
        if self.kind == "law":
            return law.claim(self.repo, ctx, key)
        return self.repo.claim(ctx, "https://example.com/", key)

    def store_files(self, claim):
        """가져온 원문과 글을 저장소에 올린 상태를 만든다."""
        if self.kind == "law":
            return law.promoted(ADMIN, self.ctx, claim)
        return web.promoted_records(ADMIN, self.ctx, claim, web.page())

    def complete(self, claim):
        content = law.document() if self.kind == "law" else web.page()
        return self.repo.complete(self.ctx, claim, content, *self.store_files(claim))

    def another_notebook(self):
        ctx = replace(self.ctx, notebook_id=self.ctx.notebook_id + "-2")
        self.admin.execute("INSERT INTO notebooks(tenant_id,workspace_id,notebook_id,created_by,created_at) "
                           "VALUES(%s,%s,%s,%s,now())", (ctx.tenant_id, ctx.workspace_id, ctx.notebook_id, ctx.actor_id))
        return ctx

    def bind(self, ctx, result):
        self.admin.execute("INSERT INTO notebook_bindings(tenant_id,workspace_id,notebook_id,binding_kind,record_id,version_id,"
                           "created_by,created_at) VALUES(%s,%s,%s,'source',%s,%s,%s,now())",
                           (ctx.tenant_id, ctx.workspace_id, ctx.notebook_id, result.source_id, result.source_version_id,
                            ctx.actor_id))

    def delete(self, ctx=None):
        ctx = ctx or self.ctx
        request, storage = "request-" + uuid.uuid4().hex[:10], _Storage()
        with self.store._transaction(CloudAccessContext(ctx.tenant_id, ctx.workspace_id, ctx.actor_id, "notebook.delete")) as connection:
            connection.execute(
                "INSERT INTO notebook_deletion_requests (request_id,tenant_id,workspace_id,notebook_id,actor_id,title_fingerprint,"
                "state,current_step,requested_at,idempotency_key,expected_version,request_fingerprint) VALUES "
                "(%s,%s,%s,%s,%s,repeat('a',64),'accepted','accepted',now(),%s,1,repeat('b',64))",
                (request, ctx.tenant_id, ctx.workspace_id, ctx.notebook_id, ctx.actor_id, request))
        result = NotebookDeletionWorker(PostgresNotebookDeletionStore(self.store, storage)).process(
            NotebookContext(ctx.tenant_id, ctx.workspace_id, ctx.actor_id, "qa-trace", "qa-policy"), request)
        return result, storage.deleted

    def files(self):
        return {key for row in self.admin.execute("SELECT object_key FROM object_records WHERE tenant_id=%s",
                                                  (self.ctx.tenant_id,)) for key in row}

    def left(self, notebook_id=None):
        """남은 (노트북, 소스, 파일 기록, 가져오기 요청, 가져온 원문 기록) 수."""
        counts = [self.admin.execute(f"SELECT count(*) FROM {table} WHERE tenant_id=%s", (self.ctx.tenant_id,)).fetchone()[0]
                  for table in ("notebooks", "sources", "object_records", REQUESTS[self.kind], SNAPSHOTS[self.kind])]
        return tuple(counts)


@pytest.fixture
def make_case(monkeypatch):
    import psycopg
    store, cases = PostgresCloudStore(DSN), []
    with psycopg.connect(ADMIN, autocommit=True) as admin:
        def build(kind):
            cases.append(_Case(kind, admin, store, monkeypatch))
            return cases[-1]
        yield build
    for case in cases:
        case.repo.close()
    store.close()


@real_db
@KINDS
def test_imported_source_is_deleted_with_its_original_file(make_case, kind):
    case = make_case(kind)
    case.complete(case.claim())
    files = case.files()
    assert case.left() == (1, 1, 2, 1, 1) and len(files) == 2
    result, deleted = case.delete()
    assert (result.status, result.safe_error_code) == ("completed", None)
    assert case.left() == (0, 0, 0, 0, 0)
    assert files <= deleted


@real_db
@KINDS
def test_failed_and_unfinished_imports_do_not_block_deletion(make_case, kind):
    case = make_case(kind)
    # 원문을 올린 뒤 실패하고, 다시 시도하다 또 멈춘 기록이다. 첫 시도의 파일 번호는 history에만 남는다.
    first = case.claim()
    case.store_files(first)
    case.repo.fail(case.ctx, first, FAILURES[kind])
    case.store_files(case.claim())
    case.claim("request-2")
    files = case.files()
    assert case.left() == (1, 0, 4, 2, 0)
    result, deleted = case.delete()
    assert (result.status, result.safe_error_code) == ("completed", None)
    assert case.left() == (0, 0, 0, 0, 0)
    assert files <= deleted


@real_db
@KINDS
def test_source_shared_with_another_notebook_is_kept(make_case, kind):
    case = make_case(kind)
    imported = case.complete(case.claim())
    other = case.another_notebook()
    case.bind(other, imported)
    text = case.admin.execute("SELECT o.object_key FROM source_versions v JOIN object_records o USING (tenant_id,workspace_id,object_id) "
                              "WHERE v.tenant_id=%s", (case.ctx.tenant_id,)).fetchone()[0]
    result, deleted = case.delete()
    assert result.status == "completed"
    # 소스와 글은 남고, 지운 노트북에만 속한 가져오기 기록과 원문은 지운다.
    assert case.left() == (1, 1, 1, 0, 0)
    assert case.files() == {text} and text not in deleted
    result, deleted = case.delete(other)
    assert result.status == "completed" and text in deleted
    assert case.left() == (0, 0, 0, 0, 0)


@real_db
@KINDS
def test_other_notebooks_import_records_are_untouched(make_case, kind):
    case = make_case(kind)
    case.claim()
    case.claim(ctx=case.another_notebook())
    assert case.delete()[0].status == "completed"
    assert case.left() == (1, 0, 0, 1, 0)


@real_db
@KINDS
def test_app_role_still_cannot_delete_import_records(make_case, kind):
    import psycopg
    case = make_case(kind)
    case.complete(case.claim())
    for table in (REQUESTS[kind], SNAPSHOTS[kind]):
        with psycopg.connect(DSN) as connection:
            for name, value in (("tenant_id", case.ctx.tenant_id), ("workspace_id", case.ctx.workspace_id),
                                ("actor_id", case.ctx.actor_id), ("notebook_id", case.ctx.notebook_id),
                                ("notebook_cleanup_scope", case.ctx.notebook_id)):
                connection.execute("SELECT set_config(%s,%s,true)", ("app." + name, value))
            with pytest.raises(psycopg.errors.InsufficientPrivilege):
                connection.execute(f"DELETE FROM {table}")
            connection.rollback()
    assert case.left() == (1, 1, 2, 1, 1)
