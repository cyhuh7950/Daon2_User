"""설정 「MCP 연결」: 사용자가 바깥 MCP 서버를 직접 연결한다(WO-N14).

등록할 때 실제로 접속해 도구 목록을 받고, 되면 저장하고 안 되면 저장하지 않고 이유만 알린다. MCP는 바깥 정보를 참조하는
통로라서 외부 LLM용 전송 정책·허용 목록을 적용하지 않는다(신산님 2026-12-16). 대신 주소를 접속할 때마다 검사하고,
인증키와 주소의 물음표 뒤는 암호화해 저장하며 응답·기록에 내보내지 않는다. 받은 글은 신뢰하지 않는 자료다.
"""

from __future__ import annotations

import ipaddress
import json
import re
import secrets
import threading
from dataclasses import dataclass
from datetime import datetime
from typing import Any, Callable, Mapping, Sequence
from urllib.parse import urlsplit

from psycopg.types.json import Jsonb

from .cloud_storage import CloudAccessContext
from .mcp_client import HttpJsonRpcTransport, McpClient, McpError, McpToolResult
from .open_law_client import OpenLawError, OpenLawSelection
from .provider_credentials import EncryptedCredential, ProviderCredentialCipher

PRESET_LAW = "open_law"
LAW_NAME = "국가법령정보센터"
LAW_URL = "https://www.law.go.kr/DRF"
AUTH_KINDS = ("none", "bearer", "header")
MAX_CONNECTIONS = 30
MAX_TOOLS = 200
MAX_SCHEMA_CHARS = 6000
MAX_RESULT_BYTES = 2 * 1024 * 1024
PROBE_SECONDS = 12.0  # 접속 확인은 세 번 이상 오간다. 화면이 기다리는 60초 안에 끝나야 한다.
_PROVIDER_CODE = "CUSTOM"
_HEADER_NAME = re.compile(r"^[A-Za-z][A-Za-z0-9-]{0,63}$")
_BLOCKED_HEADERS = frozenset({"host", "content-length", "content-type", "connection", "transfer-encoding", "accept", "mcp-session-id",
                              "mcp-protocol-version", "cookie", "upgrade", "te", "trailer", "expect"})
_TOOL_NAME = re.compile(r"^[A-Za-z0-9_./-]{1,128}$")
MCP_CONNECTION_PUBLIC_CODES = frozenset({
    "MCP_CONNECTION_NOT_FOUND", "MCP_CONNECTION_NAME_USED", "MCP_CONNECTION_LIMIT", "MCP_NAME_INVALID", "MCP_ADDRESS_INVALID", "MCP_KEY_INVALID",
    "MCP_HEADER_INVALID", "MCP_AUTH_INVALID", "MCP_SHARE_ADMIN_ONLY", "MCP_TOOL_UNKNOWN", "MCP_TOOL_OFF", "MCP_STORED_KEY_UNREADABLE",
    "MCP_KEY_REJECTED", "MCP_KEY_REQUIRED", "MCP_ADDRESS_NOT_MCP", "MCP_SERVER_ERROR", "MCP_UNREACHABLE", "MCP_NO_TOOLS", "MCP_VERSION_UNSUPPORTED",
    "MCP_ADDRESS_DENIED", "MCP_ADDRESS_ADMIN_ONLY", "MCP_HTTPS_REQUIRED", "MCP_BUSY", "MCP_RESULT_TOO_LARGE", "MCP_TOOL_FAILED",
    "MCP_LAW_KEY_REJECTED", "MCP_STORAGE_UNAVAILABLE",
})
_CODES = {"MCP_UNAUTHENTICATED": "MCP_KEY_REJECTED", "MCP_FORBIDDEN": "MCP_KEY_REJECTED", "MCP_NOT_FOUND": "MCP_ADDRESS_NOT_MCP",
          "MCP_RESPONSE_INVALID": "MCP_ADDRESS_NOT_MCP", "MCP_METHOD_NOT_FOUND": "MCP_ADDRESS_NOT_MCP", "MCP_UNAVAILABLE": "MCP_UNREACHABLE",
          "MCP_RATE_LIMITED": "MCP_BUSY", "LIMIT_EXCEEDED": "MCP_BUSY", "MCP_RESPONSE_TOO_LARGE": "MCP_RESULT_TOO_LARGE",
          "MCP_ENDPOINT_INVALID": "MCP_ADDRESS_INVALID"}
