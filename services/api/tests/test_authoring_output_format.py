"""WO-N11 ① 작업 2: 학습 문서·노트북 문서 템플릿으로 출력 형식 하나 정하기와 확인 단계."""
from __future__ import annotations

import copy
from contextlib import contextmanager
from types import SimpleNamespace

import pytest

from daon2_user_api.authoring import output_format as O
from daon2_user_api.authoring import session as S
from daon2_user_api.authoring.service import AuthoringService
from daon2_user_api.authoring.templates import AuthoringError, TemplateRegistry, parse_template
from daon2_user_api.studio_v2_postgres import PostgresStudioV2Repository
from daon2_user_api.studio_workspace import StudioContext

CTX = StudioContext("tenant-1", "workspace-1", "actor-1", "trace-1", "policy-1", "notebook-1")
REGISTRY = TemplateRegistry()
MIXED = "학습 문서에 PPTX와 DOCX가 함께 있습니다. 어떤 형식으로 만들까요?"
PDF_ONLY = "학습 문서가 PDF뿐입니다. 어떤 형식으로 만들까요?"
TEMPLATE_QUESTION = "문서 템플릿 파일이 있으면 노트북에서 선택해 주세요."


class FakeStudio:
    """작성 서비스가 쓰는 저장소 대역. 파일 이름은 노트북에 있는 버전만 돌려준다."""

    def __init__(self, session, filenames):
        self.session, self.filenames, self.revision = session, dict(filenames), 1
        self.lookups, self.applied = [], []

    def latest_content(self, context, output_id):
        return self.revision, "completed", copy.deepcopy(self.session)

    def source_version_filenames(self, context, version_ids):
        self.lookups.append(list(version_ids))
        return {v: self.filenames[v] for v in version_ids if v in self.filenames}

    def authoring_apply(self, context, output_id, expected_revision, mutate, *, enqueue_step=None, source_version_ids=(), reference_version_ids=()):
        assert expected_revision == self.revision
        self.session = mutate(copy.deepcopy(self.session))
        self.revision += 1
        self.applied.append(enqueue_step)
        return {"revision_no": self.revision, "state": self.session["state"], "queued": enqueue_step is not None}


def collect(template_id, answers, filenames):
    """수집 단계 세션에 답하고 (서비스, 저장소)를 돌려준다."""
    template = REGISTRY.get(template_id)
    studio = FakeStudio(S.new_session(template, mode="agent", notebook_references=True), filenames)
    service = AuthoringService(studio, REGISTRY)
    service.answers(CTX, "sv2-x", studio.revision, answers, True)
    return service, studio


def to_review(studio):
    studio.session.update({"state": "review", "requirements": [], "units": [],
                           "plan": {"sections": [{"key": "a", "title": "A", "purpose": "", "requirement_ids": []}], "assumptions": []}})


def general(versions, filenames, template=None):
    answers = [{"key": "document_goal", "value": "운영 보고"}]
    if versions:
        answers.append({"key": "style_references", "source_version_ids": versions})
    if template:
        answers.append({"key": "document_template", "source_version_ids": [template]})
    return collect("general_document", answers, filenames)


def view(service):
    return service.get(CTX, "sv2-x")


# -- 순수 함수 ---------------------------------------------------------------

def test_all_pptx_references_choose_pptx():
    service, studio = general(["sv-a", "sv-b"], {"sv-a": "a.pptx", "sv-b": "b.pptx"})
    data = view(service)
    assert data["output_formats"] == ["pptx"]
    assert data["format_decision"] == {"reason": "pptx", "needs_choice": False, "chosen": False}
    assert data["style_source_version_id"] == "sv-a"
    assert data["format_question"] is None
    assert studio.lookups == [["sv-a", "sv-b"]]


def test_all_docx_references_choose_docx():
    service, _ = general(["sv-a", "sv-b"], {"sv-a": "a.docx", "sv-b": "b.docx"})
    data = view(service)
    assert data["output_formats"] == ["docx"]
    assert data["format_decision"]["reason"] == "docx"
    assert data["style_source_version_id"] == "sv-a"


def test_mixed_references_need_choice():
    service, _ = general(["sv-a", "sv-b"], {"sv-a": "a.pptx", "sv-b": "b.docx"})
    data = view(service)
    assert data["format_decision"] == {"reason": "mixed", "needs_choice": True, "chosen": False}
    assert data["format_question"] == MIXED
    assert data["output_formats"] == ["docx"]
    assert data["reference_files"] == [{"source_version_id": "sv-a", "format": "pptx"}, {"source_version_id": "sv-b", "format": "docx"}]


