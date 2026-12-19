"""지식 Connector 서비스: 실DB(DAON_STUDIO_V2_TEST_DSN, 마이그레이션 0075 적용) + 같은 프로세스의 가상 MCP 서버."""
from __future__ import annotations

import os
import sys
import threading
import unittest
import uuid
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "mcp-virtual"))

from daon2_user_api.cloud_storage import PostgresCloudStore  # noqa: E402
from daon2_user_api.knowledge_connector_service import ConnectorContext, ConnectorError, KnowledgeConnectorService, validate_endpoint  # noqa: E402
from daon2_user_api.mcp_client import McpError  # noqa: E402
from daon2_user_api.provider_credentials import ProviderCredentialCipher  # noqa: E402

DSN = os.environ.get("DAON_STUDIO_V2_TEST_DSN")
KEY = b"connector-test-key-0123456789abcdef01"


def _only_local(port):
    """시험용: 지정한 이 컴퓨터 포트로만 실제 접속하고 나머지 주소는 접속 거부로 처리한다."""
    import socket
    real = socket.create_connection

    def connect(address, *args, **kwargs):
        if address[1] != port:
            raise ConnectionRefusedError
        return real(address, *args, **kwargs)
    return connect


class SettingsFromEnvTests(unittest.TestCase):
    def test_virtual_qa_switch_only_relaxes_production_when_explicit(self):
        from unittest import mock

        from daon2_user_api.knowledge_connector_service import settings_from_env
        with mock.patch.dict(os.environ, {"DAON_RUNTIME_PROFILE": "production"}, clear=True):
            self.assertTrue(settings_from_env()["production"])
        with mock.patch.dict(os.environ, {"DAON_RUNTIME_PROFILE": "production", "DAON_MCP_ALLOW_VIRTUAL_QA": "yes"}, clear=True):
            self.assertTrue(settings_from_env()["production"])
        with mock.patch.dict(os.environ, {"DAON_RUNTIME_PROFILE": "production", "DAON_MCP_ALLOW_VIRTUAL_QA": "true"}, clear=True):
            self.assertFalse(settings_from_env()["production"])


class SharedConnectionTests(unittest.TestCase):
    class _Connection:
        def __init__(self, seen):
            self.seen = seen

        def execute(self, sql, params=()):
            self.seen.append(params)
            return self

        def fetchall(self):
            return []

    def service(self):
        from contextlib import contextmanager
        outer = self
        self.scopes, self.params = [], []

        class Store:
            @contextmanager
            def _transaction(self, scope):
                outer.scopes.append(scope)
                yield outer._Connection(outer.params)

        service = KnowledgeConnectorService.__new__(KnowledgeConnectorService)
        service._store = Store()  # noqa: SLF001
        return service

    def test_shared_connection_is_read_from_its_owner(self):
        self.service().list(ConnectorContext("tenant-a", "user-a", owner_tenant_id="admin"))
        self.assertEqual(self.scopes[0].tenant_id, "admin")
        self.assertEqual(self.params, [("admin",)])

    def test_own_connection_is_unchanged(self):
        self.service().list(ConnectorContext("tenant-a", "user-a"))
        self.assertEqual(self.scopes[0].tenant_id, "tenant-a")
        self.assertEqual(self.params, [("tenant-a",)])

    def test_owner_never_applies_to_writes(self):
        scope = KnowledgeConnectorService._scope(ConnectorContext("tenant-a", "user-a", owner_tenant_id="admin"), "connector.write")  # noqa: SLF001
        self.assertEqual(scope.tenant_id, "tenant-a")


