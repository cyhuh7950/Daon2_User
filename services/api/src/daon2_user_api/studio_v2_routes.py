"""Studio v2 HTTP 라우트(플래그 DAON_STUDIO_V2_ENABLED 뒤). WO-F1 T1-09.

runtime.py의 보조 함수는 등록 시점에 지연 import한다(순환 import 방지).
"""

from __future__ import annotations

import asyncio
import os
import re
import secrets
from datetime import datetime, timezone
from typing import Any, Mapping

from fastapi import FastAPI, Header, HTTPException, Request, Response
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict, Field, model_validator

from .audit import ActorType, AuditEventDraft, AuditOutcome
from .authorization import Action
from .studio_v2_types import available_types
from .studio_workspace import StudioContext, StudioError

STUDIO_V2_PUBLIC_CODES = frozenset({
    "AUTHORING_STATE_INVALID", "AUTHORING_INPUT_INVALID", "AUTHORING_TEMPLATE_UNKNOWN", "AUTHORING_KNOWLEDGE_UNAVAILABLE", "AUTHORING_PLAN_REQUIRED",
    "AUTHORING_REFERENCE_UNAVAILABLE", "AUTHORING_SOURCE_ROLE_CONFLICT", "AUTHORING_TERMS_REVIEW_REQUIRED", "AUTHORING_FORMAT_REQUIRED",
    "STUDIO_NO_READY_SOURCE", "STUDIO_TYPE_UNAVAILABLE", "STUDIO_IMAGE_MODEL_REQUIRED", "STUDIO_VERSION_CONFLICT", "STUDIO_VALIDATION_FAILED",
    "STUDIO_GENERATION_FAILED", "STUDIO_CANCELLED", "STUDIO_EXTERNAL_PROVIDER_UNSUPPORTED", "STUDIO_REVISION_TOO_LARGE",
    "STUDIO_SOURCE_TOO_LARGE", "NOTEBOOK_SCOPE_REQUIRED", "NOTEBOOK_SCOPE_MISMATCH",
    "CHAT_EDIT_UNSUPPORTED", "CHAT_EDIT_BUSY", "CHAT_EDIT_STALE", "CHAT_EDIT_INVALID", "CHAT_EDIT_TOO_LARGE", "CHAT_EDIT_STATE_INVALID",
    # 메모를 소스로(WO-N1 NB1-F2)
    "STUDIO_OUTPUT_NOT_FOUND", "OUTPUT_NOT_MEMO", "MEMO_SOURCE_EXISTS", "MEMO_EMPTY", "MEMO_TOO_LARGE",
    "MEMO_SOURCE_NOT_LINKED", "MEMO_SOURCE_UNCHANGED", "SOURCE_PROCESSING_ACTIVE",
    # 슬라이드·동영상 생성 전 구성 확인(WO-N1 NB3-F1)
    "OUTLINE_INVALID", "OUTLINE_REVIEW_PENDING",
    # 데이터 집계(WO-N9): 원본·표 읽기·집계 실패
    "STUDIO_SOURCE_UNAVAILABLE", "TABLE_TOO_LARGE", "TABLE_TIMEOUT", "TABLE_SHEET_NOT_FOUND", "TABLE_HEADER_INVALID",
    "TABLE_FORMAT_UNSUPPORTED", "TABLE_ENCODING_UNSUPPORTED", "AGGREGATION_UNSUPPORTED", "AGGREGATION_TOO_LARGE",
    "AGGREGATION_TOO_MANY_GROUPS", "AGGREGATION_FILTER_VALUE_NOT_FOUND",
    # 문서 템플릿 저장소를 읽지 못함(WO-N11 ③-0): 확인 단계 확정 503
    "TEMPLATE_UNAVAILABLE",
})
_ID = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:-]{0,255}$")
_TURN_ID = re.compile(r"^svt-[0-9a-f]{32}$")
_EXPORT_FORMATS = frozenset({"docx", "pdf", "md", "txt", "xlsx", "csv", "json", "svg", "png", "pptx", "html", "mp3", "wav", "mp4", "vtt"})


class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid")


class CreateBody(_Strict):
    type_id: str = Field(min_length=1, max_length=64)
    format_id: str | None = Field(default=None, max_length=64)
    settings: dict[str, Any] | None = None
    source_version_ids: list[str] | None = Field(default=None, max_length=64)


class RenameBody(_Strict):
    title: str = Field(min_length=1, max_length=160)


class RevisionBody(_Strict):
    content: dict[str, Any]
    change_reason: str | None = Field(default=None, max_length=200)


class EditTurnBody(_Strict):
    instruction: str = Field(min_length=1, max_length=2000)


class RegenerateBody(_Strict):
    settings: dict[str, Any] | None = None
    format_id: str | None = Field(default=None, max_length=64)


class LearningBody(_Strict):
    revision_no: int = Field(ge=1)
    kind: str
    payload: dict[str, Any]


class CustomizationBody(_Strict):
    instruction: str = Field(max_length=4000)


class EmptyBody(_Strict):
    pass


class MemoBody(_Strict):
    title: str | None = Field(default=None, max_length=160)
    markdown: str | None = Field(default=None, max_length=200_000)
    from_run_result_id: str | None = Field(default=None, max_length=256)
    from_output_id: str | None = Field(default=None, max_length=256)


def _parse_range(header: str | None, size: int) -> tuple[int, int] | None:
    """단일 `bytes=a-b` 범위만 지원한다. 잘못된 형식은 None(전체 응답), 범위 밖은 ValueError."""
    if not header:
        return None
    match = re.fullmatch(r"bytes=(\d*)-(\d*)", header.strip())
    if not match or (match.group(1) == "" and match.group(2) == ""):
        return None
    if match.group(1) == "":
        length = int(match.group(2))
        if length == 0:
            raise ValueError
        return max(0, size - length), size - 1
    start = int(match.group(1))
    end = int(match.group(2)) if match.group(2) else size - 1
    if start >= size or end < start:
        raise ValueError
    return start, min(end, size - 1)