def test_pdf_only_needs_choice():
    service, _ = general(["sv-a"], {"sv-a": "a.pdf"})
    data = view(service)
    assert data["format_decision"]["reason"] == "pdf_only"
    assert data["format_decision"]["needs_choice"] is True
    assert data["format_question"] == PDF_ONLY


def test_no_references_use_template_default():
    service, studio = general([], {})
    data = view(service)
    assert data["format_decision"] == {"reason": "template", "needs_choice": False, "chosen": False}
    assert data["style_source_version_id"] is None
    assert data["output_formats"] == ["docx"]
    assert studio.lookups == []


def test_pdf_and_pptx_choose_pptx():
    files = O.reference_files(["sv-a", "sv-b"], {"sv-a": "a.pdf", "sv-b": "b.pptx"})
    assert O.decide(["docx"], files) == {"reason": "pptx", "needs_choice": False, "chosen": False}
    assert O.style_source(files, "pptx") == "sv-b"


def test_extension_case_and_missing_extension():
    files = O.reference_files(["sv-a", "sv-b", "sv-c", "sv-d"], {"sv-a": "보고서.PPTX", "sv-b": "memo", "sv-c": "표.xlsx"})
    assert files == [{"source_version_id": "sv-a", "format": "pptx"}]
    assert O.decide(["docx"], files)["reason"] == "pptx"
    assert O.decide(["docx"], O.reference_files(["sv-b"], {"sv-b": "memo"}))["reason"] == "template"


def test_rfp_document_is_not_a_learning_document():
    service, studio = collect("rfp_response_proposal", [{"key": "rfp_document", "source_version_ids": ["sv-rfp"]},
                                                       {"key": "reference_proposals", "source_version_ids": ["sv-old"]}],
                              {"sv-rfp": "rfp.docx", "sv-old": "old.pptx"})
    data = view(service)
    assert data["output_formats"] == ["pptx"]
    assert data["style_source_version_id"] == "sv-old"
    assert studio.lookups == [["sv-old"]]


# -- 확인 단계 ---------------------------------------------------------------

def review(service, studio, **kwargs):
    kwargs.setdefault("output_formats", None)
    kwargs.setdefault("confirm", False)
    return service.review(CTX, "sv2-x", studio.revision, requirements=None, plan_sections=None, **kwargs)


def test_user_choice_overrides_reference_and_moves_style_source():
    service, studio = general(["sv-a"], {"sv-a": "a.pptx"})
    to_review(studio)
    review(service, studio, output_formats=["docx"])
    data = view(service)
    assert data["output_formats"] == ["docx"]
    assert data["format_decision"]["chosen"] is True
    assert data["style_source_version_id"] is None

    service, studio = general(["sv-a", "sv-b"], {"sv-a": "a.pptx", "sv-b": "b.docx"})
    to_review(studio)
    review(service, studio, output_formats=["docx"])
    assert view(service)["style_source_version_id"] == "sv-b"
    assert view(service)["format_question"] is None


def test_review_rejects_two_formats():
    service, studio = general(["sv-a"], {"sv-a": "a.pptx"})
    to_review(studio)
    with pytest.raises(AuthoringError, match="AUTHORING_INPUT_INVALID"):
        review(service, studio, output_formats=["docx", "pptx"])


def test_confirm_blocked_until_format_chosen():
    service, studio = general(["sv-a", "sv-b"], {"sv-a": "a.pptx", "sv-b": "b.docx"})
    to_review(studio)
    with pytest.raises(AuthoringError, match="AUTHORING_FORMAT_REQUIRED") as raised:
        review(service, studio, confirm=True)
    assert raised.value.status == 422
    assert studio.session["state"] == "review"
    review(service, studio, output_formats=["pptx"], confirm=True)
    assert studio.session["state"] == "generating"
    assert studio.session["output_formats"] == ["pptx"]
    assert studio.session["style_source_version_id"] == "sv-a"


def test_style_source_must_match_format():
    service, studio = general(["sv-a", "sv-b", "sv-c"], {"sv-a": "a.pptx", "sv-b": "b.docx", "sv-c": "c.pptx"})
    to_review(studio)
    with pytest.raises(AuthoringError, match="AUTHORING_INPUT_INVALID"):
        review(service, studio, output_formats=["pptx"], style_source_version_id="sv-b")
    review(service, studio, output_formats=["pptx"], style_source_version_id="sv-c")
    assert view(service)["style_source_version_id"] == "sv-c"