class EndpointValidationTests(unittest.TestCase):
    def test_endpoint_rules(self):
        self.assertEqual(validate_endpoint("https://example.com/mcp", allow_private=False), "https://example.com/mcp")
        for bad in ("ftp://x/mcp", "http://u:p@example.com/mcp", "https://example.com/mcp?x=1", "https://example.com/mcp#f", "nonsense", "http:///x"):
            with self.subTest(bad=bad):
                with self.assertRaisesRegex(ConnectorError, "CONNECTOR_ENDPOINT_INVALID"):
                    validate_endpoint(bad, allow_private=True)
        for private in ("http://127.0.0.1:8641/mcp", "http://10.0.0.5/mcp", "http://192.168.1.2/mcp", "http://[::1]/mcp"):
            with self.subTest(private=private):
                with self.assertRaisesRegex(ConnectorError, "CONNECTOR_ENDPOINT_PRIVATE_DENIED"):
                    validate_endpoint(private, allow_private=False)
                self.assertEqual(validate_endpoint(private, allow_private=True), private)


    def test_private_approved_knowledge_is_limited_to_the_bearer_mcp_destination(self):
        endpoint = "http://192.168.40.84:8670/mcp"

        class ApprovedRegistrationReached(Exception):
            pass

        class Store:
            def _transaction(self, scope):
                raise ApprovedRegistrationReached

        service = KnowledgeConnectorService(
            Store(), ProviderCredentialCipher(KEY, encryption_key_version=1),
            production=True, private_approved_knowledge_endpoint=endpoint,
        )
        context = ConnectorContext("admin", "actor")
        spec = {"kind": "daon2", "name": "approved", "endpoint_url": endpoint, "token": "test-token"}
        with self.assertRaises(ApprovedRegistrationReached):
            service.register(context, spec)
        for change in (
            {"endpoint_url": "http://192.168.40.85:8670/mcp"},
            {"endpoint_url": "http://192.168.40.84:8671/mcp"},
            {"endpoint_url": "http://192.168.40.84:8670/other"},
            {"kind": "daon2_rag"},
            {"token": None},
            {"token": None, "oauth": {"token_url": endpoint}},
        ):
            with self.subTest(change=change), self.assertRaisesRegex(ConnectorError, "CONNECTOR_ENDPOINT_PRIVATE_DENIED"):
                service.register(context, {**spec, **change})

    def test_private_combined_rag_requires_scoped_bearer_and_exact_endpoint(self):
        endpoint = "http://192.168.40.84:8670/mcp"
        pair = {"project_id": str(uuid.uuid4()), "work_package_id": str(uuid.uuid4())}

        class RegistrationReached(Exception):
            pass

        class Store:
            def _transaction(self, scope):
                raise RegistrationReached

        service = KnowledgeConnectorService(Store(), ProviderCredentialCipher(KEY, encryption_key_version=1),
                                            production=True, private_approved_knowledge_endpoint=endpoint)
        context = ConnectorContext("tenant-qa", "actor")
        spec = {"kind": "daon2_rag", "name": "scoped RAG", "endpoint_url": endpoint,
                "token": "d2mcp_" + "x" * 43, "allowed_scopes": [pair]}
        with self.assertRaises(RegistrationReached):
            service.register(context, spec)
        for change in (
            {"endpoint_url": "http://192.168.40.85:8670/mcp"},
            {"endpoint_url": "http://192.168.40.84:8670/rag/mcp"},
            {"token": "ordinary-token"},
            {"allowed_scopes": []},
            {"allowed_scopes": [pair, pair]},
            {"allowed_scopes": [{"project_id": pair["project_id"]}]},
            {"allowed_scopes": [{**pair, "work_package_id": "invalid"}]},
            {"oauth": {"token_url": endpoint}},
        ):
            with self.subTest(change=change), self.assertRaisesRegex(ConnectorError, "CONNECTOR_ENDPOINT_PRIVATE_DENIED"):
                service.register(context, {**spec, **change})

    def test_scoped_private_relay_checks_scope_list_and_document_arguments(self):
        from types import SimpleNamespace
        from unittest import mock

        endpoint = "http://192.168.40.84:8670/mcp"
        pair = {"project_id": str(uuid.uuid4()), "work_package_id": str(uuid.uuid4())}
        view = {"kind": "daon2_rag", "endpoint_url": endpoint, "allowed_scopes": [pair], "status": "verified"}
        service = KnowledgeConnectorService(object(), ProviderCredentialCipher(KEY, encryption_key_version=1),
                                            production=True, private_approved_knowledge_endpoint=endpoint)
        context = ConnectorContext("tenant-qa", "actor")
        client = mock.Mock()
        result = SimpleNamespace(structured={"scopes": [pair], "next_cursor": None})
        client.call_tool.return_value = result
        with mock.patch.object(service, "_client", return_value=(client, view)):
            self.assertIs(service.call(context, "kc-test", "list_knowledge_scopes", {"limit": 10}), result)
            self.assertIs(service.call(context, "kc-test", "search_document_evidence", {**pair, "query": "test"}), result)
            self.assertIs(service.call(context, "kc-test", "get_document_evidence", {"document_id": str(uuid.uuid4())}), result)
            self.assertEqual(client.call_tool.call_args_list[-2].args, ("list_knowledge_scopes", {"limit": 2}))
            for args in ({"query": "test"}, {**pair, "work_package_id": str(uuid.uuid4())}):
                with self.assertRaisesRegex(ConnectorError, "CONNECTOR_SCOPE_DENIED"):
                    service.call(context, "kc-test", "search_document_evidence", args)
            for invalid in ({"scopes": [pair, pair], "next_cursor": None},
                            {"scopes": [pair], "next_cursor": "more"},
                            {"scopes": [{**pair, "work_package_id": str(uuid.uuid4())}], "next_cursor": None}):
                client.call_tool.return_value = SimpleNamespace(structured=invalid)
                with self.assertRaisesRegex(ConnectorError, "CONNECTOR_SCOPE_DENIED"):
                    service.call(context, "kc-test", "list_knowledge_scopes", {"limit": 10})

    def test_private_document_oauth_is_bound_to_the_exact_tls_issuer_resource_and_scope(self):
        from unittest import mock

        endpoint = "https://daon2-rag-tls.internal:8671/rag/mcp"
        oauth = {"token_url": "https://daon2-rag-tls.internal:8671/oauth/token", "resource": endpoint,
                 "scope": "rag.mcp.evidence.read", "client_id": "client-test", "client_secret": "secret-test"}

        class ApprovedRegistrationReached(Exception):
            pass

        class Store:
            def _transaction(self, scope):
                raise ApprovedRegistrationReached

        with mock.patch("daon2_user_api.knowledge_connector_service.ssl.create_default_context") as tls:
            service = KnowledgeConnectorService(
                Store(), ProviderCredentialCipher(KEY, encryption_key_version=1),
                production=True, private_document_mcp_endpoint=endpoint, private_document_mcp_ca_file="test-ca.pem",
            )
        tls.assert_called_once_with(cafile="test-ca.pem")
        with mock.patch("daon2_user_api.knowledge_connector_service._is_private_host", return_value=True):
            context = ConnectorContext("admin", "actor")
            spec = {"kind": "daon2_rag", "name": "RAG", "endpoint_url": endpoint, "oauth": oauth}
            with self.assertRaises(ApprovedRegistrationReached):
                service.register(context, spec)
            for override in (
                {"token_url": "https://other.internal:8671/oauth/token"},
                {"resource": "https://daon2-rag-tls.internal:8671/other"},
                {"scope": "knowledge.read"},
            ):
                with self.subTest(override=override), self.assertRaisesRegex(ConnectorError, "CONNECTOR_ENDPOINT_PRIVATE_DENIED"):
                    service.register(context, {**spec, "oauth": {**oauth, **override}})
            with self.assertRaisesRegex(ConnectorError, "CONNECTOR_ENDPOINT_PRIVATE_DENIED"):
                service.register(context, {**spec, "oauth": None, "token": "test-token"})

    def test_private_document_oauth_accepts_the_exact_configured_private_http_address(self):
        endpoint = "http://192.168.40.84:8670/rag/mcp"
        oauth = {"token_url": "http://192.168.40.84:8670/oauth/token", "resource": endpoint,
                 "scope": "rag.mcp.evidence.read", "client_id": "client-test", "client_secret": "secret-test"}

        class ApprovedRegistrationReached(Exception):
            pass

        class Store:
            def _transaction(self, scope):
                raise ApprovedRegistrationReached

        def service(configured):
            return KnowledgeConnectorService(Store(), ProviderCredentialCipher(KEY, encryption_key_version=1),
                                             production=True, private_document_mcp_endpoint=configured)

        context = ConnectorContext("admin", "actor")
        spec = {"kind": "daon2_rag", "name": "RAG", "endpoint_url": endpoint, "oauth": oauth}
        with self.assertRaises(ApprovedRegistrationReached):
            service(endpoint).register(context, spec)
        with self.assertRaisesRegex(ConnectorError, "CONNECTOR_ENDPOINT_PRIVATE_DENIED"):
            service(None).register(context, spec)
        for change in (
            {"endpoint_url": "http://192.168.40.85:8670/rag/mcp"},
            {"endpoint_url": "http://192.168.40.84:8671/rag/mcp"},
            {"endpoint_url": "http://192.168.40.84:8670/mcp"},
            {"kind": "daon2"},
            {"oauth": None, "token": "test-token"},
            {"oauth": {**oauth, "token_url": "http://192.168.40.85:8670/oauth/token"}},
            {"oauth": {**oauth, "token_url": "https://192.168.40.84:8670/oauth/token"}},
            {"oauth": {**oauth, "resource": "http://192.168.40.84:8670/mcp"}},
            {"oauth": {**oauth, "scope": "knowledge.read"}},
        ):
            with self.subTest(change=change), self.assertRaisesRegex(ConnectorError, "CONNECTOR_ENDPOINT_PRIVATE_DENIED"):
                service(endpoint).register(context, {**spec, **change})

    def test_private_document_http_setting_rejects_anything_but_a_private_ipv4_rag_address(self):
        for configured in (
            "http://8.8.8.8:8670/rag/mcp", "http://127.0.0.1:8670/rag/mcp", "http://169.254.1.1:8670/rag/mcp",
            "http://0.0.0.0:8670/rag/mcp", "http://daon2.internal:8670/rag/mcp", "http://192.168.40.84/rag/mcp",
            "http://192.168.40.84:8670/mcp", "http://192.168.40.84:8670/rag/mcp/", "http://192.168.40.84:08670/rag/mcp",
            "https://192.168.40.84:8670/rag/mcp",
        ):
            with self.subTest(configured=configured), self.assertRaisesRegex(ConnectorError, "CONNECTOR_ENDPOINT_INVALID"):
                KnowledgeConnectorService(object(), ProviderCredentialCipher(KEY, encryption_key_version=1),
                                          production=True, private_document_mcp_endpoint=configured)

    def test_private_document_http_calls_go_direct_for_both_the_token_and_the_documents(self):
        """사내 주소로 가는 비밀값과 문서가 서버의 프록시 설정을 타지 않는다."""
        import json
        from contextlib import contextmanager
        from http.server import BaseHTTPRequestHandler, HTTPServer
        from unittest import mock

        proxied = []

        class Proxy(BaseHTTPRequestHandler):
            def do_POST(self):
                proxied.append(self.path)
                self.send_response(502)
                self.end_headers()

            def log_message(self, *_):
                pass

        proxy = HTTPServer(("127.0.0.1", 0), Proxy)
        threading.Thread(target=proxy.serve_forever, daemon=True).start()
        self.addCleanup(proxy.server_close)
        self.addCleanup(proxy.shutdown)

        endpoint = "http://192.168.40.84:8670/rag/mcp"
        oauth = {"token_url": "http://192.168.40.84:8670/oauth/token", "resource": endpoint,
                 "scope": "rag.mcp.evidence.read", "client_id": "client-test", "client_secret": "secret-test"}
        cipher = ProviderCredentialCipher(KEY, encryption_key_version=1)
        sealed = cipher.encrypt("kc-test", "CUSTOM", 1, json.dumps(oauth).encode())
        row = ("kc-test", "daon2_rag", "RAG", endpoint, None, ["list_knowledge_scopes"], [], False, "registered", None, None, 1, True, {},
               sealed.ciphertext, sealed.nonce, 1, sealed.encryption_key_version, "oauth_client_credentials")

        class Connection:
            def execute(self, *_):
                return self

            def fetchone(self):
                return row

        class Store:
            @contextmanager
            def _transaction(self, scope):
                yield Connection()

        url = f"http://127.0.0.1:{proxy.server_address[1]}"
        with mock.patch.dict(os.environ, {"http_proxy": url, "HTTP_PROXY": url, "no_proxy": "", "NO_PROXY": ""}):
            service = KnowledgeConnectorService(Store(), cipher, production=True, private_document_mcp_endpoint=endpoint)
            client, _ = service._client(ConnectorContext("admin", "actor"), "kc-test")  # noqa: SLF001
            transport = client._transport  # noqa: SLF001
            with mock.patch("socket.create_connection", side_effect=_only_local(proxy.server_address[1])):
                with self.assertRaisesRegex(McpError, "MCP_TOKEN_UNAVAILABLE"):
                    transport._token_provider()  # noqa: SLF001
                transport._token_provider = None  # noqa: SLF001
                with self.assertRaisesRegex(McpError, "MCP_UNAVAILABLE"):
                    transport.request("tools/list")
        self.assertEqual(proxied, [])

    def test_private_document_http_address_gives_a_token_and_then_the_documents(self):
        import json
        import socket
        from contextlib import contextmanager
        from http.server import BaseHTTPRequestHandler, HTTPServer
        from unittest import mock

        seen = []

        class Server(BaseHTTPRequestHandler):
            def do_POST(self):
                self.rfile.read(int(self.headers.get("content-length", 0)))
                seen.append((self.path, self.headers.get("Host"), self.headers.get("Authorization")))
                answer = ({"access_token": "short-lived", "expires_in": 300, "token_type": "Bearer"} if self.path == "/oauth/token"
                          else {"jsonrpc": "2.0", "id": 1, "result": {"tools": []}})
                body = json.dumps(answer).encode()
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def log_message(self, *_):
                pass

        server = HTTPServer(("127.0.0.1", 0), Server)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        endpoint = "http://192.168.40.84:8670/rag/mcp"
        oauth = {"token_url": "http://192.168.40.84:8670/oauth/token", "resource": endpoint,
                 "scope": "rag.mcp.evidence.read", "client_id": "client-test", "client_secret": "secret-test"}
        cipher = ProviderCredentialCipher(KEY, encryption_key_version=1)
        sealed = cipher.encrypt("kc-test", "CUSTOM", 1, json.dumps(oauth).encode())
        row = ("kc-test", "daon2_rag", "RAG", endpoint, None, ["list_knowledge_scopes"], [], False, "registered", None, None, 1, True, {},
               sealed.ciphertext, sealed.nonce, 1, sealed.encryption_key_version, "oauth_client_credentials")

        class Connection:
            def execute(self, *_):
                return self

            def fetchone(self):
                return row

        class Store:
            @contextmanager
            def _transaction(self, scope):
                yield Connection()

        dialed, real = [], socket.create_connection

        def to_test_server(address, *args, **kwargs):
            dialed.append(address)
            return real(("127.0.0.1", server.server_address[1]), *args, **kwargs)

        service = KnowledgeConnectorService(Store(), cipher, production=True, private_document_mcp_endpoint=endpoint)
        client, _ = service._client(ConnectorContext("admin", "actor"), "kc-test")  # noqa: SLF001
        with mock.patch("socket.create_connection", side_effect=to_test_server):
            client._transport.request("tools/list")  # noqa: SLF001
        self.assertEqual(set(dialed), {("192.168.40.84", 8670)})
        self.assertEqual([path for path, _, _ in seen], ["/oauth/token", "/rag/mcp"])
        self.assertEqual(seen[1][2], "Bearer short-lived")


