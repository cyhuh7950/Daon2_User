"""작성 세션 서비스(API 계층 로직)와 워커용 생성기 어댑터. WO-A1 T-A1-03/04."""

from __future__ import annotations

from typing import Any, Mapping, Sequence

from ..authoring_preferences import on_missing_evidence
from ..studio_v2_generation import GenerationContext, GenerationResult
from ..studio_workspace import StudioContext, StudioError
from . import output_format as O
from . import session as S
from . import template_choice as TC
from .pipeline import AuthoringPipeline
from .agent import GENERAL_TEMPLATE_ID, reconcile_units, scale_units
from .export import result_document
from .slide_check import without_old_checks
from .storyline import expand_document
from .outline import NO_EXCLUDES, PAGES_MAX, plan_from_outline, validate_outline, for_format
from .sheet_evidence import with_kinds
from .outline_pages import FORMAT_UNIT, estimate, outline_units, session_allocate, source_scale
from .templates import AuthoringError, TemplateRegistry

TYPE_ID = "authored_document"
LEGACY_TARGET_MAX = 70  # 목차 세션이 아닌 세션의 확인 단계 목표 분량(쪽)


def _outline_allocate(outline: Sequence[Mapping[str, Any]], meta: Mapping[str, Any], fmt: str,
                      target: int | None) -> tuple[dict[str, int], int]:
    return session_allocate(outline, meta, fmt, target)


def _outline_estimate(content: Mapping[str, Any]) -> dict[str, Any]:
    """확인 단계 안내: 저장된 목표·형식으로 쪽수를 나눠 본 예상(형식 미정이면 pptx). 서버가 목표를 올렸으면 raised가 참이다."""
    outline, meta = content["outline"], content["outline_meta"]
    formats = content.get("output_formats") or []
    fmt = formats[0] if len(formats) == 1 and formats[0] in FORMAT_UNIT else "pptx"
    outline = for_format(outline, fmt)
    target = content.get("target_pages")
    alloc, actual = _outline_allocate(outline, meta, fmt, target)
    requested = target if target is not None else meta.get("page_limit")
    # 확정 뒤에는 목표가 실제 값으로 저장되므로 확정 때 정한 비율(source_scale)을 쓴다
    stored = content.get("source_scale")
    scale = stored if isinstance(stored, (int, float)) and not isinstance(stored, bool) else source_scale(meta, fmt, target, alloc, outline)
    return {**estimate(outline, alloc, fmt=fmt, excludes=meta.get("excludes") or NO_EXCLUDES, scale=scale), "format": fmt, "unit_label": FORMAT_UNIT[fmt],
            "target_pages": actual, "requested_pages": requested, "raised": requested is not None and actual > requested, "alloc": alloc,
            "source_limited": scale < 1.0, "source_chars": meta.get("source_chars")}


def _view(content: Mapping[str, Any], revision: int, status: str) -> dict[str, Any]:
    keys = ("template_id", "analysis", "style", "output_choices", "state", "request_text", "inputs", "assumptions", "pending_questions", "requests", "requirements", "plan", "output_formats",
            "error_code", "document", "analysis_warnings", "mode", "units", "pause_requested", "pause_reason", "target_pages", "confirm_material", "terms_review",
            "format_decision", "style_source_version_id", "template_source_version_id", "reference_files", "template_choice",
            "outline", "outline_meta", "outline_alloc", "progress")
    content = without_old_checks(content)
    data = {k: content.get(k) for k in keys}
    if content.get("outline") and isinstance(content.get("outline_meta"), Mapping):
        data["outline_estimate"] = _outline_estimate(content)
        if content["outline_meta"].get("template_sheets"):
            data["outline"] = with_kinds(content["outline"])
    data["template_options"] = []
    data["format_question"] = O.question(content)
    if isinstance(data["document"], Mapping):
        data["document"] = result_document(expand_document(content))  # 목차 PPT 문서: 섹션 문단을 장표에서 채운다
    data["knowledge_count"] = len(content.get("knowledge") or [])
    data["revision_no"] = revision
    data["job_status"] = status
    return data