_READ_WORDS = frozenset({"search", "get", "list", "read", "find", "query", "fetch", "lookup", "describe", "show", "view", "browse", "retrieve",
                         "ask", "check", "count", "resolve", "explain"})
_WRITE_WORDS = frozenset({"create", "update", "delete", "remove", "write", "send", "post", "put", "set", "add", "edit", "move", "rename", "replace",
                          "insert", "upload", "publish", "run", "execute", "exec", "invite", "approve", "reject", "merge", "close", "cancel", "pay",
                          "buy", "order", "submit", "assign", "archive", "share", "grant", "revoke", "reset", "start", "stop", "deploy", "commit",
                          "push", "reply", "comment", "save", "mark", "import", "drop", "clear", "purge", "transfer", "book", "schedule"})


class McpConnectionError(RuntimeError):
    def __init__(self, code: str, status: int = 400) -> None:
        super().__init__(code)
        self.code, self.status = code, status


@dataclass(frozen=True, slots=True)
class McpConnectionContext:
    tenant_id: str
    actor_id: str
    trace_id: str = "mcp"
    is_admin: bool = False
    workspace_id: str | None = None
    notebook_id: str | None = None
    policy_version: str = "mcp"


def clean(value: Any) -> Any:
    """바깥 서버가 보낸 글에서 저장하거나 보낼 수 없는 글자(짝 없는 이모지 조각, NUL)를 없앤다."""
    if isinstance(value, str):
        return value.encode("utf-8", "replace").decode("utf-8").replace("\x00", "")
    if isinstance(value, Mapping):
        return {clean(str(k)): clean(v) for k, v in value.items()}
    return [clean(v) for v in value] if isinstance(value, (list, tuple)) else value


def is_read_tool(tool: Mapping[str, Any]) -> bool:
    """조회만 하는 도구인가. 서버가 알려 주면 그 말을 따르고, 아니면 이름에 조회하는 말만 있을 때 그렇다고 본다."""
    hints = tool.get("annotations") if isinstance(tool.get("annotations"), Mapping) else {}
    if hints.get("destructiveHint") is True or hints.get("readOnlyHint") is False:
        return False
    if hints.get("readOnlyHint") is True:
        return True
    words = {w.lower() for w in re.findall(r"[A-Z]?[a-z]+|[A-Z]+(?![a-z])", str(tool.get("name", "")))}
    return bool(words & _READ_WORDS) and not words & _WRITE_WORDS


# 채팅 모델에 보여 주는 법령 도구. 사람이 쓰는 조문 표기와 빠뜨려도 되는 입력을 알려 준다.
_LAW_CHAT_TOOLS: dict[str, dict[str, Any]] = {
    "search_law": {"description": "국가법령정보센터에서 법령 이름으로 법령을 찾는다. 조문이나 내용으로는 찾지 못한다. 결과의 mst와 effective_date로 get_law_text를 부르면 본문을 읽는다.",
                   "input_schema": {"type": "object", "required": ["query"], "properties": {
                       "query": {"type": "string", "description": "법령 이름만. 예: 보험업법"}, "page": {"type": "integer", "description": "기본 1"}}}},
    "get_law_text": {"description": "search_law로 찾은 법령의 본문을 읽는다. 조문을 모르면 article_code를 빼고 부른다.",
                     "input_schema": {"type": "object", "required": ["mst", "effective_date"], "properties": {
                         "mst": {"type": "string", "description": "search_law 결과의 mst"}, "effective_date": {"type": "string", "description": "search_law 결과의 effective_date"},
                         "article_code": {"type": "string", "description": "읽을 조문 하나. 예: 제95조의2"}}}},
}
_ARTICLE = re.compile(r"(?<!\d)(\d{1,4})조(?:의(\d{1,2})(?!\d))?")
_ARTICLE_NUMBER = re.compile(r"제?(\d{1,4})(?:(?:의|-)(\d{1,2}))?")
_ARTICLE_START = re.compile(r"\n(?=\s*제\d+(?:장|절|관|조)(?:의\d+)?[ (])")  # 조문 단위로 나눠야 질문과 맞는 조문을 고를 수 있다.
_LAW_END = r"(?:법률|법|규정|규칙|세칙|령)(?:\s*시행(?:령|규칙))?(?=$|\s|으로|로|에서|에|의|은|는|을|를|이|가|도|상|과|와)"
_LAW_NAME = re.compile(r"^.*?" + _LAW_END)
_LONG_LAW_NAME = re.compile(r"^.*(?:관한|위한|대한|따른|의한)\s+(?:\S+\s+)?\S*?" + _LAW_END)  # 「○○에 관한 (특별)법률」
_LAST_LAW_NAME = re.compile(r"\S+?" + _LAW_END + "$")
_NOT_A_LAW = frozenset({"법", "법률", "법령", "규정", "규칙", "대통령", "시행령", "시행규칙"})


