"""작성 세션 상태 기계(순수 함수). 단계 전환은 코드가 결정한다(LLM은 판단하지 않는다). WO-A1 T-A1-03.

상태: collecting → analyzing → review → generating → completed (오류 failed, 취소 cancelled)
세션은 studio_v2_revisions의 불변 리비전(스키마 studio.authoring_session.v1)으로 쌓인다.
"""

from __future__ import annotations

import copy
import re
from typing import Any, Mapping, Sequence

from .outline import OUTLINE_TEMPLATES, plan_from_outline, validate_outline
from .outline_pages import FORMAT_UNIT, outline_units, session_allocate
from .templates import AuthoringError, AuthoringTemplate

SESSION_SCHEMA = "studio.authoring_session.v1"
STATES = ("collecting", "analyzing", "review", "generating", "paused", "completed", "failed", "cancelled")
MAX_QUESTIONS = 3
MAX_SOURCE_FILES = 10
MAX_REQUIREMENTS = 1000
REFERENCE_INPUTS = {
    "rfp_response_proposal": "reference_proposals",
    "reference_proposal_draft": "reference_proposals",
    "insurance_terms_draft": "base_terms",
}
STYLE_REFERENCES = {"key": "style_references", "question": "양식으로 삼을 기존 문서를 선택해 주세요.", "kind": "source_ref", "required": False, "max_sources": 5}
DOCUMENT_TEMPLATE = {"key": "document_template", "question": "문서 템플릿 파일이 있으면 노트북에서 선택해 주세요.", "kind": "source_ref", "required": False, "max_sources": 1}
OUTLINE_DOCUMENT = {"key": "outline_document", "question": "목차 파일이 있으면 노트북에서 선택해 주세요.", "kind": "source_ref", "required": False, "max_sources": 1}
# 노트북 소스 경로에서 _inputs가 붙이는 선택 입력. 질문 수 한도(MAX_QUESTIONS)에 세지 않고, 건너뛰어도 미결 항목으로 남기지 않는다.
INJECTED_INPUTS = ("document_template", "style_references", "outline_document")
# 화면·문서의 미결 항목에 보일 이름. 새 입력을 더하면 여기에도 더한다(없으면 키를 그대로 보인다).
INPUT_NAMES = {"rfp_document": "제안요청서", "proposer_profile": "제안사 정보", "reference_proposals": "기존 제안서", "price_schedule": "가격과 일정 정보",
               "purpose": "대상과 작성 목적", "document_goal": "문서 목적", "contract_type": "계약 유형", "base_contract": "기준 계약서", "parties": "당사자", "period_amount": "계약 기간과 금액",
               "product_type": "상품 유형", "base_terms": "기준 약관", "changes": "바꾸려는 점"}
_DROP_ON_SKIP = ("document_template", "outline_document")
GROUNDING_WARNINGS = {"ANCHOR_MISMATCH", "UNSUPPORTED_SOURCE_CLAIM"}
_ID = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:-]{0,255}$")
_TRANSITIONS = {"collecting": {"analyzing", "cancelled"}, "analyzing": {"review", "failed", "cancelled"}, "review": {"generating", "analyzing", "cancelled"},
                "generating": {"completed", "failed", "cancelled", "paused"}, "paused": {"generating", "cancelled"}, "failed": {"analyzing", "generating"}, "completed": set(), "cancelled": set()}


def transition(session: Mapping[str, Any], new_state: str) -> dict[str, Any]:
    if new_state not in _TRANSITIONS.get(session["state"], set()):
        raise AuthoringError("AUTHORING_STATE_INVALID", 409)
    updated = copy.deepcopy(dict(session))
    updated["state"] = new_state
    return updated


def _question(item: Mapping[str, Any]) -> dict[str, Any]:
    return {"key": item["key"], "question": item["question"], "kind": item["kind"], "required": bool(item["required"]), "choices": list(item.get("choices", [])),
            "document_type": item.get("document_type"), **({"max_sources": item["max_sources"]} if "max_sources" in item else {})}


