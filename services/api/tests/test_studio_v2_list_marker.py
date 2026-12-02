"""WO-N12 최종 검토 I4: 작성 리비전의 작은 상태 표시(generated_with)와 목록 SQL이 그 열만 읽기."""
from __future__ import annotations

from types import SimpleNamespace

from daon2_user_api.studio_v2_postgres import _AUTHORING_PAUSED_SQL, PostgresStudioV2Repository
from daon2_user_api.studio_workspace import StudioContext

CTX = StudioContext("tenant-1", "workspace-1", "actor-1", "trace-1", "policy-1", "notebook-1")


class Connection:
    def __init__(self):
        self.inserted = None

    def execute(self, statement, params=()):
        if statement.startswith("INSERT INTO studio_v2_revisions"):
            self.inserted = params
        row = (3,) if statement.startswith("UPDATE studio_v2_outputs SET current_revision") else None
        return SimpleNamespace(fetchone=lambda: row, fetchall=lambda: [])


def generated_with(content, given=None):
    connection = Connection()
    PostgresStudioV2Repository(None).add_revision(CTX, "sv2-1", "generated", content, generated_with=given, connection=connection)
    return connection.inserted[8].obj


def test_authoring_revision_carries_state_marker():
    session = {"schema": "studio.authoring_session.v1", "state": "paused", "outline_meta": {"origin": "file"}, "units": []}
    assert generated_with(session, {"prompt_version": "authoring-unit-v1"}) == {
        "prompt_version": "authoring-unit-v1", "authoring_state": "paused", "authoring_outline": True}
    assert generated_with({**session, "state": "completed", "outline_meta": None}) == {"authoring_state": "completed", "authoring_outline": False}
    assert generated_with({"state": "generating", "units": [], "outline_meta": {}})["authoring_outline"] is True  # 스키마 없는 시험용 세션
    assert generated_with({"schema": "studio.report.v1", "body": {}}, {"model": "m"}) == {"model": "m"}  # 작성 문서가 아니면 그대로


def test_list_sql_reads_marker_and_falls_back_only_without_it():
    sql = " ".join(_AUTHORING_PAUSED_SQL.split())
    assert "r.generated_with ? 'authoring_state'" in sql
    assert "r.generated_with->>'authoring_state'='paused'" in sql
    marker, fallback = sql.split(" ELSE ", 1)[0], sql.split(" ELSE ", 1)[1]
    assert "content_json" not in marker  # 표시가 있으면 content_json을 읽지 않는다(CASE는 갈래만 계산)
    assert "content_json" in fallback  # 예전 리비전(표시 없음)만 지금 판정
    # 끝내 실패해 paused(unit_failed)가 된 목차 세션(출력 failed)도 멈춤으로 본다(WO-N12 후속). 판정은 리비전 표시 기준 그대로.
    assert sql.startswith("(CASE WHEN o.type_id='authored_document' AND o.status IN ('completed','failed') AND o.current_revision>0")