def law_article(value: object) -> str | None:
    """「제95조의2」처럼 쓴 조문을 국가법령정보센터의 여섯 자리 번호로 바꾼다. 읽을 수 없으면 법령 전체를 읽게 None."""
    text = re.sub(r"\s+", "", str(value or ""))
    if re.fullmatch(r"\d{6}", text):
        return text
    found = _ARTICLE.search(text) or _ARTICLE_NUMBER.fullmatch(text)
    return f"{int(found[1]):04}{int(found[2] or 0):02}" if found else None


def law_names(query: str) -> tuple[str, ...]:
    """긴 검색어에서 찾아볼 법령 이름(차례대로). 국가법령정보센터는 법령 이름으로만 찾는다. 조문·낫표·문장부호를 떼고, 긴 이름부터 본다."""
    quoted = re.search(r"[「『]([^」』]{2,100})[」』]", query)
    text = re.sub(r"[^\w\s·ㆍ-]+", " ", quoted[1] if quoted else query)
    text = re.sub(r"\s+", " ", re.split(r"제?\s*\d+\s*조", text, maxsplit=1)[0] if not re.match(r"\s*제?\s*\d+\s*조", text) else text).strip()
    names = [text[:100], *(found[0].strip() for found in (_LONG_LAW_NAME.match(text), _LAW_NAME.match(text)) if found)]
    last = _LAST_LAW_NAME.search(names[-1])
    names += [last[0]] if last else []
    return tuple(dict.fromkeys(name for name in names if name and name not in _NOT_A_LAW))


def _clean_tools(listed: Sequence[Mapping[str, Any]], previous: Mapping[str, bool]) -> list[dict[str, Any]]:
    tools: list[dict[str, Any]] = []
    for raw in map(clean, listed):
        name = raw.get("name")
        if not isinstance(name, str) or _TOOL_NAME.fullmatch(name) is None or len(tools) >= MAX_TOOLS:
            continue
        schema = raw.get("inputSchema") if isinstance(raw.get("inputSchema"), dict) else {}
        if len(json.dumps(schema, ensure_ascii=False)) > MAX_SCHEMA_CHARS:
            properties = schema.get("properties") if isinstance(schema.get("properties"), dict) else {}
            schema = {"type": "object", "properties": {str(k)[:80]: {} for k in list(properties)[:40]},
                      "required": [str(k)[:80] for k in schema.get("required", []) if isinstance(k, str)][:40]}
        reading = is_read_tool(raw)
        description = raw.get("description") if isinstance(raw.get("description"), str) else ""
        tools.append({"name": name, "description": re.sub(r"\s+", " ", description).strip()[:600], "input_schema": schema, "read": reading,
                      "enabled": previous.get(name, reading)})
    return tools