def reference_input_key(template: AuthoringTemplate) -> str:
    """학습 문서를 받는 입력 키. 제안서 2종·약관 말고는 `style_references`다."""
    return REFERENCE_INPUTS.get(template.template_id, "style_references")


def _inputs(template: AuthoringTemplate, session: Mapping[str, Any]) -> list[Mapping[str, Any]]:
    if not session.get("notebook_references"):
        return list(template.inputs)
    defined = {item["key"] for item in template.inputs}
    # 템플릿이 같은 키를 이미 정의했으면 붙이지 않는다(템플릿 데이터에는 두지 않는다).
    extra = [dict(DOCUMENT_TEMPLATE)] if "document_template" not in defined else []
    if template.template_id in OUTLINE_TEMPLATES and "outline_document" not in defined:  # 목차 파일(WO-N12)
        extra.append(dict(OUTLINE_DOCUMENT))
    reference_key = REFERENCE_INPUTS.get(template.template_id)
    if reference_key is None:  # 학습 문서 입력이 없는 템플릿에는 선택 입력을 끝에 붙인다
        return [*template.inputs, *extra, *([dict(STYLE_REFERENCES)] if "style_references" not in defined else [])]
    items: list[Mapping[str, Any]] = []
    for item in template.inputs:
        if item["key"] == reference_key:
            if reference_key == "base_terms":
                item = {**item, "kind": "source_ref", "question": "노트북에서 기준 약관 한 건을 선택해 주세요.", "max_sources": 1}
            elif template.analysis == "rfp_requirements":
                item = {**item, "kind": "source_ref", "question": "노트북에서 참고할 기존 제안서를 선택해 주세요.", "required": False}
        elif reference_key == "base_terms" and item["key"] == "changes":
            item = {**item, "required": True, "question": "기준 약관에서 바꾸려는 점을 적어 주세요."}
        items.append(item)
    return [*items, *extra]


def pending(template: AuthoringTemplate, session: Mapping[str, Any]) -> list[dict[str, Any]]:
    """아직 확정되지 않은 입력 중 다음에 물을 최대 3개. 필수가 먼저, 선택 입력은 필수가 다 찬 뒤 한 번만 제안한다."""
    done = set(session["inputs"]) | {a["key"] for a in session["assumptions"]}
    asked = [i for i in _inputs(template, session) if not (session.get("mode") == "agent" and i["kind"] == "knowledge_ref")]
    required = [i for i in asked if i["required"] and i["key"] not in done]
    if required:
        return [_question(i) for i in required[:MAX_QUESTIONS]]
    optional = [i for i in asked if not i["required"] and i["key"] not in done]
    defined = {item["key"] for item in template.inputs}
    injected = [i for i in optional if i["key"] in INJECTED_INPUTS and i["key"] not in defined]
    regular = [i for i in optional if i not in injected]
    return [_question(i) for i in [*regular[:MAX_QUESTIONS], *injected]]


def requests_for(questions: Sequence[Mapping[str, Any]]) -> list[dict[str, str]]:
    """source_ref/knowledge_ref는 질문 대신 자료 요청으로 표현한다."""
    mapping = {"source_ref": "select_source", "knowledge_ref": "select_knowledge"}
    return [{"request": mapping[q["kind"]], "key": q["key"]} for q in questions if q["kind"] in mapping]


def new_session(template: AuthoringTemplate, *, request_text: str | None = None, mode: str = "legacy", target_pages: int | None = None,
                confirm_material: bool = False, notebook_references: bool = False, on_missing_evidence: str = "continue") -> dict[str, Any]:
    session: dict[str, Any] = {"schema": SESSION_SCHEMA, "template_id": template.template_id, "template_version": template.version, "analysis": template.analysis, "style": template.style, "output_choices": list(template.output["formats"]), "state": "collecting",
                               "request_text": (request_text or "")[:500], "inputs": {}, "assumptions": [], "pending_questions": [], "requests": [],
                               "requirements": [], "plan": None, "output_formats": list(template.output["default"]), "error_code": None}
    if mode == "agent":
        session.update({"mode": "agent", "target_pages": target_pages, "confirm_material": confirm_material, "units": [], "knowledge": [], "pause_requested": False, "pause_reason": None,
                        # 사용자 「자료 작성」 설정: 근거 없을 때 계속(continue, 기본)/멈춤(stop). 시작 때 값을 담아 작성 내내 같게 쓴다.
                        "on_missing_evidence": "stop" if on_missing_evidence == "stop" else "continue"})
    if notebook_references:
        session["notebook_references"] = True
    session["pending_questions"] = pending(template, session)
    session["requests"] = requests_for(session["pending_questions"])
    return session


