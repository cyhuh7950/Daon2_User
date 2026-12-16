"""설정 「MCP 연결」(WO-N14): 등록 때 실제로 접속해 보고, 되면 저장하고 안 되면 이유만 알린다."""
from __future__ import annotations

import json
from contextlib import contextmanager

import pytest
from mcp_general_server import GeneralMcpServer

from daon2_user_api.mcp_connections import McpConnectionContext, McpConnectionError, McpConnectionService, _clean_tools, is_read_tool
from daon2_user_api.open_law_client import OpenLawError
from daon2_user_api.provider_credentials import ProviderCredentialCipher


class FakeStore:
    """RLS와 같은 조건(본인 것 또는 함께 쓰기)으로 거르는 메모리 저장소. 실제 SQL은 Postgres 시험이 확인한다."""

    def __init__(self):
        self.rows: dict[str, dict] = {}

    def visible(self, ctx):
        return [r for r in self.rows.values() if r["shared"] or (r["tenant_id"], r["owner_id"]) == (ctx.tenant_id, ctx.actor_id)]

    def insert(self, ctx, row):
        if any((r["tenant_id"], r["owner_id"]) == (ctx.tenant_id, ctx.actor_id) and r["name"].lower() == row["name"].lower() for r in self.visible(ctx)):
            raise McpConnectionError("MCP_CONNECTION_NAME_USED", 409)
        self.rows[row["connection_id"]] = {**row, "tenant_id": ctx.tenant_id, "owner_id": ctx.actor_id, "version": 1, "last_checked_at": None}
        return self.rows[row["connection_id"]]

    def list(self, ctx):
        return self.visible(ctx)

    def get(self, ctx, connection_id):
        return next((r for r in self.visible(ctx) if r["connection_id"] == connection_id), None)

    def update(self, ctx, connection_id, values):
        row = self.get(ctx, connection_id)
        if row is None or row["owner_id"] != ctx.actor_id:
            return None
        row.update(values, version=row["version"] + 1)
        return row

    def delete(self, ctx, connection_id):
        row = self.get(ctx, connection_id)
        if row is None or row["owner_id"] != ctx.actor_id:
            return False
        del self.rows[connection_id]
        return True


CIPHER = ProviderCredentialCipher(b"k" * 32, encryption_key_version=1)
ME = McpConnectionContext("t1", "me")
OTHER = McpConnectionContext("t2", "other")  # 사용자마다 개인 조직이 따로 있다
ADMIN = McpConnectionContext("t1", "admin", is_admin=True)


def service(store=None, **options):
    return McpConnectionService(store or FakeStore(), CIPHER, allow_loopback=True, timeout_seconds=3, **options)


def test_connects_then_saves_without_showing_the_key():
    with GeneralMcpServer(token="token-12345678") as server:
        store = FakeStore()
        view = service(store).connect(ADMIN, {"name": "사내 문서", "endpoint_url": server.url, "auth_kind": "bearer", "credential": "token-12345678"})
        assert view["status"] == "connected" and view["mine"] is True and view["has_credential"] is True
        assert [(t["name"], t["enabled"]) for t in view["tools"]] == [("search_docs", True), ("create_issue", False)]
        saved = next(iter(store.rows.values()))
        assert "token-12345678" not in json.dumps(view, ensure_ascii=False) and b"token-12345678" not in saved["credential_ciphertext"]


def test_key_inside_the_address_is_used_but_never_shown():
    with GeneralMcpServer(query="key=secret-1") as server:
        store = FakeStore()
        view = service(store).connect(ADMIN, {"name": "x", "endpoint_url": server.url + "?key=secret-1", "auth_kind": "none"})
        assert view["endpoint_url"] == server.url and "secret-1" not in str(view)
        assert service(store).call(ADMIN, view["connection_id"], "search_docs", {"query": "휴가"}).text == "찾은 글: 휴가"


def test_a_shared_address_shows_others_only_the_host():
    with GeneralMcpServer() as server:
        s = service()
        address = server.url.replace("/mcp", "/s/path-secret-1/mcp")
        mine = s.connect(ADMIN, {"name": "x", "endpoint_url": address, "auth_kind": "none", "shared": True})
        assert mine["endpoint_url"] == address
        seen = s.list(OTHER)[0]
        assert "path-secret-1" not in str(seen) and seen["endpoint_url"] == server.url.removesuffix("/mcp")


def test_broken_characters_in_tool_descriptions_are_cleaned():
    tools = [{"name": "search_docs", "description": "문서 \ud83d\x00찾기", "inputSchema": {"type": "object", "properties": {"q": {"description": "말 \ud83d\x00"}}}}]
    cleaned = _clean_tools(tools, {})
    text = json.dumps(cleaned, ensure_ascii=False)
    text.encode("utf-8")
    assert "\x00" not in text and "\\u0000" not in text


