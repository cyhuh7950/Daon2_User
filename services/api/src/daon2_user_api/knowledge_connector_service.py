"""지식 Connector(MCP) 등록·확인·호출 서비스. WO-M0 T-M0-07.

토큰은 ProviderCredentialCipher로 암호화해 저장하고 호출 직전에만 복호화한다. 응답은 신뢰하지 않는 데이터다.
"""

from __future__ import annotations

import hashlib
import ipaddress
import json
import os
import secrets
import socket
import ssl
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any, Mapping, Sequence
from urllib.parse import urlsplit
from uuid import UUID

from psycopg.types.json import Jsonb

from .cloud_storage import CloudAccessContext
from .mcp_client import ClientCredentialsTokenSource, HttpJsonRpcTransport, McpClient, McpError, McpToolResult
from .provider_credentials import EncryptedCredential, ProviderCredentialCipher

KINDS = {"daon2_rag": "knowledge-rag", "daon2": "knowledge-ops", "law": "law"}
# Connector 종류별로 호출을 허용하는 도구의 상한(등록 시 허용 목록은 이 안에서만 고른다).
KIND_TOOLS: Mapping[str, frozenset[str]] = {
    "daon2_rag": frozenset({"search_document_evidence", "get_document_evidence", "list_documents", "get_document_outline", "read_document_section",
                            "get_document_version_status", "list_knowledge_scopes", "get_document_text", "list_approved_documents"}),
    "daon2": frozenset({"ontology_search_concepts", "ontology_get_concept", "ontology_traverse", "graphrag_query", "ruleset_list", "ruleset_get",
                        "ruleset_evaluate", "approved_knowledge_search", "approved_knowledge_read", "answerability_check"}),
    "law": frozenset({"search_law", "get_law_text"}),
}
# 관리자가 직접 추가한 연결에서만 쓰는 도구. 도구를 고르지 않고 등록한 연결의 기본 목록에는 넣지 않는다(WO-N13).
OPT_IN_TOOLS: Mapping[str, frozenset[str]] = {"daon2": frozenset({"answerability_check"})}


def default_tools(kind: str) -> list[str]:
    return sorted(KIND_TOOLS.get(kind, frozenset()) - OPT_IN_TOOLS.get(kind, frozenset()))


_PROVIDER_CODE = "CUSTOM"
_OAUTH_AUTH_KIND = "oauth_client_credentials"
# 모델을 부르는 도구는 오래 걸린다. Daon2 안내: graphrag_query 최대 약 2분, 클라이언트 대기 130초 이상(WO-K6). answerability_check도 의미 후보를 찾을 때 최대 약 2분(WO-N13).
SLOW_TOOL_TIMEOUTS: Mapping[str, float] = {"graphrag_query": 135.0, "answerability_check": 135.0}
# 도구를 고르지 않고 등록하면 종류의 기본 도구가 모두 들어간다. 서버(예: Daon2 단일 주소)가 그중 일부만 주면
# 연결 확인 때 서버에 있는 것만 남긴다. 단, 그 종류가 제 역할을 하는 데 꼭 필요한 도구는 있어야 한다.
REQUIRED_TOOLS: Mapping[str, frozenset[str]] = {
    "daon2_rag": frozenset({"search_document_evidence", "list_knowledge_scopes"}),
    "daon2": frozenset({"ontology_search_concepts", "ruleset_list"}),
}


def narrowed_default_tools(kind: str, allowed: Sequence[str], offered: set[str]) -> list[str] | None:
    """기본 도구 그대로인 연결에서 서버에 없는 도구를 뺀 목록. 바꿀 것이 없거나 사용자가 고른 목록이면 None."""
    if set(allowed) <= offered or set(allowed) != set(default_tools(kind)):
        return None
    kept = [tool for tool in allowed if tool in offered]
    return kept if REQUIRED_TOOLS.get(kind, frozenset()) <= set(kept) and kept else None
_OAUTH_LIMITS = {"token_url": 2048, "client_id": 256, "client_secret": 8192, "resource": 2048, "scope": 1024}


# Connector별 호출 한도(F4-02). 비어 있으면 서버 기본값(시간 초과 25초, 동시 4건, 응답 1 MiB, 분당 30회)을 쓴다.
LIMIT_RANGES = {"max_concurrent": (1, 8), "timeout_seconds": (1, 60), "max_response_bytes": (4096, 4 * 1024 * 1024), "calls_per_minute": (1, 600)}