def source_versions(value: Mapping[str, Any]) -> list[str]:
    """저장된 source_ref 입력의 버전 목록. 파일 1개로 시작한 이전 세션도 읽는다."""
    many = value.get("source_version_ids")
    return list(many) if isinstance(many, list) else [value["source_version_id"]]


def reference_versions(template: AuthoringTemplate, session: Mapping[str, Any]) -> list[str]:
    if not session.get("notebook_references"):
        return []
    reference = session["inputs"].get(reference_input_key(template))
    return source_versions(reference) if reference and "source_version_ids" in reference else []


def template_version(session: Mapping[str, Any]) -> str | None:
    """노트북 문서 템플릿으로 고른 버전. 문서 템플릿은 학습 문서가 아니다."""
    if not session.get("notebook_references"):
        return None
    value = session["inputs"].get("document_template")
    versions = source_versions(value) if isinstance(value, Mapping) else []
    return versions[0] if versions else None


def outline_version(session: Mapping[str, Any]) -> str | None:
    """노트북에서 고른 목차 파일 버전. 목차 파일은 학습 문서가 아니다."""
    if not session.get("notebook_references"):
        return None
    value = session["inputs"].get("outline_document")
    versions = source_versions(value) if isinstance(value, Mapping) else []
    return versions[0] if versions else None


def generation_versions(template: AuthoringTemplate, session: Mapping[str, Any]) -> list[str]:
    primary = session["inputs"].get(template.source_input) if template.source_input else None
    outline = outline_version(session)
    return list(dict.fromkeys([*(source_versions(primary) if primary else []), *reference_versions(template, session), *([outline] if outline else [])]))


def validate_value(item: Mapping[str, Any], answer: Mapping[str, Any]) -> Any:
    kind = item["kind"]
    if kind in ("text", "structured"):
        value = answer.get("value")
        if not isinstance(value, str) or not value.strip() or len(value) > 4000:
            raise AuthoringError("AUTHORING_INPUT_INVALID", 422)
        return value.strip()
    if kind == "choice":
        if answer.get("value") not in item.get("choices", []):
            raise AuthoringError("AUTHORING_INPUT_INVALID", 422)
        return answer["value"]
    if kind == "source_ref":
        versions = answer.get("source_version_ids", [answer.get("source_version_id")])
        if (not isinstance(versions, list) or not 1 <= len(versions) <= item.get("max_sources", MAX_SOURCE_FILES)
                or any(not isinstance(version, str) or not _ID.fullmatch(version) for version in versions)):
            raise AuthoringError("AUTHORING_INPUT_INVALID", 422)
        return {"source_version_ids": list(dict.fromkeys(versions))}
    if kind == "knowledge_ref":
        ref = answer.get("knowledge_ref")
        if not isinstance(ref, Mapping) or not all(isinstance(ref.get(k), str) and ref[k] for k in ("connector_id", "project_id", "work_package_id")):
            raise AuthoringError("AUTHORING_INPUT_INVALID", 422)
        docs = ref.get("document_ids")
        if not isinstance(docs, list) or not 1 <= len(docs) <= 10 or any(not isinstance(d, str) or not _ID.fullmatch(d) for d in docs):
            raise AuthoringError("AUTHORING_INPUT_INVALID", 422)
        return {"connector_id": ref["connector_id"], "project_id": ref["project_id"], "work_package_id": ref["work_package_id"], "document_ids": list(dict.fromkeys(docs))}
    raise AuthoringError("AUTHORING_INPUT_INVALID", 422)


