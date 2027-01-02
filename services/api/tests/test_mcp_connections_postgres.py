"""실제 Postgres에서 MCP 연결 저장소와 이관 0099를 확인한다(WO-N14)."""
import os
import uuid

import psycopg
import pytest

from daon2_user_api.cloud_storage import PostgresCloudStore
from daon2_user_api.mcp_connections import McpConnectionContext, McpConnectionError, McpConnectionService, PostgresMcpConnectionStore
from daon2_user_api.provider_credentials import ProviderCredentialCipher
from daon2_user_api.schema_revisions import SUPPORTED
from mcp_general_server import GeneralMcpServer

DSN = os.environ.get("DAON_STUDIO_TEST_APP_DSN", "")
pytestmark = pytest.mark.skipif(not DSN, reason="DAON_STUDIO_TEST_APP_DSN not set")


@pytest.fixture()
def world():
    cloud = PostgresCloudStore(DSN, min_size=1, max_size=2)
    tenant = f"mcp-{uuid.uuid4().hex[:10]}"
    store = PostgresMcpConnectionStore(cloud)
    service = McpConnectionService(store, ProviderCredentialCipher(b"k" * 32, encryption_key_version=1), allow_loopback=True, timeout_seconds=3)
    people = [McpConnectionContext(f"{tenant}-{name}", name, is_admin=name == "admin") for name in ("me", "other", "admin")]  # 사용자마다 개인 조직
    yield service, store, people
    for person in people:
        for view in service.list(person):
            if view["mine"]:
                service.disconnect(person, view["connection_id"])
    cloud.close()


def test_round_trip_and_visibility(world):
    service, store, (me, other, admin) = world
    with GeneralMcpServer(token="token-12345678") as server:
        mine = service.connect(me, {"name": "사내 문서", "endpoint_url": server.url, "auth_kind": "bearer", "credential": "token-12345678"})
        shared = service.connect(admin, {"name": "모두", "endpoint_url": server.url, "auth_kind": "bearer", "credential": "token-12345678", "shared": True})
        assert [v["name"] for v in service.list(me)] == ["사내 문서", "모두"] and [v["name"] for v in service.list(other)] == ["모두"]
        assert [v["name"] for v in service.list(McpConnectionContext("another-tenant", "me"))] == ["모두"]  # 이름이 같아도 다른 조직 사람이다
        assert service.call(other, shared["connection_id"], "search_docs", {"query": "휴가"}).text == "찾은 글: 휴가"
        assert service.check(me, mine["connection_id"])["status"] == "connected"
        assert [t["enabled"] for t in service.set_tools(me, mine["connection_id"], [])["tools"]] == [False, False]
        with pytest.raises(McpConnectionError) as caught:
            service.connect(me, {"name": "사내 문서", "endpoint_url": server.url, "auth_kind": "bearer", "credential": "token-12345678"})
        assert caught.value.code == "MCP_CONNECTION_NAME_USED"
        for act in (lambda: service.disconnect(other, shared["connection_id"]), lambda: service.set_tools(other, shared["connection_id"], [])):
            with pytest.raises(McpConnectionError) as caught:
                act()
            assert caught.value.code == "MCP_CONNECTION_NOT_FOUND"


def test_database_itself_blocks_other_people(world):
    service, store, (me, other, admin) = world
    with GeneralMcpServer() as server:
        service.connect(me, {"name": "내 것", "endpoint_url": server.url, "auth_kind": "none"})
        service.connect(admin, {"name": "모두", "endpoint_url": server.url, "auth_kind": "none", "shared": True})
    with psycopg.connect(DSN) as raw:
        assert raw.execute("SELECT count(*) FROM mcp_connections").fetchone()[0] == 0  # 조직을 밝히지 않으면 아무것도 보이지 않는다
        raw.execute("SELECT set_config('app.tenant_id',%s,false),set_config('app.actor_id','other',false)", (me.tenant_id,))
        assert [r[0] for r in raw.execute("SELECT name FROM mcp_connections").fetchall()] == ["모두"]
        assert raw.execute("UPDATE mcp_connections SET name='x'").rowcount == 0 and raw.execute("DELETE FROM mcp_connections").rowcount == 0


def test_server_is_ready_after_the_migration():
    """보호 검사는 알림 함수 본문까지 대조한다. 0099로 바뀐 본문을 모르면 배포 뒤 서버가 준비되지 않는다."""
    store = PostgresCloudStore(DSN, min_size=1, max_size=1, notification_inbox_enabled=True)
    try:
        state = store.readiness()
        assert state.ready and state.schema_revision == SUPPORTED[-1], state
    finally:
        store.close()


def test_law_functions_keep_owner_and_drop_the_policy_condition():
    names = ("enqueue_studio_notification", "enqueue_completed_notification", "current_completed_notification_target",
             "current_studio_notification_version", "current_studio_notice_notification_target", "source_access_notification_access")
    with psycopg.connect(DSN) as raw:
        rows = raw.execute("SELECT p.proname,pg_get_userbyid(p.proowner),p.prosecdef,position('www.law.go.kr' in p.prosrc),position('mcp-open-law-go-kr' in p.prosrc),"
                           "has_function_privilege('daon_app',p.oid,'EXECUTE') FROM pg_proc p WHERE p.pronamespace='public'::regnamespace AND p.proname=ANY(%s)", (list(names),)).fetchall()
    assert len(rows) == 6
    for name, owner, definer, policy, connector, _ in rows:
        assert (owner, definer, policy) == ("daon_notebook_delete", True, 0) and connector > 0, name
    allowed = {r[0] for r in rows if r[5]}
    assert allowed == {"enqueue_studio_notification", "enqueue_completed_notification"}