@unittest.skipUnless(DSN, "DAON_STUDIO_V2_TEST_DSN required")
class KnowledgeConnectorServiceIntegration(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        from mcp_virtual.fixtures import COLLECTIONS
        from mcp_virtual.server import make_token, serve
        cls.store = PostgresCloudStore(DSN)
        cls.cipher = ProviderCredentialCipher(KEY * 2, encryption_key_version=1)
        cls.tenant = "it-tenant-" + uuid.uuid4().hex[:8]
        cls.ctx = ConnectorContext(cls.tenant, "it-admin")
        cls.httpd = serve("rag", "127.0.0.1", 0, b"virtual-secret-key-0123456789abcdef0")
        cls.thread = threading.Thread(target=cls.httpd.serve_forever, daemon=True)
        cls.thread.start()
        cls.url = f"http://127.0.0.1:{cls.httpd.server_address[1]}/mcp"
        cls.pairs = [dict(c) for c in COLLECTIONS]
        cls.token = make_token(b"virtual-secret-key-0123456789abcdef0", aud="knowledge-rag-virtual", pairs=cls.pairs)
        cls.collection = cls.pairs[0]

    @classmethod
    def tearDownClass(cls):
        cls.httpd.shutdown()
        cls.httpd.server_close()
        cls.store.close()

    def service(self, **kw):
        return KnowledgeConnectorService(self.store, self.cipher, **kw)

    def register(self, service, **over):
        spec = {"kind": "daon2_rag", "name": "가상 RAG", "endpoint_url": self.url, "token": self.token, "virtual": True,
                "allowed_scopes": [self.collection], **over}
        return service.register(self.ctx, spec)

    def test_register_verify_call_and_disconnect(self):
        service = self.service()
        created = self.register(service)
        self.assertEqual((created["status"], created["virtual"], created["has_credential"]), ("unverified", True, True))
        self.assertNotIn(self.token, str(created))
        self.assertIn(created["connector_id"], [c["connector_id"] for c in service.list(self.ctx)])
        verified = service.verify(self.ctx, created["connector_id"])
        self.assertEqual((verified["status"], verified["protocol_version"], verified["error_code"]), ("verified", "2026-07-28", None))
        result = service.call(self.ctx, created["connector_id"], "list_documents", dict(self.collection))
        self.assertTrue(result.structured["documents"])
        with self.assertRaises(ConnectorError) as scope:
            service.call(self.ctx, created["connector_id"], "list_documents", {"project_id": "proj-beta", "work_package_id": "wp-contracts"})
        self.assertEqual(scope.exception.code, "CONNECTOR_SCOPE_DENIED")
        service.disconnect(self.ctx, created["connector_id"])
        with self.assertRaises(ConnectorError) as gone:
            service.get(self.ctx, created["connector_id"])
        self.assertEqual(gone.exception.status, 404)

    def test_credential_is_encrypted_at_rest_and_tenant_isolated(self):
        import psycopg
        service = self.service()
        created = self.register(service)
        with psycopg.connect(DSN) as connection:  # 앱 역할 DSN이라도 RLS 때문에 GUC 없이는 행이 보이지 않는다.
            self.assertEqual(connection.execute("SELECT count(*) FROM knowledge_connectors").fetchone()[0], 0)
        other = ConnectorContext("another-tenant", "x")
        self.assertEqual(service.list(other), [])
        with self.assertRaises(ConnectorError):
            service.get(other, created["connector_id"])
        with self.store._transaction(service._scope(self.ctx, "connector.read")) as connection:  # noqa: SLF001
            blob = bytes(connection.execute("SELECT credential_ciphertext FROM knowledge_connectors WHERE connector_id=%s", (created["connector_id"],)).fetchone()[0])
        self.assertNotIn(self.token.encode(), blob)
        service.disconnect(self.ctx, created["connector_id"])

    def test_tool_allow_list_is_enforced_and_editable_with_version(self):
        service = self.service()
        created = self.register(service, allowed_tools=["list_documents"])
        with self.assertRaises(McpError) as denied:
            service.call(self.ctx, created["connector_id"], "search_document_evidence", {**self.collection, "question": "x"})
        self.assertEqual(denied.exception.code, "MCP_TOOL_NOT_ALLOWED")
        updated = service.set_allowed_tools(self.ctx, created["connector_id"], ["list_documents", "search_document_evidence"], created["version"])
        self.assertEqual(updated["version"], created["version"] + 1)
        self.assertTrue(service.call(self.ctx, created["connector_id"], "search_document_evidence", {**self.collection, "question": "보험금 지급"}).structured["results"])
        with self.assertRaises(ConnectorError) as stale:
            service.set_allowed_tools(self.ctx, created["connector_id"], ["list_documents"], created["version"])
        self.assertEqual(stale.exception.code, "CONNECTOR_VERSION_CONFLICT")
        with self.assertRaises(ConnectorError):
            service.set_allowed_tools(self.ctx, created["connector_id"], ["ruleset_get"], updated["version"])
        service.disconnect(self.ctx, created["connector_id"])

    def test_call_limits_are_validated_versioned_and_applied_to_the_client(self):
        service = self.service()
        created = self.register(service)
        self.assertEqual(created["limits"], {})
        updated = service.set_limits(self.ctx, created["connector_id"], {"max_concurrent": 2, "calls_per_minute": 1}, created["version"])
        self.assertEqual(updated["limits"], {"max_concurrent": 2, "calls_per_minute": 1})
        self.assertEqual(updated["version"], created["version"] + 1)
        for bad in ({"max_concurrent": 99}, {"timeout_seconds": 0}, {"nope": 1}, {"max_response_bytes": True}, "x"):
            with self.subTest(bad=bad), self.assertRaises(ConnectorError) as raised:
                service.set_limits(self.ctx, created["connector_id"], bad, updated["version"])
            self.assertEqual(raised.exception.code, "CONNECTOR_LIMITS_INVALID")
        with self.assertRaises(ConnectorError) as stale:
            service.set_limits(self.ctx, created["connector_id"], {}, created["version"])
        self.assertEqual(stale.exception.code, "CONNECTOR_VERSION_CONFLICT")
        service.call(self.ctx, created["connector_id"], "list_documents", dict(self.collection))
        with self.assertRaises(McpError):  # 분당 1회 한도를 넘으면 두 번째 호출이 거부된다
            service.call(self.ctx, created["connector_id"], "list_documents", dict(self.collection))
        service.disconnect(self.ctx, created["connector_id"])

    def test_production_blocks_virtual_and_private_endpoints_need_opt_in(self):
        with self.assertRaises(ConnectorError) as virtual:
            self.register(self.service(production=True))
        self.assertEqual(virtual.exception.code, "VIRTUAL_CONNECTOR_FORBIDDEN_IN_PRODUCTION")
        with self.assertRaises(ConnectorError) as private:
            self.register(self.service(), virtual=False)
        self.assertEqual(private.exception.code, "CONNECTOR_ENDPOINT_PRIVATE_DENIED")
        created = self.register(self.service(allow_private=True), virtual=False)
        self.assertFalse(created["virtual"])
        self.service(allow_private=True).disconnect(self.ctx, created["connector_id"])

    def test_verify_records_failure_without_leaking_token(self):
        service = self.service()
        created = self.register(service, endpoint_url="http://127.0.0.1:1/mcp")
        failed = service.verify(self.ctx, created["connector_id"])
        self.assertEqual((failed["status"], failed["error_code"]), ("failed", "MCP_UNAVAILABLE"))
        service.disconnect(self.ctx, created["connector_id"])

    def test_invalid_registrations(self):
        service = self.service()
        for over in ({"kind": "nope"}, {"name": ""}, {"allowed_tools": ["delete_everything"]}, {"allowed_scopes": "x"}, {"token": "short"}, {"endpoint_url": "ftp://x"}):
            with self.subTest(over=over):
                with self.assertRaises(ConnectorError):
                    self.register(service, **over)


if __name__ == "__main__":
    unittest.main()
