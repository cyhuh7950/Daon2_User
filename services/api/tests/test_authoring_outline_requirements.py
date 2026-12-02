"""WO-N12 작업 4: RFP 요구사항·배점을 작성자 목차의 잎에 잇고, 필수 섹션 점검을 목차 기준으로 한다."""
from __future__ import annotations

import copy
from types import SimpleNamespace

from daon2_user_api.authoring import session as S
from daon2_user_api.authoring.outline import NO_EXCLUDES, leaves, lexical_requirement_map, outline_labels, outline_ruleset_draft, \
    outline_signature, plan_from_outline, requirement_leaves, requirement_map_prompt, validate_requirement_map
from daon2_user_api.authoring.outline_checks import rfp_missing_check, unmapped_check
from daon2_user_api.authoring.outline_pages import allocate, outline_units
from daon2_user_api.authoring.pipeline import AuthoringPipeline
from daon2_user_api.authoring.templates import TemplateRegistry
from daon2_user_api.studio_context_builder import ContextPack
from daon2_user_api.studio_source_reader import SourceSection, SourceText
from daon2_user_api.studio_text_generation import StudioError
from daon2_user_api.studio_v2_generation import GenerationContext
from daon2_user_api.studio_workspace import StudioContext

CTX = StudioContext("tenant-1", "workspace-1", "actor-1", "trace-1", "policy-1", "notebook-1")
REGISTRY = TemplateRegistry()

OUTLINE = [
    {"key": "o1", "level": 1, "title": "사업 이해", "pages": None, "source": "file"},
    {"key": "o2", "level": 2, "title": "사업 배경", "pages": None, "source": "file"},
    {"key": "o3", "level": 1, "title": "기술 부문", "pages": None, "source": "file"},
    {"key": "o4", "level": 2, "title": "시스템 구성", "pages": None, "source": "file"},
    {"key": "o5", "level": 2, "title": "보안 대책", "pages": None, "source": "file"},
    {"key": "o6", "level": 1, "title": "사업 관리", "pages": None, "source": "file"},
    {"key": "o7", "level": 2, "title": "일정 관리", "pages": None, "source": "file"},
]
RFP_OUTLINE = [{"key": "r1", "level": 1, "title": "사업 이해", "pages": None, "score": 10},
               {"key": "r2", "level": 1, "title": "기술 부문", "pages": None, "score": 50},
               {"key": "r3", "level": 2, "title": "보안 대책", "pages": None, "score": None},
               {"key": "r4", "level": 1, "title": "유지보수 지원 방안", "pages": None, "score": 20},
               {"key": "r5", "level": 1, "title": "교육 훈련 계획", "pages": None, "score": 20}]
REQUIREMENTS = [{"id": "R-001", "text": "보안 대책을 제시해야 한다.", "category": "보안", "mandatory": True},
                {"id": "R-002", "text": "일정 관리 방안을 제시해야 한다.", "category": "관리", "mandatory": True},
                {"id": "R-003", "text": "하자 담보 책임 기간을 명시한다.", "category": "기타", "mandatory": False}]
MAP_PROMPT = "authoring_outline_requirements"


def ctx():
    return GenerationContext(CTX, "sv2-x", "authored_document", None, {"step": "generate"}, (), "", "ko", "create", lambda p, n: None, lambda: None)


class Reader:
    def read(self, context, ids, **options):
        return tuple(SourceText(v, v, "요구서.pdf", (SourceSection(v, None, "page", "1", None, "보안 대책을 제시해야 한다."),), False) for v in ids)


class Stop(Exception):
    pass


class Llm:
    def __init__(self, rows=None, fail=False):
        self.prompts, self.rows, self.fail = [], rows, fail

    def generate(self, context, prompt, cancel_check=None):
        self.prompts.append(prompt)
        if prompt.schema_name == MAP_PROMPT:
            if self.fail:
                raise StudioError("STUDIO_VALIDATION_FAILED", 502)
            return SimpleNamespace(data={"rows": self.rows or []})
        if prompt.schema_name == "authoring_unit":
            raise Stop
        return SimpleNamespace(data={})


class Store:
    """체크포인트(authoring_merge)처럼 저장된 세션에 merge를 적용한다."""

    def __init__(self, session):
        self.session = session

    def merge(self, context, output_id, mutate):
        self.session = mutate(copy.deepcopy(self.session))
        return copy.deepcopy(self.session)


