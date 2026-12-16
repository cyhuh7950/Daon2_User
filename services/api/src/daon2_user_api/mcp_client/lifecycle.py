"""판본 어댑터: 서버가 알리는 판본으로 협상한다(설계서 §7A.3.1)."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Mapping

from .errors import McpError
from .transport import CLIENT_INFO, HttpJsonRpcTransport

SUPPORTED = ("2026-07-28", "2025-11-25", "2025-06-18")
GENERAL_SUPPORTED = (*SUPPORTED, "2025-03-26", "2024-11-05")  # 바깥 MCP 서버는 이전 규격도 많이 쓴다(WO-N14)


@dataclass(frozen=True, slots=True)
class Connection:
    protocol_version: str
    session_id: str | None
    server_info: Mapping[str, object] = field(default_factory=dict)
    capabilities: Mapping[str, object] = field(default_factory=dict)


def _negotiate(version: object, supported: tuple[str, ...] = SUPPORTED) -> str:
    if version not in supported:
        raise McpError("MCP_VERSION_UNSUPPORTED")
    return str(version)


class DiscoverAdapter:
    """2026-07-28: 세션 없는 server/discover."""

    def connect(self, transport: HttpJsonRpcTransport) -> Connection:
        result, _ = transport.request("server/discover", {"supportedVersions": list(SUPPORTED), "clientInfo": CLIENT_INFO}, protocol_version=SUPPORTED[0])
        offered = result.get("supportedVersions")
        versions = [v for v in offered if v in SUPPORTED] if isinstance(offered, list) else []
        version = _negotiate(versions[0] if versions else result.get("protocolVersion"))
        return Connection(version, None, result.get("serverInfo") or {}, result.get("capabilities") or {})


class InitializeAdapter:
    """2025-06-18 / 2025-11-25: initialize + notifications/initialized."""

    def connect(self, transport: HttpJsonRpcTransport, supported: tuple[str, ...] = SUPPORTED) -> Connection:
        result, headers = transport.request("initialize", {"protocolVersion": SUPPORTED[1], "capabilities": {}, "clientInfo": CLIENT_INFO})
        version = _negotiate(result.get("protocolVersion"), supported)
        session = headers.get("mcp-session-id")
        transport.notify("notifications/initialized", protocol_version=version, session_id=session)
        return Connection(version, session, result.get("serverInfo") or {}, result.get("capabilities") or {})


def connect(transport: HttpJsonRpcTransport) -> Connection:
    """discover를 먼저 시도하고, 서버가 모르면 initialize로 되돌아간다."""
    try:
        return DiscoverAdapter().connect(transport)
    except McpError as error:
        # 이 판본을 쓰지 않는 서버는 판본 헤더를 400으로 거절한다.
        if error.code in {"MCP_METHOD_NOT_FOUND", "MCP_RPC_ERROR", "MCP_NOT_FOUND", "MCP_RESPONSE_INVALID"} or (error.code == "MCP_HTTP_ERROR" and error.status == 400):
            return InitializeAdapter().connect(transport)
        raise


def connect_general(transport: HttpJsonRpcTransport) -> Connection:
    """바깥 MCP 서버는 대부분 initialize를 쓴다. 그 방식을 모르는 새 규격 서버면 discover로 연결한다."""
    try:
        return InitializeAdapter().connect(transport, GENERAL_SUPPORTED)
    except McpError as error:
        if error.code in {"MCP_METHOD_NOT_FOUND", "MCP_RPC_ERROR", "MCP_VERSION_UNSUPPORTED"} or (error.code == "MCP_HTTP_ERROR" and error.status == 400):
            return DiscoverAdapter().connect(transport)
        raise
