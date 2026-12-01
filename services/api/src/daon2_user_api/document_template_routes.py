"""문서 템플릿 경로(WO-N11 ③-0 작업 5).

- 조직 템플릿 올리기·기본으로·지우기와 작업공간 템플릿을 조직 기본으로 올리기는 시스템 관리자만
  (`settings.system_admin_user_ids`, 작성 템플릿 관리와 같은 판단). 아니면 403.
- 작업공간 경로의 목록·내려받기는 작업공간 보기 권한, 이름 바꾸기·지우기는 편집 권한. 작업공간 경로는 저장소에
  언제나 그 작업공간 id를 넘긴다(조직 템플릿은 작업공간 경로로 바꾸거나 지우지 못함, 저장소가 404).
- 모든 쓰기는 성공한 뒤 감사 기록을 남긴다. 템플릿 이름은 감사 기록에 넣지 않는다.
- 저장소 오류(AuthoringError·SourceRejected)는 여기서 안전한 코드로 바꾼다(다른 경로의 오류 처리기와 섞지 않음).
"""

from __future__ import annotations

import asyncio
import re
import secrets
from datetime import datetime, timezone
from typing import Any, Awaitable, Callable
from urllib.parse import quote

from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import JSONResponse, Response

from .audit import ActorType, AuditEventDraft, AuditOutcome
from .authorization import Action

_WORKSPACE_ID = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:-]{0,255}$")
_TEMPLATE_ID = re.compile(r"^dt-[0-9a-f]{32}$")
_FILENAME = re.compile(r"^[^/\\\x00-\x1f\x7f]{1,251}$")
_CONTROL = re.compile(r"[\x00-\x1f\x7f]")
TEMPLATE_MAX_BYTES = 25 * 1024 * 1024
NAME_MAX = 80
# 확장자 → (형식, 받는 Content-Type). 형식은 확장자로만 정한다.
_EXTENSIONS = {
    ".pptx": ("pptx", "application/vnd.openxmlformats-officedocument.presentationml.presentation"),
    ".potx": ("pptx", "application/vnd.openxmlformats-officedocument.presentationml.template"),
    ".docx": ("docx", "application/vnd.openxmlformats-officedocument.wordprocessingml.document"),
    ".dotx": ("docx", "application/vnd.openxmlformats-officedocument.wordprocessingml.template"),
}
# 내려받기 Content-Type. 저장한 템플릿은 모두 .pptx·.docx 이름으로 내려준다.
_DOWNLOAD_TYPES = {
    "pptx": "application/vnd.openxmlformats-officedocument.presentationml.presentation",
    "docx": "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
}
_SOURCE_CODES = frozenset({"CORRUPTED_SOURCE", "MIME_MISMATCH", "SOURCE_ENCRYPTED", "LIMIT_EXCEEDED", "MACRO_NOT_ALLOWED",
                           "EXTERNAL_LINK_NOT_ALLOWED", "UNSUPPORTED_FORMAT"})


class _TemplateRequestError(Exception):
    def __init__(self, status: int, code: str) -> None:
        super().__init__(code)
        self.status = status
        self.code = code


def _view(template: Any) -> dict[str, object]:
    created = template.created_at
    return {
        "template_id": template.id, "scope": template.scope, "format": template.format, "name": template.name,
        "origin": template.origin, "is_org_default": bool(template.is_org_default), "byte_size": int(template.byte_size),
        "created_at": created.isoformat() if hasattr(created, "isoformat") else str(created),
    }


def _download_filename(name: str, fmt: str) -> tuple[str, str]:
    """(ASCII 대체 이름, UTF-8 인코딩 이름). 경로·따옴표·제어 문자는 밑줄로 바꾼다."""
    clean = re.sub(r'[\\/"\x00-\x1f\x7f]', "_", name).strip() or "template"
    filename = f"{clean}.{fmt}"
    ascii_name = re.sub(r"[^A-Za-z0-9._ -]", "_", filename)
    return ascii_name, quote(filename, safe="")


class _UnavailableStore:
    """저장소(클라우드 DB)가 없을 때: 권한 확인을 지난 요청은 모두 503 TEMPLATE_UNAVAILABLE."""

    def __getattr__(self, _name: str) -> Callable[..., Any]:
        from .authoring.templates import AuthoringError

        def unavailable(*_args: Any, **_kwargs: Any) -> Any:
            raise AuthoringError("TEMPLATE_UNAVAILABLE", 503)
        return unavailable