def test_decision_recomputed_when_references_answered():
    template = REGISTRY.get("general_document")
    studio = FakeStudio(S.new_session(template, mode="agent", notebook_references=True), {"sv-a": "a.pptx"})
    service = AuthoringService(studio, REGISTRY)
    service.answers(CTX, "sv2-x", studio.revision, [{"key": "document_goal", "value": "운영 보고"}], False)
    assert studio.session["state"] == "collecting"
    assert studio.session["format_decision"]["reason"] == "template"
    service.answers(CTX, "sv2-x", studio.revision, [{"key": "style_references", "source_version_ids": ["sv-a"]}], True)
    assert studio.session["format_decision"]["reason"] == "pptx"
    assert studio.session["output_formats"] == ["pptx"]
    assert studio.lookups[-1] == ["sv-a"]


def test_template_format_beats_learning_documents():
    service, studio = general(["sv-a"], {"sv-a": "a.docx", "sv-t": "t.pptx"}, template="sv-t")
    data = view(service)
    assert data["output_formats"] == ["pptx"]
    assert data["format_decision"]["reason"] == "document_template"
    assert data["format_decision"]["needs_choice"] is False
    assert data["template_source_version_id"] == "sv-t"
    assert data["style_source_version_id"] is None
    to_review(studio)
    review(service, studio, output_formats=["docx"])
    data = view(service)
    assert data["template_source_version_id"] is None
    assert data["style_source_version_id"] == "sv-a"


def test_document_template_input_offered_and_validated():
    for item in REGISTRY.list():
        template = REGISTRY.get(item["template_id"])
        session = S.new_session(template, mode="agent", notebook_references=True)
        inputs = {i["key"]: i for i in S._inputs(template, session)}
        entry = inputs["document_template"]
        assert (entry["kind"], entry["required"], entry["max_sources"], entry["question"]) == ("source_ref", False, 1, TEMPLATE_QUESTION)
        # 필수를 채우면 선택 질문에 문서 템플릿이 나온다(질문 수 한도에 밀리지 않는다).
        answers = []
        for key, value in inputs.items():
            if not value["required"] or value["kind"] == "knowledge_ref":
                continue
            if value["kind"] == "source_ref":
                answers.append({"key": key, "source_version_ids": [f"sv-{key}"]})
            elif value["kind"] == "choice":
                answers.append({"key": key, "value": value["choices"][0]})
            else:
                answers.append({"key": key, "value": "x"})
        offered = S.apply_answers(template, session, answers)
        assert "document_template" in [q["key"] for q in offered["pending_questions"]], template.template_id
        assert S.template_version(S.apply_answers(template, session, [*answers, {"key": "document_template", "source_version_ids": ["sv-t"]}])) == "sv-t"
    assert "document_template" not in [i["key"] for i in S._inputs(template, S.new_session(template))]
    with pytest.raises(AuthoringError, match="AUTHORING_INPUT_INVALID"):
        general([], {"sv-t": "memo.txt"}, template="sv-t")
    with pytest.raises(AuthoringError, match="AUTHORING_INPUT_INVALID"):  # 다른 노트북의 버전(이름을 못 찾음)
        general([], {}, template="sv-t")


def test_injected_inputs_not_duplicated():
    raw = {"template_id": "org_memo", "title": "메모", "version": 1, "analysis": "free_outline",
           "inputs": [{"key": "goal", "question": "q", "kind": "text", "required": True},
                      {"key": "style_references", "question": "조직 양식 문서", "kind": "source_ref", "required": False, "max_sources": 3},
                      {"key": "document_template", "question": "조직 템플릿", "kind": "source_ref", "required": False, "max_sources": 1}],
           "knowledge": [], "sections": [{"key": "a", "title": "A"}], "checks": [], "output": {"formats": ["docx"], "default": ["docx"]}}
    template = parse_template(raw)
    session = S.new_session(template, mode="agent", notebook_references=True)
    keys = [i["key"] for i in S._inputs(template, session)]
    assert keys.count("style_references") == 1
    assert keys.count("document_template") == 1
    assert next(i for i in S._inputs(template, session) if i["key"] == "style_references")["question"] == "조직 양식 문서"


