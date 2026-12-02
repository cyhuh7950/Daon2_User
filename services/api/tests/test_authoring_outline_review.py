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
    outline[1]["pages"] = 4
    service, studio = service_for(outline_session("docx", outline=outline))
    review(service, studio, target_pages=12, confirm=True)
    saved = studio.session
    assert saved["outline_alloc"]["o2"] == 4
    keys = [unit["key"] for unit in saved["units"]]
    # 4쪽 = 6,000자 → 3부분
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
    assert estimate["minutes"] == -(-estimate["calls"] * 20 // 60)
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
