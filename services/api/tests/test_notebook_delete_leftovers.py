"""0094: 노트북 삭제가 남은 재색인 요청과 연결 안 된 새 판 때문에 막히지 않는다."""
from pathlib import Path
import os
import subprocess

import pytest


VERSIONS = Path(__file__).parents[1] / "migrations" / "versions"
UP = VERSIONS / "0094_notebook_delete_leftovers.sql"
DOWN = VERSIONS / "0094_notebook_delete_leftovers_downgrade.sql"


def test_0094_chains_after_0093_and_keeps_owner_safe_search_path():
    migration = (VERSIONS / "0094_notebook_delete_leftovers.py").read_text(encoding="utf-8")
    assert "revision = '0094'" in migration
    assert "down_revision = '0093'" in migration
    for path in (UP, DOWN):
        sql = path.read_text(encoding="utf-8")
        assert "CREATE OR REPLACE FUNCTION public.delete_notebook_scope(" in sql
        assert "SECURITY DEFINER SET search_path TO pg_catalog, public, pg_temp" in sql
        assert "OWNER TO" not in sql and "GRANT" not in sql and "REVOKE" not in sql


def test_0094_deletes_reindex_requests_and_every_version_of_deleted_sources():
    sql = UP.read_text(encoding="utf-8")
    # 지울 동기화 판을 가리키는 재색인 요청을 먼저 지운다(보호 트리거는 그동안만 끈다).
    assert "DELETE FROM sync_reindex_requests" in sql
    assert sql.index("DELETE FROM sync_reindex_requests") < sql.index("DELETE FROM sync_target_versions")
    assert "ALTER TABLE sync_reindex_requests DISABLE TRIGGER USER;" in sql
    assert "ALTER TABLE sync_reindex_requests ENABLE TRIGGER USER;" in sql
    # 지우는 Source의 판은 노트북에 연결되지 않은 새 판까지 모두 지운다.
    assert "sv.source_id=ANY(v_source_ids)" in sql
    # 공유 Source를 남기는 0092 규칙과 막는 규칙은 그대로다.
    assert "v_shared_source_ids" in sql
    assert "RETENTION_HOLD" in sql and "DELETE_SHARED_DATA_BLOCKED" in sql
    assert "pg_advisory_xact_lock" in sql


def test_0094_downgrade_restores_0092_function():
    down = DOWN.read_text(encoding="utf-8")
    original = (VERSIONS / "0092_notebook_delete_shared_source.sql").read_text(encoding="utf-8")
    start = "CREATE OR REPLACE FUNCTION"
    assert down[down.index(start):].strip() == original[original.index(start):].strip()


CONTAINER = os.environ.get("DAON_NBDEL_0094_CONTAINER", "daon2-user-nbdel-0094-test")
DATABASE = os.environ.get("DAON_NBDEL_0094_DATABASE", "daon2_user_nbdel_0094")
DIGEST = "encode(sha256(convert_to('{}','UTF8')),'hex')"


def _psql(sql, timeout=90):
    return subprocess.run(
        ["ssh", "WSL-server",
         f"docker exec -i {CONTAINER} psql -U postgres -d {DATABASE} -v ON_ERROR_STOP=1 -X -q -At -f -"],
        input=sql, text=True, capture_output=True, check=False, timeout=timeout,
    )


def _object(tenant, object_id):
    return (
        "INSERT INTO public.object_records (tenant_id,workspace_id,object_id,area,staging_key,object_key,digest_sha256,"
        "byte_size,content_type,status,created_by,trace_id,idempotency_key,request_fingerprint,created_at) VALUES "
        f"('{tenant}','qa-ws','{object_id}','source','stg-{object_id}','key-{object_id}',{DIGEST},2,'text/plain',"
        f"'completed','qa-actor','qa-trace','idem-{object_id}',repeat('a',64),now());\n"
    )


def _base(tenant):
    return (
        f"INSERT INTO public.tenants (tenant_id,display_name) VALUES ('{tenant}','QA 0094');\n"
        f"INSERT INTO public.workspaces (tenant_id,workspace_id,display_name) VALUES ('{tenant}','qa-ws','QA');\n"
        "INSERT INTO public.notebooks (tenant_id,workspace_id,notebook_id,created_by,created_at) "
        f"VALUES ('{tenant}','qa-ws','qa-nb','qa-actor',now());\n"
    )