class PostgresMcpConnectionStore:
    _COLUMNS = ("connection_id", "tenant_id", "owner_id", "shared", "private_allowed", "preset", "name", "endpoint_url", "auth_kind", "credential_ciphertext",
                "credential_nonce", "credential_version", "encryption_key_version", "tools", "status", "error_code", "last_checked_at", "version")
    _WRITABLE = frozenset({"credential_ciphertext", "credential_nonce", "credential_version", "encryption_key_version", "tools", "status", "error_code", "last_checked_at"})

    def __init__(self, cloud_store: Any) -> None:
        self._store = cloud_store

    def _open(self, ctx: McpConnectionContext, capability: str):  # type: ignore[no-untyped-def]
        return self._store._transaction(CloudAccessContext(ctx.tenant_id, "mcp-connections", ctx.actor_id, capability))  # noqa: SLF001

    def _row(self, row: Sequence[Any] | None) -> dict[str, Any] | None:
        return None if row is None else dict(zip(self._COLUMNS, row))

    def insert(self, ctx: McpConnectionContext, row: Mapping[str, Any]) -> dict[str, Any]:
        names = [n for n in self._COLUMNS if n in row and n not in {"tenant_id", "owner_id"}]
        with self._open(ctx, "mcp_connections.write") as connection:
            connection.execute("SELECT pg_advisory_xact_lock(hashtextextended(%s,0))", (f"mcp-connections|{ctx.tenant_id}|{ctx.actor_id}",))
            count, used = connection.execute(
                "SELECT count(*),coalesce(bool_or(lower(name)=lower(%s) OR (preset IS NOT NULL AND preset=%s)),false) FROM mcp_connections WHERE tenant_id=%s AND owner_id=%s",
                (row["name"], row.get("preset"), ctx.tenant_id, ctx.actor_id)).fetchone()
            if used:
                raise McpConnectionError("MCP_CONNECTION_NAME_USED", 409)
            if count >= MAX_CONNECTIONS:
                raise McpConnectionError("MCP_CONNECTION_LIMIT", 409)
            values = [Jsonb(row[n]) if n == "tools" else row[n] for n in names]
            saved = connection.execute(
                f"INSERT INTO mcp_connections(tenant_id,owner_id,{','.join(names)}) VALUES (%s,%s,{','.join(['%s'] * len(names))}) RETURNING {','.join(self._COLUMNS)}",
                (ctx.tenant_id, ctx.actor_id, *values)).fetchone()
        return self._row(saved) or {}

    def list(self, ctx: McpConnectionContext) -> list[dict[str, Any]]:
        with self._open(ctx, "mcp_connections.read") as connection:
            rows = connection.execute(f"SELECT {','.join(self._COLUMNS)} FROM mcp_connections WHERE (shared OR (tenant_id=%s AND owner_id=%s)) ORDER BY created_at,connection_id",
                                      (ctx.tenant_id, ctx.actor_id)).fetchall()
        return [row for row in map(self._row, rows) if row is not None]

    def get(self, ctx: McpConnectionContext, connection_id: str) -> dict[str, Any] | None:
        with self._open(ctx, "mcp_connections.read") as connection:
            return self._row(connection.execute(
                f"SELECT {','.join(self._COLUMNS)} FROM mcp_connections WHERE (shared OR (tenant_id=%s AND owner_id=%s)) AND connection_id=%s",
                (ctx.tenant_id, ctx.actor_id, connection_id)).fetchone())

    def update(self, ctx: McpConnectionContext, connection_id: str, values: Mapping[str, Any]) -> dict[str, Any] | None:
        if not values or not set(values) <= self._WRITABLE:
            raise ValueError("mcp_connections columns")
        with self._open(ctx, "mcp_connections.write") as connection:
            return self._row(connection.execute(
                f"UPDATE mcp_connections SET {','.join(f'{n}=%s' for n in values)},version=version+1,updated_at=now() "
                f"WHERE tenant_id=%s AND owner_id=%s AND connection_id=%s RETURNING {','.join(self._COLUMNS)}",
                (*(Jsonb(v) if n == "tools" else v for n, v in values.items()), ctx.tenant_id, ctx.actor_id, connection_id)).fetchone())

    def delete(self, ctx: McpConnectionContext, connection_id: str) -> bool:
        with self._open(ctx, "mcp_connections.write") as connection:
            return connection.execute("DELETE FROM mcp_connections WHERE tenant_id=%s AND owner_id=%s AND connection_id=%s RETURNING connection_id",
                                      (ctx.tenant_id, ctx.actor_id, connection_id)).fetchone() is not None


def default_law_client(key: str) -> Any:
    from .open_law_mcp_client import OpenLawMcpClient

    class AnyWorkspace(OpenLawMcpClient):
        def _check(self, context, fingerprint=None):  # type: ignore[no-untyped-def]
            self._qa = context.workspace_id
            return super()._check(context, fingerprint)

    return AnyWorkspace(api_key=key, enabled=True, authorize_context=lambda _context: "mcp-connection")


