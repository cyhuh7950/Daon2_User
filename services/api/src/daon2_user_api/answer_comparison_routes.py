"""설정 「답변 비교」 HTTP 경로(WO-N18). 시스템 관리자만 쓴다. 감사 기록에는 질문도 답도 넣지 않는다."""

from __future__ import annotations

import asyncio
import re
import secrets
from collections.abc import Callable
from datetime import datetime, timezone
from typing import Any

from fastapi import FastAPI, Header, HTTPException, Request
from fastapi.responses import JSONResponse, Response
from pydantic import BaseModel, ConfigDict, Field

from .answer_comparison_store import ANSWER_COMPARISON_PUBLIC_CODES, AnswerComparisonError, ComparisonContext
from .audit import ActorType, AuditEventDraft, AuditOutcome
from .authorization import Action
from .cloud_storage import CloudDatabaseError
from .knowledge_connector_service import ConnectorError
from .knowledge_scope_service import KnowledgeScopeContext, KnowledgeScopeError
from .mcp_client import McpError
from .model_selection import ModelSelectionContext, ModelSelectionError

BASE = "/api/v1/admin/answer-comparison"
_SET, _RUN, _CASE = (re.compile(rule) for rule in (r"acs-[0-9a-f]{32}", r"acr-[0-9a-f]{32}", r"[A-Za-z0-9][A-Za-z0-9_-]{0,39}"))


class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid")


class PackageBody(_Strict):
    project_id: str = Field(min_length=1, max_length=256)
    work_package_id: str = Field(min_length=1, max_length=256)


class SetBody(_Strict):
    name: str = Field(max_length=200)
    package: PackageBody
    cases: list[Any] = Field(max_length=1000)  # 낱낱은 저장소가 확인해 몇 번째가 틀렸는지 알린다


class ModelBody(_Strict):
    connection_id: str = Field(min_length=1, max_length=256)
    model_id: str = Field(min_length=1, max_length=256)
    reasoning_level: str | None = Field(default=None, max_length=16)


class StartBody(_Strict):
    set_id: str = Field(max_length=64)
    model: ModelBody | None = None  # 없으면 작업공간 기본 모델
    rounds: int = Field(ge=1, le=3)
    call_limit: int | None = Field(default=None, ge=1, le=5000)


class ResumeBody(_Strict):
    call_limit: int | None = Field(default=None, ge=1, le=5000)


class MarkBody(_Strict):
    marks: dict[str, dict[str, str]]
    note: str = Field(default="", max_length=2000)


def _matched(rule: re.Pattern[str], value: str) -> str:
    if rule.fullmatch(value) is None:
        raise HTTPException(status_code=400)
    return value


