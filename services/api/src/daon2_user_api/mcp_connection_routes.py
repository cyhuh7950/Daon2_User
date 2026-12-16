"""설정 「MCP 연결」 HTTP 경로(WO-N14). 누구나 자기 MCP를 연결하고, 시스템 관리자는 모두 함께 쓰도록 열 수 있다.

연결에 필요한 것은 이 경로 하나로 끝난다. 인증키는 요청으로만 받고 응답·감사 기록에 남기지 않는다.
"""

from __future__ import annotations

import asyncio
import re
import secrets
from datetime import datetime, timezone
from typing import Any, Callable

from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import JSONResponse, Response
from pydantic import BaseModel, ConfigDict, Field, StrictBool

from .audit import ActorType, AuditEventDraft, AuditOutcome
from .cloud_storage import CloudDatabaseError
from .mcp_connections import MCP_CONNECTION_PUBLIC_CODES, McpConnectionContext, McpConnectionError

_ID = re.compile(r"^mcp-[0-9a-f]{32}$")


class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid")


class ConnectBody(_Strict):
    name: str | None = Field(default=None, max_length=80)
    endpoint_url: str | None = Field(default=None, max_length=4096)
    auth_kind: str | None = Field(default=None, max_length=16)
    header_name: str | None = Field(default=None, max_length=64)
    credential: str | None = Field(default=None, max_length=8192)
    preset: str | None = Field(default=None, max_length=32)
    shared: StrictBool = False


class ToolsBody(_Strict):
    enabled_tools: list[str] = Field(max_length=200)


class KeyBody(_Strict):
    credential: str = Field(min_length=1, max_length=8192)


def register_mcp_connection_routes(app: FastAPI, dependencies: Any, service: Any) -> None:
    from .runtime import _error_response, _principal, _require_query_keys

    def _context(request: Request) -> McpConnectionContext:
        _require_query_keys(request, frozenset())
        principal = _principal(request, dependencies)
        return McpConnectionContext(principal.tenant_id, principal.user_id, request.state.trace_id,
                                    principal.user_id in dependencies.settings.system_admin_user_ids)

    def _id(value: str) -> str:
        if _ID.fullmatch(value) is None:
            raise HTTPException(status_code=400)
        return value

    def _audit(ctx: McpConnectionContext, action: str, target: str, outcome: AuditOutcome, **meta: object) -> None:
        dependencies.audit_store.append(AuditEventDraft(
            event_id="mcp-" + secrets.token_hex(16), occurred_at=datetime.now(timezone.utc), actor_id=ctx.actor_id, actor_type=ActorType.USER,
            tenant_id=ctx.tenant_id, workspace_id=None, action=action, target_type="mcp_connection", target_id=target, outcome=outcome,
            trace_id=ctx.trace_id, policy_version=dependencies.settings.policy_version, metadata=dict(meta)))

    async def _run(request: Request, ctx: McpConnectionContext, action: str | None, target: str, call: Callable[[], Any], status: int = 200) -> Response:
        try:
            data = await asyncio.to_thread(call)
        except (McpConnectionError, CloudDatabaseError) as error:
            code, http = ("MCP_STORAGE_UNAVAILABLE", 503) if isinstance(error, CloudDatabaseError) else (error.code, error.status)
            if code not in MCP_CONNECTION_PUBLIC_CODES:
                code, http = "MCP_SERVER_ERROR", 502
            if action is not None:
                _audit(ctx, action, target, AuditOutcome.FAILED, reason_code=code)
            response = _error_response(http, code, request.state.trace_id)
        else:
            if action is not None:
                connection = data if isinstance(data, dict) else {}
                _audit(ctx, action, str(connection.get("connection_id", target)), AuditOutcome.SUCCEEDED,
                       shared=bool(connection.get("shared")), status=str(connection.get("status", "")))
            if status == 204:
                return Response(status_code=204)
            response = JSONResponse({"data": data, "meta": {"trace_id": request.state.trace_id}}, status_code=status)
        response.headers["Cache-Control"] = "no-store"
        return response

    @app.get("/api/v1/mcp-connections")
    async def list_mcp_connections(request: Request) -> Response:
        ctx = _context(request)
        return await _run(request, ctx, None, "", lambda: {"connections": service.list(ctx), "can_share": ctx.is_admin})

    @app.post("/api/v1/mcp-connections", status_code=201)
    async def connect_mcp(body: ConnectBody, request: Request) -> Response:
        ctx = _context(request)
        return await _run(request, ctx, "mcp_connection.connect", "new", lambda: service.connect(ctx, body.model_dump(exclude_none=True)), 201)

    @app.post("/api/v1/mcp-connections/{connection_id}/check")
    async def check_mcp(connection_id: str, request: Request) -> Response:
        ctx, target = _context(request), _id(connection_id)
        return await _run(request, ctx, "mcp_connection.check", target, lambda: service.check(ctx, target))

    @app.put("/api/v1/mcp-connections/{connection_id}/credential")
    async def replace_mcp_key(connection_id: str, body: KeyBody, request: Request) -> Response:
        ctx, target = _context(request), _id(connection_id)
        return await _run(request, ctx, "mcp_connection.replace_key", target, lambda: service.replace_key(ctx, target, body.credential))

    @app.put("/api/v1/mcp-connections/{connection_id}/tools")
    async def set_mcp_tools(connection_id: str, body: ToolsBody, request: Request) -> Response:
        ctx, target = _context(request), _id(connection_id)
        return await _run(request, ctx, "mcp_connection.set_tools", target, lambda: service.set_tools(ctx, target, body.enabled_tools))

    @app.delete("/api/v1/mcp-connections/{connection_id}", status_code=204)
    async def disconnect_mcp(connection_id: str, request: Request) -> Response:
        ctx, target = _context(request), _id(connection_id)
        return await _run(request, ctx, "mcp_connection.disconnect", target, lambda: service.disconnect(ctx, target), 204)