def test_a_new_key_repairs_a_key_that_cannot_be_read():
    with GeneralMcpServer(token="one-token-1") as server:
        store = FakeStore()
        view = service(store).connect(ADMIN, {"name": "a", "endpoint_url": server.url, "auth_kind": "bearer", "credential": "one-token-1"})
        store.rows[view["connection_id"]]["credential_ciphertext"] = b"broken-broken-broken-broken"
        with pytest.raises(McpConnectionError) as caught:
            service(store).call(ADMIN, view["connection_id"], "search_docs", {"query": "휴가"})
        assert caught.value.code == "MCP_STORED_KEY_UNREADABLE"
        assert service(store).replace_key(ADMIN, view["connection_id"], "one-token-1")["status"] == "connected"
        assert service(store).call(ADMIN, view["connection_id"], "search_docs", {"query": "휴가"}).text == "찾은 글: 휴가"


def test_custom_header_key():
    with GeneralMcpServer(header=("X-API-Key", "abc")) as server:
        assert service().connect(ADMIN, {"name": "x", "endpoint_url": server.url, "auth_kind": "header", "header_name": "X-API-Key", "credential": "abc"})["status"] == "connected"


@pytest.mark.parametrize(("options", "code"), [
    ({"token": "right-token"}, "MCP_KEY_REJECTED"), ({"status": 404}, "MCP_ADDRESS_NOT_MCP"), ({"status": 500}, "MCP_SERVER_ERROR"),
    ({"tools": []}, "MCP_NO_TOOLS")])
def test_failed_connection_is_not_saved_and_tells_why(options, code):
    with GeneralMcpServer(**options) as server:
        store = FakeStore()
        with pytest.raises(McpConnectionError) as caught:
            service(store).connect(ADMIN, {"name": "x", "endpoint_url": server.url, "auth_kind": "bearer", "credential": "wrong-token"})
        assert caught.value.code == code and store.rows == {}


@pytest.mark.parametrize("spec", [
    {"endpoint_url": "ftp://a.example/mcp"}, {"endpoint_url": "https://u:p@a.example/mcp"}, {"endpoint_url": "없음"}, {"name": "  "},
    {"auth_kind": "bearer"}, {"auth_kind": "header", "credential": "k"}, {"auth_kind": "header", "credential": "k", "header_name": "Host"},
    {"auth_kind": "header", "credential": "k", "header_name": "X A"}, {"auth_kind": "bearer", "credential": "a\r\nb"}, {"auth_kind": "oauth"}])
def test_wrong_input_is_refused_before_connecting(spec):
    with pytest.raises(McpConnectionError) as caught:
        service().connect(ADMIN, {"name": "x", "endpoint_url": "https://mcp.example.com/mcp", "auth_kind": "none", **spec})
    assert caught.value.status == 422


def test_addresses(monkeypatch):
    guard = McpConnectionService(FakeStore(), CIPHER)._guard
    for address in ("127.0.0.1", "::1", "169.254.169.254", "0.0.0.0", "224.0.0.1", "::ffff:127.0.0.1", "fe80::1"):
        for private in (False, True):
            with pytest.raises(Exception) as caught:
                guard("https", private)(address)
            assert caught.value.code == "MCP_ADDRESS_DENIED"
    for address in ("10.0.0.5", "192.168.1.2", "172.17.0.2", "100.64.0.1", "::ffff:10.0.0.5", "fd00::1"):
        with pytest.raises(Exception) as caught:
            guard("https", False)(address)
        assert caught.value.code == "MCP_ADDRESS_ADMIN_ONLY"
        guard("http", True)(address)
    guard("https", False)("8.8.8.8")
    with pytest.raises(Exception) as caught:
        guard("http", False)("8.8.8.8")
    assert caught.value.code == "MCP_HTTPS_REQUIRED"


def test_only_the_owner_and_shared_users_see_it_and_only_admin_can_share():
    with GeneralMcpServer() as server:
        store = FakeStore()
        s = service(store)
        mine = s.connect(ME, {"name": "a", "endpoint_url": server.url, "auth_kind": "none"})
        with pytest.raises(McpConnectionError):
            s.connect(ME, {"name": "b", "endpoint_url": server.url, "auth_kind": "none", "shared": True})
        shared = s.connect(ADMIN, {"name": "c", "endpoint_url": server.url, "auth_kind": "none", "shared": True})
        assert [v["connection_id"] for v in s.list(OTHER)] == [shared["connection_id"]] and s.list(OTHER)[0]["mine"] is False
        assert {v["connection_id"] for v in s.list(ME)} == {mine["connection_id"], shared["connection_id"]}
        with pytest.raises(McpConnectionError) as caught:
            s.disconnect(OTHER, shared["connection_id"])
        assert caught.value.code == "MCP_CONNECTION_NOT_FOUND"
        s.disconnect(ME, mine["connection_id"])
        assert len(s.list(ME)) == 1


