"""작성 세션 서비스(API 계층 로직)와 워커용 생성기 어댑터. WO-A1 T-A1-03/04."""

from __future__ import annotations

from typing import Any, Mapping, Sequence

from ..studio_v2_generation import GenerationContext, GenerationResult
from ..studio_workspace import StudioContext, StudioError
from . import output_format as O
from . import session as S
from .pipeline import AuthoringPipeline
from .agent import GENERAL_TEMPLATE_ID, reconcile_units
from .export import result_document
from .templates import AuthoringError, TemplateRegistry

TYPE_ID = "authored_document"


def _view(content: Mapping[str, Any], revision: int, status: str) -> dict[str, Any]:
    keys = ("template_id", "analysis", "style", "output_choices", "state", "request_text", "inputs", "assumptions", "pending_questions", "requests", "requirements", "plan", "output_formats",
            "error_code", "document", "analysis_warnings", "mode", "units", "pause_requested", "pause_reason", "target_pages", "confirm_material", "terms_review",
            "format_decision", "style_source_version_id", "template_source_version_id", "reference_files")
    data = {k: content.get(k) for k in keys}
    data["format_question"] = O.question(content)
    if isinstance(data["document"], Mapping):
        data["document"] = result_document(data["document"])
    data["knowledge_count"] = len(content.get("knowledge") or [])
    data["revision_no"] = revision
    data["job_status"] = status
    return data