def test_legacy_session_without_decision_still_confirms():
    template = REGISTRY.get("general_document")
    legacy = S.new_session(template, mode="agent")
    legacy = S.apply_answers(template, legacy, [{"key": "document_goal", "value": "운영 보고"}], skip_remaining=True)
    for key in ("format_decision", "reference_files"):
        assert key not in legacy
    studio = FakeStudio(legacy, {})
    service = AuthoringService(studio, REGISTRY)
    to_review(studio)
    data = view(service)
    assert data["format_question"] is None and data["format_decision"] is None
    review(service, studio, confirm=True)
    assert studio.session["state"] == "generating"
    assert studio.session["output_formats"] == ["docx"]


def test_skipped_injected_inputs_are_not_open_items():
    assumptions = [{"key": k, "reason": "user_skipped", "default": "[작성 필요]"} for k in ("document_template", "style_references", "parties")]
    assert S.unresolved_inputs(assumptions) == ["당사자: [작성 필요]"]


def test_open_items_use_korean_names_for_saved_documents_too():
    from daon2_user_api.authoring.export import result_document
    doc = {"sections": [], "open_items": ["price_schedule: [작성 필요]", "제안사 소개 보완"],
           "assumptions": [{"key": "price_schedule", "reason": "user_skipped", "default": "[작성 필요]"}]}
    assert result_document(doc)["open_items"] == ["제안사 소개 보완", "가격과 일정 정보: [작성 필요]"]


def test_every_template_input_has_a_korean_name():
    keys = {item["key"] for template in REGISTRY._templates.values() for item in template.inputs}
    assert keys and keys <= {*S.INPUT_NAMES, *S.INJECTED_INPUTS}


# -- 파일 이름 조회 ------------------------------------------------------------

class _Rows:
    """노트북 소스 연결 행을 흉내 내는 연결: SQL 매개변수로 실제로 거른다."""

    rows = [  # (tenant, workspace, notebook, version, filename)
        ("tenant-1", "workspace-1", "notebook-1", "sv-a", "a.pptx"),
        ("tenant-1", "workspace-1", "notebook-2", "sv-b", "b.docx"),
        ("tenant-1", "workspace-2", "notebook-1", "sv-c", "c.docx"),
        ("tenant-1", "workspace-1", "notebook-1", "sv-d", None),
    ]

    def __init__(self):
        self.sql = []

    def execute(self, statement, params):
        self.sql.append(statement)
        tenant, workspace, notebook, ids = params
        found = [(r[3], r[4]) for r in self.rows if r[:3] == (tenant, workspace, notebook) and r[3] in ids]
        return SimpleNamespace(fetchall=lambda: found)


def test_source_version_filenames_scoped_to_notebook():
    connection = _Rows()

    @contextmanager
    def transaction(scope):
        assert scope.capability == "studio.v2.read"
        yield connection

    repo = PostgresStudioV2Repository(SimpleNamespace(_transaction=transaction))
    assert repo.source_version_filenames(CTX, ["sv-a", "sv-b", "sv-c", "sv-d"]) == {"sv-a": "a.pptx"}
    assert repo.source_version_filenames(CTX, []) == {}
    statement = connection.sql[0]
    assert "notebook_bindings" in statement and "binding_kind='source'" in statement and "notebook_source_unbindings" in statement
    assert "canonical_json->>'filename'" in statement


# -- 수정 1차: 떼어 낸 문서 템플릿이 세션을 막지 않는다 --------------------------

def test_unlinked_document_template_is_dropped_on_later_answers():
    template = REGISTRY.get("general_document")
    studio = FakeStudio(S.new_session(template, mode="agent", notebook_references=True), {"sv-t": "t.pptx", "sv-a": "a.docx"})
    service = AuthoringService(studio, REGISTRY)
    service.answers(CTX, "sv2-x", studio.revision, [{"key": "document_template", "source_version_ids": ["sv-t"]}], False)
    assert studio.session["inputs"]["document_template"] == {"source_version_ids": ["sv-t"]}
    assert studio.session["template_source_version_id"] == "sv-t"
    del studio.filenames["sv-t"]  # 노트북에서 템플릿 소스를 뗐다
    service.answers(CTX, "sv2-x", studio.revision, [{"key": "document_goal", "value": "운영 보고"},
                                                    {"key": "style_references", "source_version_ids": ["sv-a"]}], True)
    assert "document_template" not in studio.session["inputs"]
    assert studio.session["template_file"] is None
    assert studio.session["template_source_version_id"] is None
    assert studio.session["format_decision"]["reason"] == "docx"
    assert studio.session["state"] == "analyzing"