def apply_answers(template: AuthoringTemplate, session: Mapping[str, Any], answers: Sequence[Mapping[str, Any]], *, skip_remaining: bool = False) -> dict[str, Any]:
    """답변을 반영한다. 확정된 키는 다시 묻지 않고, 건너뛴 선택 입력은 가정으로 기록한다. 필수가 모두 차면 analyzing으로 전환."""
    if session["state"] != "collecting":
        raise AuthoringError("AUTHORING_STATE_INVALID", 409)
    updated = copy.deepcopy(dict(session))
    items = {item["key"]: item for item in _inputs(template, updated)}
    for answer in answers:
        key = answer.get("key")
        if key not in items:
            raise AuthoringError("AUTHORING_INPUT_INVALID", 422)
        item = items[key]
        if answer.get("skip") is True:
            if item["required"]:
                raise AuthoringError("AUTHORING_INPUT_INVALID", 422)
            updated["assumptions"].append({"key": key, "reason": "user_skipped", "default": "[작성 필요]"})
            if key in _DROP_ON_SKIP:  # 고른 문서 템플릿·목차 파일을 건너뛰면 해제한다(뗀 소스로 세션이 막히지 않게)
                updated["inputs"].pop(key, None)
            continue
        # 변경 전 화면을 열어 둔 세션도 기존 실손보험 명칭으로 제출할 수 있다.
        if template.template_id == "insurance_terms_draft" and key == "product_type" and answer.get("value") == "실손의료보험":
            answer = {**answer, "value": "실손보험"}
        updated["inputs"][key] = validate_value(item, answer)
        updated["assumptions"] = [a for a in updated["assumptions"] if a["key"] != key]
    if skip_remaining:
        for item in items.values():
            if not item["required"] and item["key"] not in updated["inputs"] and all(a["key"] != item["key"] for a in updated["assumptions"]):
                updated["assumptions"].append({"key": item["key"], "reason": "user_skipped", "default": "[작성 필요]"})
    if template.analysis == "rfp_requirements" and template.source_input in updated["inputs"]:
        if set(source_versions(updated["inputs"][template.source_input])).intersection(reference_versions(template, updated)):
            raise AuthoringError("AUTHORING_SOURCE_ROLE_CONFLICT", 422)
    outline = outline_version(updated)
    if outline is not None:  # 목차 파일은 RFP·학습 문서와 같은 판일 수 없다
        primary = updated["inputs"].get(template.source_input) if template.source_input else None
        if outline in {*(source_versions(primary) if isinstance(primary, Mapping) else []), *reference_versions(template, updated)}:
            raise AuthoringError("AUTHORING_SOURCE_ROLE_CONFLICT", 422)
    questions = pending(template, updated)
    if any(q["required"] for q in questions):
        updated["pending_questions"], updated["requests"] = questions, requests_for(questions)
        return updated
    if questions and not updated.get("optional_offered"):
        # 필수가 다 찼으면 선택 입력을 한 번만 제안한다(건너뛰기 허용).
        updated["optional_offered"] = True
        updated["pending_questions"], updated["requests"] = questions, requests_for(questions)
        return updated
    for question in questions:  # 이미 제안했는데 답하지 않은 선택 입력은 건너뛴 것으로 본다.
        updated["assumptions"].append({"key": question["key"], "reason": "user_skipped", "default": "[작성 필요]"})
    updated["pending_questions"], updated["requests"] = [], []
    updated["state"] = "analyzing"
    return updated


def _unit_index(session: Mapping[str, Any], key: str) -> int:
    for index, unit in enumerate(session.get("units") or []):
        if unit["key"] == key:
            return index
    raise AuthoringError("AUTHORING_INPUT_INVALID", 422)


def _grounding_warnings(unit: Mapping[str, Any]) -> list[Mapping[str, Any]]:
    return [warning for warning in unit.get("warnings", []) if warning.get("code") in GROUNDING_WARNINGS]