def validate_limits(limits: Any) -> dict[str, int]:
    if not isinstance(limits, Mapping):
        raise ConnectorError("CONNECTOR_LIMITS_INVALID")
    cleaned: dict[str, int] = {}
    for key, value in limits.items():
        low_high = LIMIT_RANGES.get(key)
        if low_high is None or type(value) is not int or not low_high[0] <= value <= low_high[1]:
            raise ConnectorError("CONNECTOR_LIMITS_INVALID")
        cleaned[key] = value
    return cleaned


class ConnectorError(RuntimeError):
    def __init__(self, code: str, status: int = 400) -> None:
        super().__init__(code)
        self.code, self.status = code, status


@dataclass(frozen=True, slots=True)
class ConnectorContext:
    tenant_id: str
    actor_id: str
    trace_id: str = "connector"
    workspace_id: str | None = None  # 호출 직전 외부 전송 판정에 쓴다(없으면 공용 주소 호출은 거부된다)
    policy_version: str | None = None
    owner_tenant_id: str | None = None  # 시스템 공용 연결을 가진 조직. 읽기에만 쓰고 외부 전송 판정은 호출 조직 기준이다


def _is_private_host(host: str) -> bool:
    try:
        addresses = {ipaddress.ip_address(host)}
    except ValueError:
        try:
            addresses = {ipaddress.ip_address(info[4][0]) for info in socket.getaddrinfo(host, None)}
        except OSError:
            return False
    return any(a.is_private or a.is_loopback or a.is_link_local or a.is_reserved for a in addresses)


def validate_endpoint(url: str, *, allow_private: bool) -> str:
    parsed = urlsplit(url)
    if parsed.scheme not in {"http", "https"} or not parsed.hostname or parsed.username or parsed.password or parsed.query or parsed.fragment or len(url) > 2048:
        raise ConnectorError("CONNECTOR_ENDPOINT_INVALID")
    if not allow_private and _is_private_host(parsed.hostname):
        raise ConnectorError("CONNECTOR_ENDPOINT_PRIVATE_DENIED", 403)
    return url


def _is_private_http_address(endpoint: str, path: str) -> bool:
    """`http://<사설 IPv4>:<포트><path>` 모양 그대로인가. 이름·공인 주소·이 컴퓨터 주소는 거부한다."""
    parsed = urlsplit(endpoint)
    try:
        address = ipaddress.IPv4Address(parsed.hostname or "")
        port = parsed.port
    except ValueError:
        return False
    return (address.is_private and not (address.is_loopback or address.is_link_local or address.is_unspecified or address.is_reserved)
            and port is not None and endpoint == f"http://{address}:{port}{path}")


def _view(row: Sequence[Any]) -> dict[str, Any]:
    return {"connector_id": row[0], "kind": row[1], "name": row[2], "endpoint_url": row[3], "protocol_version": row[4], "allowed_tools": list(row[5] or []),
            "allowed_scopes": row[6], "virtual": bool(row[7]), "status": row[8], "last_checked_at": row[9].isoformat() if isinstance(row[9], datetime) else None,
            "error_code": row[10], "version": int(row[11]), "has_credential": bool(row[12]),
            "limits": dict(row[13]) if len(row) > 13 and isinstance(row[13], Mapping) else {}}


_COLUMNS = ("connector_id,kind,name,endpoint_url,protocol_version,allowed_tools,allowed_scopes,is_virtual,status,last_checked_at,error_code,version,"
            "credential_ciphertext IS NOT NULL,call_limits")