def _source(tenant, source_id):
    return (
        "INSERT INTO public.sources (tenant_id,workspace_id,record_id,aggregate_id,digest_sha256,created_by,trace_id) "
        f"VALUES ('{tenant}','qa-ws','{source_id}','{source_id}',{DIGEST},'qa-actor','qa-trace');\n"
    )


def _version(tenant, version_id, source_id, object_id, previous=None):
    # 새 판은 앞 판과 같은 묶음(aggregate)에 판 번호 2로 쌓아야 판 검사 트리거를 통과한다.
    aggregate, number, prev = (version_id, 1, "NULL") if previous is None else (previous, 2, f"'{previous}'")
    return (
        "INSERT INTO public.source_versions (tenant_id,workspace_id,record_id,aggregate_id,version,source_id,object_id,"
        "previous_version_id,digest_sha256,created_by,trace_id) "
        f"VALUES ('{tenant}','qa-ws','{version_id}','{aggregate}',{number},'{source_id}','{object_id}',{prev},"
        f"{DIGEST},'qa-actor','qa-trace');\n"
    )


def _bind(tenant, source_id, version_id, notebook="qa-nb"):
    return (
        "INSERT INTO public.notebook_bindings (tenant_id,workspace_id,notebook_id,binding_kind,record_id,version_id,"
        f"created_by,created_at) VALUES ('{tenant}','qa-ws','{notebook}','source','{source_id}','{version_id}',"
        "'qa-actor',now());\n"
    )


def _delete(tenant):
    return (
        "SET LOCAL ROLE daon_app;\n"
        f"SELECT set_config('app.tenant_id','{tenant}',true), set_config('app.workspace_id','qa-ws',true);\n"
        "SELECT 'KEYS:' || coalesce(string_agg(object_key, ',' ORDER BY object_key), '') "
        f"FROM public.delete_notebook_scope('{tenant}','qa-ws','qa-nb') WHERE object_key IS NOT NULL;\n"
        "RESET ROLE;\n"
    )


def _rows(result):
    return [line for line in result.stdout.splitlines() if line and "|" not in line]


opt_in = pytest.mark.skipif(
    os.environ.get("DAON_NBDEL_0094_CLONE_PSQL") != "1",
    reason="explicit opt-in required for the disposable WSL 0094 schema clone",
)


@opt_in
def test_0094_deletes_notebook_whose_source_object_has_a_reindex_request():
    tenant = "qa-nbdel-0094-reindex"
    sql = (
        "BEGIN;\n" + _base(tenant) + _source(tenant, "qa-src") + _object(tenant, "qa-obj")
        + _version(tenant, "qa-sv", "qa-src", "qa-obj") + _bind(tenant, "qa-src", "qa-sv")
        # 동기화 기록은 참조 대상(승인 스냅샷·목록 항목)이 많아 복제 모드로 심는다. 삭제는 일반 모드에서 FK를 다시 지킨다.
        + "SET LOCAL session_replication_role = replica;\n"
        + "INSERT INTO public.sync_operations (tenant_id,workspace_id,operation_id,actor_id,target_area,state,version,"
          "preview_digest,policy_version,idempotency_key,request_fingerprint,trace_id,state_document,created_at,updated_at) "
          f"VALUES ('{tenant}','qa-ws','qa-op','qa-actor','cloud_sync','reindex_requested',1,repeat('a',64),'p1',"
          "'qa-op-idem',repeat('a',64),'qa-trace','{}',now(),now());\n"
        + "INSERT INTO public.sync_target_versions (tenant_id,workspace_id,target_version_id,operation_id,approval_snapshot_id,"
          "item_id,object_id,digest_sha256,relation,trace_id,created_at,item_kind) "
          f"VALUES ('{tenant}','qa-ws','qa-tv','qa-op','qa-snap','qa-item','qa-obj',repeat('a',64),'copy','qa-trace',now(),"
          "'source_version');\n"
        + "INSERT INTO public.sync_reindex_requests (tenant_id,workspace_id,reindex_request_id,operation_id,target_version_id,"
          f"state,trace_id,requested_at) VALUES ('{tenant}','qa-ws','qa-rr','qa-op','qa-tv','reindex_requested','qa-trace',now());\n"
        + "SET LOCAL session_replication_role = origin;\n"
        + _delete(tenant)
        + "SELECT 'LEFT:' || (SELECT count(*) FROM public.notebooks WHERE tenant_id='" + tenant + "') || ','"
          " || (SELECT count(*) FROM public.sync_target_versions WHERE tenant_id='" + tenant + "') || ','"
          " || (SELECT count(*) FROM public.sync_reindex_requests WHERE tenant_id='" + tenant + "') || ','"
          " || (SELECT count(*) FROM public.object_records WHERE tenant_id='" + tenant + "');\n"
        + "ROLLBACK;\n"
    )
    result = _psql(sql)
    assert result.returncode == 0, result.stderr
    assert _rows(result) == ["KEYS:key-qa-obj", "LEFT:0,0,0,0"], result.stdout