def outline_session(fmt="docx", outline=OUTLINE):
    template = REGISTRY.get("rfp_response_proposal")
    session = S.new_session(template, mode="agent", notebook_references=True)
    session = S.apply_answers(template, session, [{"key": "rfp_document", "source_version_ids": ["rfp-v1"]}], skip_remaining=True)
    alloc, _ = allocate(outline, fmt=fmt, target=None, scores={}, excludes=NO_EXCLUDES)
    session.update({"state": "generating", "requirements": copy.deepcopy(REQUIREMENTS), "output_formats": [fmt],
                    "outline": copy.deepcopy(outline), "outline_alloc": alloc, "units": outline_units(outline, alloc, fmt=fmt),
                    "outline_meta": {"origin": "file", "page_limit": None, "excludes": dict(NO_EXCLUDES), "rfp_outline": copy.deepcopy(RFP_OUTLINE),
                                     "warnings": [], "next_key": 8, "requirements_for": None},
                    "plan": {"sections": plan_from_outline(outline), "assumptions": []}})
    return template, session


def run_generate(pipeline, store):
    try:
        pipeline.generate_units(ctx(), store.session)
    except Stop:
        pass


def test_requirement_map_accepts_only_known_leaves():
    rows = requirement_leaves(OUTLINE)
    prompt = requirement_map_prompt(REQUIREMENTS, rows, outline_labels(OUTLINE))
    assert (prompt.prompt_version, prompt.schema_name) == ("authoring-outline-requirements-v1", MAP_PROMPT)
    assert "o5" in prompt.user and "Ⅱ-2" in prompt.user and "보안 대책을 제시해야 한다." in prompt.user
    assert "o3]" not in prompt.user  # 상위 항목(1단계 기술 부문)은 잎이 아니다
    data = {"rows": [{"requirement_id": "R-001", "leaf_key": "o5"},
                     {"requirement_id": "R-001", "leaf_key": "o5"},  # 같은 줄 두 번
                     {"requirement_id": "R-002", "leaf_key": "o6"},  # 상위 항목(잎이 아님)
                     {"requirement_id": "R-999", "leaf_key": "o7"},  # 없는 요구사항
                     {"requirement_id": "R-003", "leaf_key": "o99"},  # 없는 잎
                     "깨진 줄"]}
    mapping, unmapped = validate_requirement_map(data, REQUIREMENTS, rows)
    assert mapping == {"o5": ["R-001"]}
    assert unmapped == ["R-002", "R-003"]
    assert validate_requirement_map({"rows": "x"}, REQUIREMENTS, rows) == ({}, ["R-001", "R-002", "R-003"])


def test_requirement_map_falls_back_to_overlap_when_model_fails():
    mapping, unmapped = lexical_requirement_map(REQUIREMENTS, requirement_leaves(OUTLINE))
    assert mapping == {"o5": ["R-001"], "o7": ["R-002"]}
    assert unmapped == ["R-003"]

    template, session = outline_session()
    store = Store(session)
    llm = Llm(fail=True)
    pipeline = AuthoringPipeline(REGISTRY, Reader(), llm, None, lambda *_: {}, checkpoint=store.merge)
    pipeline._gather_unit = lambda *_: []
    run_generate(pipeline, store)
    saved = store.session
    assert saved["outline_requirements"] == {"o5": ["R-001"], "o7": ["R-002"]}
    assert saved["unmapped_requirements"] == ["R-003"]
    assert saved["outline_meta"]["requirements_for"] == outline_signature(OUTLINE)
    assert {unit["outline_key"]: unit["requirement_ids"] for unit in saved["units"]}["o5"] == ["R-001"]
    assert {section["key"]: section["requirement_ids"] for section in saved["plan"]["sections"]} == {"o1": [], "o3": ["R-001"], "o6": ["R-002"]}