def register_studio_v2_routes(app: FastAPI, dependencies: Any, service: Any, license_check: Any = None, authoring: Any = None, tts_resolver: Any = None,
                              memo_sources: Any = None, image_service: Any = None, image_settings: Any = None) -> None:
    from .tts_engines import configured_from_env
    file_tts = configured_from_env()
    """`service`는 PostgresStudioV2Repository + export(context, output_id, format, revision)를 가진 객체."""
    from .runtime import _error_response, _principal, _require_query_keys, _studio_idempotency_key  # noqa: F401

    base = "/api/v1/workspaces/{id}/notebooks/{notebook_id}/studio"

    def _ctx(request: Request, id: str, notebook_id: str, action: Action) -> StudioContext:
        for value in (id, notebook_id):
            if _ID.fullmatch(value) is None:
                raise HTTPException(status_code=400)
        principal = _principal(request, dependencies)
        dependencies.authorization_service.authorize_action(
            principal=principal, workspace_id=id, action=action, trace_id=request.state.trace_id,
            policy_version=dependencies.settings.policy_version)
        return StudioContext(principal.tenant_id, id, principal.user_id, request.state.trace_id,
                             dependencies.settings.policy_version, notebook_id)

    def _meta(request: Request, id: str) -> dict[str, object]:
        return {"trace_id": request.state.trace_id, "workspace_id": id}

    def _output_id(value: str) -> str:
        if _ID.fullmatch(value) is None:
            raise HTTPException(status_code=400)
        return value

    def _turn_id(value: str) -> str:
        if _TURN_ID.fullmatch(value) is None:
            raise HTTPException(status_code=400)
        return value

    def _revision(request: Request) -> int | None:
        raw = request.query_params.get("revision")
        if raw is None:
            return None
        if not raw.isdigit() or not 1 <= int(raw) <= 100_000:
            raise HTTPException(status_code=400)
        return int(raw)

    def _audit(ctx: StudioContext, action: str, target: str, outcome: AuditOutcome = AuditOutcome.SUCCEEDED,
               metadata: Mapping[str, object] | None = None) -> None:
        # 본문·제목·지시문은 기록하지 않는다.
        dependencies.audit_store.append(AuditEventDraft(
            event_id="sv2-" + secrets.token_hex(16), occurred_at=datetime.now(timezone.utc), actor_id=ctx.actor_id,
            actor_type=ActorType.USER, tenant_id=ctx.tenant_id, workspace_id=ctx.workspace_id, action=action,
            target_type="studio_v2_output", target_id=target, outcome=outcome, trace_id=ctx.trace_id,
            policy_version=ctx.policy_version, metadata=dict(metadata or {"notebook_id": ctx.notebook_id})))

    async def run(fn, *args, **kwargs):  # type: ignore[no-untyped-def]
        return await asyncio.to_thread(fn, *args, **kwargs)

    def _prefs(ctx: StudioContext):  # type: ignore[no-untyped-def]
        """사용자 그림 설정(작업 8). 저장소가 없거나 읽지 못하면 None(= 기본형·기본값)."""
        from .studio_image_settings import StudioImageSettingsError, effective
        if image_settings is None:
            return None
        try:
            return effective(image_settings, tenant_id=ctx.tenant_id, actor_id=ctx.actor_id)
        except StudioImageSettingsError:
            return None  # 설정을 못 읽어도 창은 기본값으로 연다

    def _image_ability(ctx: StudioContext, prefs) -> tuple[bool, bool]:  # type: ignore[no-untyped-def]
        """고른 그림 모델이 있으면 그 모델로, 없으면 Workspace 기본 모델로 본다(고른 모델이 안 되면 기본 모델로 대신하지 않는다)."""
        if image_service is None:
            return False, False
        if prefs is not None and prefs.image_connection_id is not None and prefs.image_model_id is not None:
            return image_service.available(ctx, connection_id=prefs.image_connection_id, model_id=prefs.image_model_id)
        return image_service.available(ctx)

    def _illustration(ctx: StudioContext) -> dict[str, object]:
        """삽화 가능 여부. inspect_available은 모델이 검사까지 되고 사용자 설정의 그림 검사도 켜진 경우다(창이 그대로 견적에 쓴다).
        expression은 사용자 설정의 표현(basic|editable). 만들기 창은 이 값으로 그림 칸을 보일지 정한다."""
        from .studio_image_settings import DEFAULT_EXPRESSION, DEFAULT_ORG_MAX, DEFAULT_USER_MAX
        prefs = _prefs(ctx)
        draw_ok, inspect_ok = _image_ability(ctx, prefs)
        max_images, inspect_on, expression = min(DEFAULT_USER_MAX, DEFAULT_ORG_MAX), True, DEFAULT_EXPRESSION
        if prefs is not None:
            max_images, inspect_on, expression = prefs.max_images, prefs.inspect, prefs.expression
        return {"available": draw_ok, "inspect_available": draw_ok and inspect_ok and inspect_on, "max_images": max_images,
                "expression": expression}

    def _illustration_fill(ctx: StudioContext) -> dict[str, object]:
        """접수 때 작업 설정에 넣을 사용자 그림 설정. expression과, editable이면 고른 그림 모델(고르지 않았으면 둘 다 None).
        생성 작업은 사용자 설정을 다시 읽지 않고 이 값만 쓴다. 다만 구성 확인 확정·다시 생성은 regenerate 접수라
        그 시점의 사용자 설정을 다시 읽어 새로 채운다."""
        from .studio_image_settings import DEFAULT_EXPRESSION
        prefs = _prefs(ctx)
        expression = prefs.expression if prefs is not None else DEFAULT_EXPRESSION
        if expression != "editable":
            return {"expression": expression}
        return {"expression": expression, "image_connection_id": prefs.image_connection_id, "image_model_id": prefs.image_model_id}

    def _drop_server_keys(settings: Mapping[str, object] | None) -> dict[str, object] | None:
        """클라이언트가 보낸 서버 전용 그림 모델 키는 조용히 버린다. 출처 창의 「이 설정으로 다시 생성」처럼 저장된 설정을
        그대로 다시 보내는 경로와 옛 화면이 실패하지 않게 하고, 값은 늘 서버가 사용자 설정으로 다시 채운다."""
        from .studio_v2_types import SERVER_IMAGE_MODEL_KEYS
        if settings is None:
            return None
        return {key: value for key, value in settings.items() if key not in SERVER_IMAGE_MODEL_KEYS}

    def _create_settings(ctx: StudioContext, type_id: str, settings: Mapping[str, object] | None) -> dict[str, object] | None:
        """접수 설정에 사용자 설정의 expression·그림 모델을 채운다(창이 보낸 expression은 거절하지 않고 덮는다). 그림 모델이 없어도
        접수하고 생성에서 실패 정책으로 처리한다. 삽화 설정이 없는 유형과 슬라이드에서 만드는 동영상(그림을 다시 그리지 않음)은 그대로 둔다."""
        from .studio_v2_types import supports_illustration
        settings = _drop_server_keys(settings)
        if not supports_illustration(type_id):
            return settings
        if type_id == "video_overview" and isinstance(settings, Mapping) and settings.get("from_slides_output_id"):
            return dict(settings)
        return {**dict(settings or {}), **_illustration_fill(ctx)}

    def _regenerate_settings(ctx: StudioContext, settings: Mapping[str, object] | None) -> dict[str, object]:
        # 「설정 변경 후 다시 생성」(구성 확정 포함)은 그 시점의 사용자 설정을 쓴다. 유형을 여기서 모르므로 항상 채우고,
        # 삽화 설정이 없는 유형·기본형의 남은 모델 키·슬라이드에서 만든 동영상은 서비스가 지운다.
        return {**(_drop_server_keys(settings) or {}), **_illustration_fill(ctx)}

    @app.get(base + "/types")
    async def studio_v2_types(id: str, notebook_id: str, request: Request) -> JSONResponse:
        _require_query_keys(request, frozenset())
        ctx = _ctx(request, id, notebook_id, Action.VIEW)
        tts = await run(tts_resolver.for_tenant, ctx.tenant_id) if tts_resolver is not None else file_tts
        # 사용자별 동시 생성 한도(워커와 같은 환경 변수). 화면이 "대기 중"과 "생성 중"을 구분하는 데 쓴다.
        limits = {"user_concurrency": max(1, int(os.environ.get("DAON_STUDIO_V2_USER_CONCURRENCY", "2")))}
        illustration = await run(_illustration, ctx)
        return JSONResponse({"data": {"types": available_types(authoring_enabled=authoring is not None, tts_enabled=tts is not None,
                                                                                 tts_settings=tts.settings_overlay() if tts else None), "limits": limits,
                                      "illustration": illustration}, "meta": _meta(request, id)})

    @app.get(base + "/table-profile")
    async def studio_v2_table_profile(id: str, notebook_id: str, request: Request) -> JSONResponse:
        """데이터 집계(WO-N9) 표 정보: 시트·열 이름과 종류·행 수. 셀 값은 돌려주지 않는다."""
        _require_query_keys(request, frozenset({"source_version_id", "sheet", "header_row"}))
        ctx = _ctx(request, id, notebook_id, Action.VIEW)
        version = request.query_params.get("source_version_id") or ""
        sheet = request.query_params.get("sheet") or None
        header_raw = request.query_params.get("header_row", "1")
        if (_ID.fullmatch(version) is None or (sheet is not None and len(sheet) > 120)
                or not header_raw.isdigit() or not 1 <= int(header_raw) <= 50):
            raise HTTPException(status_code=400)
        data = await run(service.table_profile, ctx, version, sheet, int(header_raw))
        response = JSONResponse({"data": data, "meta": _meta(request, id)})
        response.headers["Cache-Control"] = "no-store"
        return response

    @app.post(base + "/outputs", status_code=202)
    async def studio_v2_create(id: str, notebook_id: str, body: CreateBody, request: Request,
                               idempotency_key: str = Header(alias="Idempotency-Key")) -> JSONResponse:
        _require_query_keys(request, frozenset())
        _studio_idempotency_key(idempotency_key)
        ctx = _ctx(request, id, notebook_id, Action.EDIT)
        if license_check is not None:
            await run(license_check, _principal(request, dependencies), id, request)
        request_body = body.model_dump(exclude_none=True)
        settings = await run(_create_settings, ctx, body.type_id, body.settings)
        if settings is not None:
            request_body["settings"] = settings
        result = await run(service.enqueue, ctx, request_body, idempotency_key)
        if not result["replayed"]:
            _audit(ctx, "studio_v2.output.create", str(result["output_id"]),
                   metadata={"notebook_id": notebook_id, "type_id": body.type_id})
        return JSONResponse({"data": {k: result[k] for k in ("output_id", "job_id", "status")},
                             "meta": {**_meta(request, id), "replayed": result["replayed"]}},
                            status_code=200 if result["replayed"] else 202)

    @app.get(base + "/outputs")
    async def studio_v2_list(id: str, notebook_id: str, request: Request) -> JSONResponse:
        _require_query_keys(request, frozenset({"cursor", "limit"}))
        ctx = _ctx(request, id, notebook_id, Action.VIEW)
        limit_raw = request.query_params.get("limit", "25")
        if not limit_raw.isdigit():
            raise HTTPException(status_code=400)
        page = await run(service.list_outputs, ctx, cursor=request.query_params.get("cursor"), limit=int(limit_raw))
        if hasattr(service, "apply_knowledge_stale"):
            service.apply_knowledge_stale(ctx, page["items"])
        response = JSONResponse({"data": page, "meta": _meta(request, id)})
        response.headers["Cache-Control"] = "no-store"
        return response

    @app.get(base + "/outputs/{output_id}")
    async def studio_v2_get(id: str, notebook_id: str, output_id: str, request: Request) -> JSONResponse:
        _require_query_keys(request, frozenset({"revision"}))
        ctx = _ctx(request, id, notebook_id, Action.VIEW)
        data = await run(service.get_output, ctx, _output_id(output_id), _revision(request))
        if not data.get("stale") and hasattr(service, "knowledge_changed"):
            data["stale"] = await run(service.knowledge_changed, ctx, _output_id(output_id), _revision(request))
        if data.get("type_id") == "memo":
            # 메모를 소스로 쓴 연결(NB1-F2). 연결이 없거나 소스를 노트북에서 뗐으면 null.
            data["source_link"] = None
            if memo_sources is not None:
                from .cloud_storage import CloudDatabaseError
                try:
                    data["source_link"] = await run(memo_sources.source_link, ctx, data["output_id"], data.get("current_revision"))
                except CloudDatabaseError:
                    pass  # 연결을 못 읽어도(예: 0084 적용 전 DB) 메모 조회는 막지 않는다.
        response = JSONResponse({"data": data, "meta": _meta(request, id)})
        response.headers["ETag"] = f'"studio-v2:{data["output_id"]}:{data["updated_at"]}"'
        response.headers["Cache-Control"] = "no-store"
        return response

    @app.patch(base + "/outputs/{output_id}")
    async def studio_v2_rename(id: str, notebook_id: str, output_id: str, body: RenameBody, request: Request,
                               if_match: str | None = Header(default=None, alias="If-Match")) -> JSONResponse:
        _require_query_keys(request, frozenset())
        ctx = _ctx(request, id, notebook_id, Action.EDIT)
        expected = None
        if if_match:
            match = re.fullmatch(r'"studio-v2:[^:]+:(.+)"', if_match)
            if match is None:
                raise HTTPException(status_code=400)
            expected = match.group(1)
        data = await run(service.rename, ctx, _output_id(output_id), body.title, expected)
        _audit(ctx, "studio_v2.output.rename", data["output_id"])
        response = JSONResponse({"data": data, "meta": _meta(request, id)})
        response.headers["ETag"] = f'"studio-v2:{data["output_id"]}:{data["updated_at"]}"'
        return response

    @app.delete(base + "/outputs/{output_id}", status_code=204)
    async def studio_v2_delete(id: str, notebook_id: str, output_id: str, request: Request) -> Response:
        _require_query_keys(request, frozenset())
        ctx = _ctx(request, id, notebook_id, Action.EDIT)
        await run(service.soft_delete, ctx, _output_id(output_id))
        _audit(ctx, "studio_v2.output.delete", output_id)
        return Response(status_code=204)

    @app.post(base + "/outputs/{output_id}/revisions", status_code=201)
    async def studio_v2_revision(id: str, notebook_id: str, output_id: str, body: RevisionBody, request: Request,
                                 idempotency_key: str = Header(alias="Idempotency-Key")) -> JSONResponse:
        _require_query_keys(request, frozenset())
        _studio_idempotency_key(idempotency_key)
        ctx = _ctx(request, id, notebook_id, Action.EDIT)
        number = await run(service.save_user_edit, ctx, _output_id(output_id), body.content, body.change_reason)
        return JSONResponse({"data": {"output_id": output_id, "revision_no": number}, "meta": _meta(request, id)}, status_code=201)

    @app.post(base + "/outputs/{output_id}/regenerate", status_code=202)
    async def studio_v2_regenerate(id: str, notebook_id: str, output_id: str, body: RegenerateBody, request: Request,
                                   idempotency_key: str = Header(alias="Idempotency-Key")) -> JSONResponse:
        _require_query_keys(request, frozenset())
        _studio_idempotency_key(idempotency_key)
        ctx = _ctx(request, id, notebook_id, Action.EDIT)
        settings = await run(_regenerate_settings, ctx, body.settings)
        result = await run(service.regenerate, ctx, _output_id(output_id), settings, idempotency_key, format_id=body.format_id)
        return JSONResponse({"data": {k: result[k] for k in ("output_id", "job_id", "status")},
                             "meta": {**_meta(request, id), "replayed": result["replayed"]}}, status_code=202)

    @app.post(base + "/outputs/{output_id}/edit-turns", status_code=202)
    async def studio_v2_edit_turn(id: str, notebook_id: str, output_id: str, body: EditTurnBody, request: Request,
                                  idempotency_key: str = Header(alias="Idempotency-Key")) -> JSONResponse:
        _require_query_keys(request, frozenset())
        _studio_idempotency_key(idempotency_key)
        ctx = _ctx(request, id, notebook_id, Action.EDIT)
        result = await run(service.enqueue_edit_turn, ctx, _output_id(output_id), body.instruction, idempotency_key)
        return JSONResponse({"data": {k: result[k] for k in ("turn_id", "job_id", "state")},
                             "meta": {**_meta(request, id), "replayed": result["replayed"]}}, status_code=202)

    @app.get(base + "/outputs/{output_id}/edit-turns")
    async def studio_v2_edit_turns(id: str, notebook_id: str, output_id: str, request: Request) -> JSONResponse:
        _require_query_keys(request, frozenset())
        ctx = _ctx(request, id, notebook_id, Action.EDIT)
        turns = await run(service.list_edit_turns, ctx, _output_id(output_id))
        return JSONResponse({"data": {"turns": turns}, "meta": _meta(request, id)})

    @app.post(base + "/outputs/{output_id}/edit-turns/{turn_id}/apply", status_code=201)
    async def studio_v2_edit_turn_apply(id: str, notebook_id: str, output_id: str, turn_id: str, request: Request) -> JSONResponse:
        _require_query_keys(request, frozenset())
        ctx = _ctx(request, id, notebook_id, Action.EDIT)
        number = await run(service.apply_edit_turn, ctx, _output_id(output_id), _turn_id(turn_id))
        return JSONResponse({"data": {"output_id": output_id, "turn_id": turn_id, "revision_no": number}, "meta": _meta(request, id)}, status_code=201)

    @app.post(base + "/outputs/{output_id}/edit-turns/{turn_id}/discard", status_code=204)
    async def studio_v2_edit_turn_discard(id: str, notebook_id: str, output_id: str, turn_id: str, request: Request) -> Response:
        _require_query_keys(request, frozenset())
        ctx = _ctx(request, id, notebook_id, Action.EDIT)
        await run(service.discard_edit_turn, ctx, _output_id(output_id), _turn_id(turn_id))
        return Response(status_code=204)

    @app.post(base + "/outputs/{output_id}/cancel", status_code=202)
    async def studio_v2_cancel(id: str, notebook_id: str, output_id: str, request: Request) -> JSONResponse:
        _require_query_keys(request, frozenset())
        ctx = _ctx(request, id, notebook_id, Action.EDIT)
        result = await run(service.request_cancel, ctx, _output_id(output_id))
        return JSONResponse({"data": result, "meta": _meta(request, id)}, status_code=202)

    @app.get(base + "/outputs/{output_id}/provenance")
    async def studio_v2_provenance(id: str, notebook_id: str, output_id: str, request: Request) -> JSONResponse:
        _require_query_keys(request, frozenset({"revision"}))
        ctx = _ctx(request, id, notebook_id, Action.VIEW)
        data = await run(service.provenance, ctx, _output_id(output_id), _revision(request))
        return JSONResponse({"data": data, "meta": _meta(request, id)})

    @app.get(base + "/outputs/{output_id}/exports/{format_name}")
    async def studio_v2_export(id: str, notebook_id: str, output_id: str, format_name: str, request: Request) -> Response:
        _require_query_keys(request, frozenset({"revision", "include_sources"}))
        include_sources = request.query_params.get("include_sources") != "0"
        if format_name not in _EXPORT_FORMATS:
            raise HTTPException(status_code=400)
        ctx = _ctx(request, id, notebook_id, Action.VIEW)  # 기본은 승인·step-up 없음(D2). 조직이 내보내기 추가 인증을 켠 경우에만 요구한다(ST-T27).
        from .export_policy_routes import EXPORT_STEP_UP_GROUP
        if dependencies.identity_service.requires_step_up(ctx.tenant_id, EXPORT_STEP_UP_GROUP):
            from .runtime import _credential
            access_token, _client = _credential(request)
            dependencies.identity_service.consume_step_up(
                step_up_authorization=request.headers.get("x-daon-step-up-authorization"), access_token=access_token,
                action_group=EXPORT_STEP_UP_GROUP, target_id=output_id, policy_version=dependencies.settings.policy_version, trace_id=request.state.trace_id)
        exported = await run(service.export, ctx, _output_id(output_id), format_name, _revision(request), include_sources)
        _audit(ctx, "studio_v2.output.export", output_id, metadata={"notebook_id": notebook_id, "format": format_name, "include_sources": include_sources})
        return Response(exported.content, media_type=exported.media_type, headers={
            "Content-Disposition": f'attachment; filename="{exported.ascii_filename}"; filename*=UTF-8\'\'{exported.quoted_filename}',
            "X-Content-Type-Options": "nosniff", "Cache-Control": "no-store", "ETag": f'"sha256:{exported.sha256}"'})

    async def _serve_media(id: str, notebook_id: str, output_id: str, request: Request, getter: Any, media_type: str) -> Response:
        _require_query_keys(request, frozenset())
        ctx = _ctx(request, id, notebook_id, Action.VIEW)
        asset = await run(getter, ctx, _output_id(output_id))
        body: bytes = asset["content"]  # type: ignore[assignment]
        headers = {"Accept-Ranges": "bytes", "Cache-Control": "private, no-store", "X-Content-Type-Options": "nosniff",
                   "ETag": f'"sha256:{asset["sha256"]}"', "X-Media-Duration-Ms": str(asset.get("duration_ms") or 0)}
        try:
            span = _parse_range(request.headers.get("range"), len(body))
        except ValueError:
            return Response(status_code=416, headers={**headers, "Content-Range": f"bytes */{len(body)}"})
        if span is None:
            return Response(body, media_type=media_type, headers=headers)
        start, end = span
        return Response(body[start:end + 1], status_code=206, media_type=media_type,
                        headers={**headers, "Content-Range": f"bytes {start}-{end}/{len(body)}"})

    @app.get(base + "/outputs/{output_id}/audio")
    async def studio_v2_audio(id: str, notebook_id: str, output_id: str, request: Request) -> Response:
        return await _serve_media(id, notebook_id, output_id, request, service.get_audio, "audio/mpeg")

    @app.get(base + "/outputs/{output_id}/slides-preview")
    async def studio_v2_slides_preview(id: str, notebook_id: str, output_id: str, request: Request) -> Response:
        return await _serve_media(id, notebook_id, output_id, request, service.get_slides_preview, "image/png")

    @app.get(base + "/outputs/{output_id}/image")
    async def studio_v2_image(id: str, notebook_id: str, output_id: str, request: Request) -> Response:
        return await _serve_media(id, notebook_id, output_id, request, service.get_infographic_image, "image/png")

    @app.get(base + "/outputs/{output_id}/captions")
    async def studio_v2_captions(id: str, notebook_id: str, output_id: str, request: Request) -> Response:
        return await _serve_media(id, notebook_id, output_id, request, service.get_video_captions, "text/vtt")

    @app.get(base + "/outputs/{output_id}/video")
    async def studio_v2_video(id: str, notebook_id: str, output_id: str, request: Request) -> Response:
        return await _serve_media(id, notebook_id, output_id, request, service.get_video, "video/mp4")

    @app.get(base + "/outputs/{output_id}/sharing")
    async def studio_v2_sharing(id: str, notebook_id: str, output_id: str, request: Request) -> JSONResponse:
        _require_query_keys(request, frozenset())
        ctx = _ctx(request, id, notebook_id, Action.VIEW)
        await run(service.get_output, ctx, _output_id(output_id), None)
        # 접근 대상은 노트북 권한을 따른다(별도 공개 링크 없음).
        return JSONResponse({"data": {"scope": "notebook", "public_link": False, "notebook_id": notebook_id},
                             "meta": _meta(request, id)})

    @app.post(base + "/outputs/{output_id}/learning-attempts", status_code=201)
    async def studio_v2_attempt_create(id: str, notebook_id: str, output_id: str, body: LearningBody, request: Request,
                                       idempotency_key: str = Header(alias="Idempotency-Key")) -> JSONResponse:
        _require_query_keys(request, frozenset())
        _studio_idempotency_key(idempotency_key)
        ctx = _ctx(request, id, notebook_id, Action.VIEW)
        data = await run(service.record_learning_attempt, ctx, _output_id(output_id), body.revision_no, body.kind,
                         body.payload, idempotency_key)
        return JSONResponse({"data": data, "meta": _meta(request, id)}, status_code=201)

    @app.get(base + "/outputs/{output_id}/learning-attempts")
    async def studio_v2_attempt_list(id: str, notebook_id: str, output_id: str, request: Request) -> JSONResponse:
        _require_query_keys(request, frozenset())
        ctx = _ctx(request, id, notebook_id, Action.VIEW)
        items = await run(service.list_learning_attempts, ctx, _output_id(output_id))
        return JSONResponse({"data": {"items": items}, "meta": _meta(request, id)})

    @app.get(base + "/customization")
    async def studio_v2_customization_get(id: str, notebook_id: str, request: Request) -> JSONResponse:
        _require_query_keys(request, frozenset())
        ctx = _ctx(request, id, notebook_id, Action.VIEW)
        data = await run(service.get_customization, ctx)
        response = JSONResponse({"data": data, "meta": _meta(request, id)})
        response.headers["ETag"] = f'"studio-v2-customization:{notebook_id}:{data["version"]}"'
        return response

    @app.put(base + "/customization")
    async def studio_v2_customization_put(id: str, notebook_id: str, body: CustomizationBody, request: Request,
                                          if_match: str | None = Header(default=None, alias="If-Match")) -> JSONResponse:
        _require_query_keys(request, frozenset())
        ctx = _ctx(request, id, notebook_id, Action.EDIT)
        expected = 0
        if if_match:
            match = re.fullmatch(r'"studio-v2-customization:[^:]+:(\d+)"', if_match)
            if match is None:
                raise HTTPException(status_code=400)
            expected = int(match.group(1))
        data = await run(service.save_customization, ctx, body.instruction, expected)
        response = JSONResponse({"data": data, "meta": _meta(request, id)})
        response.headers["ETag"] = f'"studio-v2-customization:{notebook_id}:{data["version"]}"'
        return response

    @app.post(base + "/memos", status_code=201)
    async def studio_v2_memo(id: str, notebook_id: str, body: MemoBody, request: Request,
                             idempotency_key: str = Header(alias="Idempotency-Key")) -> JSONResponse:
        _require_query_keys(request, frozenset())
        _studio_idempotency_key(idempotency_key)
        ctx = _ctx(request, id, notebook_id, Action.EDIT)
        if body.from_output_id is not None and (body.from_run_result_id is not None or body.markdown is not None):
            raise StudioError("STUDIO_INPUT_INVALID", 400)
        if body.from_output_id is not None:
            data = await run(service.create_memo_from_output, ctx, _output_id(body.from_output_id), body.title, idempotency_key)
        elif body.from_run_result_id is not None:
            data = await run(service.create_memo_from_run_result, ctx, body.from_run_result_id, body.title, idempotency_key)
        else:
            data = await run(service.create_memo, ctx, body.title, body.markdown or "", idempotency_key)
        return JSONResponse({"data": data, "meta": _meta(request, id)}, status_code=201)

    def _memo_sources() -> Any:
        if memo_sources is None:
            raise StudioError("STUDIO_SERVICE_UNAVAILABLE", 503)
        return memo_sources

    @app.post(base + "/outputs/{output_id}/source", status_code=201)
    async def studio_v2_memo_source_create(id: str, notebook_id: str, output_id: str, body: EmptyBody, request: Request) -> JSONResponse:
        """메모를 소스로 사용(N1-3). 메모 본문을 텍스트 소스로 등록하고 문서 처리 작업에 넣는다."""
        _require_query_keys(request, frozenset())
        ctx = _ctx(request, id, notebook_id, Action.EDIT)
        data = await run(_memo_sources().create, ctx, _output_id(output_id))
        _audit(ctx, "studio.memo.source_created", output_id, metadata={
            "notebook_id": notebook_id, "source_id": data["source_id"], "source_version_id": data["source_version_id"],
            "revision_no": data["revision_no"]})
        return JSONResponse({"data": {k: data[k] for k in ("source_id", "source_version_id", "state")}, "meta": _meta(request, id)},
                            status_code=201)

    @app.post(base + "/outputs/{output_id}/source/reflect", status_code=200)
    async def studio_v2_memo_source_reflect(id: str, notebook_id: str, output_id: str, body: EmptyBody, request: Request) -> JSONResponse:
        """메모의 현재 리비전을 같은 소스의 새 버전으로 반영한다(D-10: 버튼으로만)."""
        _require_query_keys(request, frozenset())
        ctx = _ctx(request, id, notebook_id, Action.EDIT)
        data = await run(_memo_sources().reflect, ctx, _output_id(output_id))
        _audit(ctx, "studio.memo.source_reflected", output_id, metadata={
            "notebook_id": notebook_id, "source_id": data["source_id"], "source_version_id": data["source_version_id"],
            "revision_no": data["revision_no"]})
        return JSONResponse({"data": {k: data[k] for k in ("source_id", "source_version_id")}, "meta": _meta(request, id)})

    @app.get(base + "/outputs/{output_id}/evidence/{ref_id}/content")
    async def studio_v2_evidence_content(id: str, notebook_id: str, output_id: str, ref_id: str, request: Request) -> Response:
        _require_query_keys(request, frozenset({"revision"}))
        ctx = _ctx(request, id, notebook_id, Action.VIEW)
        if _ID.fullmatch(ref_id) is None:
            raise HTTPException(status_code=400)
        content = await run(service.evidence_content, ctx, _output_id(output_id), ref_id, _revision(request))
        return Response(content.body, media_type=content.media_type, headers={**content.headers, "Cache-Control": "no-store",
                                                                           "X-Content-Type-Options": "nosniff"})