@opt_in
def test_0094_deletes_notebook_whose_source_has_an_unbound_newer_version():
    tenant = "qa-nbdel-0094-newer"
    sql = (
        "BEGIN;\n" + _base(tenant) + _source(tenant, "qa-src")
        + _object(tenant, "qa-obj-old") + _object(tenant, "qa-obj-new")
        + _version(tenant, "qa-sv-old", "qa-src", "qa-obj-old")
        + _version(tenant, "qa-sv-new", "qa-src", "qa-obj-new", previous="qa-sv-old")
        + _bind(tenant, "qa-src", "qa-sv-old")
        + _delete(tenant)
        + "SELECT 'LEFT:' || (SELECT count(*) FROM public.notebooks WHERE tenant_id='" + tenant + "') || ','"
          " || (SELECT count(*) FROM public.sources WHERE tenant_id='" + tenant + "') || ','"
          " || (SELECT count(*) FROM public.source_versions WHERE tenant_id='" + tenant + "') || ','"
          " || (SELECT count(*) FROM public.object_records WHERE tenant_id='" + tenant + "');\n"
        + "ROLLBACK;\n"
    )
    result = _psql(sql)
    assert result.returncode == 0, result.stderr
    # 새 판의 저장 객체 키도 돌려줘야 저장소 파일까지 지워진다.
    assert _rows(result) == ["KEYS:key-qa-obj-new,key-qa-obj-old", "LEFT:0,0,0,0"], result.stdout


@opt_in
def test_0094_still_blocks_when_an_unbound_newer_version_shares_another_sources_object():
    tenant = "qa-nbdel-0094-shared-obj"
    sql = (
        "BEGIN;\n" + _base(tenant) + _source(tenant, "qa-src") + _source(tenant, "qa-other")
        + _object(tenant, "qa-obj-old") + _object(tenant, "qa-obj-common")
        + _version(tenant, "qa-sv-old", "qa-src", "qa-obj-old")
        + _version(tenant, "qa-sv-new", "qa-src", "qa-obj-common", previous="qa-sv-old")
        + _version(tenant, "qa-sv-other", "qa-other", "qa-obj-common")
        + _bind(tenant, "qa-src", "qa-sv-old")
        + "SET LOCAL ROLE daon_app;\n"
        + f"SELECT set_config('app.tenant_id','{tenant}',true), set_config('app.workspace_id','qa-ws',true);\n"
        + "DO $blocked$ BEGIN\n"
          f"  PERFORM public.delete_notebook_scope('{tenant}','qa-ws','qa-nb');\n"
          "  RAISE EXCEPTION 'NBDEL_0094_SHARED_OBJECT_DELETE_SUCCEEDED';\n"
          "EXCEPTION WHEN SQLSTATE '55000' THEN\n"
          "  IF SQLERRM <> 'DELETE_SHARED_DATA_BLOCKED' THEN RAISE; END IF;\n"
          "END $blocked$;\n"
        + "SELECT 'BLOCKED_OK';\n"
        + "ROLLBACK;\n"
    )
    result = _psql(sql)
    assert result.returncode == 0, result.stderr
    assert _rows(result) == ["BLOCKED_OK"], result.stdout
