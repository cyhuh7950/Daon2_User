"""설정 「MCP 연결」 HTTP 경로(WO-N14): 로그인한 사람이 자기 연결을 다루고, 인증키는 어디에도 남지 않는다."""
import json
import unittest

import httpx

from daon2_user_api.mcp_connections import McpConnectionError

CONNECTION = {"connection_id": "mcp-" + "a" * 32, "name": "사내 문서", "status": "connected", "shared": False}


class Service:
    def __init__(self):
        self.calls = []
        self.error = None

    def _do(self, name, ctx, *args):
        self.calls.append((name, ctx.tenant_id, ctx.actor_id, ctx.is_admin, *args))
        if self.error:
            raise self.error
        return dict(CONNECTION)

    def list(self, ctx):
        return [self._do("list", ctx)]

    def connect(self, ctx, spec):
        return self._do("connect", ctx, spec)

    def check(self, ctx, target):
        return self._do("check", ctx, target)

    def replace_key(self, ctx, target, key):
        return self._do("replace_key", ctx, target, key)

    def set_tools(self, ctx, target, tools):
        return self._do("set_tools", ctx, target, tools)

    def disconnect(self, ctx, target):
        self._do("disconnect", ctx, target)


class McpConnectionRouteTests(unittest.IsolatedAsyncioTestCase):
    from test_website_source_runtime import WebsiteRuntimeTests as _Fixture
    _authenticated = _Fixture._authenticated
    asyncTearDown = _Fixture.asyncTearDown

    async def asyncSetUp(self):
        await self._Fixture.asyncSetUp(self)
        await self.client.aclose()
        from daon2_user_api.runtime import create_app
        self.service = self.dependencies.mcp_connection_service = Service()
        self.client = httpx.AsyncClient(transport=httpx.ASGITransport(app=create_app(self.dependencies)), base_url="http://127.0.0.1")
        self.url = "/api/v1/mcp-connections"

    async def test_connect_check_key_tools_disconnect(self):
        one = f"{self.url}/{CONNECTION['connection_id']}"
        secret = "synthetic-key-value"
        with self._authenticated():
            created = await self.client.post(self.url, json={"name": "사내 문서", "endpoint_url": "https://mcp.example.com/mcp", "auth_kind": "bearer", "credential": secret}, headers=self.headers)
            self.assertEqual(created.status_code, 201, created.text)
            listed = await self.client.get(self.url, headers=self.headers)
            self.assertEqual(listed.json()["data"], {"connections": [CONNECTION], "can_share": False})
            self.assertEqual((await self.client.post(one + "/check", json={}, headers=self.headers)).status_code, 200)
            self.assertEqual((await self.client.put(one + "/credential", json={"credential": secret}, headers=self.headers)).status_code, 200)
            self.assertEqual((await self.client.put(one + "/tools", json={"enabled_tools": ["search"]}, headers=self.headers)).status_code, 200)
            gone = await self.client.delete(one, headers=self.headers)
            self.assertEqual((gone.status_code, gone.content), (204, b""))
        self.assertEqual([c[0] for c in self.service.calls], ["connect", "list", "check", "replace_key", "set_tools", "disconnect"])
        self.assertTrue(all(c[1:4] == ("tenant-001", "user-001", False) for c in self.service.calls))
        self.assertEqual(created.headers["cache-control"], "no-store")
        events = [e for action in ("connect", "check", "replace_key", "set_tools", "disconnect")
                  for e in self.audit.list(tenant_id="tenant-001", action="mcp_connection." + action).items]
        self.assertEqual(len(events), 5)
        self.assertNotIn(secret, json.dumps([dict(e.metadata) for e in events]) + created.text)

    async def test_failures_are_plain_codes_and_audited(self):
        self.service.error = McpConnectionError("MCP_KEY_REJECTED", 422)
        with self._authenticated():
            failed = await self.client.post(self.url, json={"endpoint_url": "https://mcp.example.com/mcp"}, headers=self.headers)
            self.assertEqual((failed.status_code, failed.json()["error"]["code"]), (422, "MCP_KEY_REJECTED"), failed.text)
            self.service.error = McpConnectionError("LEAKED internal detail", 502)
            hidden = await self.client.get(self.url, headers=self.headers)
            self.assertEqual((hidden.status_code, hidden.json()["error"]["code"]), (502, "MCP_SERVER_ERROR"))
            self.assertNotIn("LEAKED", hidden.text)
            self.service.calls.clear()
            for method, path, body in (("POST", self.url, {"tenant_id": "other"}), ("POST", self.url + "/bad-id/check", {}), ("GET", self.url + "?actor_id=other", None)):
                response = await self.client.request(method, path, json=body, headers=self.headers)
                self.assertIn(response.status_code, (400, 422), response.text)
        self.assertEqual(self.service.calls, [])
        event = self.audit.list(tenant_id="tenant-001", action="mcp_connection.connect").items[0]
        self.assertEqual(event.metadata["reason_code"], "MCP_KEY_REJECTED")

    async def test_login_is_required(self):
        self.assertEqual((await self.client.get(self.url)).status_code, 401)
        self.assertEqual(self.service.calls, [])