class AuthoringService:
    def __init__(self, studio, registry: TemplateRegistry) -> None:  # type: ignore[no-untyped-def]
        self._studio = studio
        self._registry = registry

    def templates(self, tenant_id: str | None = None) -> list[dict[str, Any]]:
        return self._registry.list(tenant_id)

    def create(self, context: StudioContext, template_id: str | None, request_text: str | None, idempotency_key: str, target_pages: int | None = None, confirm_material: bool = False) -> dict[str, Any]:
        if template_id is None:
            candidates = self._registry.classify(request_text or "", context.tenant_id)
            if len(candidates) > 1:
                return {"template_candidates": candidates, "created": False}
            # 맞는 템플릿이 없으면 LLM이 목차를 만드는 범용 문서로 시작한다(K-4).
            template_id = candidates[0] if candidates else GENERAL_TEMPLATE_ID
        template = self._registry.get(template_id, context.tenant_id)
        session = S.new_session(template, request_text=request_text, mode="agent", target_pages=target_pages,
                                confirm_material=confirm_material, notebook_references=True)
        made = self._studio.create_authoring_session(context, template.title, session, idempotency_key)
        revision, status, content = self._studio.latest_content(context, made["output_id"])
        return {"created": True, "output_id": made["output_id"], **_view(content, revision, status)}

    def get(self, context: StudioContext, output_id: str) -> dict[str, Any]:
        revision, status, content = self._studio.latest_content(context, output_id)
        if content.get("schema") != S.SESSION_SCHEMA:
            raise StudioError("RESOURCE_UNAVAILABLE", 404)
        return {"output_id": output_id, **_view(content, revision, status)}

    def answers(self, context: StudioContext, output_id: str, expected_revision: int, answers: Sequence[Mapping[str, Any]], skip_remaining: bool) -> dict[str, Any]:
        _, _, current = self._studio.latest_content(context, output_id)
        template = self._registry.get(current["template_id"], context.tenant_id, current.get("template_version"))
        updated = S.apply_answers(template, current, answers, skip_remaining=skip_remaining)
        analyzing = updated["state"] == "analyzing"
        versions = S.generation_versions(template, updated)
        reference_versions = S.reference_versions(template, updated)
        decide = self._format_decider(context, template, updated, reference_versions,
                                      template_answered=any(a.get("key") == "document_template" and a.get("skip") is not True for a in answers))
        result = self._studio.authoring_apply(context, output_id, expected_revision, lambda _content: decide(updated), enqueue_step="analyze" if analyzing else None,
                                              source_version_ids=versions, **({"reference_version_ids": reference_versions} if reference_versions else {}))
        return {"output_id": output_id, **result}

    def _format_decider(self, context: StudioContext, template, session: Mapping[str, Any], reference_versions: Sequence[str], *,  # type: ignore[no-untyped-def]
                        template_answered: bool = False):
        """학습 문서·문서 템플릿 파일 이름으로 출력 형식을 정하는 함수. 노트북 소스 경로가 아닌 예전 세션은 그대로 둔다.

        이번 답변에서 고른 문서 템플릿이 pptx·potx·docx·dotx가 아니거나 이 노트북 소스가 아니면 거부한다. 전에 저장한 템플릿이
        더는 맞지 않으면(노트북에서 뗌·이름 바뀜) 입력에서 지우고 계속한다."""
        if not session.get("notebook_references"):
            return lambda content: content
        template_version = S.template_version(session)
        wanted = list(dict.fromkeys([*reference_versions, *([template_version] if template_version else [])]))
        filenames = self._studio.source_version_filenames(context, wanted) if wanted else {}
        stale = False
        try:
            tfile = O.template_file(template_version, filenames)
        except ValueError:  # 이름이 pptx·potx·docx·dotx가 아니거나 이 노트북의 소스가 아니다
            if template_answered:
                raise AuthoringError("AUTHORING_INPUT_INVALID", 422) from None
            tfile, stale = None, True
        files = O.reference_files(reference_versions, filenames)

        def decide(content: dict[str, Any]) -> dict[str, Any]:
            if stale:
                content = {**content, "inputs": {k: v for k, v in content["inputs"].items() if k != "document_template"}}
            return O.apply_decision(content, template, files, tfile)

        return decide

    def review(self, context: StudioContext, output_id: str, expected_revision: int, *, requirements: Sequence[Mapping[str, Any]] | None,
               plan_sections: Sequence[Mapping[str, Any]] | None, output_formats: Sequence[str] | None, confirm: bool,
               style_source_version_id: str | None = None) -> dict[str, Any]:
        _, _, current = self._studio.latest_content(context, output_id)
        if current["state"] != "review":
            raise AuthoringError("AUTHORING_STATE_INVALID", 409)
        template = self._registry.get(current["template_id"], context.tenant_id, current.get("template_version"))
        cleaned = S.validate_review_edit(requirements) if requirements is not None else current["requirements"]
        ids = {r["id"] for r in cleaned}
        plan = dict(current["plan"])
        if plan_sections is not None:
            by_key = {s["key"]: s for s in plan["sections"]}
            new_sections = []
            for item in plan_sections:
                base = by_key.get(item.get("key"))
                title = str(item.get("title") or (base or {}).get("title") or "").strip()
                key = str(item.get("key") or "")
                if not title or not key.replace("_", "").isalnum():
                    raise AuthoringError("AUTHORING_INPUT_INVALID", 422)
                new_sections.append({"key": key, "title": title[:120], "purpose": str(item.get("purpose") or (base or {}).get("purpose") or "")[:300],
                                     "knowledge_refs": (base or {}).get("knowledge_refs", []),
                                     "requirement_ids": [r for r in item.get("requirement_ids", (base or {}).get("requirement_ids", [])) if r in ids]})
            if not new_sections or len({s["key"] for s in new_sections}) != len(new_sections):
                raise AuthoringError("AUTHORING_INPUT_INVALID", 422)
            plan["sections"] = new_sections
        else:  # 삭제된 요구사항 ID는 계획에서도 뺀다.
            plan["sections"] = [{**s, "requirement_ids": [r for r in s["requirement_ids"] if r in ids]} for s in plan["sections"]]
        formats = list(output_formats) if output_formats is not None else current["output_formats"]
        if not formats or not set(formats) <= set(template.output["formats"]):
            raise AuthoringError("AUTHORING_INPUT_INVALID", 422)
        format_fields: dict[str, Any] = {"output_formats": formats}
        if output_formats is not None or style_source_version_id is not None:
            # 출력 형식은 하나만. 보낸 값이면 사용자가 고른 것으로 본다(틀 학습 문서도 그 형식으로 옮긴다).
            if len(formats) != 1 or (output_formats is None and O.question(current) is not None):
                raise AuthoringError("AUTHORING_INPUT_INVALID", 422)
            try:
                format_fields = O.choose(current, formats[0], style_source_version_id)
            except ValueError:
                raise AuthoringError("AUTHORING_INPUT_INVALID", 422) from None
            if output_formats is None:  # 틀 학습 문서만 바꿀 때는 형식을 고른 것으로 치지 않는다
                format_fields = {"output_formats": formats, "style_source_version_id": format_fields.get("style_source_version_id")}
        if confirm and O.question({**current, **format_fields}) is not None:
            raise AuthoringError("AUTHORING_FORMAT_REQUIRED", 422)
        if confirm:
            assigned = {r for s in plan["sections"] for r in s["requirement_ids"]}
            if ids - assigned and plan["sections"]:
                plan["sections"][0]["requirement_ids"] = list(dict.fromkeys(plan["sections"][0]["requirement_ids"] + sorted(ids - assigned)))

        def mutate(content: dict[str, Any]) -> dict[str, Any]:
            content.update({"requirements": cleaned, "plan": plan, **format_fields})
            if content.get("mode") == "agent":
                content["units"] = reconcile_units(content["units"], plan["sections"])
            return S.transition(content, "generating") if confirm else content

        versions = S.generation_versions(template, current)
        result = self._studio.authoring_apply(context, output_id, expected_revision, mutate, enqueue_step="generate" if confirm else None,
                                              source_version_ids=versions if confirm else ())
        return {"output_id": output_id, **result}


    def _versions(self, context: StudioContext, current: Mapping[str, Any]) -> list[str]:
        template = self._registry.get(current["template_id"], context.tenant_id, current.get("template_version"))
        return S.generation_versions(template, current)

    def control(self, context: StudioContext, output_id: str, action: str, expected_revision: int | None, unit_key: str | None = None, material_refs: Sequence[str] | None = None) -> dict[str, Any]:
        """pause는 작업 중에도 받는다. 진행 중인 소목차까지 쓰고 멈춘다. resume은 다음 미완료 소목차부터 잇는다."""
        _, _, current = self._studio.latest_content(context, output_id)
        if current.get("mode") != "agent":
            raise AuthoringError("AUTHORING_STATE_INVALID", 409)
        if action == "pause":
            if current["state"] != "generating":
                raise AuthoringError("AUTHORING_STATE_INVALID", 409)
            merged = self._studio.authoring_merge(context, output_id, lambda content: {**content, "pause_requested": True, "pause_reason": "user"})
            return {"output_id": output_id, "state": merged["state"], "pause_requested": True}
        if action == "resume" and expected_revision is not None:
            result = self._studio.authoring_apply(context, output_id, expected_revision, S.resume, enqueue_step="generate", source_version_ids=self._versions(context, current))
            return {"output_id": output_id, **result}
        if action == "material" and expected_revision is not None and unit_key and material_refs is not None:
            return {"output_id": output_id, **self._studio.authoring_apply(context, output_id, expected_revision, lambda content: S.set_material(content, unit_key, material_refs))}
        if action == "reopen" and expected_revision is not None:
            return {"output_id": output_id, **self._studio.authoring_apply(context, output_id, expected_revision, S.reopen)}
        if action == "redo" and expected_revision is not None and unit_key:
            return {"output_id": output_id, **self._studio.authoring_apply(context, output_id, expected_revision, lambda content: S.redo_unit(content, unit_key))}
        raise AuthoringError("AUTHORING_INPUT_INVALID", 422)

    def edit_unit(self, context: StudioContext, output_id: str, expected_revision: int, key: str, paragraphs: Sequence[str]) -> dict[str, Any]:
        result = self._studio.authoring_apply(context, output_id, expected_revision, lambda content: S.edit_unit(content, key, paragraphs))
        return {"output_id": output_id, **result}

    def outline(self, context: StudioContext, output_id: str, expected_revision: int, units: Sequence[Mapping[str, Any]], *, confirm: bool) -> dict[str, Any]:
        """구조 변경의 영향 범위를 먼저 보여 주고, confirm일 때만 적용한다."""
        _, _, current = self._studio.latest_content(context, output_id)
        if current.get("mode") != "agent" or current["state"] != "paused":
            raise AuthoringError("AUTHORING_STATE_INVALID", 409)
        affected = S.outline_impact(current, units)
        if not confirm:
            return {"output_id": output_id, "affected": affected, "applied": False}
        result = self._studio.authoring_apply(context, output_id, expected_revision, lambda content: S.apply_outline(content, units))
        return {"output_id": output_id, "affected": affected, "applied": True, **result}


class AuthoringGenerator:
    """워커가 쓰는 생성기. 작업의 step(analyze|generate)에 맞춰 세션을 다음 상태로 옮긴다."""

    type_id = TYPE_ID

    def __init__(self, pipeline: AuthoringPipeline) -> None:
        self._pipeline = pipeline

    def generate(self, ctx: GenerationContext) -> GenerationResult:
        _, _, session = self._pipeline._get_session(ctx.context, ctx.output_id)  # noqa: SLF001
        session = dict(session)
        step = ctx.settings.get("step")
        if step == "analyze" and session["state"] == "analyzing":
            updated = self._pipeline.analyze(ctx, session)
            ctx.progress(95, "분석 완료")
            return GenerationResult(content={**updated, "language": "ko", "warnings": []}, generated_with={"prompt_version": "authoring-analyze-v1"})
        if step == "generate" and session["state"] == "generating":
            return self._pipeline.generate_units(ctx, session) if session.get("mode") == "agent" else self._pipeline.generate(ctx, session)
        raise StudioError("STUDIO_VERSION_CONFLICT", 409)