def resume(session: Mapping[str, Any]) -> dict[str, Any]:
    """검토한 초안에서 이어 쓰되 근거 불일치가 있는 본문은 먼저 수정해야 한다."""
    if session.get("terms_review"):
        raise AuthoringError("AUTHORING_TERMS_REVIEW_REQUIRED", 409)
    if any(unit["status"] == "needs_review" and _grounding_warnings(unit) for unit in session["units"]):
        raise AuthoringError("AUTHORING_STATE_INVALID", 409)
    updated = transition(session, "generating")
    updated.update({"pause_requested": False, "pause_reason": None})
    for unit in updated["units"]:
        if unit["status"] == "needs_review":
            unit["status"] = "done"
        elif unit["status"] == "material_review":
            unit.update({"status": "pending", "material_approved": True})
        elif unit["status"] == "failed":
            unit.update({"status": "pending", "error_code": None})
        for row in unit.get("slides") or []:  # 목차 PPT 단위: 묶음 호출이 실패한 장표만 다시 쓴다
            if isinstance(row, dict) and row.get("status") == "failed":
                _pending_slide(row)
    return updated


def set_material(session: Mapping[str, Any], key: str, refs: Sequence[str]) -> dict[str, Any]:
    """사람이 확인한 자료만 남긴다. 목록에 없는 자료는 넣을 수 없다."""
    if session["state"] != "paused":
        raise AuthoringError("AUTHORING_STATE_INVALID", 409)
    updated = copy.deepcopy(dict(session))
    unit = updated["units"][_unit_index(updated, key)]
    known = {item["ref"] for item in unit.get("material", [])}
    if unit["status"] != "material_review" or not set(refs) <= known:
        raise AuthoringError("AUTHORING_INPUT_INVALID", 422)
    unit["material"] = [item for item in unit["material"] if item["ref"] in set(refs)]
    return updated


def reopen(session: Mapping[str, Any]) -> dict[str, Any]:
    """완성된 문서를 다시 열어 사람이 고치거나 소목차를 다시 쓰게 한다."""
    if session.get("mode") != "agent" or session["state"] != "completed":
        raise AuthoringError("AUTHORING_STATE_INVALID", 409)
    updated = copy.deepcopy(dict(session))
    updated.update({"state": "paused", "pause_requested": False, "pause_reason": "user"})
    return updated


def redo_unit(session: Mapping[str, Any], key: str) -> dict[str, Any]:
    """소목차 하나만 다시 쓴다. 사람이 고정한 소목차는 덮어쓰지 않는다."""
    if session["state"] != "paused":
        raise AuthoringError("AUTHORING_STATE_INVALID", 409)
    updated = copy.deepcopy(dict(session))
    unit = updated["units"][_unit_index(updated, key)]
    if unit["locked"]:
        raise AuthoringError("AUTHORING_INPUT_INVALID", 422)
    unit.update({"status": "pending", "paragraphs": [], "summary": "", "terms": [], "open_items": [], "warnings": [], "error_code": None})
    for row in unit.get("slides") or []:  # 목차 PPT 단위: 기획은 두고 장표를 모두 다시 쓴다
        _pending_slide(row)
    _allow_terms_recheck(updated, {key})
    return updated


def _pending_slide(row: dict[str, Any]) -> None:
    row.pop("values", None)  # 장표(sheet)는 그대로 두고 칸 글만 다시 쓴다
    row.update({"status": "pending", "slide": None, "flags": [f for f in row.get("flags") or [] if f == "STORYLINE_FALLBACK"]})


def _slide_unit(session: Mapping[str, Any], key: str) -> tuple[dict[str, Any], dict[str, Any]]:
    """(복사한 세션, 그 안의 목차 PPT 단위). 멈춤 상태·잠기지 않은 장표 단위만."""
    if session["state"] != "paused":
        raise AuthoringError("AUTHORING_STATE_INVALID", 409)
    updated = copy.deepcopy(dict(session))
    unit = updated["units"][_unit_index(updated, key)]
    if unit.get("locked") or "target_slides" not in unit:
        raise AuthoringError("AUTHORING_INPUT_INVALID", 422)
    return updated, unit


