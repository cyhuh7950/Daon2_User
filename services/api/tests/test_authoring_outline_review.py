"""WO-N12 작업 3: 확인 단계에서 목차·목표 분량을 확정하면 서버가 쪽수를 나눠 작성 단위를 만든다."""
from __future__ import annotations

import copy

import pytest

from daon2_user_api.authoring import session as S
from daon2_user_api.authoring.outline import NO_EXCLUDES, plan_from_outline
from daon2_user_api.authoring.service import AuthoringService
from daon2_user_api.authoring.templates import AuthoringError, TemplateRegistry
from daon2_user_api.studio_workspace import StudioContext

CTX = StudioContext("tenant-1", "workspace-1", "actor-1", "trace-1", "policy-1", "notebook-1")
REGISTRY = TemplateRegistry()

OUTLINE = [
    {"key": "o1", "level": 1, "title": "사업 이해", "pages": None, "source": "rfp", "rfp_ref": "r1"},
    {"key": "o2", "level": 2, "title": "사업 배경", "pages": None, "source": "rfp"},
    {"key": "o3", "level": 1, "title": "기술 부문", "pages": None, "source": "rfp", "rfp_ref": "r2"},
    {"key": "o4", "level": 2, "title": "시스템 구성", "pages": None, "source": "rfp"},
    {"key": "o5", "level": 2, "title": "보안 대책", "pages": None, "source": "rfp"},
    {"key": "o6", "level": 1, "title": "사업 관리", "pages": None, "source": "rfp", "rfp_ref": "r3"},
]
RFP_OUTLINE = [{"key": "r1", "level": 1, "title": "사업 이해", "pages": None, "score": 10},
               {"key": "r2", "level": 1, "title": "기술 부문", "pages": None, "score": 60},
               {"key": "r3", "level": 1, "title": "사업 관리", "pages": None, "score": 30}]
REQUIREMENTS = [{"id": "R-001", "text": "보안 대책을 제시해야 한다.", "category": "보안", "source": "요구서.pdf", "locator": "1"},
                {"id": "R-002", "text": "일정 관리 방안을 제시해야 한다.", "category": "관리", "source": "요구서.pdf", "locator": "2"}]


class FakeStudio:
    def __init__(self, session):
        self.session, self.revision, self.applied = session, 1, []

    def latest_content(self, context, output_id):
        return self.revision, "completed", copy.deepcopy(self.session)

    def source_version_filenames(self, context, version_ids):
        return {}

    def authoring_apply(self, context, output_id, expected_revision, mutate, *, enqueue_step=None, source_version_ids=(), reference_version_ids=()):
        assert expected_revision == self.revision
        self.session = mutate(copy.deepcopy(self.session))
        self.revision += 1
        self.applied.append(enqueue_step)
        return {"revision_no": self.revision, "state": self.session["state"], "queued": enqueue_step is not None}


def outline_session(fmt="pptx", *, page_limit=None, outline=OUTLINE, excludes=None, target_pages=None):
    template = REGISTRY.get("rfp_response_proposal")
    session = S.new_session(template, mode="agent", notebook_references=True, target_pages=target_pages)
    session.update({"state": "review", "requirements": copy.deepcopy(REQUIREMENTS), "output_formats": [fmt], "units": [],
                    "outline": copy.deepcopy(outline),
                    "outline_meta": {"origin": "rfp", "page_limit": page_limit, "excludes": dict(excludes or NO_EXCLUDES),
                                     "rfp_outline": copy.deepcopy(RFP_OUTLINE), "warnings": [], "next_key": 7, "requirements_for": None},
                    "plan": {"sections": plan_from_outline(outline), "assumptions": []}})
    return session