class KnowledgeConnectorService:
    def __init__(self, cloud_store, cipher: ProviderCredentialCipher, *, production: bool = False, allow_private: bool = False,
                 private_approved_knowledge_endpoint: str | None = None,
                 private_document_mcp_endpoint: str | None = None, private_document_mcp_ca_file: str | None = None,
                 call_timeout_seconds: float = 25.0, clock=None, egress_gate=None) -> None:  # type: ignore[no-untyped-def]
        self._store = cloud_store
        self._cipher = cipher
        self._production = production
        self._allow_private = allow_private
        self._private_approved_endpoint = private_approved_knowledge_endpoint
        if private_approved_knowledge_endpoint:
            endpoint = validate_endpoint(private_approved_knowledge_endpoint, allow_private=True)
            if not _is_private_http_address(endpoint, "/mcp"):
                raise ConnectorError("CONNECTOR_ENDPOINT_INVALID")
        self._private_document_endpoint = private_document_mcp_endpoint
        self._private_document_token_url = None
        self._private_document_tls = None
        if private_document_mcp_endpoint:
            endpoint = validate_endpoint(private_document_mcp_endpoint, allow_private=True)
            parsed = urlsplit(endpoint)
            if _is_private_http_address(endpoint, "/rag/mcp"):  # https가 없는 사내 서버. 인증서를 쓰지 않는다.
                self._private_document_token_url = f"http://{parsed.netloc}/oauth/token"
            elif (parsed.scheme != "https" or parsed.path != "/rag/mcp" or parsed.port is None
                    or endpoint != f"https://{parsed.netloc}/rag/mcp" or not private_document_mcp_ca_file):
                raise ConnectorError("CONNECTOR_ENDPOINT_INVALID")
            else:
                self._private_document_token_url = f"https://{parsed.netloc}/oauth/token"
                self._private_document_tls = ssl.create_default_context(cafile=private_document_mcp_ca_file)
        self._timeout = call_timeout_seconds
        self._egress_gate = egress_gate
        self._clock = clock or (lambda: datetime.now(timezone.utc))
        self._clients: dict[tuple[str, str, int], McpClient] = {}
        self._token_urls: dict[tuple[str, str, int], str] = {}

    @staticmethod
    def _scope(context: ConnectorContext, capability: str) -> CloudAccessContext:
        tenant_id = context.owner_tenant_id if capability == "connector.read" and context.owner_tenant_id else context.tenant_id
        return CloudAccessContext(tenant_id, "connectors", context.actor_id, capability)

    def _is_private_document_oauth(self, kind: object, endpoint: str, oauth: object) -> bool:
        return (kind == "daon2_rag" and endpoint == self._private_document_endpoint
                and isinstance(oauth, Mapping) and oauth.get("token_url") == self._private_document_token_url
                and oauth.get("resource") == endpoint and oauth.get("scope") == "rag.mcp.evidence.read")

    def _is_private_approved_bearer(self, kind: object, endpoint: str, token: object, scopes: object) -> bool:
        if endpoint != self._private_approved_endpoint or not isinstance(token, str) or not token:
            return False
        if kind == "daon2":
            return True
        # The combined gateway can relay document evidence only with a scoped MCP access token.
        if kind != "daon2_rag" or not token.startswith("d2mcp_"):
            return False
        if not isinstance(scopes, list) or len(scopes) != 1 or not isinstance(scopes[0], dict):
            return False
        pair = scopes[0]
        if set(pair) != {"project_id", "work_package_id"}:
            return False
        try:
            return all(isinstance(value, str) and str(UUID(value)) == value for value in pair.values())
        except ValueError:
            return False

    def _is_scoped_private_relay(self, view: Mapping[str, Any]) -> bool:
        return (not self._allow_private and view["kind"] == "daon2_rag"
                and view["endpoint_url"] == self._private_approved_endpoint)

    @staticmethod
    def _check_relay_scope(result: McpToolResult, expected: list[dict[str, str]]) -> None:
        page = result.structured
        rows = page.get("scopes") if isinstance(page, Mapping) else None
        if not isinstance(rows, list) or len(rows) != 1 or page.get("next_cursor") is not None:
            raise ConnectorError("CONNECTOR_SCOPE_DENIED", 403)
        row = rows[0]
        if not isinstance(row, Mapping) or {key: row.get(key) for key in expected[0]} != expected[0]:
            raise ConnectorError("CONNECTOR_SCOPE_DENIED", 403)

    # ------------------------------------------------------------ 관리
    def register(self, context: ConnectorContext, spec: Mapping[str, Any]) -> dict[str, Any]:
        kind = spec.get("kind")
        if kind not in KINDS:
            raise ConnectorError("CONNECTOR_KIND_INVALID")
        name = str(spec.get("name", "")).strip()
        if not 1 <= len(name) <= 120:
            raise ConnectorError("CONNECTOR_NAME_INVALID")
        virtual = bool(spec.get("virtual", False))
        if virtual and self._production:
            raise ConnectorError("VIRTUAL_CONNECTOR_FORBIDDEN_IN_PRODUCTION", 403)
        endpoint_url = str(spec.get("endpoint_url", ""))
        approved_private = (not spec.get("oauth") and self._is_private_approved_bearer(
            kind, endpoint_url, spec.get("token"), spec.get("allowed_scopes")))
        document_private = self._is_private_document_oauth(kind, endpoint_url, spec.get("oauth"))
        endpoint = validate_endpoint(endpoint_url, allow_private=self._allow_private or virtual or approved_private or document_private)
        tools = list(dict.fromkeys(spec.get("allowed_tools") or default_tools(kind)))
        if not set(tools) <= KIND_TOOLS[kind]:
            raise ConnectorError("CONNECTOR_TOOL_NOT_ALLOWED")
        scopes = spec.get("allowed_scopes") or []
        if not isinstance(scopes, list) or any(not isinstance(s, dict) for s in scopes):
            raise ConnectorError("CONNECTOR_SCOPE_INVALID")
        token = spec.get("token")
        oauth = spec.get("oauth")
        if token and oauth:
            raise ConnectorError("CONNECTOR_CREDENTIAL_INVALID")
        connector_id = "kc-" + secrets.token_hex(16)
        sealed = None
        auth_kind = "none"
        if oauth:
            secret = json.dumps(self._validated_oauth(oauth, virtual, document_private), ensure_ascii=False).encode("utf-8")
            sealed = self._cipher.encrypt(connector_id, _PROVIDER_CODE, 1, secret)
            auth_kind = _OAUTH_AUTH_KIND
        elif token:
            if not isinstance(token, str) or not 8 <= len(token) <= 8192:
                raise ConnectorError("CONNECTOR_CREDENTIAL_INVALID")
            sealed = self._cipher.encrypt(connector_id, _PROVIDER_CODE, 1, token.encode("utf-8"))
            auth_kind = "bearer"
        with self._store._transaction(self._scope(context, "connector.write")) as connection:
            row = connection.execute(
                "INSERT INTO knowledge_connectors(tenant_id,connector_id,kind,name,endpoint_url,auth_kind,credential_ciphertext,credential_nonce,credential_version,"
                "encryption_key_version,allowed_tools,allowed_scopes,is_virtual,created_by) VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s) "
                f"RETURNING {_COLUMNS}",
                (context.tenant_id, connector_id, kind, name, endpoint, auth_kind, None if sealed is None else sealed.ciphertext,
                 None if sealed is None else sealed.nonce, 1 if sealed else 0, None if sealed is None else sealed.encryption_key_version, tools,
                 Jsonb(scopes), virtual, context.actor_id)).fetchone()
        return _view(row)

    def _validated_oauth(self, oauth: Any, virtual: bool, document_private: bool = False) -> dict[str, str]:
        if not isinstance(oauth, Mapping) or set(oauth) != set(_OAUTH_LIMITS):
            raise ConnectorError("CONNECTOR_CREDENTIAL_INVALID")
        for key, limit in _OAUTH_LIMITS.items():
            if not isinstance(oauth[key], str) or not 1 <= len(oauth[key]) <= limit:
                raise ConnectorError("CONNECTOR_CREDENTIAL_INVALID")
        validate_endpoint(oauth["token_url"], allow_private=self._allow_private or virtual or document_private)
        return {key: oauth[key] for key in _OAUTH_LIMITS}

    def list(self, context: ConnectorContext) -> list[dict[str, Any]]:
        with self._store._transaction(self._scope(context, "connector.read")) as connection:
            rows = connection.execute(f"SELECT {_COLUMNS} FROM knowledge_connectors WHERE tenant_id=%s ORDER BY created_at,connector_id", (context.owner_tenant_id or context.tenant_id,)).fetchall()
        return [_view(r) for r in rows]

    def get(self, context: ConnectorContext, connector_id: str) -> dict[str, Any]:
        with self._store._transaction(self._scope(context, "connector.read")) as connection:
            row = connection.execute(f"SELECT {_COLUMNS} FROM knowledge_connectors WHERE tenant_id=%s AND connector_id=%s", (context.tenant_id, connector_id)).fetchone()
        if row is None:
            raise ConnectorError("CONNECTOR_NOT_FOUND", 404)
        return _view(row)

    def set_allowed_tools(self, context: ConnectorContext, connector_id: str, tools: Sequence[str], expected_version: int) -> dict[str, Any]:
        current = self.get(context, connector_id)
        if not set(tools) <= KIND_TOOLS[current["kind"]]:
            raise ConnectorError("CONNECTOR_TOOL_NOT_ALLOWED")
        with self._store._transaction(self._scope(context, "connector.write")) as connection:
            row = connection.execute(
                f"UPDATE knowledge_connectors SET allowed_tools=%s,version=version+1,updated_at=now() WHERE tenant_id=%s AND connector_id=%s AND version=%s RETURNING {_COLUMNS}",
                (list(dict.fromkeys(tools)), context.tenant_id, connector_id, expected_version)).fetchone()
        if row is None:
            raise ConnectorError("CONNECTOR_VERSION_CONFLICT", 409)
        self._clients = {k: v for k, v in self._clients.items() if k[:2] != (context.tenant_id, connector_id)}
        return _view(row)

    def set_limits(self, context: ConnectorContext, connector_id: str, limits: Any, expected_version: int) -> dict[str, Any]:
        cleaned = validate_limits(limits)
        with self._store._transaction(self._scope(context, "connector.write")) as connection:
            row = connection.execute(
                f"UPDATE knowledge_connectors SET call_limits=%s,version=version+1,updated_at=now() WHERE tenant_id=%s AND connector_id=%s AND version=%s RETURNING {_COLUMNS}",
                (Jsonb(cleaned), context.tenant_id, connector_id, expected_version)).fetchone()
        if row is None:
            raise ConnectorError("CONNECTOR_VERSION_CONFLICT", 409)
        self._clients = {k: v for k, v in self._clients.items() if k[:2] != (context.tenant_id, connector_id)}
        return _view(row)

    def disconnect(self, context: ConnectorContext, connector_id: str) -> None:
        with self._store._transaction(self._scope(context, "connector.write")) as connection:
            row = connection.execute("DELETE FROM knowledge_connectors WHERE tenant_id=%s AND connector_id=%s RETURNING connector_id", (context.tenant_id, connector_id)).fetchone()
        if row is None:
            raise ConnectorError("CONNECTOR_NOT_FOUND", 404)
        self._clients = {k: v for k, v in self._clients.items() if k[:2] != (context.tenant_id, connector_id)}

    # ------------------------------------------------------------ 연결 확인·호출
    def _client(self, context: ConnectorContext, connector_id: str) -> tuple[McpClient, dict[str, Any]]:
        with self._store._transaction(self._scope(context, "connector.read")) as connection:
            row = connection.execute(
                f"SELECT {_COLUMNS},credential_ciphertext,credential_nonce,credential_version,encryption_key_version,auth_kind FROM knowledge_connectors WHERE tenant_id=%s AND connector_id=%s",
                (context.owner_tenant_id or context.tenant_id, connector_id)).fetchone()
        if row is None:
            raise ConnectorError("CONNECTOR_NOT_FOUND", 404)
        view = _view(row[:14])
        if view["virtual"] and self._production:
            raise ConnectorError("VIRTUAL_CONNECTOR_FORBIDDEN_IN_PRODUCTION", 403)
        key = (context.owner_tenant_id or context.tenant_id, connector_id, view["version"])
        client = self._clients.get(key)
        if client is None:
            token, token_provider = None, None
            document_private = False
            if row[14] is not None:
                sealed = EncryptedCredential(bytes(row[14]), bytes(row[15]), int(row[17]), int(row[16]), 1)
                try:
                    credential = self._cipher.decrypt(connector_id, _PROVIDER_CODE, int(row[16]), sealed).decode("utf-8")
                    if row[18] == _OAUTH_AUTH_KIND:
                        oauth = json.loads(credential)
                        document_private = self._is_private_document_oauth(view["kind"], view["endpoint_url"], oauth)
                        validate_endpoint(oauth["token_url"], allow_private=self._allow_private or view["virtual"] or document_private)
                        token_source = ClientCredentialsTokenSource(
                            **oauth, direct=document_private, tls_context=self._private_document_tls if document_private else None)
                        token_provider = token_source.token
                        self._token_urls[key] = oauth["token_url"]
                    else:
                        token = credential
                except ConnectorError:
                    raise
                except Exception:
                    raise ConnectorError("CONNECTOR_CREDENTIAL_UNAVAILABLE", 503) from None
            approved_private = (row[18] == "bearer" and self._is_private_approved_bearer(
                view["kind"], view["endpoint_url"], token, view["allowed_scopes"]))
            validate_endpoint(view["endpoint_url"], allow_private=self._allow_private or view["virtual"] or approved_private or document_private)
            limits = view["limits"]
            transport_options = {"timeout_seconds": float(limits.get("timeout_seconds", self._timeout)),
                                 "direct": approved_private or document_private,
                                 "tls_context": self._private_document_tls if document_private else None}
            if "max_response_bytes" in limits:
                transport_options["max_response_bytes"] = int(limits["max_response_bytes"])
            client_options = {}
            if "max_concurrent" in limits:
                client_options["max_concurrent"] = int(limits["max_concurrent"])
            if "calls_per_minute" in limits:
                client_options["per_minute"] = int(limits["calls_per_minute"])
            client = McpClient(HttpJsonRpcTransport(view["endpoint_url"], token=token, token_provider=token_provider, **transport_options),
                               allowed_tools=view["allowed_tools"], **client_options)
            self._clients[key] = client
        if key in self._token_urls:
            view["token_url"] = self._token_urls[key]
        return client, view

    def verify(self, context: ConnectorContext, connector_id: str) -> dict[str, Any]:
        """연결 → 도구 목록 → 허용 도구가 서버에 있는지 대조. 결과를 저장한다."""
        status, error, protocol = "verified", None, None
        try:
            client, view = self._client(context, connector_id)
            protocol = client.connect().protocol_version
            names = {t["name"] for t in client.list_tools()}
            narrowed = narrowed_default_tools(view["kind"], view["allowed_tools"], names)
            if narrowed is not None:
                # 연결은 되지만 빠진 도구가 쓰는 기능(문서 목록·템플릿 원문 등)은 안 된다. 종류를 잘못 고른 것일 수도 있어 화면에 남긴다.
                view = self.set_allowed_tools(context, connector_id, narrowed, view["version"])
                error = "CONNECTOR_TOOLS_REDUCED"
            elif not set(view["allowed_tools"]) <= names:
                status, error = "failed", "CONNECTOR_TOOLS_MISSING"
            if status == "verified" and self._is_scoped_private_relay(view):
                self._check_relay_scope(client.call_tool("list_knowledge_scopes", {"limit": 2}), view["allowed_scopes"])
        except McpError as exc:
            status, error = "failed", exc.code
        except ConnectorError as exc:  # 도구를 줄이는 사이 다른 저장과 겹친 경우 등: 확인 결과로 기록한다
            status, error = "failed", exc.code
        with self._store._transaction(self._scope(context, "connector.write")) as connection:
            row = connection.execute(
                f"UPDATE knowledge_connectors SET status=%s,error_code=%s,protocol_version=COALESCE(%s,protocol_version),last_checked_at=now(),updated_at=now() "
                f"WHERE tenant_id=%s AND connector_id=%s RETURNING {_COLUMNS}", (status, error, protocol, context.tenant_id, connector_id)).fetchone()
        if row is None:
            raise ConnectorError("CONNECTOR_NOT_FOUND", 404)
        return _view(row)

    def tool_limit(self, context: ConnectorContext, connector_id: str, tool: str) -> int | None:
        """서버 도구 설명의 limit 최댓값(Daon2 권고: 고정값 대신 이 값을 쓴다). 모르면 None."""
        client, view = self._client(context, connector_id)
        if view.get("status") == "disabled":
            return None
        self._authorize_egress(context, view, {"tool": tool})  # 일반 호출과 같은 외부 전송 확인을 거친다
        if client._connection is None:  # noqa: SLF001
            client.connect()
        tools = client._tools or {t["name"]: t for t in client.list_tools()}  # noqa: SLF001
        limit = (((tools.get(tool) or {}).get("inputSchema") or {}).get("properties") or {}).get("limit") or {}
        maximum = limit.get("maximum") if isinstance(limit, Mapping) else None
        return maximum if isinstance(maximum, int) and not isinstance(maximum, bool) and maximum >= 1 else None

    def call(self, context: ConnectorContext, connector_id: str, tool: str, arguments: Mapping[str, Any]) -> McpToolResult:
        client, view = self._client(context, connector_id)
        if view["status"] == "disabled":
            raise ConnectorError("CONNECTOR_DISABLED", 409)
        # 허용 도구는 호출마다 DB에서 읽은 판본으로 만든 클라이언트가 확인한다(판본이 바뀌면 클라이언트를 다시 만든다).
        self._authorize_egress(context, view, arguments)
        scopes = view["allowed_scopes"] or []
        # Daon2 도구는 범위를 중첩 인자 scope로 받는다.
        target = arguments["scope"] if isinstance(arguments.get("scope"), Mapping) else arguments
        pair = {k: target[k] for k in ("project_id", "work_package_id") if k in target}
        scoped_relay = self._is_scoped_private_relay(view)
        document_relay = scoped_relay and tool in {"get_document_text", "get_document_evidence"}
        if pair and scopes and pair not in scopes:
            raise ConnectorError("CONNECTOR_SCOPE_DENIED", 403)
        if scoped_relay and not document_relay and tool != "list_knowledge_scopes" and pair not in scopes:
            raise ConnectorError("CONNECTOR_SCOPE_DENIED", 403)
        if client._connection is None:  # noqa: SLF001
            client.connect()
        if document_relay:
            # These tools take a document ID, and the gateway checks its authoritative package.
            # Recheck the token's single allowed package before a document-ID-only call.
            self._check_relay_scope(client.call_tool("list_knowledge_scopes", {"limit": 2}), scopes)
        slow = SLOW_TOOL_TIMEOUTS.get(tool)
        result = client.call_tool(tool, arguments, timeout_seconds=slow) if slow else client.call_tool(tool, arguments)
        if scoped_relay and tool == "list_knowledge_scopes":
            self._check_relay_scope(result, scopes)
        return result

    def _authorize_egress(self, context: ConnectorContext, view: Mapping[str, Any], arguments: Mapping[str, Any]) -> None:
        if self._egress_gate is None or view["virtual"]:
            return
        targets = [(view, len(json.dumps(arguments, ensure_ascii=False).encode("utf-8")))]
        if view.get("token_url"):  # 토큰 발급 요청도 같은 외부 전송 판정을 받는다.
            targets.append(({**view, "endpoint_url": view["token_url"]}, 1024))
        for target, size in targets:
            if _is_private_host(urlsplit(target["endpoint_url"]).hostname or ""):
                continue
            allowed, _reason = self._egress_gate.authorize(context, target, size)
            if not allowed:
                raise ConnectorError("CONNECTOR_EGRESS_DENIED", 403)

    @staticmethod
    def arguments_fingerprint(arguments: Mapping[str, Any]) -> str:
        return hashlib.sha256(json.dumps(arguments, sort_keys=True, ensure_ascii=False).encode()).hexdigest()


def settings_from_env() -> dict[str, Any]:
    # 가상 서버 허용 스위치는 WSL 시험 스택에서만 켠다(기본 false). 운영 Compose는 설정하지 않는다.
    production = (os.environ.get("DAON_RUNTIME_PROFILE") == "production" or os.environ.get("ENV") == "production") and \
        os.environ.get("DAON_MCP_ALLOW_VIRTUAL_QA", "false") != "true"
    return {"production": production,
            "allow_private": os.environ.get("DAON_MCP_ALLOW_PRIVATE_ENDPOINTS", "false") == "true",
            "private_approved_knowledge_endpoint": os.environ.get("DAON_APPROVED_KNOWLEDGE_PRIVATE_ENDPOINT") or None,
            "private_document_mcp_endpoint": os.environ.get("DAON_DOCUMENT_MCP_PRIVATE_ENDPOINT") or None,
            "private_document_mcp_ca_file": os.environ.get("DAON_DOCUMENT_MCP_PRIVATE_CA_FILE") or None,
            "call_timeout_seconds": float(os.environ.get("DAON_MCP_CALL_TIMEOUT_SECONDS", "25"))}