def redo_slide(session: Mapping[str, Any], key: str, slide_no: int) -> dict[str, Any]:
    """목차 PPT 단위의 장표 하나만 다시 쓴다(기획 헤드라인·유형은 그대로). 이어 쓰기가 그 장표만 쓴다."""
    updated, unit = _slide_unit(session, key)
    row = next((row for row in unit.get("slides") or [] if row.get("slide_no") == slide_no), None)
    if row is None or isinstance(slide_no, bool):
        raise AuthoringError("AUTHORING_INPUT_INVALID", 422)
    _pending_slide(row)
    unit.update({"status": "pending", "error_code": None})
    return updated


def replan_unit(session: Mapping[str, Any], key: str) -> dict[str, Any]:
    """목차 PPT 단위를 다시 기획한다: 기획·장표·문단을 비워 이어 쓰기가 기획부터 다시 한다."""
    updated, unit = _slide_unit(session, key)
    unit.update({"status": "pending", "storyline": [], "slides": [], "paragraphs": [], "summary": "", "terms": [], "open_items": [],
                 "warnings": [], "error_code": None})
    return updated


def edit_unit(session: Mapping[str, Any], key: str, paragraphs: Sequence[str]) -> dict[str, Any]:
    """사람이 고친 본문은 기준값으로 고정한다. 이후 LLM이 덮어쓰지 않는다."""
    if session["state"] != "paused":
        raise AuthoringError("AUTHORING_STATE_INVALID", 409)
    texts = [text.strip() for text in paragraphs if isinstance(text, str) and text.strip()]
    if not texts or len(texts) > 40 or any(len(text) > 4000 for text in texts):
        raise AuthoringError("AUTHORING_INPUT_INVALID", 422)
    updated = copy.deepcopy(dict(session))
    unit = updated["units"][_unit_index(updated, key)]
    if "target_slides" in unit:  # 목차 PPT 단위: 문단을 고쳐도 덱(slides에서 조립)에 반영되지 않는다 → 다시 쓰기·다시 기획만(최종 검토 M1)
        raise AuthoringError("AUTHORING_INPUT_INVALID", 422)
    original = [paragraph["text"] for paragraph in unit["paragraphs"]]
    for warning in _grounding_warnings(unit):
        path = warning.get("path") or ""
        match = re.search(r"\.p(\d+)$", path)
        index = int(match[1]) if match else len(original)
        if texts == original or (index < len(original) and original[index] in texts):
            raise AuthoringError("AUTHORING_INPUT_INVALID", 422)
    if texts != original:
        _allow_terms_recheck(updated, {key})
    unit.update({"status": "done", "locked": True, "error_code": None, "paragraphs": [{"text": text, "refs": [], "origin": "user"} for text in texts],
                 "summary": " ".join(texts)[:300], "warnings": []})
    return updated


def _allow_terms_recheck(session: dict[str, Any], edited: set[str]) -> None:
    # 한쪽 문장을 고치면 여러 소목차 사이의 충돌이 함께 해소될 수 있으므로 본문 전체를 다시 검사한다.
    if any(item["unit_key"] in edited for item in session.get("terms_review", [])):
        session.pop("terms_review")


def _changed(unit: Mapping[str, Any], item: Mapping[str, Any]) -> bool:
    return any(field in item and item[field] != unit[field] for field in ("title", "purpose", "target_chars"))


def outline_impact(session: Mapping[str, Any], change: Sequence[Mapping[str, Any]]) -> list[str]:
    """바뀐 소목차 중 사람이 고정하지 않고 이미 쓴 것을 돌려준다. 이 목록을 보여 주고 확정받는다."""
    known = {unit["key"]: unit for unit in session["units"]}
    return [item["key"] for item in change if item.get("key") in known and _changed(known[item["key"]], item)
            and not known[item["key"]]["locked"] and known[item["key"]]["status"] != "pending"]