def old_session():
    """배포 전 세션: 목차(outline_meta)가 없고 장(plan_sections)·작성 단위로 확정한다."""
    template = REGISTRY.get("rfp_response_proposal")
    session = S.new_session(template, mode="agent", notebook_references=True)
    units = [{"key": "approach__u1", "section_key": "approach", "section_title": "수행 방안", "title": "단계별 수행", "purpose": "",
              "target_chars": 1500, "status": "pending", "paragraphs": [], "material_refs": [], "warnings": [], "summary": ""},
             {"key": "approach__u2", "section_key": "approach", "section_title": "수행 방안", "title": "산출물", "purpose": "",
              "target_chars": 1500, "status": "pending", "paragraphs": [], "material_refs": [], "warnings": [], "summary": ""},
             {"key": "schedule__u1", "section_key": "schedule", "section_title": "추진 일정", "title": "일정", "purpose": "",
              "target_chars": 1500, "status": "pending", "paragraphs": [], "material_refs": [], "warnings": [], "summary": ""}]
    session.update({"state": "review", "requirements": copy.deepcopy(REQUIREMENTS), "output_formats": ["docx"], "units": units,
                    "plan": {"sections": [{"key": "approach", "title": "수행 방안", "purpose": "", "knowledge_refs": [], "requirement_ids": ["R-001"]},
                                          {"key": "schedule", "title": "추진 일정", "purpose": "", "knowledge_refs": [], "requirement_ids": []}],
                             "assumptions": []}})
    return session


def service_for(session):
    studio = FakeStudio(session)
    return AuthoringService(studio, REGISTRY), studio


def review(service, studio, **kwargs):
    options = {"requirements": None, "plan_sections": None, "output_formats": None, "confirm": False, **kwargs}
    return service.review(CTX, "sv2-x", studio.revision, **options)


def leaf_pages(units):
    seen = {}
    for unit in units:
        seen[unit["outline_key"]] = unit.get("target_slides")
    return seen


def test_review_confirms_outline_and_builds_ppt_units():
    service, studio = service_for(outline_session("pptx"))
    review(service, studio, target_pages=20, confirm=True)
    saved = studio.session
    assert studio.applied == ["generate"]
    assert saved["state"] == "generating"
    # 고정 쪽 = 표지 1 + 목차 1 + 장 구분 3 = 5 → 본문 15장
    assert saved["target_pages"] == 20
    assert sum(saved["outline_alloc"].values()) == 15
    assert set(saved["outline_alloc"]) == {"o2", "o4", "o5", "o6"}
    assert [unit["outline_key"] for unit in saved["units"]] == ["o2", "o4", "o5", "o6"]
    assert sum(unit["target_slides"] for unit in saved["units"]) == 15
    assert [unit["key"] for unit in saved["units"]] == ["o1__u201", "o3__u401", "o3__u501", "o6__u601"]
    # 배점(사업 이해 10, 기술 부문 60, 사업 관리 30)에 따라 나눈다 — 기술 부문 아래 잎이 더 많다
    assert saved["outline_alloc"]["o4"] + saved["outline_alloc"]["o5"] > saved["outline_alloc"]["o2"]
    assert saved["plan"]["sections"] == plan_from_outline(saved["outline"])
    # 남은 요구사항을 첫 장에 몰지 않는다(연결은 작업 4)
    assert all(section["requirement_ids"] == [] for section in saved["plan"]["sections"])


def test_review_confirms_outline_docx_units():
    outline = copy.deepcopy(OUTLINE)
    outline[1]["pages"] = 6
    service, studio = service_for(outline_session("docx", outline=outline))
    review(service, studio, target_pages=14, confirm=True)
    saved = studio.session
    assert saved["outline_alloc"]["o2"] == 6
    keys = [unit["key"] for unit in saved["units"]]
    # 워드 6쪽 = 6,000자(쪽당 1,000자) → 3부분
    assert keys[:3] == ["o1__u201", "o1__u202", "o1__u203"]
    assert all("target_slides" not in unit for unit in saved["units"])
    assert saved["target_pages"] == 1 + 1 + sum(saved["outline_alloc"].values())


def test_review_rejects_bad_outline():
    service, studio = service_for(outline_session())
    bad = [{"key": "o1", "level": 1, "title": "사업 이해", "pages": None}, {"key": "o2", "level": 3, "title": "건너뜀", "pages": None}]
    for outline in (bad, [], [{"key": "o1", "level": 1, "title": " ", "pages": None}], [{"key": "o1", "level": 1, "title": "가", "pages": 0}]):
        with pytest.raises(AuthoringError, match="AUTHORING_INPUT_INVALID"):
            review(service, studio, outline=outline, confirm=True)
    with pytest.raises(AuthoringError, match="AUTHORING_INPUT_INVALID"):
        review(service, studio, target_pages=301)
    assert studio.applied == []