def register_document_template_routes(app: FastAPI, dependencies: Any, store: Any) -> None:
    from .authoring.templates import AuthoringError
    from .runtime import _error_response, _principal, _require_query_keys, _source_filename
    from .source_ingest import SourceRejected

    if store is None:
        store = _UnavailableStore()

    def _admin(request: Request) -> Any:
        principal = _principal(request, dependencies)
        if principal.user_id not in dependencies.settings.system_admin_user_ids:
            raise HTTPException(status_code=403)
        return principal

    def _member(request: Request, workspace_id: str, action: Action) -> Any:
        if _WORKSPACE_ID.fullmatch(workspace_id) is None:
            raise HTTPException(status_code=400)
        principal = _principal(request, dependencies)
        dependencies.authorization_service.authorize_action(
            principal=principal, workspace_id=workspace_id, action=action, trace_id=request.state.trace_id,
            policy_version=dependencies.settings.policy_version)
        return principal

    def _template_id(value: str) -> str:
        if _TEMPLATE_ID.fullmatch(value) is None:
            raise _TemplateRequestError(404, "TEMPLATE_UNKNOWN")
        return value

    def _audit(principal: Any, request: Request, action: str, target: str, workspace_id: str | None, **meta: object) -> None:
        dependencies.audit_store.append(AuditEventDraft(
            event_id="dt-" + secrets.token_hex(16), occurred_at=datetime.now(timezone.utc), actor_id=principal.user_id,
            actor_type=ActorType.USER, tenant_id=principal.tenant_id, workspace_id=workspace_id, action=action,
            target_type="document_template", target_id=target, outcome=AuditOutcome.SUCCEEDED, trace_id=request.state.trace_id,
            policy_version=dependencies.settings.policy_version, metadata=dict(meta)))

    def _meta(request: Request) -> dict[str, object]:
        return {"trace_id": request.state.trace_id}

    async def _guard(request: Request, work: Callable[[], Awaitable[Response]]) -> Response:
        try:
            return await work()
        except _TemplateRequestError as error:
            return _error_response(error.status, error.code, request.state.trace_id)
        except SourceRejected as error:
            code = str(error)
            return _error_response(422, code if code in _SOURCE_CODES else "DOCUMENT_TEMPLATE_INVALID", request.state.trace_id)
        except AuthoringError as error:
            code = error.code.partition(":")[0]
            if code == "TEMPLATE_UNKNOWN":
                return _error_response(404, code, request.state.trace_id)
            if code == "DOCUMENT_TEMPLATE_INVALID":
                return _error_response(422, code, request.state.trace_id)
            return _error_response(503, "TEMPLATE_UNAVAILABLE", request.state.trace_id, retryable=True)

    async def _body(request: Request) -> bytes:
        chunks: list[bytes] = []
        size = 0
        async for chunk in request.stream():
            size += len(chunk)
            if size > TEMPLATE_MAX_BYTES:
                raise _TemplateRequestError(413, "REQUEST_TOO_LARGE")
            chunks.append(chunk)
        return b"".join(chunks)

    # ------------------------------------------------------------ 조직 템플릿(시스템 관리자)
    @app.get("/api/v1/admin/document-templates")
    async def list_org_templates(request: Request) -> Response:
        _require_query_keys(request, frozenset())
        principal = _admin(request)

        async def work() -> Response:
            items = await asyncio.to_thread(store.list_org, principal.tenant_id)
            return JSONResponse({"data": {"templates": [_view(item) for item in items]}, "meta": _meta(request)})
        return await _guard(request, work)

    @app.post("/api/v1/admin/document-templates", status_code=201)
    async def upload_org_template(request: Request) -> Response:
        _require_query_keys(request, frozenset())
        principal = _admin(request)

        async def work() -> Response:
            filename = _source_filename(request.headers.get("x-template-filename", "")).strip()
            if _FILENAME.fullmatch(filename) is None:
                raise _TemplateRequestError(422, "DOCUMENT_TEMPLATE_INVALID")
            stem, dot, extension = filename.rpartition(".")
            found = _EXTENSIONS.get((dot + extension).lower())
            if found is None or not stem.strip():
                raise _TemplateRequestError(422, "UNSUPPORTED_FORMAT")
            fmt, expected_type = found
            content_type = request.headers.get("content-type", "").split(";", 1)[0].strip().lower()
            if content_type != expected_type:
                raise _TemplateRequestError(422, "MIME_MISMATCH")
            content = await _body(request)
            if not content:
                raise _TemplateRequestError(422, "CORRUPTED_SOURCE")
            name = stem.strip()[:NAME_MAX].strip()
            created = await asyncio.to_thread(store.upload_org, principal.tenant_id, principal.user_id, fmt=fmt, name=name, content=content)
            _audit(principal, request, "document_template.upload", created.id, None, format=fmt)
            return JSONResponse({"data": _view(created), "meta": _meta(request)}, status_code=201)
        return await _guard(request, work)

    @app.post("/api/v1/admin/document-templates/{template_id}/default")
    async def set_org_default(template_id: str, request: Request) -> Response:
        _require_query_keys(request, frozenset())
        principal = _admin(request)

        async def work() -> Response:
            updated = await asyncio.to_thread(store.set_org_default, principal.tenant_id, principal.user_id, _template_id(template_id))
            _audit(principal, request, "document_template.set_default", updated.id, None, format=updated.format)
            return JSONResponse({"data": _view(updated), "meta": _meta(request)})
        return await _guard(request, work)

    @app.delete("/api/v1/admin/document-templates/{template_id}")
    async def delete_org_template(template_id: str, request: Request) -> Response:
        _require_query_keys(request, frozenset())
        principal = _admin(request)

        async def work() -> Response:
            target = _template_id(template_id)
            await asyncio.to_thread(store.delete, principal.tenant_id, principal.user_id, None, target)
            _audit(principal, request, "document_template.delete", target, None)
            return JSONResponse({"data": {"template_id": target, "deleted": True}, "meta": _meta(request)})
        return await _guard(request, work)

    # ------------------------------------------------------------ 작업공간(조직 + 작업공간 템플릿)
    @app.get("/api/v1/workspaces/{id}/document-templates")
    async def list_workspace_templates(id: str, request: Request) -> Response:
        _require_query_keys(request, frozenset())
        principal = _member(request, id, Action.VIEW)

        async def work() -> Response:
            items = await asyncio.to_thread(store.list_for_workspace, principal.tenant_id, id)
            return JSONResponse({"data": {"templates": [_view(item) for item in items]}, "meta": _meta(request)})
        return await _guard(request, work)

    @app.get("/api/v1/workspaces/{id}/document-templates/{template_id}/content")
    async def download_template(id: str, template_id: str, request: Request) -> Response:
        _require_query_keys(request, frozenset())
        principal = _member(request, id, Action.VIEW)

        async def work() -> Response:
            target = _template_id(template_id)
            template = await asyncio.to_thread(store.get, principal.tenant_id, id, target)
            if template is None:
                raise _TemplateRequestError(404, "TEMPLATE_UNKNOWN")
            content = await asyncio.to_thread(store.read_bytes, principal.tenant_id, id, target)
            ascii_name, quoted = _download_filename(template.name, template.format)
            return Response(content, media_type=_DOWNLOAD_TYPES[template.format], headers={
                "Content-Disposition": f"attachment; filename=\"{ascii_name}\"; filename*=UTF-8''{quoted}",
                "Cache-Control": "no-store", "X-Content-Type-Options": "nosniff", "X-Trace-Id": request.state.trace_id})
        return await _guard(request, work)

    @app.patch("/api/v1/workspaces/{id}/document-templates/{template_id}")
    async def rename_template(id: str, template_id: str, request: Request) -> Response:
        _require_query_keys(request, frozenset())
        principal = _member(request, id, Action.EDIT)

        async def work() -> Response:
            target = _template_id(template_id)
            try:
                body = await request.json()
            except ValueError:
                raise _TemplateRequestError(422, "DOCUMENT_TEMPLATE_INVALID") from None
            name = body.get("name") if isinstance(body, dict) and set(body) == {"name"} else None
            name = name.strip() if isinstance(name, str) else ""
            if not 1 <= len(name) <= NAME_MAX or _CONTROL.search(name):
                raise _TemplateRequestError(422, "DOCUMENT_TEMPLATE_INVALID")
            updated = await asyncio.to_thread(store.rename, principal.tenant_id, principal.user_id, id, target, name)
            _audit(principal, request, "document_template.rename", target, id)
            return JSONResponse({"data": _view(updated), "meta": _meta(request)})
        return await _guard(request, work)

    @app.delete("/api/v1/workspaces/{id}/document-templates/{template_id}")
    async def delete_workspace_template(id: str, template_id: str, request: Request) -> Response:
        _require_query_keys(request, frozenset())
        principal = _member(request, id, Action.EDIT)

        async def work() -> Response:
            target = _template_id(template_id)
            await asyncio.to_thread(store.delete, principal.tenant_id, principal.user_id, id, target)
            _audit(principal, request, "document_template.delete", target, id)
            return JSONResponse({"data": {"template_id": target, "deleted": True}, "meta": _meta(request)})
        return await _guard(request, work)

    @app.post("/api/v1/workspaces/{id}/document-templates/{template_id}/promote")
    async def promote_template(id: str, template_id: str, request: Request) -> Response:
        _require_query_keys(request, frozenset())
        principal = _admin(request)
        _member(request, id, Action.VIEW)

        async def work() -> Response:
            target = _template_id(template_id)
            created = await asyncio.to_thread(store.promote, principal.tenant_id, principal.user_id, id, target)
            _audit(principal, request, "document_template.promote", target, id, promoted_template_id=created.id, format=created.format)
            return JSONResponse({"data": _view(created), "meta": _meta(request)})
        return await _guard(request, work)
