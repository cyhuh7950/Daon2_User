"""0092: 다른 노트북과 Source를 함께 쓰는 노트북도 삭제된다(공유 Source는 남김)."""
from pathlib import Path
import os
import subprocess

import pytest


VERSIONS = Path(__file__).parents[1] / "migrations" / "versions"
UP = VERSIONS / "0092_notebook_delete_shared_source.sql"
DOWN = VERSIONS / "0092_notebook_delete_shared_source_downgrade.sql"


def test_0092_chains_after_0091_and_keeps_owner_safe_search_path():
    migration = (VERSIONS / "0092_notebook_delete_shared_source.py").read_text(encoding="utf-8")
    assert "revision = '0092'" in migration
    assert "down_revision = '0091'" in migration
    for path in (UP, DOWN):
        sql = path.read_text(encoding="utf-8")
        assert "CREATE OR REPLACE FUNCTION public.delete_notebook_scope(" in sql
        assert "SECURITY DEFINER SET search_path TO pg_catalog, public, pg_temp" in sql
        assert "OWNER TO" not in sql and "GRANT" not in sql and "REVOKE" not in sql


def test_0092_skips_shared_sources_instead_of_blocking():
    sql = UP.read_text(encoding="utf-8")
    assert "v_shared_source_ids" in sql
    assert "other.notebook_id<>b.notebook_id" in sql
    # 공유 Source는 삭제 대상·반환(저장 객체 키) 모두에서 빠진다.
    assert sql.count("record_id<>ALL(v_shared_source_ids)") == 4
    assert "pg_advisory_xact_lock" in sql and "ORDER BY b.record_id" in sql
    # 노트북 연결 행은 그대로 이 노트북 것만 지운다.
    assert "DELETE FROM notebook_bindings WHERE tenant_id=p_tenant_id AND workspace_id=p_workspace_id AND notebook_id=p_notebook_id;" in sql
    # 다른 판이 같은 저장 객체를 쓰는 경우와 보존 보류는 계속 막는다.
    assert "RETENTION_HOLD" in sql and "DELETE_SHARED_DATA_BLOCKED" in sql


def test_0092_downgrade_restores_shared_block():
    sql = DOWN.read_text(encoding="utf-8")
    assert "v_shared_source_ids" not in sql
    assert "(other.notebook_id<>b.notebook_id OR other.version_id IS DISTINCT FROM b.version_id)" in sql


