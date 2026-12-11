"""WO-N12 작업 6: 목차 세션의 근거 불일치는 멈추지 않고 flagged로 표시, 점검 탭 '확인 필요' 목록."""
from __future__ import annotations

import copy
from types import SimpleNamespace

from daon2_user_api.authoring import session as S
from daon2_user_api.authoring.outline_checks import flagged_check
from daon2_user_api.authoring.pipeline import AuthoringPipeline
from daon2_user_api.studio_context_builder import ContextPack
from test_authoring_outline_docx import REGISTRY, Llm, Reader, ctx, outline_session, run_pipeline

SMALL = [
    {"key": "o1", "level": 1, "title": "기술 부문", "pages": None, "source": "file"},
    {"key": "o2", "level": 2, "title": "시스템 구성", "pages": 1, "source": "file"},
    {"key": "o3", "level": 2, "title": "보안 대책", "pages": 1, "source": "file"},
]


class MismatchLlm(Llm):
    """첫 단위(검사 후 수정 재시도 포함)는 근거 없는 문단을 돌려주고, 이후는 정상."""

    def __init__(self, bad_title="시스템 구성"):
        super().__init__()
        self.bad_title = bad_title

    def generate(self, context, prompt, cancel_check=None):
        if prompt.schema_name != "authoring_unit":
            return super().generate(context, prompt, cancel_check)
        self.prompts.append(prompt)
        if f"[작성할 소목차] {self.bad_title}" in prompt.user or f"'{self.bad_title}' 소목차" in prompt.user:
            paragraphs = [{"text": "확인되지 않은 내용", "refs": []}]
        else:
            paragraphs = [{"text": "보안 대책" * 100, "refs": ["S1"]}]
        data = {"paragraphs": paragraphs, "open_items": [], "summary": "요약", "terms": []}
        return SimpleNamespace(data=data, usage={}, model_id="m", provider_code="CUSTOM", connection_short_code="MS")


def flagged_session():
    _, session = outline_session(SMALL)
    return session


def finished_with_flag():
    return run_pipeline(flagged_session(), MismatchLlm()).content


def test_grounding_mismatch_flags_and_continues():
    content = finished_with_flag()
    assert content["state"] == "completed" and content.get("pause_reason") is None
    statuses = [u["status"] for u in content["units"]]
    assert statuses[0] == "flagged" and statuses[1:] == ["done"] * (len(statuses) - 1)
    check = next(c for c in content["document"]["checks"] if c["id"] == "flagged_review")
    assert check["summary"] == {"items": 1}


def test_non_outline_session_mismatch_flags_and_continues():
    # 자료가 없거나 근거가 맞지 않아도 멈추지 않는다: 그 자리를 표시하고 다음 단위로 넘어간다(일반 문서 포함).
    session = flagged_session()
    session.pop("outline_meta")
    for unit in session["units"]:
        for key in ("outline_key", "part", "parts"):
            unit.pop(key, None)
    result = run_pipeline(session, MismatchLlm())
    assert result.content["state"] == "completed" and result.content.get("pause_reason") is None
    statuses = [u["status"] for u in result.content["units"]]
    assert statuses[0] == "flagged" and statuses[1:] == ["done"] * (len(statuses) - 1)
    check = next(c for c in result.content["document"]["checks"] if c["id"] == "flagged_review")
    assert check["summary"] == {"items": 1}


def test_terms_session_mismatch_flags_too():
    # 약관 템플릿도 멈추지 않고 표시만 한다
    template = REGISTRY.get("insurance_terms_draft")
    session = flagged_session()
    pipeline = AuthoringPipeline(REGISTRY, Reader(), MismatchLlm(), None, lambda *_: {})
    pipeline._gather_unit = lambda *_: []
    result = pipeline._write_unit(ctx(), session, template, session["units"][0], ContextPack((), False, 0), [])
    assert result["status"] == "flagged"


def test_resume_keeps_flagged():
    paused = {**finished_with_flag(), "state": "paused", "pause_reason": "user"}
    resumed = S.resume(paused)  # 막지 않고, 완료로 바꾸지도 않는다
    assert resumed["state"] == "generating"
    assert resumed["units"][0]["status"] == "flagged"


def test_edit_flagged_unit_clears_flag():
    reopened = S.reopen(finished_with_flag())
    edited = S.edit_unit(reopened, reopened["units"][0]["key"], ["확인한 본문입니다."])
    unit = edited["units"][0]
    assert (unit["status"], unit["locked"], unit["warnings"]) == ("done", True, [])
    assert flagged_check(edited)["items"] == []


def test_flagged_check_lists_location():
    content = finished_with_flag()
    check = flagged_check(content)
    item = check["items"][0]
    assert (check["id"], check["title"], check["status"], check["summary"]) == ("flagged_review", "확인 필요 장표", "done", {"items": 1})
    assert item["location"] == "Ⅰ-1 시스템 구성"
    assert item["slide_no"] is None and item["title"] == "시스템 구성" and item["codes"]
    slides_session = copy.deepcopy(content)
    slides_session["units"][1]["slides"] = [{"headline": "가"}, {"headline": "나", "flags": ["slide_overflow"]}]
    items = flagged_check(slides_session)["items"]
    assert [(i["location"], i["slide_no"], i["codes"]) for i in items[1:]] == [("Ⅰ-2 · 2/2", 2, ["slide_overflow"])]