def test_mapping_runs_once_per_outline_signature(monkeypatch):
    import daon2_user_api.authoring.pipeline as pipeline_module

    called = []
    monkeypatch.setattr(pipeline_module, "assign_requirements_to_plan", lambda *args: called.append(args))
    template, session = outline_session()
    store = Store(session)
    llm = Llm(rows=[{"requirement_id": "R-001", "leaf_key": "o5"}, {"requirement_id": "R-003", "leaf_key": "o2"}])
    pipeline = AuthoringPipeline(REGISTRY, Reader(), llm, None, lambda *_: {}, checkpoint=store.merge)
    pipeline._gather_unit = lambda *_: []
    run_generate(pipeline, store)
    assert [p.schema_name for p in llm.prompts].count(MAP_PROMPT) == 1
    assert store.session["outline_requirements"] == {"o5": ["R-001"], "o2": ["R-003"]}
    assert store.session["unmapped_requirements"] == ["R-002"]
    # 두 번째 작업(이어 쓰기·이어 걸기): 목차가 그대로면 모델을 다시 부르지 않는다
    llm.prompts.clear()
    run_generate(pipeline, store)
    assert MAP_PROMPT not in [p.schema_name for p in llm.prompts]
    # 목차(잎 제목)가 바뀌면 다시 잇는다
    store.session["outline"][4]["title"] = "정보 보호 대책"
    llm.prompts.clear()
    run_generate(pipeline, store)
    assert [p.schema_name for p in llm.prompts].count(MAP_PROMPT) == 1
    assert store.session["outline_meta"]["requirements_for"] == outline_signature(store.session["outline"])
    assert not called  # 목차 세션은 고정 장 배정(assign_requirements_to_plan)을 쓰지 않는다


def test_unit_prompt_uses_leaf_requirements():
    template, session = outline_session()
    session["plan"]["sections"] = plan_from_outline(OUTLINE, {"o4": ["R-002"], "o5": ["R-001"]})
    for unit in session["units"]:
        unit["requirement_ids"] = {"o4": ["R-002"], "o5": ["R-001"]}.get(unit["outline_key"], [])
    unit = next(unit for unit in session["units"] if unit["outline_key"] == "o5")
    llm = Llm()
    pipeline = AuthoringPipeline(REGISTRY, Reader(), llm, None, lambda *_: {})
    pipeline._gather_unit = lambda *_: []
    try:
        pipeline._write_unit(ctx(), session, template, unit, ContextPack((), False, 0), [])
    except Stop:
        pass
    prompt = llm.prompts[-1].user
    assert "보안 대책을 제시해야 한다." in prompt
    assert "일정 관리 방안을 제시해야 한다." not in prompt  # 같은 장(기술 부문)의 다른 잎 요구사항은 넣지 않는다


def test_ruleset_draft_groups_by_level_one_under_100():
    outline = []
    for number in range(1, 121):
        outline.append({"key": f"o{2 * number - 1}", "level": 1, "title": f"장 {number}", "pages": None, "source": "file"})
        outline.append({"key": f"o{2 * number}", "level": 2, "title": f"절 {number}", "pages": None, "source": "file"})
    sections = [{"key": "o1__u201", "title": "절 1", "paragraphs": [{"text": "가" * 15000}]},
                {"key": "o1__u202", "title": "절 1", "paragraphs": [{"text": "나" * 15000}]},
                {"key": "o3__u401", "title": "절 2", "paragraphs": [{"text": "둘째 장 본문"}]},
                {"key": "o239__u24001", "title": "절 120", "paragraphs": [{"text": "마지막 장 본문"}]}]
    draft = outline_ruleset_draft(outline, sections)
    assert len(draft) == 100
    assert draft[0]["id"] == "o1" and draft[0]["title"] == "장 1 / 절 1"
    assert len(draft[0]["text"]) == 20000 and draft[0]["text"].startswith("가")
    assert draft[1] == {"id": "o3", "title": "장 2 / 절 2", "text": "둘째 장 본문"}
    assert "마지막 장 본문" in draft[-1]["text"]  # 100개를 넘는 장은 마지막 묶음에 합친다(본문을 버리지 않음)
    small = outline_ruleset_draft(OUTLINE, [{"key": "o3__u501", "title": "보안 대책", "paragraphs": [{"text": "보안 본문"}]}])
    assert small == [{"id": "o1", "title": "사업 이해 / 사업 배경", "text": ""},
                     {"id": "o3", "title": "기술 부문 / 시스템 구성 / 보안 대책", "text": "보안 본문"},
                     {"id": "o6", "title": "사업 관리 / 일정 관리", "text": ""}]

    # 목차 세션의 ruleset()은 목차 초안을 보내고 basis "outline"을 붙인다
    calls = []
    connectors = SimpleNamespace(list=lambda _: [{"kind": "daon2", "status": "verified", "virtual": True, "connector_id": "c1"}],
                                 call=lambda c, cid, tool, args: calls.append(args) or SimpleNamespace(structured={"results": [{"rule_id": "x", "status": "fail"}]}))
    pipeline = AuthoringPipeline(REGISTRY, Reader(), Llm(), connectors, lambda *_: {})
    result = pipeline.ruleset(ctx(), REGISTRY.get("rfp_response_proposal"), [], outline=OUTLINE)
    assert result["basis"] == "outline" and result["status"] == "done"
    assert [row["id"] for row in calls[0]["draft"]["sections"]] == ["o1", "o3", "o6"]
    legacy = pipeline.ruleset(ctx(), REGISTRY.get("rfp_response_proposal"), [{"key": "approach", "title": "수행", "paragraphs": []}])
    assert "basis" not in legacy