CONTAINER = os.environ.get("DAON_NBDEL_0092_CONTAINER", "daon2-user-nbdel-0092-test")
DATABASE = "daon2_user_nbdel_0092"
SCENARIO = r"""
BEGIN;
DO $guard$ BEGIN
  IF current_database() <> 'daon2_user_nbdel_0092'
     OR EXISTS (SELECT 1 FROM public.tenants WHERE tenant_id='qa-nbdel-0092')
  THEN RAISE EXCEPTION 'NBDEL_0092_PRECONDITION_FAILED'; END IF;
END $guard$;
INSERT INTO public.tenants (tenant_id,display_name) VALUES ('qa-nbdel-0092','QA 0092');
INSERT INTO public.workspaces (tenant_id,workspace_id,display_name) VALUES ('qa-nbdel-0092','qa-nbdel-ws','QA 0092');
INSERT INTO public.notebooks (tenant_id,workspace_id,notebook_id,created_by,created_at)
SELECT 'qa-nbdel-0092','qa-nbdel-ws',v.id,'qa-nbdel-actor',now()
FROM (VALUES ('qa-nbdel-a'),('qa-nbdel-b')) AS v(id);
INSERT INTO public.sources (tenant_id,workspace_id,record_id,aggregate_id,digest_sha256,created_by,trace_id)
SELECT 'qa-nbdel-0092','qa-nbdel-ws',v.id,v.id,encode(sha256(convert_to('{}','UTF8')),'hex'),'qa-nbdel-actor','qa-nbdel-trace'
FROM (VALUES ('qa-nbdel-src-shared'),('qa-nbdel-src-solo')) AS v(id);
INSERT INTO public.source_versions (tenant_id,workspace_id,record_id,aggregate_id,source_id,digest_sha256,created_by,trace_id)
SELECT 'qa-nbdel-0092','qa-nbdel-ws',v.id,v.id,v.source_id,encode(sha256(convert_to('{}','UTF8')),'hex'),'qa-nbdel-actor','qa-nbdel-trace'
FROM (VALUES ('qa-nbdel-sv-shared','qa-nbdel-src-shared'),('qa-nbdel-sv-solo','qa-nbdel-src-solo')) AS v(id,source_id);
INSERT INTO public.processing_runs (tenant_id,workspace_id,record_id,aggregate_id,source_version_id,modality,trigger_type,digest_sha256,created_by,trace_id)
VALUES ('qa-nbdel-0092','qa-nbdel-ws','qa-nbdel-run-shared','qa-nbdel-run-shared','qa-nbdel-sv-shared','document','initial',
        encode(sha256(convert_to('{}','UTF8')),'hex'),'qa-nbdel-actor','qa-nbdel-trace');
INSERT INTO public.notebook_bindings (tenant_id,workspace_id,notebook_id,binding_kind,record_id,version_id,created_by,created_at)
VALUES ('qa-nbdel-0092','qa-nbdel-ws','qa-nbdel-a','source','qa-nbdel-src-shared','qa-nbdel-sv-shared','qa-nbdel-actor',now()),
       ('qa-nbdel-0092','qa-nbdel-ws','qa-nbdel-a','source','qa-nbdel-src-solo','qa-nbdel-sv-solo','qa-nbdel-actor',now()),
       ('qa-nbdel-0092','qa-nbdel-ws','qa-nbdel-b','source','qa-nbdel-src-shared','qa-nbdel-sv-shared','qa-nbdel-actor',now());
SET LOCAL ROLE daon_app;
SELECT set_config('app.tenant_id','qa-nbdel-0092',true), set_config('app.workspace_id','qa-nbdel-ws',true);
SELECT string_agg(source_id, ',' ORDER BY source_id) FROM public.delete_notebook_scope('qa-nbdel-0092','qa-nbdel-ws','qa-nbdel-a');
RESET ROLE;
DO $after_a$ BEGIN
  IF EXISTS (SELECT 1 FROM public.notebooks WHERE notebook_id='qa-nbdel-a')
     OR EXISTS (SELECT 1 FROM public.notebook_bindings WHERE notebook_id='qa-nbdel-a')
     OR EXISTS (SELECT 1 FROM public.sources WHERE record_id='qa-nbdel-src-solo')
     OR EXISTS (SELECT 1 FROM public.source_versions WHERE record_id='qa-nbdel-sv-solo')
  THEN RAISE EXCEPTION 'NBDEL_0092_A_NOT_DELETED'; END IF;
  IF NOT EXISTS (SELECT 1 FROM public.sources WHERE record_id='qa-nbdel-src-shared')
     OR NOT EXISTS (SELECT 1 FROM public.source_versions WHERE record_id='qa-nbdel-sv-shared')
     OR NOT EXISTS (SELECT 1 FROM public.processing_runs WHERE record_id='qa-nbdel-run-shared')
     OR NOT EXISTS (SELECT 1 FROM public.notebook_bindings WHERE notebook_id='qa-nbdel-b')
  THEN RAISE EXCEPTION 'NBDEL_0092_SHARED_SOURCE_LOST'; END IF;
END $after_a$;
SET LOCAL ROLE daon_app;
SELECT set_config('app.tenant_id','qa-nbdel-0092',true), set_config('app.workspace_id','qa-nbdel-ws',true);
SELECT string_agg(source_id, ',' ORDER BY source_id) FROM public.delete_notebook_scope('qa-nbdel-0092','qa-nbdel-ws','qa-nbdel-b');
RESET ROLE;
DO $after_b$ BEGIN
  IF EXISTS (SELECT 1 FROM public.notebooks WHERE notebook_id='qa-nbdel-b')
     OR EXISTS (SELECT 1 FROM public.sources WHERE record_id='qa-nbdel-src-shared')
     OR EXISTS (SELECT 1 FROM public.source_versions WHERE record_id='qa-nbdel-sv-shared')
     OR EXISTS (SELECT 1 FROM public.processing_runs WHERE record_id='qa-nbdel-run-shared')
  THEN RAISE EXCEPTION 'NBDEL_0092_LAST_NOTEBOOK_DID_NOT_CLEAN'; END IF;
END $after_b$;
SELECT 'NBDEL_0092_OK';
ROLLBACK;
"""


@pytest.mark.skipif(
    os.environ.get("DAON_NBDEL_0092_CLONE_PSQL") != "1",
    reason="explicit opt-in required for the disposable WSL 0092 schema clone",
)
def test_0092_shared_source_notebooks_delete_in_any_order_and_last_one_cleans():
    result = subprocess.run(
        ["ssh", "WSL-server",
         f"docker exec -i {CONTAINER} psql -U postgres -d {DATABASE} -v ON_ERROR_STOP=1 -X -q -At -f -"],
        input=SCENARIO, text=True, capture_output=True, check=False, timeout=90,
    )
    assert result.returncode == 0, result.stderr
    lines = [line for line in result.stdout.splitlines() if line and not line.startswith("qa-nbdel-0092|")]
    # A는 혼자 쓰는 Source만 지우고(공유 Source는 반환·삭제 안 함), 마지막 B가 공유 Source를 지운다.
    assert lines == ["qa-nbdel-src-solo", "qa-nbdel-src-shared", "NBDEL_0092_OK"], result.stdout


