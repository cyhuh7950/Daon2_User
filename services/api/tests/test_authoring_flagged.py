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


def test_old_session_mismatch_still_pauses():
    session = flagged_session()
    session.pop("outline_meta")
    for unit in session["units"]:
        for key in ("outline_key", "part", "parts"):
            unit.pop(key, None)
    result = run_pipeline(session, MismatchLlm())
    assert (result.content["state"], result.content["pause_reason"]) == ("paused", "needs_review")
    assert result.content["units"][0]["status"] == "needs_review"
    assert result.content["units"][1]["status"] == "pending"


def test_terms_session_mismatch_still_pauses():
    # 약관 템플릿은 목차 세션이 되지 않는다: outline_meta가 있어도 needs_review
    template = REGISTRY.get("insurance_terms_draft")
    session = flagged_session()
    pipeline = AuthoringPipeline(REGISTRY, Reader(), MismatchLlm(), None, lambda *_: {})
    pipeline._gather_unit = lambda *_: []
    result = pipeline._write_unit(ctx(), session, template, session["units"][0], ContextPack((), False, 0), [])
    assert result["status"] == "needs_review"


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