def register_answer_comparison_routes(app: FastAPI, dependencies: Any, store: Any, models: Any, scopes: Any) -> None:
    from .runtime import _error_response, _principal, _require_query_keys, _studio_idempotency_key

    def _context(request: Request, *extra: str) -> ComparisonContext:
        _require_query_keys(request, frozenset({"workspace_id", *extra}))
        principal = _principal(request, dependencies)
        if principal.user_id not in dependencies.settings.system_admin_user_ids:
            raise HTTPException(status_code=403)
        workspace = request.query_params.get("workspace_id") or ""
        if not workspace:
            raise HTTPException(status_code=400)
        dependencies.authorization_service.authorize_action(principal=principal, workspace_id=workspace, action=Action.VIEW, trace_id=request.state.trace_id,
                                                            policy_version=dependencies.settings.policy_version)
        return ComparisonContext(principal.tenant_id, workspace, principal.user_id, request.state.trace_id)

    def _audit(ctx: ComparisonContext, action: str, target: str, outcome: AuditOutcome, **meta: object) -> None:
        dependencies.audit_store.append(AuditEventDraft(
            event_id="ac-" + secrets.token_hex(16), occurred_at=datetime.now(timezone.utc), actor_id=ctx.actor_id, actor_type=ActorType.USER, tenant_id=ctx.tenant_id,
            workspace_id=ctx.workspace_id, action=f"answer_comparison.{action}", target_type="answer_comparison", target_id=target, outcome=outcome, trace_id=ctx.trace_id,
            policy_version=dependencies.settings.policy_version, metadata=dict(meta)))

    async def _run(request: Request, ctx: ComparisonContext, call: Callable[[], Any], action: str | None = None, target: str = "new", status: int = 200) -> Response:
        try:
            data = await asyncio.to_thread(call)
        except (AnswerComparisonError, CloudDatabaseError, ModelSelectionError, KnowledgeScopeError, ConnectorError, McpError) as error:
            own = isinstance(error, AnswerComparisonError) and error.code in ANSWER_COMPARISON_PUBLIC_CODES
            code, http = (error.code, error.status) if own else ("COMPARISON_UNAVAILABLE", 503)  # type: ignore[union-attr]
            if action is not None:
                _audit(ctx, action, target, AuditOutcome.FAILED, reason_code=code)
            response = _error_response(http, code, ctx.trace_id, details=error.details if own else None)  # type: ignore[union-attr]
        else:
            if action is not None:
                _audit(ctx, action, str((data or {}).get("run_id") or (data or {}).get("set_id") or target), AuditOutcome.SUCCEEDED)
            response = Response(status_code=204) if status == 204 else JSONResponse({"data": data, "meta": {"trace_id": ctx.trace_id}}, status_code=status)
        response.headers["Cache-Control"] = "no-store"
        return response

    def _scope(ctx: ComparisonContext) -> KnowledgeScopeContext:
        return KnowledgeScopeContext(ctx.tenant_id, ctx.workspace_id, ctx.actor_id, ctx.trace_id, dependencies.settings.policy_version)

    def _packages(ctx: ComparisonContext) -> list[dict[str, str]]:
        return [{"project_id": project["project_id"], "project_name": project["project_name"], "work_package_id": row["work_package_id"], "work_package_name": row["work_package_name"]}
                for project in scopes.catalog(_scope(ctx))["projects"] for row in project["work_packages"]]

    def _models(ctx: ComparisonContext) -> tuple[list[dict[str, Any]], dict[str, Any] | None]:
        return models.workspace_models(ModelSelectionContext(ctx.tenant_id, ctx.workspace_id, ctx.actor_id, ctx.trace_id, dependencies.settings.policy_version))

    def _ontology(ctx: ComparisonContext) -> bool:
        found = scopes.daon2_target(_scope(ctx))
        return found is not None and scopes.daon2_allows(_scope(ctx), found[1], "answerability_check")

    def _options(ctx: ComparisonContext) -> dict[str, Any]:
        available, default = _models(ctx)
        problems = [] if available else ["COMPARISON_MODEL_UNAVAILABLE"]
        try:
            packages = _packages(ctx)
        except (KnowledgeScopeError, ConnectorError, McpError):
            packages = []
        if not packages:
            problems.append("COMPARISON_PACKAGE_UNAVAILABLE")
        if not _ontology(ctx):
            problems.append("COMPARISON_ONTOLOGY_UNAVAILABLE")
        shown = [{name: row[name] for name in ("connection_id", "model_id", "display_name", "reasoning_levels")} for row in available]
        return {"packages": packages, "models": shown, "default_model": default, "problems": problems}

    def _package(ctx: ComparisonContext, body: PackageBody, set_id: str | None = None) -> dict[str, str]:
        """이름은 화면이 보낸 것을 믿지 않고 승인 목록에서 읽는다. 고칠 때 패키지가 그대로면 다시 읽지 않는다."""
        wanted = (body.project_id, body.work_package_id)
        kept = [store.read_set(ctx, set_id)["package"]] if set_id else []
        for row in kept:
            if (row["project_id"], row["work_package_id"]) == wanted:
                return row
        found = next((row for row in _packages(ctx) if (row["project_id"], row["work_package_id"]) == wanted), None)
        if found is None:
            raise AnswerComparisonError("COMPARISON_PACKAGE_UNAVAILABLE", 409)
        return found

    def _start(ctx: ComparisonContext, body: StartBody, key: str) -> dict[str, Any]:
        """여기서는 가볍게만 본다. 전송 정책과 승인 목록은 작업자가 시작하자마자 운영과 같은 길로 확인한다."""
        available, default = _models(ctx)
        wanted = body.model.model_dump() if body.model else {**default, "reasoning_level": None} if default else None
        match = next((row for row in available if wanted and (row["connection_id"], row["model_id"]) == (wanted["connection_id"], wanted["model_id"])), None)
        if wanted is None or match is None or wanted["reasoning_level"] is not None and wanted["reasoning_level"] not in match["reasoning_levels"]:
            raise AnswerComparisonError("COMPARISON_MODEL_UNAVAILABLE", 409)
        if not _ontology(ctx):
            raise AnswerComparisonError("COMPARISON_ONTOLOGY_UNAVAILABLE", 409)
        model = {**wanted, "mode": "chosen" if body.model else "default", "label": f"{match['display_name']} · {match['model_id']}"}
        return store.start(ctx, key=key, set_id=_matched(_SET, body.set_id), model=model, rounds=body.rounds, call_limit=body.call_limit)

    @app.get(f"{BASE}/options")
    async def comparison_options(request: Request) -> Response:
        ctx = _context(request)
        return await _run(request, ctx, lambda: _options(ctx))

    @app.get(f"{BASE}/sets")
    async def comparison_sets(request: Request) -> Response:
        ctx = _context(request)
        return await _run(request, ctx, lambda: {"sets": store.sets(ctx)})

    @app.post(f"{BASE}/sets", status_code=201)
    async def create_comparison_set(body: SetBody, request: Request, idempotency_key: str = Header(alias="Idempotency-Key")) -> Response:
        ctx, key = _context(request), _studio_idempotency_key(idempotency_key)
        return await _run(request, ctx, lambda: store.save_set(ctx, name=body.name, package=_package(ctx, body.package), cases=body.cases, key=key), "set_create", status=201)

    @app.get(BASE + "/sets/{set_id}")
    async def read_comparison_set(set_id: str, request: Request) -> Response:
        ctx, target = _context(request), _matched(_SET, set_id)
        return await _run(request, ctx, lambda: store.read_set(ctx, target))

    @app.put(BASE + "/sets/{set_id}")
    async def update_comparison_set(set_id: str, body: SetBody, request: Request, if_match: str = Header(alias="If-Match")) -> Response:
        ctx, target = _context(request), _matched(_SET, set_id)
        version = if_match.strip('"')
        if not version.isascii() or not version.isdigit() or len(version) > 9:
            raise HTTPException(status_code=400)
        return await _run(request, ctx, lambda: store.save_set(ctx, name=body.name, package=_package(ctx, body.package, target), cases=body.cases, set_id=target, version=int(version)),
                          "set_update", target)

    @app.delete(BASE + "/sets/{set_id}", status_code=204)
    async def delete_comparison_set(set_id: str, request: Request) -> Response:
        ctx, target = _context(request), _matched(_SET, set_id)
        return await _run(request, ctx, lambda: store.delete_set(ctx, target), "set_delete", target, 204)

    @app.get(f"{BASE}/runs")
    async def comparison_runs(request: Request) -> Response:
        ctx = _context(request)
        return await _run(request, ctx, lambda: {"runs": store.runs(ctx)})

    @app.post(f"{BASE}/runs", status_code=201)
    async def start_comparison(body: StartBody, request: Request, idempotency_key: str = Header(alias="Idempotency-Key")) -> Response:
        ctx, key = _context(request), _studio_idempotency_key(idempotency_key)
        return await _run(request, ctx, lambda: _start(ctx, body, key), "start", status=201)

    @app.get(BASE + "/runs/{run_id}")
    async def read_comparison(run_id: str, request: Request) -> Response:
        ctx, target = _context(request), _matched(_RUN, run_id)
        return await _run(request, ctx, lambda: store.read_run(ctx, target))

    @app.delete(BASE + "/runs/{run_id}", status_code=204)
    async def delete_comparison(run_id: str, request: Request) -> Response:
        ctx, target = _context(request), _matched(_RUN, run_id)
        return await _run(request, ctx, lambda: store.delete_run(ctx, target), "run_delete", target, 204)

    @app.post(BASE + "/runs/{run_id}/stop")
    async def stop_comparison(run_id: str, request: Request) -> Response:
        ctx, target = _context(request), _matched(_RUN, run_id)
        return await _run(request, ctx, lambda: store.stop(ctx, target), "stop", target)

    @app.post(BASE + "/runs/{run_id}/resume")
    async def resume_comparison(run_id: str, body: ResumeBody, request: Request) -> Response:
        ctx, target = _context(request), _matched(_RUN, run_id)
        return await _run(request, ctx, lambda: store.resume(ctx, target, call_limit=body.call_limit), "resume", target)

    @app.post(BASE + "/runs/{run_id}/retry")
    async def retry_comparison(run_id: str, body: ResumeBody, request: Request) -> Response:
        ctx, target = _context(request), _matched(_RUN, run_id)
        return await _run(request, ctx, lambda: store.resume(ctx, target, call_limit=body.call_limit, retry=True), "retry", target)

    @app.get(BASE + "/runs/{run_id}/cases/{case_id}/{number}")
    async def comparison_pair(run_id: str, case_id: str, number: int, request: Request) -> Response:
        ctx, target, case = _context(request), _matched(_RUN, run_id), _matched(_CASE, case_id)
        return await _run(request, ctx, lambda: store.pair(ctx, target, case, number))

    @app.post(BASE + "/runs/{run_id}/cases/{case_id}/{number}/marks")
    async def mark_comparison(run_id: str, case_id: str, number: int, body: MarkBody, request: Request) -> Response:
        ctx, target, case = _context(request), _matched(_RUN, run_id), _matched(_CASE, case_id)
        return await _run(request, ctx, lambda: store.mark(ctx, target, case, number, body.marks, body.note), "mark", target)

    @app.get(BASE + "/runs/{run_id}/compare")
    async def compare_comparisons(run_id: str, request: Request) -> Response:
        ctx, target = _context(request, "with"), _matched(_RUN, run_id)
        before = _matched(_RUN, request.query_params.get("with") or "")
        return await _run(request, ctx, lambda: store.changes(ctx, target, before))

    @app.get(BASE + "/runs/{run_id}/export")
    async def export_comparison(run_id: str, request: Request) -> Response:
        ctx, target = _context(request), _matched(_RUN, run_id)
        return await _run(request, ctx, lambda: store.export(ctx, target), "export", target)
