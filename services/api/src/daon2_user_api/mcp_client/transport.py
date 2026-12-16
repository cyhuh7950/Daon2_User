"""HTTP JSON-RPC 전송. 응답 크기 상한, 연결·호출 타임아웃, 리다이렉트 금지, 토큰 비노출."""

from __future__ import annotations

import http.client
import json
import socket
import ssl
import time
import urllib.error
import urllib.request
from typing import Any, Callable, Iterator, Mapping
from urllib.parse import urlsplit

from .errors import McpError

MAX_RESPONSE_BYTES = 1024 * 1024
STATELESS_PROTOCOL = "2026-07-28"
CLIENT_INFO = {"name": "daon2-user", "version": "0.1.0"}
_STATELESS_META = {"io.modelcontextprotocol/protocolVersion": STATELESS_PROTOCOL, "io.modelcontextprotocol/clientInfo": CLIENT_INFO,
                   "io.modelcontextprotocol/clientCapabilities": {}}


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):  # type: ignore[no-untyped-def]
        return None


def _guarded_handlers(guard: Callable[[str], None], tls_context: ssl.SSLContext | None) -> list[urllib.request.BaseHandler]:
    """실제로 접속하는 그 주소를 검사한다. 이름을 미리 조회해 검사하면 그사이 주소가 바뀔 수 있다."""
    def connect(address, timeout=None, source_address=None):  # type: ignore[no-untyped-def]
        found = socket.getaddrinfo(address[0], address[1], 0, socket.SOCK_STREAM)
        for info in found:
            guard(str(info[4][0]).split("%")[0])
        failure: OSError = OSError("no address")
        for family, kind, proto, _name, target in found:
            sock = socket.socket(family, kind, proto)
            try:
                if isinstance(timeout, (int, float)):
                    sock.settimeout(timeout)
                sock.connect(target)
                return sock
            except OSError as error:
                sock.close()
                failure = error
        raise failure

    class Plain(http.client.HTTPConnection):
        def __init__(self, *args, **kwargs):  # type: ignore[no-untyped-def]
            super().__init__(*args, **kwargs)
            self._create_connection = connect

    class Secure(http.client.HTTPSConnection):
        def __init__(self, *args, **kwargs):  # type: ignore[no-untyped-def]
            super().__init__(*args, **kwargs)
            self._create_connection = connect

    class PlainHandler(urllib.request.HTTPHandler):
        def http_open(self, req):  # type: ignore[no-untyped-def]
            return self.do_open(Plain, req)

    class SecureHandler(urllib.request.HTTPSHandler):
        def https_open(self, req):  # type: ignore[no-untyped-def]
            return self.do_open(Secure, req, context=tls_context or ssl.create_default_context())

    return [urllib.request.ProxyHandler({}), PlainHandler(), SecureHandler()]