class McpConnectionService:
    def __init__(self, store: Any, cipher: ProviderCredentialCipher, *, law_client: Callable[[str], Any] = default_law_client,
                 timeout_seconds: float = 20.0, allow_loopback: bool = False, clock: Callable[[], datetime] | None = None) -> None:
        self._store, self._cipher, self._law_client = store, cipher, law_client
        self._timeout, self._allow_loopback = timeout_seconds, allow_loopback  # allow_loopback은 시험 서버용이다
        self._clock = clock or (lambda: datetime.now().astimezone())
        self._clients: dict[tuple[str, int], McpClient] = {}
        self._lock = threading.Lock()

    # ------------------------------------------------------------ 주소·입력 검사
    def _guard(self, scheme: str, private_allowed: bool) -> Callable[[str], None]:
        def check(value: str) -> None:
            address: Any = ipaddress.ip_address(value)
            address = getattr(address, "ipv4_mapped", None) or address
            if address.is_loopback and self._allow_loopback:
                return
            if address.is_loopback or address.is_link_local or address.is_multicast or address.is_unspecified or (address.is_reserved and not address.is_private):
                raise McpError("MCP_ADDRESS_DENIED")
            if not address.is_global:
                if not private_allowed:
                    raise McpError("MCP_ADDRESS_ADMIN_ONLY")
            elif scheme != "https":
                raise McpError("MCP_HTTPS_REQUIRED")  # 공용 인터넷에서 키와 검색어를 그대로 흘리지 않는다
        return check

    @staticmethod
    def _address(value: object) -> tuple[str, str]:
        text = value.strip() if isinstance(value, str) else ""
        try:
            parsed = urlsplit(text)
            valid = (8 <= len(text) <= 4096 and parsed.scheme in {"http", "https"} and bool(parsed.hostname) and not parsed.username and not parsed.password
                     and (parsed.port is None or parsed.port > 0) and text.isascii() and not re.search(r"[\s\x00-\x1f\x7f]", text))
        except ValueError:
            valid = False
        if not valid or len(text.split("?")[0]) > 2048:
            raise McpConnectionError("MCP_ADDRESS_INVALID", 422)
        base, _, query = text.split("#")[0].partition("?")
        return base, query

    @staticmethod
    def _key(value: object) -> str:
        key = value.strip() if isinstance(value, str) else ""
        if not 1 <= len(key) <= 8192 or not key.isascii() or not key.isprintable():
            raise McpConnectionError("MCP_KEY_INVALID", 422)
        return key

    def _spec(self, ctx: McpConnectionContext, spec: Mapping[str, Any]) -> tuple[dict[str, Any], dict[str, str]]:
        shared = spec.get("shared") is True
        if shared and not ctx.is_admin:
            raise McpConnectionError("MCP_SHARE_ADMIN_ONLY", 403)
        row: dict[str, Any] = {"shared": shared, "private_allowed": ctx.is_admin, "preset": None}
        if spec.get("preset") == PRESET_LAW:
            return {**row, "preset": PRESET_LAW, "private_allowed": False, "name": LAW_NAME, "endpoint_url": LAW_URL, "auth_kind": "bearer"}, {"key": self._key(spec.get("credential"))}
        if spec.get("preset") is not None:
            raise McpConnectionError("MCP_ADDRESS_INVALID", 422)
        name = re.sub(r"\s+", " ", str(spec.get("name") or "")).strip()
        if not 1 <= len(name) <= 80 or not name.isprintable():
            raise McpConnectionError("MCP_NAME_INVALID", 422)
        base, query = self._address(spec.get("endpoint_url"))
        kind = spec.get("auth_kind")
        if kind not in AUTH_KINDS:
            raise McpConnectionError("MCP_AUTH_INVALID", 422)
        secret = {"query": query} if query else {}
        if kind != "none":
            secret["key"] = self._key(spec.get("credential"))
        if kind == "header":
            header = str(spec.get("header_name") or "").strip()
            if _HEADER_NAME.fullmatch(header) is None or header.lower() in _BLOCKED_HEADERS:
                raise McpConnectionError("MCP_HEADER_INVALID", 422)
            secret["header"] = header
        return {**row, "name": name, "endpoint_url": base, "auth_kind": kind}, secret

    @staticmethod
    def _mine(ctx: McpConnectionContext, row: Mapping[str, Any]) -> bool:
        return (row["tenant_id"], row["owner_id"]) == (ctx.tenant_id, ctx.actor_id)

    # ------------------------------------------------------------ 저장값
    def _sealed(self, connection_id: str, version: int, secret: Mapping[str, str]) -> dict[str, Any]:
        if not secret:
            return {"credential_ciphertext": None, "credential_nonce": None, "credential_version": 0, "encryption_key_version": None}
        sealed = self._cipher.encrypt(connection_id, _PROVIDER_CODE, version, json.dumps(dict(secret)).encode("utf-8"))
        return {"credential_ciphertext": sealed.ciphertext, "credential_nonce": sealed.nonce, "credential_version": version,
                "encryption_key_version": sealed.encryption_key_version}

    def _secret(self, row: Mapping[str, Any]) -> dict[str, str]:
        if row["credential_ciphertext"] is None:
            return {}
        version = int(row["credential_version"])
        sealed = EncryptedCredential(bytes(row["credential_ciphertext"]), bytes(row["credential_nonce"]), int(row["encryption_key_version"]), version, 1)
        try:
            return dict(json.loads(self._cipher.decrypt(str(row["connection_id"]), _PROVIDER_CODE, version, sealed).decode("utf-8")))
        except Exception:
            raise McpConnectionError("MCP_STORED_KEY_UNREADABLE", 503) from None

    @staticmethod
    def _view(ctx: McpConnectionContext, row: Mapping[str, Any]) -> dict[str, Any]:
        checked, mine = row.get("last_checked_at"), McpConnectionService._mine(ctx, row)
        # 주소 경로 자체가 열쇠인 서버가 있다. 남이 연 연결은 서버 이름까지만 보여 준다.
        address = str(row["endpoint_url"])
        shown = address if mine else "://".join(urlsplit(address)[:2])
        return {"connection_id": row["connection_id"], "name": row["name"], "endpoint_url": shown, "auth_kind": row["auth_kind"],
                "preset": row["preset"], "shared": bool(row["shared"]), "mine": mine, "status": row["status"],
                "error_code": row["error_code"], "has_credential": row["credential_ciphertext"] is not None,
                "last_checked_at": checked.isoformat() if isinstance(checked, datetime) else None,
                "tools": [{k: t[k] for k in ("name", "description", "read", "enabled")} for t in row["tools"]]}

    # ------------------------------------------------------------ 접속
    def _client(self, row: Mapping[str, Any], secret: Mapping[str, str], timeout: float | None = None) -> McpClient:
        url = str(row["endpoint_url"]) + (f"?{secret['query']}" if secret.get("query") else "")
        kind = row["auth_kind"]
        transport = HttpJsonRpcTransport(
            url, token=secret.get("key") if kind == "bearer" else None, extra_headers={secret["header"]: secret["key"]} if kind == "header" else None,
            timeout_seconds=timeout or self._timeout, max_response_bytes=MAX_RESULT_BYTES, general=True,
            address_guard=self._guard(urlsplit(url).scheme, bool(row["private_allowed"])))
        return McpClient(transport, general=True)

    @staticmethod
    def _failure(error: McpError, auth_kind: object) -> McpConnectionError:
        code = _CODES.get(error.code, error.code)
        if code == "MCP_KEY_REJECTED" and auth_kind == "none":
            code = "MCP_KEY_REQUIRED"
        elif error.code == "MCP_HTTP_ERROR":
            code = "MCP_ADDRESS_NOT_MCP" if error.status is not None and 300 <= error.status < 500 else "MCP_SERVER_ERROR"
        return McpConnectionError(code if code in MCP_CONNECTION_PUBLIC_CODES else "MCP_SERVER_ERROR", 502)

    @staticmethod
    def _law_failure(error: OpenLawError) -> McpConnectionError:
        code = str(error)
        return McpConnectionError({"OPEN_LAW_CREDENTIAL_REQUIRED": "MCP_LAW_KEY_REJECTED", "OPEN_LAW_BUSY": "MCP_BUSY", "OPEN_LAW_TIMEOUT": "MCP_UNREACHABLE",
                                   "OPEN_LAW_UPSTREAM_FAILED": "MCP_UNREACHABLE", "OPEN_LAW_CONTENT_TOO_LARGE": "MCP_RESULT_TOO_LARGE"}.get(code, "MCP_TOOL_FAILED"), 502)

    def _probe(self, ctx: McpConnectionContext, row: Mapping[str, Any], secret: Mapping[str, str]) -> list[dict[str, Any]]:
        """실제로 접속해 도구 목록을 받는다. 저장은 하지 않는다."""
        previous = {t["name"]: bool(t["enabled"]) for t in row.get("tools") or []}
        if row["preset"] == PRESET_LAW:
            from .open_law_mcp_server import TOOLS
            try:
                self._law_client(secret["key"]).probe(self._law_context(ctx))
            except OpenLawError as error:
                raise self._law_failure(error) from None
            return _clean_tools(TOOLS, previous)
        try:
            client = self._client(row, secret, min(self._timeout, PROBE_SECONDS))
            client.connect()
            tools = _clean_tools(client.list_tools(), previous)
        except McpError as error:
            raise self._failure(error, row["auth_kind"]) from None
        if not tools:
            raise McpConnectionError("MCP_NO_TOOLS", 502)
        return tools

    @staticmethod
    def _law_context(ctx: McpConnectionContext) -> McpConnectionContext:
        return McpConnectionContext(ctx.tenant_id, ctx.actor_id, ctx.trace_id or "mcp", False, ctx.workspace_id or "mcp-connection", ctx.notebook_id or "mcp-connection",
                                    ctx.policy_version or "mcp")

    # ------------------------------------------------------------ 설정 화면
    def connect(self, ctx: McpConnectionContext, spec: Mapping[str, Any]) -> dict[str, Any]:
        row, secret = self._spec(ctx, spec)
        tools = self._probe(ctx, row, secret)
        connection_id = "mcp-" + secrets.token_hex(16)
        return self._view(ctx, self._store.insert(ctx, {
            **row, "connection_id": connection_id, **self._sealed(connection_id, 1, secret), "tools": tools, "status": "connected", "error_code": None}))

    def list(self, ctx: McpConnectionContext) -> list[dict[str, Any]]:
        return [self._view(ctx, row) for row in self._store.list(ctx)]

    def _own(self, ctx: McpConnectionContext, connection_id: str) -> dict[str, Any]:
        row = self._store.get(ctx, connection_id)
        if row is None or not self._mine(ctx, row):
            raise McpConnectionError("MCP_CONNECTION_NOT_FOUND", 404)
        return row

    def _save(self, ctx: McpConnectionContext, connection_id: str, values: Mapping[str, Any]) -> dict[str, Any]:
        row = self._store.update(ctx, connection_id, values)
        if row is None:
            raise McpConnectionError("MCP_CONNECTION_NOT_FOUND", 404)
        self._forget(connection_id)
        return self._view(ctx, row)

    def _forget(self, connection_id: str) -> None:
        with self._lock:
            self._clients = {k: v for k, v in self._clients.items() if k[0] != connection_id}

    def check(self, ctx: McpConnectionContext, connection_id: str) -> dict[str, Any]:
        row = self._own(ctx, connection_id)
        try:
            values = {"tools": self._probe(ctx, row, self._secret(row)), "status": "connected", "error_code": None}
        except McpConnectionError as error:
            values = {"status": "failed", "error_code": error.code}
        return self._save(ctx, connection_id, {**values, "last_checked_at": self._clock()})

    def replace_key(self, ctx: McpConnectionContext, connection_id: str, credential: object) -> dict[str, Any]:
        row = self._own(ctx, connection_id)
        if row["auth_kind"] == "none":
            raise McpConnectionError("MCP_AUTH_INVALID", 422)
        try:
            kept = self._secret(row)
        except McpConnectionError:
            if row["auth_kind"] == "header":
                raise  # 헤더 이름도 함께 저장돼 있어 새로 연결해야 한다
            kept = {}
        secret = {**kept, "key": self._key(credential)}
        tools = self._probe(ctx, row, secret)
        return self._save(ctx, connection_id, {**self._sealed(connection_id, int(row["credential_version"]) + 1, secret), "tools": tools,
                                               "status": "connected", "error_code": None, "last_checked_at": self._clock()})

    def set_tools(self, ctx: McpConnectionContext, connection_id: str, enabled: Sequence[str]) -> dict[str, Any]:
        row = self._own(ctx, connection_id)
        chosen = set(enabled)
        if not chosen <= {t["name"] for t in row["tools"]}:
            raise McpConnectionError("MCP_TOOL_UNKNOWN", 422)
        return self._save(ctx, connection_id, {"tools": [{**t, "enabled": t["name"] in chosen} for t in row["tools"]]})

    def disconnect(self, ctx: McpConnectionContext, connection_id: str) -> dict[str, Any]:
        row = self._own(ctx, connection_id)
        if not self._store.delete(ctx, connection_id):
            raise McpConnectionError("MCP_CONNECTION_NOT_FOUND", 404)
        self._forget(connection_id)
        return self._view(ctx, row)

    # ------------------------------------------------------------ 질문·법령에서 쓰기
    def law_key(self, ctx: McpConnectionContext) -> str | None:
        """이 사람이 쓸 수 있는 국가법령정보센터 인증키. 본인 것을 먼저 쓴다."""
        rows = sorted((r for r in self._store.list(ctx) if r["preset"] == PRESET_LAW), key=lambda r: not self._mine(ctx, r))
        return self._secret(rows[0]).get("key") if rows else None

    def usable_tools(self, ctx: McpConnectionContext, connection_ids: Sequence[str]) -> list[dict[str, Any]]:
        """질문에 쓸 수 있는 도구(켜 둔 것만). 모델에 보여 줄 설명과 입력 모양을 함께 준다."""
        wanted = set(connection_ids)
        return [{"connection_id": r["connection_id"], "connection_name": r["name"], **{k: t[k] for k in ("name", "description", "input_schema")},
                 **(_LAW_CHAT_TOOLS.get(t["name"], {}) if r["preset"] == PRESET_LAW else {})}
                for r in self._store.list(ctx) if r["connection_id"] in wanted for t in r["tools"] if t["enabled"]]

    def call(self, ctx: McpConnectionContext, connection_id: str, tool: str, arguments: Mapping[str, Any]) -> McpToolResult:
        row = self._store.get(ctx, connection_id)
        if row is None:
            raise McpConnectionError("MCP_CONNECTION_NOT_FOUND", 404)
        if not any(t["name"] == tool and t["enabled"] for t in row["tools"]):
            raise McpConnectionError("MCP_TOOL_OFF", 409)
        if row["preset"] == PRESET_LAW:
            return self._law_call(ctx, self._secret(row)["key"], tool, arguments)
        cache = (connection_id, int(row["version"]))
        for attempt in (0, 1):
            with self._lock:
                client = self._clients.get(cache)
            try:
                if client is None:
                    client = self._client(row, self._secret(row))
                    client.connect()
                    with self._lock:
                        self._clients[cache] = client
                result = client.call_tool(tool, arguments)
                break
            except McpError as error:
                # 세션이 끝난 서버는 404나 400으로 답한다. 한 번만 다시 연결한다.
                self._forget(connection_id)
                if attempt or error.code not in {"MCP_NOT_FOUND", "MCP_HTTP_ERROR"} or error.status not in {400, 404}:
                    raise self._failure(error, row["auth_kind"]) from None
        if result.is_error:
            raise McpConnectionError("MCP_TOOL_FAILED", 502)
        return result

    def _law_call(self, ctx: McpConnectionContext, key: str, tool: str, arguments: Mapping[str, Any]) -> McpToolResult:
        client, law = self._law_client(key), self._law_context(ctx)
        try:
            if tool == "search_law":
                asked, page = str(arguments.get("query") or "").strip(), arguments.get("page")
                page = int(page) if type(page) is int or isinstance(page, str) and re.fullmatch(r"[1-9]\d{0,3}", page) else 1
                names = law_names(asked)
                if not names:
                    raise McpConnectionError("MCP_TOOL_FAILED", 400)
                for name in names:
                    found = client.search(law, name, page)
                    if found["items"]:
                        break
                return McpToolResult(found, False, "2025-11-25", json.dumps(found, ensure_ascii=False))
            document = client.read(law, OpenLawSelection(str(arguments.get("mst") or ""), str(arguments.get("effective_date") or ""), law_article(arguments.get("article_code"))))
        except OpenLawError as error:
            raise self._law_failure(error) from None
        head = f"{document.law['title']} (시행 {document.law['effective_date']})\n"
        return McpToolResult({}, False, "2025-11-25", head + "\n" + _ARTICLE_START.sub("\n\n", document.text_content.decode("utf-8")))