class SessionCreateBody(_Strict):
    template_id: str | None = Field(default=None, max_length=64)
    request_text: str | None = Field(default=None, max_length=500)
    target_pages: int | None = Field(default=None, ge=1, le=100)
    confirm_material: bool = False


class AnswersBody(_Strict):
    expected_revision: int = Field(ge=1)
    answers: list[dict[str, Any]] = Field(max_length=10)
    skip_remaining: bool = False


class ControlBody(_Strict):
    action: str = Field(pattern="^(pause|resume|reopen|redo|material|replan)$")
    expected_revision: int | None = Field(default=None, ge=1)
    unit_key: str | None = Field(default=None, max_length=128)
    material_refs: list[str] | None = Field(default=None, max_length=40)
    slide_no: int | None = Field(None, ge=1, le=300)  # 목차 PPT 세션: redo할 장표 번호(WO-N12 작업 7)


class UnitEditBody(_Strict):
    expected_revision: int = Field(ge=1)
    paragraphs: list[str] = Field(min_length=1, max_length=40)


class OutlineBody(_Strict):
    expected_revision: int = Field(ge=1)
    # units = 소목차 단위 바꾸기(지금 동작), outline = 목차 세션의 목차째 바꾸기(WO-N12). 둘 중 정확히 하나.
    units: list[dict[str, Any]] | None = Field(None, min_length=1, max_length=60)
    outline: list[dict[str, Any]] | None = Field(None, max_length=400)
    confirm: bool = False

    @model_validator(mode="after")
    def _exactly_one(self) -> "OutlineBody":
        if (self.units is None) == (self.outline is None):
            raise ValueError("units 또는 outline 중 하나만 보냅니다.")
        return self