class HttpJsonRpcTransport:
    def __init__(self, endpoint: str, *, token: str | None = None, timeout_seconds: float = 25.0,
                 max_response_bytes: int = MAX_RESPONSE_BYTES, extra_headers: Mapping[str, str] | None = None,
                 token_provider: Callable[[], str] | None = None, direct: bool = False,
                 tls_context: ssl.SSLContext | None = None, general: bool = False,
                 address_guard: Callable[[str], None] | None = None) -> None:
        """general: 바깥 MCP 서버용. 이벤트 스트림 응답을 받겠다고 알린다. address_guard: 접속 직전 실제 IP를 검사한다."""
        parsed = urlsplit(endpoint)
        if parsed.scheme not in {"http", "https"} or not parsed.hostname or parsed.username or parsed.password or parsed.fragment:
            raise McpError("MCP_ENDPOINT_INVALID")
        self._endpoint = endpoint
        self._token = token
        self._token_provider = token_provider
        self._timeout = timeout_seconds
        self._max = max_response_bytes
        self._extra = dict(extra_headers or {})
        self._general = general
        handlers: list[urllib.request.BaseHandler] = [_NoRedirect()]
        if address_guard is not None:
            handlers += _guarded_handlers(address_guard, tls_context)
        else:
            if direct:
                handlers.append(urllib.request.ProxyHandler({}))
            if tls_context is not None:
                handlers.append(urllib.request.HTTPSHandler(context=tls_context))
        self._opener = urllib.request.build_opener(*handlers)
        self._counter = 0

    def __repr__(self) -> str:  # 토큰을 노출하지 않는다.
        return f"HttpJsonRpcTransport(endpoint={self._endpoint.split('?')[0]!r}, token={'set' if self._token or self._token_provider else 'none'})"

    def request(self, method: str, params: Mapping[str, Any] | None = None, *, protocol_version: str | None = None,
                session_id: str | None = None, timeout_seconds: float | None = None) -> tuple[Mapping[str, Any], Mapping[str, str]]:
        self._counter += 1
        body: dict[str, Any] = {"jsonrpc": "2.0", "id": self._counter, "method": method}
        if params is not None:
            body["params"] = dict(params)
        if protocol_version == STATELESS_PROTOCOL:
            body["params"] = {**body.get("params", {}), "_meta": _STATELESS_META}
        return self._post(body, protocol_version, session_id, expect_result=True, timeout_seconds=timeout_seconds)

    def notify(self, method: str, params: Mapping[str, Any] | None = None, *, protocol_version: str | None = None,
               session_id: str | None = None) -> None:
        body: dict[str, Any] = {"jsonrpc": "2.0", "method": method}
        if params is not None:
            body["params"] = dict(params)
        self._post(body, protocol_version, session_id, expect_result=False)

    def _post(self, body: Mapping[str, Any], protocol_version: str | None, session_id: str | None, *, expect_result: bool, timeout_seconds: float | None = None):  # type: ignore[no-untyped-def]
        headers = {"Content-Type": "application/json", "Accept": "application/json", **self._extra}
        token = self._token_provider() if self._token_provider else self._token
        if token:
            headers["Authorization"] = f"Bearer {token}"
        if protocol_version:
            headers["MCP-Protocol-Version"] = protocol_version
        if protocol_version == STATELESS_PROTOCOL:  # 이 판본의 서버는 헤더와 본문의 method가 일치하는지 검사한다.
            headers["Accept"] = "application/json, text/event-stream"
            headers["Mcp-Method"] = str(body["method"])
            if body["method"] == "tools/call":
                headers["Mcp-Name"] = str(body["params"]["name"])
        if self._general:
            headers["Accept"] = "application/json, text/event-stream"
            headers.setdefault("User-Agent", "daon2-user")
        if session_id:
            headers["Mcp-Session-Id"] = session_id
        request = urllib.request.Request(self._endpoint, data=json.dumps(body, separators=(",", ":")).encode("utf-8"), headers=headers, method="POST")
        try:
            with self._opener.open(request, timeout=timeout_seconds or self._timeout) as response:
                stream = "text/event-stream" in str(response.headers.get("Content-Type", "")).lower()
                raw = (self._read_event(response, body.get("id"), timeout_seconds or self._timeout) if stream and expect_result
                       else b"" if stream else self._read_all(response, timeout_seconds or self._timeout) if self._general else response.read(self._max + 1))
                response_headers = {k.lower(): v for k, v in response.headers.items()}
                status = response.status
        except urllib.error.HTTPError as error:
            code = {401: "MCP_UNAUTHENTICATED", 403: "MCP_FORBIDDEN", 404: "MCP_NOT_FOUND", 429: "MCP_RATE_LIMITED"}.get(error.code, "MCP_HTTP_ERROR")
            try:  # 서버가 JSON-RPC 오류 본문을 함께 보냈다면 그 안전 코드를 우선한다(예: SCOPE_FORBIDDEN).
                detail = json.loads(error.read(65536).decode("utf-8")).get("error", {}).get("data", {}).get("code")
                if isinstance(detail, str) and detail.isupper() and len(detail) <= 64:
                    code = detail
            except (ValueError, AttributeError, OSError):
                pass
            raise McpError(code, retryable=error.code in {408, 429} or error.code >= 500, status=error.code) from None
        except (urllib.error.URLError, TimeoutError, OSError, http.client.HTTPException):
            raise McpError("MCP_UNAVAILABLE", retryable=True) from None
        if len(raw) > self._max:
            raise McpError("MCP_RESPONSE_TOO_LARGE")
        if not expect_result:
            return {}, response_headers
        if status == 202 or not raw:
            return {}, response_headers
        try:
            payload = json.loads(raw.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError):
            raise McpError("MCP_RESPONSE_INVALID") from None
        if not isinstance(payload, dict) or payload.get("jsonrpc") != "2.0":
            raise McpError("MCP_RESPONSE_INVALID")
        if "error" in payload:
            error = payload["error"] if isinstance(payload["error"], dict) else {}
            data = error.get("data") if isinstance(error.get("data"), dict) else {}
            code = data.get("code") if isinstance(data.get("code"), str) and data["code"].isupper() else "MCP_RPC_ERROR"
            if error.get("code") == -32601:
                code = "MCP_METHOD_NOT_FOUND"
            raise McpError(code, retryable=bool(data.get("retryable", False)))
        result = payload.get("result")
        if not isinstance(result, dict):
            raise McpError("MCP_RESPONSE_INVALID")
        return result, response_headers

    @staticmethod
    def _chunks(response: Any, timeout: float) -> Iterator[bytes]:
        """도착한 만큼씩 읽는다. 조금씩 흘려보내는 서버도 정한 시간에 끊는다."""
        deadline = time.monotonic() + timeout
        while data := response.read1(65536):
            yield data
            if time.monotonic() > deadline:
                raise McpError("MCP_UNAVAILABLE", retryable=True)

    def _read_all(self, response: Any, timeout: float) -> bytes:
        raw = b""
        for data in self._chunks(response, timeout):
            raw += data
            if len(raw) > self._max:
                break
        return raw

    def _read_event(self, response: Any, request_id: object, timeout: float) -> bytes:
        """이벤트 스트림에서 이 요청의 답만 꺼낸다. 답을 받으면 서버가 스트림을 닫지 않아도 끝낸다."""
        size, lines, rest, source = 0, [], b"", self._chunks(response, timeout)
        while True:
            while b"\n" not in rest and (more := next(source, b"")):
                rest += more
                size += len(more)
                if size > self._max:
                    raise McpError("MCP_RESPONSE_TOO_LARGE")
            line, newline, rest = rest.partition(b"\n")
            line += newline
            text = line.strip(b"\r\n")
            if text.startswith(b"data:"):
                lines.append(text[5:].lstrip(b" "))
            elif not text and lines:
                data, lines = b"\n".join(lines), []
                try:
                    message = json.loads(data.decode("utf-8"))
                except (UnicodeDecodeError, json.JSONDecodeError):
                    raise McpError("MCP_RESPONSE_INVALID") from None
                if isinstance(message, dict) and message.get("id") == request_id and ("result" in message or "error" in message):
                    return data
            if not line:
                raise McpError("MCP_RESPONSE_INVALID")