def apply_outline(session: Mapping[str, Any], change: Sequence[Mapping[str, Any]]) -> dict[str, Any]:
    """사람이 구조를 바꾸면 영향받는 소목차만 다시 대기로 돌린다."""
    if session["state"] != "paused":
        raise AuthoringError("AUTHORING_STATE_INVALID", 409)
    known = {unit["key"]: unit for unit in session["units"]}
    keys = [item.get("key") for item in change]
    if not change or len(change) > 60 or len(set(keys)) != len(keys) or any(key not in known for key in keys):
        raise AuthoringError("AUTHORING_INPUT_INVALID", 422)
    affected = set(outline_impact(session, change))
    updated = copy.deepcopy(dict(session))
    units = []
    for item in change:
        unit = copy.deepcopy(known[item["key"]])
        title = item.get("title", unit["title"])
        purpose = item.get("purpose", unit["purpose"])
        size = item.get("target_chars", unit["target_chars"])
        if not isinstance(title, str) or not title.strip() or len(title) > 120 or not isinstance(purpose, str) or len(purpose) > 300 or type(size) is not int or not 100 <= size <= 2400:
            raise AuthoringError("AUTHORING_INPUT_INVALID", 422)
        unit.update({"title": title.strip(), "purpose": purpose, "target_chars": size})
        if unit["key"] in affected:
            unit.update({"status": "pending", "paragraphs": [], "summary": "", "terms": [], "open_items": [], "warnings": [], "error_code": None})
        units.append(unit)
    updated["units"] = units
    _allow_terms_recheck(updated, affected | (set(known) - set(keys)))
    return updated


# 잠긴 단위를 새 목차 자리로 옮길 때 새 목차에서 가져오는 필드(내용·분량은 사람이 고정한 그대로 둔다)
_LOCKED_PLACE = ("key", "section_key", "section_title", "title", "purpose", "outline_key", "part", "parts")


def _tree_units(session: Mapping[str, Any], outline: Sequence[Mapping[str, Any]]) -> tuple[list[dict[str, Any]], int, dict[str, int], int, list[dict[str, Any]], list[str]]:
    """목차 세션의 새 목차를 정리하고 저장된 형식·목표로 다시 나눈다. (목차, next_key, 잎 쪽수, 실제 목표, 작성 단위, 잃는 잠긴 단위 키).
    바뀌지 않은 잎의 단위는 outline_units가 그대로 두고, 잠긴 단위는 같은 잎·같은 부분이 남아 있으면 내용을 유지한다.
    잠긴 단위의 잎·부분이 없어지거나 PPT 잎의 장수가 바뀌면 그 단위는 지키지 않는다(잠금을 풀고 바꾼 장수대로 다시 쓴다).
    사람이 고친 내용을 잃으므로 확인 목록(removed_locked)에 따로 보인다."""
    meta = session.get("outline_meta")
    formats = session.get("output_formats") or []
    if not isinstance(meta, Mapping) or len(formats) != 1 or formats[0] not in FORMAT_UNIT:
        raise AuthoringError("AUTHORING_INPUT_INVALID", 422)
    fmt = formats[0]
    cleaned, next_key = validate_outline(outline, previous=session.get("outline") or [], next_key=int(meta.get("next_key") or 1))
    target = session.get("target_pages")
    alloc, actual = session_allocate(cleaned, meta, fmt, target if isinstance(target, int) and not isinstance(target, bool) else None)
    previous = session.get("units") or []
    scale = session.get("source_scale")
    units = outline_units(cleaned, alloc, fmt=fmt, previous_units=previous,
                          scale=scale if isinstance(scale, (int, float)) and not isinstance(scale, bool) else 1.0)
    locked = {(unit.get("outline_key"), unit.get("part")): unit for unit in previous if unit.get("locked") and unit.get("outline_key")}
    kept_keys: set[str] = set()
    for index, unit in enumerate(units):
        old = locked.get((unit["outline_key"], unit["part"]))
        if old is not None and (fmt != "pptx" or old.get("target_slides") == unit.get("target_slides")):
            kept = copy.deepcopy(dict(old))
            kept.update({field: unit[field] for field in _LOCKED_PLACE})
            units[index] = kept
            kept_keys.add(old["key"])
    removed_locked = [unit["key"] for unit in previous if unit.get("locked") and unit["key"] not in kept_keys]
    return cleaned, next_key, alloc, actual, units, removed_locked


def _tree_affected(previous: Sequence[Mapping[str, Any]], units: Sequence[Mapping[str, Any]]) -> list[str]:
    after = {unit["key"]: unit for unit in units}
    return [unit["key"] for unit in previous if not unit.get("locked") and unit.get("status") != "pending"
            and (unit["key"] not in after or after[unit["key"]].get("status") == "pending")]