OBJECT_SCENARIO = r"""
BEGIN;
INSERT INTO public.tenants (tenant_id,display_name) VALUES ('qa-nbdel-obj','QA 0092 obj');
INSERT INTO public.workspaces (tenant_id,workspace_id,display_name) VALUES ('qa-nbdel-obj','qa-nbdel-ws','QA');
INSERT INTO public.notebooks (tenant_id,workspace_id,notebook_id,created_by,created_at)
SELECT 'qa-nbdel-obj','qa-nbdel-ws',v.id,'qa-nbdel-actor',now() FROM (VALUES ('qa-nbdel-a'),('qa-nbdel-b')) AS v(id);
INSERT INTO public.sources (tenant_id,workspace_id,record_id,aggregate_id,digest_sha256,created_by,trace_id)
SELECT 'qa-nbdel-obj','qa-nbdel-ws',v.id,v.id,encode(sha256(convert_to('{}','UTF8')),'hex'),'qa-nbdel-actor','qa-nbdel-trace'
FROM (VALUES ('qa-nbdel-src-s'),('qa-nbdel-src-t')) AS v(id);
INSERT INTO public.object_records (tenant_id,workspace_id,object_id,area,staging_key,object_key,digest_sha256,byte_size,content_type,
  status,created_by,trace_id,idempotency_key,request_fingerprint,created_at)
VALUES ('qa-nbdel-obj','qa-nbdel-ws','qa-nbdel-object-x','source','qa-nbdel-staging-x','qa-nbdel-key-x',
  encode(sha256(convert_to('{}','UTF8')),'hex'),2,'text/plain','completed','qa-nbdel-actor','qa-nbdel-trace',
  'qa-nbdel-object-key',repeat('a',64),now());
INSERT INTO public.source_versions (tenant_id,workspace_id,record_id,aggregate_id,source_id,object_id,digest_sha256,created_by,trace_id)
SELECT 'qa-nbdel-obj','qa-nbdel-ws',v.id,v.id,v.source_id,'qa-nbdel-object-x',encode(sha256(convert_to('{}','UTF8')),'hex'),'qa-nbdel-actor','qa-nbdel-trace'
FROM (VALUES ('qa-nbdel-sv-s','qa-nbdel-src-s'),('qa-nbdel-sv-t','qa-nbdel-src-t')) AS v(id,source_id);
INSERT INTO public.notebook_bindings (tenant_id,workspace_id,notebook_id,binding_kind,record_id,version_id,created_by,created_at)
VALUES ('qa-nbdel-obj','qa-nbdel-ws','qa-nbdel-a','source','qa-nbdel-src-s','qa-nbdel-sv-s','qa-nbdel-actor',now()),
       ('qa-nbdel-obj','qa-nbdel-ws','qa-nbdel-a','source','qa-nbdel-src-t','qa-nbdel-sv-t','qa-nbdel-actor',now()),
       ('qa-nbdel-obj','qa-nbdel-ws','qa-nbdel-b','source','qa-nbdel-src-s','qa-nbdel-sv-s','qa-nbdel-actor',now());
SET LOCAL ROLE daon_app;
SELECT set_config('app.tenant_id','qa-nbdel-obj',true), set_config('app.workspace_id','qa-nbdel-ws',true);
DO $blocked$ BEGIN
  PERFORM public.delete_notebook_scope('qa-nbdel-obj','qa-nbdel-ws','qa-nbdel-a');
  RAISE EXCEPTION 'NBDEL_0092_SHARED_OBJECT_DELETE_SUCCEEDED';
EXCEPTION WHEN SQLSTATE '55000' THEN
  IF SQLERRM <> 'DELETE_SHARED_DATA_BLOCKED' THEN RAISE; END IF;
END $blocked$;
SELECT 'NBDEL_0092_OBJECT_OK';
ROLLBACK;
"""


def _psql(sql, timeout=90):
    return subprocess.run(
        ["ssh", "WSL-server",
         f"docker exec -i {CONTAINER} psql -U postgres -d {DATABASE} -v ON_ERROR_STOP=1 -X -q -At -f -"],
        input=sql, text=True, capture_output=True, check=False, timeout=timeout,
    )