class AuthoringService:
    def __init__(self, studio, registry: TemplateRegistry, templates=None, preferences=None) -> None:  # type: ignore[no-untyped-def]
        self._studio = studio
        self._registry = registry
        self._templates = templates  # 문서 템플릿 저장소(③-0). 없으면 쓸 템플릿을 정하지 않는다(예전 동작)
        self._preferences = preferences  # 사용자 「자료 작성」 설정 저장소. 없으면 기본값(근거 없을 때 계속)

    def _template_view(self, context: StudioContext, content: Mapping[str, Any], *,
                       strict: bool = False) -> tuple[dict[str, Any] | None, list[dict[str, Any]]]:
        """확인 단계의 쓸 템플릿과 같은 형식의 고를 수 있는 목록. 아무것도 만들지 않는다.

        보기(GET)는 저장소를 읽지 못하면 조직·저장 템플릿 없이 정한다(화면은 계속 열림). 확인 요청(strict)은 저장소 오류를
        그대로 올린다(`TEMPLATE_UNAVAILABLE` 503) — 순서가 바뀐 채 확정하거나 사용자 잘못(422)처럼 보이지 않게."""
        formats = content.get("output_formats") or []
        fmt = formats[0] if len(formats) == 1 else None
        if self._templates is None or fmt not in TC.FORMATS:
            return None, []
        notebook = TC.notebook_source(content, fmt)
        learning = content.get("style_source_version_id") if isinstance(content.get("style_source_version_id"), str) else None
        wanted = [v for v in (notebook, learning) if v]
        filenames = self._studio.source_version_filenames(context, wanted) if wanted else {}
        org_default, saved, templates = None, None, []
        try:
            org_default = self._templates.org_default(context.tenant_id, fmt)
            templates = self._templates.list_for_workspace(context.tenant_id, context.workspace_id)
            if learning and learning in filenames:
                digest = self._studio.source_version_digests(context, [learning]).get(learning)
                if digest:
                    saved = self._templates.find_generated(context, fmt, digest)
        except (AuthoringError, StudioError):
            if strict:
                raise
            org_default, saved, templates = None, None, []
        notebook_name = filenames.get(notebook) if notebook else None
        choice = TC.choose(content, fmt=fmt, org_default=org_default, saved=saved,
                           learning_name=filenames.get(learning) if learning else None, notebook_name=notebook_name)
        return choice, TC.options(content, fmt, templates, notebook_name,
                                  learning_name=filenames.get(learning) if learning else None, saved=saved)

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
        on_missing = on_missing_evidence(self._preferences, tenant_id=context.tenant_id, actor_id=context.actor_id)
        session = S.new_session(template, request_text=request_text, mode="agent", target_pages=target_pages,
                                confirm_material=confirm_material, notebook_references=True, on_missing_evidence=on_missing)
        made = self._studio.create_authoring_session(context, template.title, session, idempotency_key)
        revision, status, content = self._studio.latest_content(context, made["output_id"])
        return {"created": True, "output_id": made["output_id"], **_view(content, revision, status)}

    def get(self, context: StudioContext, output_id: str) -> dict[str, Any]:
        revision, status, content = self._studio.latest_content(context, output_id)
        if content.get("schema") != S.SESSION_SCHEMA:
            raise StudioError("RESOURCE_UNAVAILABLE", 404)
        data = _view(content, revision, status)
        if content.get("state") == "review" and self._templates is not None:
            choice, options = self._template_view(context, content)
            data.update({"template_choice": choice, "template_options": options})
        return {"output_id": output_id, **data}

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
               style_source_version_id: str | None = None, template_id: str | None = None,
               outline: Sequence[Mapping[str, Any]] | None = None, target_pages: int | None = None) -> dict[str, Any]:
        _, _, current = self._studio.latest_content(context, output_id)
        if current["state"] != "review":
            raise AuthoringError("AUTHORING_STATE_INVALID", 409)
        template = self._registry.get(current["template_id"], context.tenant_id, current.get("template_version"))
        # 목차 세션(WO-N12)은 outline_meta로 가른다. 배포 전 세션은 장(plan_sections)·작성 단위 그대로 확정한다.
        outline_meta = current.get("outline_meta") if isinstance(current.get("outline_meta"), Mapping) else None
        if outline is not None and outline_meta is None:
            raise AuthoringError("AUTHORING_INPUT_INVALID", 422)
        target_max = PAGES_MAX if outline_meta is not None else LEGACY_TARGET_MAX
        if target_pages is not None and (isinstance(target_pages, bool) or not isinstance(target_pages, int) or not 1 <= target_pages <= target_max):
            raise AuthoringError("AUTHORING_INPUT_INVALID", 422)
        outline_fields: dict[str, Any] = {}
        if outline_meta is not None:
            stored = current.get("outline") or []
            cleaned_outline, next_key = validate_outline(outline if outline is not None else stored, previous=stored,
                                                         next_key=int(outline_meta.get("next_key") or 1))
            outline_fields = {"outline": cleaned_outline, "outline_meta": {**outline_meta, "next_key": next_key},
                              "target_pages": target_pages if target_pages is not None else current.get("target_pages")}
        cleaned = S.validate_review_edit(requirements) if requirements is not None else current["requirements"]
        ids = {r["id"] for r in cleaned}
        plan = dict(current["plan"])
        if outline_meta is not None:
            # 목차가 장을 정한다. 지금 화면이 함께 보내는 plan_sections는 쓰지 않는다. 요구사항 연결은 작성 시작 때 한다(작업 4).
            plan["sections"] = plan_from_outline(outline_fields["outline"])
        elif plan_sections is not None:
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
        # 쓸 템플릿(③-0): 보낸 template_id는 같은 형식의 고를 수 있는 목록에 있어야 한다. 확정 때 세션에 저장한다.
        choice, options = self._template_view(context, {**current, **format_fields}, strict=True)
        if template_id is not None:
            option = next((item for item in options if item["template_id"] == template_id), None)
            if option is None:
                raise AuthoringError("AUTHORING_INPUT_INVALID", 422)
            choice = TC.selected(option, format_fields["output_formats"][0], {**current, **format_fields})
        if confirm and choice is not None:
            format_fields = {**format_fields, "template_choice": choice}
        if confirm and outline_meta is not None:
            outline_fields["outline"] = for_format(outline_fields["outline"], format_fields["output_formats"][0])
            plan["sections"] = plan_from_outline(outline_fields["outline"])
        if confirm and outline_meta is None:
            assigned = {r for s in plan["sections"] for r in s["requirement_ids"]}
            if ids - assigned and plan["sections"]:
                plan["sections"][0]["requirement_ids"] = list(dict.fromkeys(plan["sections"][0]["requirement_ids"] + sorted(ids - assigned)))
        if confirm and outline_meta is not None:
            # 고른 형식으로 쪽수를 나누고 잎마다 작성 단위를 만든다. 서버가 올린 목표(고정 쪽 + 정한 합 등)를 실제 목표로 저장한다.
            fmt = format_fields["output_formats"][0]
            if fmt not in FORMAT_UNIT:
                raise AuthoringError("AUTHORING_INPUT_INVALID", 422)
            alloc, actual = _outline_allocate(outline_fields["outline"], outline_meta, fmt, outline_fields["target_pages"])
            scale = source_scale(outline_meta, fmt, outline_fields["target_pages"], alloc, outline_fields["outline"])  # F8-06: 짧은 원문이면 기본 분량을 줄인다
            outline_fields.update({"outline_alloc": alloc, "target_pages": actual, "source_scale": scale,
                                   "units": outline_units(outline_fields["outline"], alloc, fmt=fmt, previous_units=current.get("units") or [], scale=scale)})

        def mutate(content: dict[str, Any]) -> dict[str, Any]:
            content.update({"requirements": cleaned, "plan": plan, **format_fields, **outline_fields})
            if outline_meta is None and content.get("mode") == "agent":
                content["units"] = reconcile_units(content["units"], plan["sections"])
                if target_pages is not None:
                    content["target_pages"] = target_pages
                    if confirm:
                        content["units"] = scale_units(content["units"], target_pages)
            return S.transition(content, "generating") if confirm else content

        versions = S.generation_versions(template, current)
        result = self._studio.authoring_apply(context, output_id, expected_revision, mutate, enqueue_step="generate" if confirm else None,
                                              source_version_ids=versions if confirm else ())
        return {"output_id": output_id, **result}


    def _versions(self, context: StudioContext, current: Mapping[str, Any]) -> list[str]:
        template = self._registry.get(current["template_id"], context.tenant_id, current.get("template_version"))
        return S.generation_versions(template, current)

    def control(self, context: StudioContext, output_id: str, action: str, expected_revision: int | None, unit_key: str | None = None,
                material_refs: Sequence[str] | None = None, slide_no: int | None = None) -> dict[str, Any]:
        """pause는 작업 중에도 받는다. 진행 중인 소목차까지 쓰고 멈춘다. resume은 다음 미완료 소목차부터 잇는다.
        목차 PPT 세션(WO-N12): redo에 slide_no가 있으면 그 장표만, replan은 잎 하나를 다시 기획한다(둘 다 멈춤 상태, 이어 쓰기로 반영)."""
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
        if action == "redo" and expected_revision is not None and unit_key and slide_no is not None:
            return {"output_id": output_id, **self._studio.authoring_apply(context, output_id, expected_revision, lambda content: S.redo_slide(content, unit_key, slide_no))}
        if action == "replan" and expected_revision is not None and unit_key:
            return {"output_id": output_id, **self._studio.authoring_apply(context, output_id, expected_revision, lambda content: S.replan_unit(content, unit_key))}
        if action == "redo" and expected_revision is not None and unit_key:
            return {"output_id": output_id, **self._studio.authoring_apply(context, output_id, expected_revision, lambda content: S.redo_unit(content, unit_key))}
        raise AuthoringError("AUTHORING_INPUT_INVALID", 422)

    def edit_unit(self, context: StudioContext, output_id: str, expected_revision: int, key: str, paragraphs: Sequence[str]) -> dict[str, Any]:
        result = self._studio.authoring_apply(context, output_id, expected_revision, lambda content: S.edit_unit(content, key, paragraphs))
        return {"output_id": output_id, **result}

    def outline(self, context: StudioContext, output_id: str, expected_revision: int, units: Sequence[Mapping[str, Any]] | None = None, *,
                confirm: bool, outline: Sequence[Mapping[str, Any]] | None = None) -> dict[str, Any]:
        """구조 변경의 영향 범위를 먼저 보여 주고, confirm일 때만 적용한다.
        units(소목차 단위 바꾸기, 지금 동작)와 outline(목차 세션의 목차째 바꾸기, WO-N12) 중 정확히 하나를 받는다."""
        if (units is None) == (outline is None):
            raise AuthoringError("AUTHORING_INPUT_INVALID", 422)
        _, _, current = self._studio.latest_content(context, output_id)
        if outline is not None and not isinstance(current.get("outline_meta"), Mapping):
            raise AuthoringError("AUTHORING_INPUT_INVALID", 422)
        if current.get("mode") != "agent" or current["state"] != "paused":
            raise AuthoringError("AUTHORING_STATE_INVALID", 409)
        change: Sequence[Mapping[str, Any]]
        if outline is not None:
            # 목차째 바꾸기: 잃는 잠긴(사람이 고친) 단위는 removed_locked로 따로 보인다.
            preview: dict[str, Any] = S.outline_tree_preview(current, outline)
            apply, change = S.apply_outline_tree, outline
        else:
            change = units or []
            preview = {"affected": S.outline_impact(current, change)}
            apply = S.apply_outline
        if not confirm:
            return {"output_id": output_id, **preview, "applied": False}
        result = self._studio.authoring_apply(context, output_id, expected_revision, lambda content: apply(content, change))
        return {"output_id": output_id, **preview, "applied": True, **result}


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