def outline_tree_preview(session: Mapping[str, Any], outline: Sequence[Mapping[str, Any]]) -> dict[str, list[str]]:
    """확인 목록: affected = 다시 쓸 잠기지 않은 단위, removed_locked = 지워지거나 잠금이 풀려 다시 쓰이는 잠긴(사람이 고친) 단위."""
    _, _, _, _, units, removed_locked = _tree_units(session, outline)
    return {"affected": _tree_affected(session.get("units") or [], units), "removed_locked": removed_locked}


def outline_tree_impact(session: Mapping[str, Any], outline: Sequence[Mapping[str, Any]]) -> list[str]:
    """목차 세션(WO-N12): 이미 쓴(대기 아님) 잠기지 않은 단위 중 잎이 지워졌거나 제목·쪽수·1단계 상위가 바뀌어 다시 쓸 단위 키.
    잃는 잠긴 단위는 outline_tree_preview의 removed_locked."""
    return outline_tree_preview(session, outline)["affected"]


def apply_outline_tree(session: Mapping[str, Any], outline: Sequence[Mapping[str, Any]]) -> dict[str, Any]:
    """목차 세션(WO-N12)을 멈춘 상태에서 목차째 바꾼다. 바뀐 잎만 대기(PPT는 기획부터)로 두고 나머지는 그대로 둔다.
    요구사항 연결은 다음 작성 작업이 다시 한다(requirements_for = None)."""
    if session["state"] != "paused":
        raise AuthoringError("AUTHORING_STATE_INVALID", 409)
    cleaned, next_key, alloc, actual, units, removed_locked = _tree_units(session, outline)
    previous = session.get("units") or []
    affected = set(_tree_affected(previous, units))
    removed = {unit["key"] for unit in previous} - {unit["key"] for unit in units}
    updated = copy.deepcopy(dict(session))
    updated.update({"outline": cleaned, "outline_meta": {**updated["outline_meta"], "next_key": next_key, "requirements_for": None},
                    "outline_alloc": alloc, "target_pages": actual, "units": units,
                    "plan": {**updated.get("plan", {}), "sections": plan_from_outline(cleaned)}})
    _allow_terms_recheck(updated, affected | removed | set(removed_locked))
    return updated


def unresolved_inputs(assumptions: Sequence[Mapping[str, Any]]) -> list[str]:
    # 건너뛴 학습 문서·문서 템플릿·목차 파일은 본문에 채울 내용이 아니므로 미결 항목으로 남기지 않는다.
    return [f"{INPUT_NAMES.get(item['key'], item['key'])}: [작성 필요]" for item in assumptions if item.get("default") == "[작성 필요]" and item.get("key") not in INJECTED_INPUTS]


def validate_review_edit(requirements: Sequence[Mapping[str, Any]]) -> list[dict[str, Any]]:
    """사용자가 수정한 요구사항 목록을 정규화·검증한다."""
    if not isinstance(requirements, (list, tuple)) or len(requirements) > MAX_REQUIREMENTS:
        raise AuthoringError("AUTHORING_INPUT_INVALID", 422)
    cleaned, seen = [], set()
    for index, req in enumerate(requirements, 1):
        text = req.get("text") if isinstance(req, Mapping) else None
        if not isinstance(text, str) or not text.strip() or len(text) > 1000:
            raise AuthoringError("AUTHORING_INPUT_INVALID", 422)
        rid = str(req.get("id") or f"REQ-{index:03d}")
        if not _ID.fullmatch(rid) or rid in seen:
            raise AuthoringError("AUTHORING_INPUT_INVALID", 422)
        seen.add(rid)
        cleaned.append({"id": rid, "text": text.strip(), "mandatory": bool(req.get("mandatory", True)), "category": str(req.get("category", ""))[:60],
                        "refs": [r for r in req.get("refs", []) if isinstance(r, str)][:8],
                        **({"source_name": str(req["source_name"])[:255]} if req.get("source_name") else {})})
    return cleaned