@pytest.mark.skipif(
    os.environ.get("DAON_NBDEL_0092_CLONE_PSQL") != "1",
    reason="explicit opt-in required for the disposable WSL 0092 schema clone",
)
def test_0092_keeps_blocking_when_a_solo_source_shares_the_object_of_a_shared_source():
    result = _psql(OBJECT_SCENARIO)
    assert result.returncode == 0, result.stderr
    assert result.stdout.splitlines()[-1] == "NBDEL_0092_OBJECT_OK", result.stdout


CONCURRENT_SEED = r"""
INSERT INTO public.tenants (tenant_id,display_name) VALUES ('qa-nbdel-conc','QA 0092 conc');
INSERT INTO public.workspaces (tenant_id,workspace_id,display_name) VALUES ('qa-nbdel-conc','qa-nbdel-ws','QA');
INSERT INTO public.notebooks (tenant_id,workspace_id,notebook_id,created_by,created_at)
SELECT 'qa-nbdel-conc','qa-nbdel-ws',v.id,'qa-nbdel-actor',now() FROM (VALUES ('qa-nbdel-a'),('qa-nbdel-b')) AS v(id);
INSERT INTO public.sources (tenant_id,workspace_id,record_id,aggregate_id,digest_sha256,created_by,trace_id)
VALUES ('qa-nbdel-conc','qa-nbdel-ws','qa-nbdel-src-s','qa-nbdel-src-s',encode(sha256(convert_to('{}','UTF8')),'hex'),'qa-nbdel-actor','qa-nbdel-trace');
INSERT INTO public.source_versions (tenant_id,workspace_id,record_id,aggregate_id,source_id,digest_sha256,created_by,trace_id)
VALUES ('qa-nbdel-conc','qa-nbdel-ws','qa-nbdel-sv-s','qa-nbdel-sv-s','qa-nbdel-src-s',encode(sha256(convert_to('{}','UTF8')),'hex'),'qa-nbdel-actor','qa-nbdel-trace');
INSERT INTO public.notebook_bindings (tenant_id,workspace_id,notebook_id,binding_kind,record_id,version_id,created_by,created_at)
VALUES ('qa-nbdel-conc','qa-nbdel-ws','qa-nbdel-a','source','qa-nbdel-src-s','qa-nbdel-sv-s','qa-nbdel-actor',now()),
       ('qa-nbdel-conc','qa-nbdel-ws','qa-nbdel-b','source','qa-nbdel-src-s','qa-nbdel-sv-s','qa-nbdel-actor',now());
SELECT 'SEEDED';
"""


def _concurrent_delete(tenant, notebook, hold_seconds):
    return f"""
BEGIN;
SET LOCAL ROLE daon_app;
SELECT set_config('app.tenant_id','{tenant}',true), set_config('app.workspace_id','qa-nbdel-ws',true);
SELECT count(*) FROM public.delete_notebook_scope('{tenant}','qa-nbdel-ws','{notebook}');
SELECT pg_sleep({hold_seconds});
COMMIT;
"""


@pytest.mark.skipif(
    os.environ.get("DAON_NBDEL_0092_CLONE_PSQL") != "1",
    reason="explicit opt-in required for the disposable WSL 0092 schema clone",
)
def test_0092_concurrent_deletes_of_sharing_notebooks_leave_no_orphan_source():
    import threading
    import time
    tenant = f"qa-nbdel-conc-{int(time.time() * 1000)}"
    seed = _psql(CONCURRENT_SEED.replace("qa-nbdel-conc", tenant))
    assert seed.returncode == 0 and seed.stdout.strip().endswith("SEEDED"), seed.stderr
    results = {}
    first = threading.Thread(target=lambda: results.setdefault("a", _psql(_concurrent_delete(tenant, "qa-nbdel-a", 4))))
    first.start()
    time.sleep(1.5)
    results["b"] = _psql(_concurrent_delete(tenant, "qa-nbdel-b", 0))
    first.join()
    assert results["a"].returncode == 0, results["a"].stderr
    assert results["b"].returncode == 0, results["b"].stderr
    # 일회용 DB라 시험 행은 남겨 둔다(작업공간·테넌트 삭제는 보호 트리거가 막음).
    check = _psql(f"SELECT (SELECT count(*) FROM public.sources WHERE tenant_id='{tenant}') || ',' || "
                  f"(SELECT count(*) FROM public.notebooks WHERE tenant_id='{tenant}');")
    assert check.returncode == 0, check.stderr
    assert check.stdout.splitlines()[0] == "0,0", check.stdout