def test_check_again_records_the_result_and_keeps_tool_choices():
    with GeneralMcpServer(token="one-token-1") as server:
        s = service()
        view = s.connect(ADMIN, {"name": "a", "endpoint_url": server.url, "auth_kind": "bearer", "credential": "one-token-1"})
        view = s.set_tools(ADMIN, view["connection_id"], ["create_issue"])
        assert [(t["name"], t["enabled"]) for t in view["tools"]] == [("search_docs", False), ("create_issue", True)]
        assert [t["enabled"] for t in s.check(ADMIN, view["connection_id"])["tools"]] == [False, True]
    failed = s.check(ADMIN, view["connection_id"])
    assert (failed["status"], failed["error_code"]) == ("failed", "MCP_UNREACHABLE") and len(failed["tools"]) == 2


def test_replacing_the_key_checks_it_first():
    with GeneralMcpServer(token="new-token-1") as server:
        store = FakeStore()
        s = service(store)
        store.rows.clear()
        with GeneralMcpServer(token="old-token-1") as old:
            view = s.connect(ADMIN, {"name": "a", "endpoint_url": old.url, "auth_kind": "bearer", "credential": "old-token-1"})
        store.rows[view["connection_id"]]["endpoint_url"] = server.url
        with pytest.raises(McpConnectionError):
            s.replace_key(ADMIN, view["connection_id"], "bad-token-1")
        assert s.replace_key(ADMIN, view["connection_id"], "new-token-1")["status"] == "connected"
        assert s.call(ADMIN, view["connection_id"], "search_docs", {"query": "q"}).text


def test_turned_off_tool_is_never_called():
    with GeneralMcpServer() as server:
        s = service()
        view = s.connect(ADMIN, {"name": "a", "endpoint_url": server.url, "auth_kind": "none"})
        with pytest.raises(McpConnectionError) as caught:
            s.call(ADMIN, view["connection_id"], "create_issue", {"title": "x"})
        assert caught.value.code == "MCP_TOOL_OFF"
        assert all(r["body"].get("params", {}).get("name") != "create_issue" for r in server.requests)


@pytest.mark.parametrize(("tool", "expected"), [
    ({"name": "search"}, True), ({"name": "getPageById"}, True), ({"name": "confluence_search_pages"}, True), ({"name": "list-issues"}, True),
    ({"name": "delete_page"}, False), ({"name": "get_or_create_page"}, False), ({"name": "run_sql"}, False), ({"name": "do_thing"}, False),
    ({"name": "weather", "annotations": {"readOnlyHint": True}}, True), ({"name": "search", "annotations": {"readOnlyHint": False}}, False),
    ({"name": "get_x", "annotations": {"destructiveHint": True}}, False), ({"name": "searchAndReplace"}, False)])
def test_read_tools(tool, expected):
    assert is_read_tool(tool) is expected


class FakeLaw:
    def __init__(self, code=None):
        self.code = code

    def probe(self, context):
        if self.code:
            raise OpenLawError(self.code)
        return {"protocol_version": "p", "tool_schema_digest": "d", "checked_at": "2026-12-16T00:00:00Z"}

    def search(self, context, query, page):
        return {"items": [{"mst": "1", "title": query}], "page": page, "total_count": 1}


def test_law_needs_only_the_key():
    keys = []
    s = service(law_client=lambda key: keys.append(key) or FakeLaw())
    view = s.connect(ME, {"preset": "open_law", "credential": "oc-key"})
    assert (view["name"], view["preset"], view["status"]) == ("국가법령정보센터", "open_law", "connected") and keys == ["oc-key"]
    assert [t["enabled"] for t in view["tools"]] == [True, True]
    assert s.law_key(ME) == "oc-key" and s.law_key(OTHER) is None
    assert "민법" in s.call(McpConnectionContext("t1", "me", workspace_id="w", notebook_id="n"), view["connection_id"], "search_law", {"query": "민법"}).text


def test_law_key_that_is_refused_is_not_saved():
    store = FakeStore()
    with pytest.raises(McpConnectionError) as caught:
        service(store, law_client=lambda key: FakeLaw("OPEN_LAW_CREDENTIAL_REQUIRED")).connect(ME, {"preset": "open_law", "credential": "bad"})
    assert caught.value.code == "MCP_LAW_KEY_REJECTED" and store.rows == {}