def test_review_draft_outline_saved_without_confirm():
    service, studio = service_for(outline_session())
    edited = copy.deepcopy(OUTLINE)
    edited[1]["title"] = "추진 배경"
    edited.append({"level": 2, "title": "위험 관리", "pages": 2})
    review(service, studio, outline=edited, target_pages=30)
    saved = studio.session
    assert studio.applied == [None]
    assert saved["state"] == "review"
    assert saved["target_pages"] == 30
    assert saved["units"] == []
    assert "outline_alloc" not in saved
    assert saved["outline"][1] == {"key": "o2", "level": 2, "title": "추진 배경", "pages": None, "source": "user"}
    assert saved["outline"][-1]["key"] == "o7" and saved["outline"][-1]["source"] == "user"
    assert saved["outline_meta"]["next_key"] == 8
    assert saved["plan"]["sections"] == plan_from_outline(saved["outline"])
    # 다시 확정하면 저장된 목차·목표로 단위를 만든다
    review(service, studio, confirm=True)
    assert [unit["outline_key"] for unit in studio.session["units"]] == ["o2", "o4", "o5", "o7"]
    assert studio.session["outline_alloc"]["o7"] == 2


def test_review_target_defaults_to_rfp_page_limit():
    service, studio = service_for(outline_session("pptx", page_limit=40, excludes={"cover": True, "toc": True, "divider": True}))
    review(service, studio, confirm=True)
    saved = studio.session
    assert saved["target_pages"] == 40
    assert sum(saved["outline_alloc"].values()) == 40
    # 목표가 고정 쪽 + 잎 수보다 작으면 서버가 올린 목표를 저장한다
    service, studio = service_for(outline_session("pptx"))
    review(service, studio, target_pages=4, confirm=True)
    assert studio.session["target_pages"] == 5 + 4
    assert studio.session["outline_alloc"] == {"o2": 1, "o4": 1, "o5": 1, "o6": 1}


def test_review_outline_too_large():
    service, studio = service_for(outline_session("docx"))
    big = [{"key": "o1", "level": 1, "title": "본문", "pages": None}] + [
        {"key": f"o{n}", "level": 2, "title": f"항목 {n}", "pages": 300} for n in range(2, 7)]
    with pytest.raises(AuthoringError, match="AUTHORING_OUTLINE_TOO_LARGE"):
        review(service, studio, outline=big, confirm=True)
    many = [{"level": 1, "title": f"장 {n}", "pages": None} for n in range(401)]
    with pytest.raises(AuthoringError, match="AUTHORING_OUTLINE_TOO_LARGE"):
        review(service, studio, outline=many)
    assert studio.applied == []


