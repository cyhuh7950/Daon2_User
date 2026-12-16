"""McpClient: connect / list_tools / call_tool / read_resource. 선언된 도구만 호출하고 결과는 신뢰하지 않는 데이터로 다룬다."""

from __future__ import annotations

import json
import threading
import time
from collections import deque
from dataclasses import dataclass
from typing import Any, Mapping, Sequence

from .errors import McpError
from .lifecycle import Connection, connect, connect_general
from .schemas import validate
from .transport import HttpJsonRpcTransport


MAX_TOOL_PAGES = 20


def _result_text(result: Mapping[str, Any], structured: Mapping[str, Any]) -> str:
    parts = []
    for item in result.get("content") if isinstance(result.get("content"), list) else []:
        source = item.get("resource") if isinstance(item, dict) and item.get("type") == "resource" else item
        if isinstance(source, dict) and isinstance(source.get("text"), str):
            parts.append(source["text"])
    text = "\n".join(part for part in parts if part.strip())
    return text or (json.dumps(structured, ensure_ascii=False) if structured else "")


@dataclass(frozen=True, slots=True)
class McpToolResult:
    structured: Mapping[str, Any]
    is_error: bool
    protocol_version: str
    text: str = ""  # 바깥 MCP 서버의 글 결과(general 클라이언트만 채운다)


class McpClient:
    def __init__(self, transport: HttpJsonRpcTransport, *, allowed_tools: Sequence[str] | None = None, max_concurrent: int = 4,
                 per_minute: int = 30, clock=time.monotonic, general: bool = False) -> None:  # type: ignore[no-untyped-def]
        self._transport = transport
        self._general = general
        self._allowed = frozenset(allowed_tools) if allowed_tools is not None else None
        self._slots = threading.BoundedSemaphore(max_concurrent)
        self._per_minute = per_minute
        self._calls: deque[float] = deque()
        self._clock = clock
        self._lock = threading.Lock()
        self._connection: Connection | None = None
        self._tools: dict[str, Mapping[str, Any]] = {}

    @property
    def connection(self) -> Connection:
        if self._connection is None:
            raise McpError("MCP_NOT_CONNECTED")
        return self._connection

    def connect(self) -> Connection:
        self._connection = (connect_general if self._general else connect)(self._transport)
        return self._connection

    def list_tools(self) -> list[Mapping[str, Any]]:
        conn = self.connection
        result, _ = self._transport.request("tools/list", {}, protocol_version=conn.protocol_version, session_id=conn.session_id)
        tools = result.get("tools")
        if not isinstance(tools, list) or any(not isinstance(t, dict) or not isinstance(t.get("name"), str) for t in tools):
            raise McpError("MCP_RESPONSE_INVALID")
        cursor, pages = result.get("nextCursor"), 1
        while self._general and isinstance(cursor, str) and cursor and pages < MAX_TOOL_PAGES:
            result, _ = self._transport.request("tools/list", {"cursor": cursor}, protocol_version=conn.protocol_version, session_id=conn.session_id)
            more = result.get("tools")
            if not isinstance(more, list) or any(not isinstance(t, dict) or not isinstance(t.get("name"), str) for t in more):
                raise McpError("MCP_RESPONSE_INVALID")
            tools, cursor, pages = [*tools, *more], result.get("nextCursor"), pages + 1
        self._tools = {t["name"]: t for t in tools}
        return list(tools)

    def _throttle(self) -> None:
        now = self._clock()
        with self._lock:
            while self._calls and now - self._calls[0] > 60:
                self._calls.popleft()
            if len(self._calls) >= self._per_minute:
                raise McpError("LIMIT_EXCEEDED", retryable=True)
            self._calls.append(now)

    def call_tool(self, name: str, arguments: Mapping[str, Any], *, timeout_seconds: float | None = None) -> McpToolResult:
        """선언된(허용된) 도구만 호출한다. 입력·출력은 서버가 알린 스키마로 검증한다."""
        if self._allowed is not None and name not in self._allowed:
            raise McpError("MCP_TOOL_NOT_ALLOWED")
        if not self._tools:
            self.list_tools()
        tool = self._tools.get(name)
        if tool is None:
            raise McpError("MCP_TOOL_UNKNOWN")
        input_schema = tool.get("inputSchema")
        if not self._general and isinstance(input_schema, dict) and validate(dict(arguments), input_schema):
            raise McpError("MCP_ARGUMENTS_INVALID")
        self._throttle()
        if not self._slots.acquire(blocking=False):
            raise McpError("LIMIT_EXCEEDED", retryable=True)
        try:
            conn = self.connection
            result, _ = self._transport.request("tools/call", {"name": name, "arguments": dict(arguments)},
                                                protocol_version=conn.protocol_version, session_id=conn.session_id,
                                                **({"timeout_seconds": timeout_seconds} if timeout_seconds else {}))
        finally:
            self._slots.release()
        structured = result.get("structuredContent")
        if self._general:  # 검사는 서버 몫이다. 모양을 모르는 응답은 글로만 다룬다.
            structured = structured if isinstance(structured, dict) else {}
            return McpToolResult(structured, bool(result.get("isError")), conn.protocol_version, _result_text(result, structured))
        if not isinstance(structured, dict):
            raise McpError("MCP_RESPONSE_INVALID")
        output_schema = tool.get("outputSchema")
        if not result.get("isError") and isinstance(output_schema, dict) and validate(structured, output_schema):
            raise McpError("MCP_RESPONSE_INVALID")
        return McpToolResult(structured, bool(result.get("isError")), conn.protocol_version)

    def read_resource(self, uri: str) -> Mapping[str, Any]:
        conn = self.connection
        result, _ = self._transport.request("resources/read", {"uri": uri}, protocol_version=conn.protocol_version, session_id=conn.session_id)
        if not isinstance(result.get("contents"), list):
            raise McpError("MCP_RESPONSE_INVALID")
        return result