def test_rfp_missing_check_lists_uncovered_rfp_items():
    outline = [{**item, **({"rfp_ref": "r2"} if item["key"] == "o3" else {})} for item in OUTLINE]
    outline.append({"key": "o8", "level": 1, "title": "유지 보수 지원 방안", "pages": None, "source": "user"})
    check = rfp_missing_check(outline, RFP_OUTLINE)
    assert check == {"id": "outline_rfp_missing", "title": "RFP 목차 대비 빠진 항목", "status": "done", "summary": {"missing": 1},
                     "items": [{"label": "Ⅳ", "title": "교육 훈련 계획"}]}
    assert rfp_missing_check(outline, RFP_OUTLINE, origin="rfp")["summary"] == {"missing": 0}
    assert rfp_missing_check(outline, [])["items"] == []


def test_unmapped_check():
    check = unmapped_check(REQUIREMENTS, ["R-003", "R-404"])
    assert check == {"id": "outline_requirements", "title": "목차에 연결하지 못한 요구사항", "status": "done", "summary": {"unmapped": 1},
                     "items": [{"id": "R-003", "text": "하자 담보 책임 기간을 명시한다."}]}
    assert unmapped_check(REQUIREMENTS, [])["summary"] == {"unmapped": 0}


def test_coverage_works_with_outline_units():
    mapping = {"o5": ["R-001"], "o7": ["R-002"]}
    plan = {"sections": plan_from_outline(OUTLINE, mapping)}
    sections = [{"key": "o3__u401", "title": "시스템 구성", "paragraphs": [{"text": "서버를 이중화해 구성한다.", "refs": []}]},
                {"key": "o3__u501", "title": "보안 대책", "paragraphs": [{"text": "보안 대책을 제시해야 한다는 요구에 따라 접근 통제를 둔다.", "refs": []}]},
                {"key": "o6__u701", "title": "일정 관리", "paragraphs": [{"text": "일정 관리 방안을 제시해야 한다.", "refs": []}]}]
    rows = {row["requirement_id"]: row for row in AuthoringPipeline.coverage(REQUIREMENTS[:2], plan, sections)}
    assert rows["R-001"]["section_key"] == "o3__u501"
    assert rows["R-002"]["section_key"] == "o6__u701"
    assert {row["section_key"] for row in rows.values()} <= {section["key"] for section in sections}
    assert [leaf["key"] for leaf in leaves(OUTLINE)] == ["o2", "o4", "o5", "o7"]


def test_requirements_beyond_model_limit_use_overlap():
    """모델에는 앞 400개만 보낸다. 보내지 않은 요구사항(401번째부터)은 낱말 겹침으로 잇고 모델 결과와 합친다."""
    many = [{"id": f"R-{n:04d}", "text": f"기타 조건 {n}번을 따른다.", "category": "기타", "mandatory": False} for n in range(1, 450)]
    many.append({"id": "R-0450", "text": "일정 관리 방안을 제시해야 한다.", "category": "관리", "mandatory": True})
    template, session = outline_session()
    session["requirements"] = many
    store = Store(session)
    llm = Llm(rows=[{"requirement_id": "R-0001", "leaf_key": "o5"}])
    pipeline = AuthoringPipeline(REGISTRY, Reader(), llm, None, lambda *_: {}, checkpoint=store.merge)
    pipeline._gather_unit = lambda *_: []
    run_generate(pipeline, store)
    sent = next(p for p in llm.prompts if p.schema_name == MAP_PROMPT).user
    assert "R-0400:" in sent and "R-0401:" not in sent
    saved = store.session
    assert saved["outline_requirements"] == {"o5": ["R-0001"], "o7": ["R-0450"]}
    assert "R-0450" not in saved["unmapped_requirements"] and "R-0001" not in saved["unmapped_requirements"]
    assert len(saved["unmapped_requirements"]) == 448
    check = unmapped_check(saved["requirements"], saved["unmapped_requirements"])
    assert check["summary"] == {"unmapped": 448}
    assert {"R-0001", "R-0450"}.isdisjoint(item["id"] for item in check["items"])