class ReviewBody(_Strict):
    expected_revision: int = Field(ge=1)
    requirements: list[dict[str, Any]] | None = Field(default=None, max_length=1000)
    plan_sections: list[dict[str, Any]] | None = Field(default=None, max_length=30)
    output_formats: list[str] | None = Field(default=None, max_length=4)
    style_source_version_id: str | None = Field(default=None, min_length=1, max_length=256, pattern=r"^[A-Za-z0-9][A-Za-z0-9._:-]{0,255}$")
    # 확인 단계에서 고른 문서 템플릿(③-0). 저장소 id "dt-…" 또는 노트북 템플릿 "notebook:<소스 판>".
    template_id: str | None = Field(default=None, min_length=1, max_length=300, pattern=r"^[A-Za-z0-9][A-Za-z0-9._:-]{0,299}$")
    # 목차 세션(WO-N12): 확인 단계에서 고친 목차와 목표 분량(PPT 장·워드 쪽). 목차 세션이 아니면 목표는 1~70쪽만 받는다.
    outline: list[dict[str, Any]] | None = Field(None, max_length=400)
    target_pages: int | None = Field(None, ge=1, le=300)
    confirm: bool = False


_TEMPLATE_ADMIN_CODES = frozenset({"AUTHORING_TEMPLATE_INVALID", "AUTHORING_TEMPLATE_EXISTS", "AUTHORING_TEMPLATE_VERSION_CONFLICT", "AUTHORING_TEMPLATE_UNAVAILABLE"})