def test_view_has_outline_and_estimate():
    service, studio = service_for(outline_session("pptx", page_limit=20))
    data = service.get(CTX, "sv2-x")
    assert data["outline"] == OUTLINE
    assert data["outline_meta"]["page_limit"] == 20
    assert data["outline_alloc"] is None and data["progress"] is None
    estimate = data["outline_estimate"]
    assert estimate["format"] == "pptx"
    assert estimate["target_pages"] == 20 and estimate["requested_pages"] == 20 and estimate["raised"] is False
    assert estimate["pages"] == 20 and sum(estimate["alloc"].values()) == 15
    assert estimate["units"] == 4
    assert estimate["calls"] == 4 + 2 * sum(-(-pages // 3) for pages in estimate["alloc"].values())
    batches = sum(-(-pages // 3) for pages in estimate["alloc"].values())
    assert estimate["minutes"] == -(-(len(estimate["alloc"]) * 40 + batches * 20) // 60)  # 기획 40초·묶음 20초
    # 목표가 너무 작으면 올린 목표를 보여 준다
    review(service, studio, target_pages=4)
    estimate = service.get(CTX, "sv2-x")["outline_estimate"]
    assert estimate["requested_pages"] == 4 and estimate["target_pages"] == 9 and estimate["raised"] is True
    # 형식이 정해지지 않았으면 pptx로 셈한다
    session = outline_session("docx")
    session["output_formats"] = ["docx", "pptx"]
    service, studio = service_for(session)
    assert service.get(CTX, "sv2-x")["outline_estimate"]["format"] == "pptx"
    # 목차가 없는 세션에는 예상이 없다
    service, studio = service_for(old_session())
    data = service.get(CTX, "sv2-x")
    assert data["outline"] is None and "outline_estimate" not in data


def test_non_outline_review_target_scales_units():
    service, studio = service_for(old_session())
    with pytest.raises(AuthoringError, match="AUTHORING_INPUT_INVALID"):
        review(service, studio, target_pages=71, confirm=True)
    review(service, studio, target_pages=2, confirm=True)
    saved = studio.session
    assert saved["target_pages"] == 2
    assert sum(unit["target_chars"] for unit in saved["units"]) == 2 * 1500
    assert "outline_alloc" not in saved


def test_old_session_review_unchanged():
    service, studio = service_for(old_session())
    sections = [{"key": "approach", "title": "수행 방안", "requirement_ids": ["R-001"]}]
    review(service, studio, plan_sections=sections, confirm=True)
    saved = studio.session
    assert [section["key"] for section in saved["plan"]["sections"]] == ["approach"]
    # 남은 요구사항은 지금처럼 첫 장에 붙는다
    assert saved["plan"]["sections"][0]["requirement_ids"] == ["R-001", "R-002"]
    assert [unit["key"] for unit in saved["units"]] == ["approach__u1", "approach__u2"]
    assert "outline" not in saved and "outline_alloc" not in saved
    assert saved["target_pages"] is None


def test_outline_on_non_outline_session_rejected():
    service, studio = service_for(old_session())
    with pytest.raises(AuthoringError, match="AUTHORING_INPUT_INVALID"):
        review(service, studio, outline=copy.deepcopy(OUTLINE), confirm=True)
    assert studio.applied == []


# ── WO-N12 작업 10: 멈춘 상태에서 목차 바꾸기 ──────────────────────────────────

PINNED = [{**item, "pages": pages} for item, pages in zip(OUTLINE, (None, 3, None, 5, 4, 3))]  # 잎 합 15 + 고정 5 = 20


def _written(unit):
    unit.update({"status": "done", "paragraphs": [{"text": f"{unit['title']} 본문", "refs": [], "origin": "llm"}], "summary": unit["title"]})
    if "target_slides" in unit:
        unit["storyline"] = [{"slide_no": n, "headline": f"{unit['title']} {n}", "type": "cards", "purpose": "", "needs": "",
                              "status": "done", "slide": {"visual": "cards"}, "flags": []} for n in range(1, unit["target_slides"] + 1)]
        unit["slides"] = copy.deepcopy(unit["storyline"])
    return unit


def paused_outline(fmt="pptx", outline=PINNED, target_pages=20, reason="cancelled"):
    service, studio = service_for(outline_session(fmt, outline=outline))
    review(service, studio, target_pages=target_pages, confirm=True)
    session = studio.session
    for unit in session["units"]:
        _written(unit)
    session.update({"state": "paused", "pause_requested": False, "pause_reason": reason,
                    "outline_meta": {**session["outline_meta"], "requirements_for": "signature-before"}})
    studio.session, studio.applied = session, []
    return service, studio


def change_outline(service, studio, outline, *, confirm):
    return service.outline(CTX, "sv2-x", studio.revision, None, outline=outline, confirm=confirm)


def test_outline_change_while_paused_resets_only_changed_leaves():
    service, studio = paused_outline()
    before = copy.deepcopy(studio.session)
    changed = copy.deepcopy(before["outline"])
    changed[3]["title"] = "시스템 구성 방안"  # o4 제목
    changed[5]["pages"] = 4  # o6 쪽수
    del changed[4]  # o5 지움
    preview = change_outline(service, studio, changed, confirm=False)
    assert preview["applied"] is False
    assert sorted(preview["affected"]) == ["o3__u401", "o3__u501", "o6__u601"]
    assert studio.session == before and studio.applied == []

    result = change_outline(service, studio, changed, confirm=True)
    saved = studio.session
    assert result["applied"] is True and studio.applied == [None]  # 이어 쓰기는 작성자가 누른다
    assert saved["state"] == "paused"
    by_key = {unit["key"]: unit for unit in saved["units"]}
    assert list(by_key) == ["o1__u201", "o3__u401", "o6__u601"]
    old = {unit["key"]: unit for unit in before["units"]}
    assert by_key["o1__u201"] == old["o1__u201"]  # 바뀌지 않은 잎은 내용 그대로
    for key in ("o3__u401", "o6__u601"):  # 바뀐 PPT 잎은 기획부터
        assert by_key[key]["status"] == "pending"
        assert by_key[key]["storyline"] == [] and by_key[key]["slides"] == [] and by_key[key]["paragraphs"] == []
    assert by_key["o3__u401"]["title"] == "시스템 구성 방안"
    assert by_key["o6__u601"]["target_slides"] == 4
    assert saved["outline_alloc"] == {"o2": 3, "o4": 5, "o6": 4}
    assert saved["target_pages"] == 5 + 12
    assert saved["outline_meta"]["requirements_for"] is None
    assert saved["plan"]["sections"] == plan_from_outline(saved["outline"])
    assert [item["key"] for item in saved["outline"]] == ["o1", "o2", "o3", "o4", "o6"]


def test_outline_change_keeps_locked_unit():
    service, studio = paused_outline("docx", target_pages=None)
    locked_key = next(unit["key"] for unit in studio.session["units"] if unit["outline_key"] == "o4")
    for unit in studio.session["units"]:
        if unit["key"] == locked_key:
            unit.update({"locked": True, "paragraphs": [{"text": "사람이 고친 본문", "refs": [], "origin": "user"}]})
    changed = copy.deepcopy(studio.session["outline"])
    changed[3]["title"] = "시스템 구성 방안"
    preview = change_outline(service, studio, changed, confirm=False)
    assert locked_key not in preview["affected"]
    assert preview["affected"]  # 같은 잎의 잠기지 않은 다른 부분은 다시 쓴다
    change_outline(service, studio, changed, confirm=True)
    unit = next(unit for unit in studio.session["units"] if unit["key"] == locked_key)
    assert unit["locked"] is True and unit["status"] == "done"
    assert unit["paragraphs"] == [{"text": "사람이 고친 본문", "refs": [], "origin": "user"}]
    assert unit["title"] == "시스템 구성 방안"


def test_outline_add_leaf_creates_pending_unit_and_remaps():
    service, studio = paused_outline()
    before = {unit["key"]: unit for unit in studio.session["units"]}
    changed = copy.deepcopy(studio.session["outline"])
    changed.insert(2, {"level": 3, "title": "추진 배경", "pages": 3})  # o2 아래 새 잎 → o2는 상위가 된다
    changed.insert(6, {"level": 2, "title": "품질 관리", "pages": 2})  # 기술 부문 끝에 새 잎
    preview = change_outline(service, studio, changed, confirm=False)
    assert preview["affected"] == ["o1__u201"]
    change_outline(service, studio, changed, confirm=True)
    saved = studio.session
    keys = [unit["key"] for unit in saved["units"]]
    assert keys == ["o1__u701", "o3__u401", "o3__u501", "o3__u801", "o6__u601"]
    assert saved["outline"][2]["key"] == "o7" and saved["outline"][6]["key"] == "o8"
    assert saved["outline_meta"]["next_key"] == 9
    new = {unit["key"]: unit for unit in saved["units"]}
    assert new["o1__u701"]["status"] == "pending" and new["o1__u701"]["target_slides"] == 3
    assert new["o3__u801"]["status"] == "pending" and new["o3__u801"]["section_key"] == "o3"
    assert new["o3__u401"] == before["o3__u401"] and new["o6__u601"] == before["o6__u601"]
    assert saved["outline_meta"]["requirements_for"] is None  # 다음 작업이 요구사항을 다시 잇는다
    assert saved["plan"]["sections"] == plan_from_outline(saved["outline"])
    assert saved["outline_alloc"]["o7"] == 3 and "o2" not in saved["outline_alloc"]


def test_outline_change_requires_paused():
    service, studio = paused_outline()
    changed = copy.deepcopy(studio.session["outline"])
    changed[3]["title"] = "시스템 구성 방안"
    for state in ("generating", "completed", "review"):
        studio.session["state"] = state
        with pytest.raises(AuthoringError, match="AUTHORING_STATE_INVALID"):
            change_outline(service, studio, changed, confirm=True)
    with pytest.raises(AuthoringError, match="AUTHORING_STATE_INVALID"):
        S.apply_outline_tree({**studio.session, "state": "generating"}, changed)
    assert studio.applied == []
    # 목차가 없는 세션에 outline을 보내면 422
    old = old_session()
    old.update({"state": "paused"})
    service, studio = service_for(old)
    with pytest.raises(AuthoringError, match="AUTHORING_INPUT_INVALID"):
        change_outline(service, studio, OUTLINE, confirm=False)


def test_outline_body_requires_exactly_one():
    from pydantic import ValidationError

    from daon2_user_api.studio_v2_routes import OutlineBody

    assert OutlineBody(expected_revision=1, units=[{"key": "a__u1"}]).outline is None
    assert OutlineBody(expected_revision=1, outline=[{"level": 1, "title": "가"}]).units is None
    for bad in ({}, {"units": [{"key": "a__u1"}], "outline": [{"level": 1, "title": "가"}]}, {"outline": [{}] * 401}, {"units": [{}] * 61}):
        with pytest.raises(ValidationError):
            OutlineBody(expected_revision=1, **bad)
    service, studio = paused_outline()
    with pytest.raises(AuthoringError, match="AUTHORING_INPUT_INVALID"):
        service.outline(CTX, "sv2-x", studio.revision, None, confirm=False)
    with pytest.raises(AuthoringError, match="AUTHORING_INPUT_INVALID"):
        service.outline(CTX, "sv2-x", studio.revision, [{"key": "o1__u201"}], outline=studio.session["outline"], confirm=False)


def test_old_units_outline_change_unchanged():
    old = old_session()
    old.update({"state": "paused"})
    for unit in old["units"]:
        unit["locked"] = False
    old["units"][0].update({"status": "done", "paragraphs": [{"text": "본문", "refs": [], "origin": "llm"}]})
    change = [{"key": "approach__u1", "title": "단계별 수행 방안"}, {"key": "schedule__u1"}]
    expected = S.apply_outline(copy.deepcopy(old), change)
    service, studio = service_for(old)
    preview = service.outline(CTX, "sv2-x", studio.revision, change, confirm=False)
    assert preview == {"output_id": "sv2-x", "affected": ["approach__u1"], "applied": False}
    service.outline(CTX, "sv2-x", studio.revision, change, confirm=True)
    assert studio.session == expected
    # 목차 세션에서도 units 경로는 지금 동작 그대로
    service, studio = paused_outline()
    unit_change = [{"key": unit["key"]} for unit in studio.session["units"]]
    unit_change[0]["title"] = "새 제목"
    expected = S.apply_outline(copy.deepcopy(studio.session), unit_change)
    service.outline(CTX, "sv2-x", studio.revision, unit_change, confirm=True)
    assert studio.session == expected


# ── 수정 1회차: 잠긴 단위가 사라지거나 다시 쓰이면 확인 목록(removed_locked)에 보인다 ──


def _lock(studio, key, text="사람이 고친 본문"):
    for unit in studio.session["units"]:
        if unit["key"] == key:
            unit.update({"locked": True, "paragraphs": [{"text": text, "refs": [], "origin": "user"}]})


def test_locked_unit_of_deleted_leaf_is_reported():
    for fmt in ("pptx", "docx"):
        service, studio = paused_outline(fmt)
        locked_key = next(unit["key"] for unit in studio.session["units"] if unit["outline_key"] == "o5")
        _lock(studio, locked_key)
        changed = [item for item in studio.session["outline"] if item["key"] != "o5"]
        preview = change_outline(service, studio, changed, confirm=False)
        assert preview["removed_locked"] == [locked_key]
        assert locked_key not in preview["affected"]
        result = change_outline(service, studio, changed, confirm=True)
        assert result["removed_locked"] == [locked_key]
        assert all(unit["outline_key"] != "o5" for unit in studio.session["units"])


def test_locked_docx_part_beyond_new_part_count_is_reported():
    service, studio = paused_outline("docx")
    parts = [unit for unit in studio.session["units"] if unit["outline_key"] == "o4"]
    assert len(parts) == 3  # 워드 5쪽 = 5,000자(쪽당 1,000자) → 3부분
    _lock(studio, parts[0]["key"], "첫 부분")
    _lock(studio, parts[2]["key"], "셋째 부분")
    changed = copy.deepcopy(studio.session["outline"])
    changed[3]["pages"] = 1  # 1쪽 → 1부분
    preview = change_outline(service, studio, changed, confirm=False)
    assert preview["removed_locked"] == [parts[2]["key"]]
    change_outline(service, studio, changed, confirm=True)
    kept = [unit for unit in studio.session["units"] if unit["outline_key"] == "o4"]
    assert [unit["key"] for unit in kept] == [parts[0]["key"]]
    assert kept[0]["locked"] is True and kept[0]["paragraphs"][0]["text"] == "첫 부분"


def test_locked_ppt_leaf_slide_count_change_rewrites_and_reports():
    service, studio = paused_outline("pptx")
    _lock(studio, "o3__u401")
    changed = copy.deepcopy(studio.session["outline"])
    changed[3]["pages"] = 2  # 잠긴 잎 o4 5장 → 2장
    preview = change_outline(service, studio, changed, confirm=False)
    assert preview["removed_locked"] == ["o3__u401"] and preview["affected"] == []
    change_outline(service, studio, changed, confirm=True)
    unit = next(unit for unit in studio.session["units"] if unit["key"] == "o3__u401")
    # 잠금을 풀고 바꾼 장수대로 기획부터 다시 쓴다 → 단위 장수와 outline_alloc이 맞는다
    assert unit["locked"] is False and unit["status"] == "pending" and unit["slides"] == []
    assert unit["target_slides"] == 2 == studio.session["outline_alloc"]["o4"]
    # 장수를 그대로 두고 제목만 바꾸면 잠긴 내용은 그대로
    service, studio = paused_outline("pptx")
    _lock(studio, "o3__u401")
    changed = copy.deepcopy(studio.session["outline"])
    changed[3]["title"] = "시스템 구성 방안"
    assert change_outline(service, studio, changed, confirm=False)["removed_locked"] == []


def test_unspecified_pages_redistribute_on_leaf_delete():
    # 쪽수를 정하지 않은 잎이 있으면 저장된 목표로 다시 나누므로 지운 잎의 쪽수가 다른 미지정 잎에 퍼져 그 잎도 다시 쓴다(의도된 동작).
    service, studio = paused_outline("pptx", outline=OUTLINE, target_pages=30)
    before = dict(studio.session["outline_alloc"])
    changed = [item for item in studio.session["outline"] if item["key"] != "o5"]
    preview = change_outline(service, studio, changed, confirm=False)
    change_outline(service, studio, changed, confirm=True)
    after = studio.session["outline_alloc"]
    assert studio.session["target_pages"] == 30 == sum(after.values()) + 5  # 목표 그대로, 남은 잎이 나눠 가진다
    moved = sorted(key for key in after if after[key] != before[key])
    assert moved and set(preview["affected"]) == {"o3__u501"} | {unit["key"] for unit in studio.session["units"] if unit["outline_key"] in moved}
    assert all(unit["status"] == "pending" for unit in studio.session["units"] if unit["outline_key"] in moved)


def _leaf_chars(session):
    total = {}
    for unit in session["units"]:
        total[unit["outline_key"]] = total.get(unit["outline_key"], 0) + unit["target_chars"]
    return total


def _thin_session():
    session = outline_session("docx")
    session["outline_meta"]["source_chars"] = 1000  # 근거 원문 1,000자 × 3 = 3,000자 < 기본 본문 8,000자(잎 4 × 2쪽)
    return session


def test_thin_source_estimate_and_confirm_scale_docx_units():
    service, studio = service_for(_thin_session())
    estimate = service.get(CTX, "sv2-x")["outline_estimate"]
    assert estimate["source_limited"] is True and estimate["source_chars"] == 1000
    assert estimate["pages"] == 2 + 3
    review(service, studio, confirm=True)
    saved = studio.session
    assert saved["source_scale"] == 0.375
    assert [unit["target_chars"] for unit in saved["units"]] == [750, 750, 750, 750]
    assert service.get(CTX, "sv2-x")["outline_estimate"]["pages"] == 2 + 3  # 확정 뒤에도 같은 예상


def test_thin_source_scale_kept_on_outline_change_while_paused():
    service, studio = service_for(_thin_session())
    review(service, studio, confirm=True)
    session = studio.session
    session.update({"state": "paused", "pause_requested": False, "pause_reason": "cancelled"})
    changed = copy.deepcopy(session["outline"])
    del changed[4]  # o5 지움
    change_outline(service, studio, changed, confirm=True)
    saved = studio.session
    assert saved["source_scale"] == 0.375
    assert _leaf_chars(saved) == {key: round(pages * 1000 * 0.375) for key, pages in saved["outline_alloc"].items()}


def test_author_target_or_enough_source_keeps_full_units():
    service, studio = service_for(_thin_session())
    assert "source_limited" in service.get(CTX, "sv2-x")["outline_estimate"]
    review(service, studio, target_pages=10, confirm=True)
    assert studio.session["source_scale"] == 1.0
    saved = studio.session
    assert _leaf_chars(saved) == {key: pages * 1000 for key, pages in saved["outline_alloc"].items()}
    session = outline_session("docx")
    session["outline_meta"]["source_chars"] = 50000
    service, studio = service_for(session)
    assert service.get(CTX, "sv2-x")["outline_estimate"]["source_limited"] is False