def test_document_template_with_bad_name_set_now_is_rejected_but_stale_one_is_dropped():
    template = REGISTRY.get("general_document")
    studio = FakeStudio(S.new_session(template, mode="agent", notebook_references=True), {"sv-t": "t.docx"})
    service = AuthoringService(studio, REGISTRY)
    service.answers(CTX, "sv2-x", studio.revision, [{"key": "document_template", "source_version_ids": ["sv-t"]}], False)
    studio.filenames["sv-t"] = "t.txt"  # 이름이 더는 pptx·docx가 아니다
    service.answers(CTX, "sv2-x", studio.revision, [{"key": "document_goal", "value": "운영 보고"}], False)
    assert "document_template" not in studio.session["inputs"]
    with pytest.raises(AuthoringError, match="AUTHORING_INPUT_INVALID"):
        service.answers(CTX, "sv2-x", studio.revision, [{"key": "document_template", "source_version_ids": ["sv-t"]}], False)


def test_skipping_document_template_removes_stored_value():
    template = REGISTRY.get("general_document")
    session = S.new_session(template, mode="agent", notebook_references=True)
    session = S.apply_answers(template, session, [{"key": "document_template", "source_version_ids": ["sv-t"]}])
    skipped = S.apply_answers(template, session, [{"key": "document_template", "skip": True}])
    assert "document_template" not in skipped["inputs"]
    assert S.template_version(skipped) is None

    studio = FakeStudio(session, {})  # 뗀 뒤 건너뛰기로도 풀린다
    service = AuthoringService(studio, REGISTRY)
    service.answers(CTX, "sv2-x", studio.revision, [{"key": "document_template", "skip": True}], False)
    assert "document_template" not in studio.session["inputs"]
    assert studio.session["template_source_version_id"] is None


def test_source_version_filenames_excludes_deleted_sources():
    connection = _Rows()

    @contextmanager
    def transaction(scope):
        yield connection

    PostgresStudioV2Repository(SimpleNamespace(_transaction=transaction)).source_version_filenames(CTX, ["sv-a"])
    statement = connection.sql[0]
    assert "deletion_requests" in statement and "d.source_active=false" in statement


def test_source_version_filenames_fall_back_to_source_name():
    """버전에 파일 이름이 없으면 다른 읽기 경로처럼 소스 단위 이름을 쓴다(학습 문서가 형식 판단에서 조용히 빠지지 않게)."""
    connection = _Rows()

    @contextmanager
    def transaction(scope):
        yield connection

    PostgresStudioV2Repository(SimpleNamespace(_transaction=transaction)).source_version_filenames(CTX, ["sv-a"])
    statement = connection.sql[0]
    assert "COALESCE(sv.canonical_json->>'filename',s.canonical_json->>'filename')" in statement
    assert "JOIN sources s ON s.tenant_id=sv.tenant_id AND s.workspace_id=sv.workspace_id AND s.record_id=sv.source_id" in statement


# -- WO-N11 ③-0 작업 2: 템플릿 파일(.potx·.dotx)도 문서 템플릿으로 받는다 -----------------

def test_document_template_accepts_potx_dotx():
    assert O.template_file("sv-t", {"sv-t": "회사양식.POTX"}) == {"source_version_id": "sv-t", "format": "pptx"}
    assert O.template_file("sv-t", {"sv-t": "양식.dotx"}) == {"source_version_id": "sv-t", "format": "docx"}
    for name, fmt in (("회사양식.potx", "pptx"), ("양식.dotx", "docx")):
        service, studio = general(["sv-a"], {"sv-a": "a.docx" if fmt == "pptx" else "a.pptx", "sv-t": name}, template="sv-t")
        data = view(service)
        assert data["output_formats"] == [fmt]
        assert data["format_decision"]["reason"] == "document_template"
        assert data["template_source_version_id"] == "sv-t"
    # 템플릿 파일은 학습 문서(문체·구성 표본)가 아니다.
    assert O.reference_files(["sv-t", "sv-a"], {"sv-t": "양식.potx", "sv-a": "a.docx"}) == [{"source_version_id": "sv-a", "format": "docx"}]