def anchor_flagged_content():
    """ANCHOR_MISMATCH로 flagged됐지만 근거 번호(S1)는 붙어 있는 단위를 가진 완료 문서."""
    content = finished_with_flag()
    unit = content["units"][0]
    unit["paragraphs"] = [{"text": "목록 999건을 처리한다.", "refs": ["S1"], "origin": "new"}]
    unit["warnings"] = [{"code": "ANCHOR_MISMATCH", "path": "paragraphs.p0"}]
    return content


def test_evidence_integrity_counts_flagged_grounding_paragraph_unverified():
    from daon2_user_api.authoring.checks import evidence_integrity
    from daon2_user_api.authoring.outline_checks import flagged_paragraph_indexes

    unit = anchor_flagged_content()["units"][0]
    assert flagged_paragraph_indexes(unit) == [0]
    section = {"key": unit["key"], "title": unit["title"], "paragraphs": unit["paragraphs"], "flagged_paragraphs": [0]}
    check = evidence_integrity([section], {"S1"})
    assert check["summary"] == {"verified": 0, "unverified": 1}
    assert check["items"][0]["reason"] == "grounding_mismatch"
    assert evidence_integrity([{**section, "flagged_paragraphs": []}], {"S1"})["summary"] == {"verified": 1, "unverified": 0}


def test_pipeline_flagged_section_and_unverified_count():
    content = finished_with_flag()
    sections = content["document"]["sections"]
    assert sections[0]["flagged_paragraphs"] == []  # 자료 없음(NO_MATERIAL)은 본문 표시와 근거 없음으로 이미 드러난다
    assert "flagged_paragraphs" not in sections[1]
    integrity = next(c for c in content["document"]["checks"] if c["id"] == "evidence_integrity")
    assert integrity["summary"]["unverified"] >= 1


def test_export_appendix_lists_flagged_items_only_for_outline_sessions():
    import io
    from zipfile import ZipFile

    from daon2_user_api.authoring.export import authored_appendix, result_document
    from daon2_user_api.studio_v2_export import export_v2

    content = finished_with_flag()
    output = {"output_id": "o-1", "title": "제안서", "type_id": "authored_document", "revision": {"content": content}, "evidence": []}
    with ZipFile(io.BytesIO(export_v2("docx", output).content)) as archive:
        body = archive.read("word/document.xml").decode()
    assert "확인 필요 항목" in body and "Ⅰ-1 시스템 구성" in body
    doc = result_document(content["document"])
    with_items = authored_appendix(doc, [])
    stripped = {**doc, "checks": [c for c in doc["checks"] if c["id"] != "flagged_review"]}
    empty = {**doc, "checks": [{**c, "items": []} if c["id"] == "flagged_review" else c for c in doc["checks"]]}
    assert authored_appendix(stripped, []) == authored_appendix(empty, [])  # 항목이 없거나 점검이 없으면 예전과 같은 요소
    assert authored_appendix(stripped, []) != with_items


def test_resume_refuses_needs_review_with_grounding_warning():
    import pytest

    from daon2_user_api.authoring.templates import AuthoringError

    session = copy.deepcopy(finished_with_flag())
    session.update({"state": "paused", "pause_reason": "needs_review"})
    session["units"][0].update({"status": "needs_review", "warnings": [{"code": "ANCHOR_MISMATCH", "path": "paragraphs.p0"}]})
    with pytest.raises(AuthoringError) as error:
        S.resume(session)
    assert (error.value.code, error.value.status) == ("AUTHORING_STATE_INVALID", 409)


def test_flagged_check_merges_unit_codes_with_slide_flags():
    content = finished_with_flag()
    content["units"][0]["warnings"] = [{"code": "ANCHOR_MISMATCH"}]
    content["units"][0]["slides"] = [{"headline": "가", "flags": [{"code": "slide_overflow"}, {"note": "x"}, None]}]
    item = flagged_check(content)["items"][0]
    assert item["codes"] == ["ANCHOR_MISMATCH", "slide_overflow"] and item["slide_no"] == 1


def test_stop_preference_pauses_at_missing_evidence():
    # 사용자 설정이 「그 자리에서 멈춤」이면 예전처럼 needs_review로 멈춘다(목차 세션이어도).
    session = flagged_session()
    session["on_missing_evidence"] = "stop"
    result = run_pipeline(session, MismatchLlm())
    assert (result.content["state"], result.content["pause_reason"]) == ("paused", "needs_review")
    assert result.content["units"][0]["status"] == "needs_review"
    assert result.content["units"][1]["status"] == "pending"


def test_new_session_records_on_missing_evidence():
    template = REGISTRY.get("insurance_terms_draft")
    assert S.new_session(template, mode="agent")["on_missing_evidence"] == "continue"
    assert S.new_session(template, mode="agent", on_missing_evidence="stop")["on_missing_evidence"] == "stop"