def register_authoring_routes(app: FastAPI, dependencies: Any, authoring: Any, enqueue_license_check: Any = None) -> None:
    """작성(Authoring) 라우트. 세션 상태는 산출물 리비전으로 저장된다(WO-A1)."""
    from .authoring.templates import AuthoringError
    from .runtime import _error_response, _principal, _require_query_keys, _studio_idempotency_key

    base = "/api/v1/workspaces/{id}/notebooks/{notebook_id}/studio/authoring"

    def _ctx(request: Request, id: str, notebook_id: str, action: Action) -> StudioContext:
        for value in (id, notebook_id):
            if _ID.fullmatch(value) is None:
                raise HTTPException(status_code=400)
        principal = _principal(request, dependencies)
        dependencies.authorization_service.authorize_action(principal=principal, workspace_id=id, action=action, trace_id=request.state.trace_id,
                                                            policy_version=dependencies.settings.policy_version)
        return StudioContext(principal.tenant_id, id, principal.user_id, request.state.trace_id, dependencies.settings.policy_version, notebook_id)

    def _out(value: str) -> str:
        if _ID.fullmatch(value) is None:
            raise HTTPException(status_code=400)
        return value

    meta = lambda request, id: {"trace_id": request.state.trace_id, "workspace_id": id}  # noqa: E731

    @app.exception_handler(AuthoringError)
    async def authoring_error(request: Request, error: AuthoringError) -> JSONResponse:
        code, _, reason = error.code.partition(":")
        public = code if code in STUDIO_V2_PUBLIC_CODES or code in _TEMPLATE_ADMIN_CODES else "INVALID_REQUEST"
        # 관리자 템플릿 검증 오류만 위치 사유(예: sections[2].key)를 함께 돌려준다.
        details = {"reason": reason} if reason and request.url.path.startswith("/api/v1/admin/") and re.fullmatch(r"[A-Za-z0-9_.\[\]]{1,80}", reason) else None
        return _error_response(error.status, public, request.state.trace_id, details=details)

    @app.get(base + "/templates")
    async def authoring_templates(id: str, notebook_id: str, request: Request) -> JSONResponse:
        _require_query_keys(request, frozenset())
        ctx = _ctx(request, id, notebook_id, Action.VIEW)
        return JSONResponse({"data": {"templates": authoring.templates(ctx.tenant_id)}, "meta": meta(request, id)})

    @app.post(base + "/sessions", status_code=201)
    async def authoring_create(id: str, notebook_id: str, body: SessionCreateBody, request: Request,
                               idempotency_key: str = Header(alias="Idempotency-Key")) -> JSONResponse:
        _require_query_keys(request, frozenset())
        _studio_idempotency_key(idempotency_key)
        ctx = _ctx(request, id, notebook_id, Action.EDIT)
        if body.template_id is None and not body.request_text:
            raise HTTPException(status_code=400)
        if enqueue_license_check is not None:
            await asyncio.to_thread(enqueue_license_check, _principal(request, dependencies), id, request)
        data = await asyncio.to_thread(authoring.create, ctx, body.template_id, body.request_text, idempotency_key, body.target_pages, body.confirm_material)
        return JSONResponse({"data": data, "meta": meta(request, id)}, status_code=201 if data.get("created") else 200)

    @app.get(base + "/sessions/{output_id}")
    async def authoring_get(id: str, notebook_id: str, output_id: str, request: Request) -> JSONResponse:
        _require_query_keys(request, frozenset())
        ctx = _ctx(request, id, notebook_id, Action.VIEW)
        data = await asyncio.to_thread(authoring.get, ctx, _out(output_id))
        response = JSONResponse({"data": data, "meta": meta(request, id)})
        response.headers["Cache-Control"] = "no-store"
        return response

    @app.post(base + "/sessions/{output_id}/answers", status_code=202)
    async def authoring_answers(id: str, notebook_id: str, output_id: str, body: AnswersBody, request: Request,
                                idempotency_key: str = Header(alias="Idempotency-Key")) -> JSONResponse:
        _require_query_keys(request, frozenset())
        _studio_idempotency_key(idempotency_key)
        ctx = _ctx(request, id, notebook_id, Action.EDIT)
        data = await asyncio.to_thread(authoring.answers, ctx, _out(output_id), body.expected_revision, body.answers, body.skip_remaining)
        return JSONResponse({"data": data, "meta": meta(request, id)}, status_code=202)

    @app.post(base + "/sessions/{output_id}/control", status_code=202)
    async def authoring_control(id: str, notebook_id: str, output_id: str, body: ControlBody, request: Request) -> JSONResponse:
        _require_query_keys(request, frozenset())
        ctx = _ctx(request, id, notebook_id, Action.EDIT)
        data = await asyncio.to_thread(authoring.control, ctx, _out(output_id), body.action, body.expected_revision, body.unit_key, body.material_refs, body.slide_no)
        return JSONResponse({"data": data, "meta": meta(request, id)}, status_code=202)

    @app.put(base + "/sessions/{output_id}/units/{unit_key}", status_code=202)
    async def authoring_edit_unit(id: str, notebook_id: str, output_id: str, unit_key: str, body: UnitEditBody, request: Request) -> JSONResponse:
        _require_query_keys(request, frozenset())
        ctx = _ctx(request, id, notebook_id, Action.EDIT)
        data = await asyncio.to_thread(authoring.edit_unit, ctx, _out(output_id), body.expected_revision, _out(unit_key), body.paragraphs)
        return JSONResponse({"data": data, "meta": meta(request, id)}, status_code=202)

    @app.put(base + "/sessions/{output_id}/outline", status_code=202)
    async def authoring_outline(id: str, notebook_id: str, output_id: str, body: OutlineBody, request: Request) -> JSONResponse:
        _require_query_keys(request, frozenset())
        ctx = _ctx(request, id, notebook_id, Action.EDIT)
        data = await asyncio.to_thread(authoring.outline, ctx, _out(output_id), body.expected_revision, body.units,
                                       confirm=body.confirm, outline=body.outline)
        return JSONResponse({"data": data, "meta": meta(request, id)}, status_code=202)

    @app.put(base + "/sessions/{output_id}/review", status_code=202)
    async def authoring_review(id: str, notebook_id: str, output_id: str, body: ReviewBody, request: Request) -> JSONResponse:
        _require_query_keys(request, frozenset())
        ctx = _ctx(request, id, notebook_id, Action.EDIT)
        data = await asyncio.to_thread(authoring.review, ctx, _out(output_id), body.expected_revision, requirements=body.requirements,
                                       plan_sections=body.plan_sections, output_formats=body.output_formats, confirm=body.confirm,
                                       style_source_version_id=body.style_source_version_id, template_id=body.template_id,
                                       outline=body.outline, target_pages=body.target_pages)
        return JSONResponse({"data": data, "meta": meta(request, id)}, status_code=202)
