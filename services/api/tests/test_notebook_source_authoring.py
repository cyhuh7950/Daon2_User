"""노트북 기준 문서의 입력 역할과 작성 작업 검수."""

import copy
import io
import json
import re
from contextlib import nullcontext
from types import SimpleNamespace
from zipfile import ZipFile

import pytest
from fastapi import FastAPI, Request
from fastapi.testclient import TestClient

from daon2_user_api import runtime
from daon2_user_api.authoring import session
from daon2_user_api.authoring.agent import NO_MATERIAL
from daon2_user_api.authoring.export import authored_elements
from daon2_user_api.authoring.pipeline import AuthoringPipeline
from daon2_user_api.authoring.service import AuthoringGenerator, AuthoringService, _view
from daon2_user_api.authoring.templates import AuthoringError, TemplateRegistry
from daon2_user_api.studio_context_builder import build_pack
from daon2_user_api.studio_source_reader import SourceSection, SourceText, StudioSourceReader
from daon2_user_api.studio_v2_export import export_v2
from daon2_user_api.studio_v2_generation import GeneratorRegistry
from daon2_user_api.studio_v2_queue import StudioV2Job
from daon2_user_api.studio_v2_routes import register_authoring_routes
from daon2_user_api.studio_v2_worker import StudioV2Worker
from daon2_user_api.studio_workspace import StudioContext, StudioError
from test_docx_source import docx_bytes


@pytest.mark.parametrize(("template_id", "answers", "versions"), [
    ("reference_proposal_draft", [
        {"key": "reference_proposals", "source_version_ids": ["proposal-v1"]},
        {"key": "purpose", "value": "새 고객용 운영 제안서를 작성"},
    ], ["proposal-v1"]),
    ("rfp_response_proposal", [
        {"key": "rfp_document", "source_version_ids": ["rfp-v1"]},
        {"key": "reference_proposals", "source_version_ids": ["proposal-v1"]},
    ], ["rfp-v1", "proposal-v1"]),
    ("insurance_terms_draft", [
        {"key": "base_terms", "source_version_ids": ["terms-v1"]},
        {"key": "product_type", "value": "자동차보험"},
        {"key": "changes", "value": "지급 기한 변경"},
    ], ["terms-v1"]),
])
def test_current_sessions_queue_reference_sources(template_id, answers, versions):
    template = TemplateRegistry().get(template_id)
    current = session.new_session(template, mode="agent", notebook_references=True)
    updated = session.apply_answers(template, current, answers, skip_remaining=True)
    assert updated["state"] == "analyzing"
    assert session.generation_versions(template, updated) == versions


def test_terms_requires_one_base_and_previous_session_still_reads():
    template = TemplateRegistry().get("insurance_terms_draft")
    previous = session.new_session(template, mode="agent")
    current = session.new_session(template, mode="agent", notebook_references=True)
    assert [question["key"] for question in previous["pending_questions"]] == ["product_type"]
    assert "base_terms" in {question["key"] for question in current["pending_questions"]}
    with pytest.raises(AuthoringError, match="AUTHORING_INPUT_INVALID"):
        session.apply_answers(template, current, [{"key": "base_terms", "source_version_ids": ["one", "two"]}])


def test_terms_product_choices_follow_the_requested_order():
    template = TemplateRegistry().get("insurance_terms_draft")
    expected = [
        "연금보험", "저축보험", "종신보험", "정기보험", "암 보험", "건강보험", "치아보험", "자녀보험",
        "실손보험", "여행보험", "생활보험", "화재보험", "자동차보험", "운전자보험", "팻 보험", "기타",
    ]
    current = session.new_session(template, mode="agent", notebook_references=True)
    question = next(question for question in current["pending_questions"] if question["key"] == "product_type")
    assert question["required"] is True
    assert question["choices"] == expected
    for product in expected:
        updated = session.apply_answers(template, current, [{"key": "product_type", "value": product}])
        assert updated["inputs"]["product_type"] == product


def test_legacy_medical_insurance_answer_can_continue():
    template = TemplateRegistry().get("insurance_terms_draft")
    current = session.new_session(template, mode="agent", notebook_references=True)
    legacy_answer = {"key": "product_type", "value": "실손의료보험"}
    remaining = [
        {"key": "base_terms", "source_version_ids": ["terms-v1"]},
        {"key": "changes", "value": "지급 절차를 변경"},
    ]
    # 필수를 채우면 문서 템플릿(선택)을 한 번 제안하므로 나머지는 건너뛴다(WO-N11 ①).
    submitted = session.apply_answers(template, current, [legacy_answer, *remaining], skip_remaining=True)
    assert submitted["inputs"]["product_type"] == "실손보험"
    assert submitted["state"] == "analyzing"

    current["inputs"]["product_type"] = legacy_answer["value"]
    resumed = session.apply_answers(template, current, remaining, skip_remaining=True)
    assert resumed["state"] == "analyzing"
    assert resumed["inputs"]["product_type"] == "실손의료보험"


def test_rfp_cannot_also_be_its_own_reference():
    template = TemplateRegistry().get("rfp_response_proposal")
    current = session.new_session(template, mode="agent", notebook_references=True)
    answers = [{"key": key, "source_version_ids": ["rfp-v1"]} for key in ("rfp_document", "reference_proposals")]
    with pytest.raises(AuthoringError, match="AUTHORING_SOURCE_ROLE_CONFLICT"):
        session.apply_answers(template, current, answers)


def _input_keys(template_id, notebook_references=True):
    template = TemplateRegistry().get(template_id)
    current = session.new_session(template, mode="agent", notebook_references=notebook_references)
    return [item["key"] for item in session._inputs(template, current)]


def test_outline_document_injected_for_proposal_templates_only():
    for template_id in ("rfp_response_proposal", "reference_proposal_draft"):
        assert _input_keys(template_id).count("outline_document") == 1
        assert "outline_document" not in _input_keys(template_id, notebook_references=False)
    for template_id in ("insurance_terms_draft", "general_document"):
        assert "outline_document" not in _input_keys(template_id)
    template = TemplateRegistry().get("rfp_response_proposal")
    current = session.new_session(template, mode="agent", notebook_references=True)
    entry = next(item for item in session._inputs(template, current) if item["key"] == "outline_document")
    assert entry == session.OUTLINE_DOCUMENT
    assert entry["question"] == "목차 파일이 있으면 노트북에서 선택해 주세요."
    offered = session.apply_answers(template, current, [{"key": "rfp_document", "source_version_ids": ["rfp-v1"]}])
    keys = [question["key"] for question in offered["pending_questions"]]
    # 질문 수 한도(3)에 세지 않는 붙인 입력이라 일반 선택 질문 뒤에 함께 나온다.
    assert "outline_document" in keys and "document_template" in keys
    assert len([key for key in keys if key not in session.INJECTED_INPUTS]) <= session.MAX_QUESTIONS


def test_outline_document_skip_is_not_open_item():
    template = TemplateRegistry().get("rfp_response_proposal")
    current = session.new_session(template, mode="agent", notebook_references=True)
    chosen = session.apply_answers(template, current, [{"key": "outline_document", "source_version_ids": ["outline-v1"]}])
    assert session.outline_version(chosen) == "outline-v1"
    skipped = session.apply_answers(template, chosen, [{"key": "rfp_document", "source_version_ids": ["rfp-v1"]},
                                                       {"key": "outline_document", "skip": True}], skip_remaining=True)
    assert skipped["state"] == "analyzing"
    assert "outline_document" not in skipped["inputs"]
    assert session.outline_version(skipped) is None
    assert not [item for item in session.unresolved_inputs(skipped["assumptions"]) if item.startswith("outline_document")]


def test_outline_document_same_as_rfp_conflicts():
    template = TemplateRegistry().get("rfp_response_proposal")
    current = session.new_session(template, mode="agent", notebook_references=True)
    with pytest.raises(AuthoringError, match="AUTHORING_SOURCE_ROLE_CONFLICT"):
        session.apply_answers(template, current, [{"key": "rfp_document", "source_version_ids": ["rfp-v1"]},
                                                  {"key": "outline_document", "source_version_ids": ["rfp-v1"]}])
    with pytest.raises(AuthoringError, match="AUTHORING_SOURCE_ROLE_CONFLICT"):
        session.apply_answers(template, current, [{"key": "rfp_document", "source_version_ids": ["rfp-v1"]},
                                                  {"key": "reference_proposals", "source_version_ids": ["proposal-v1"]},
                                                  {"key": "outline_document", "source_version_ids": ["proposal-v1"]}])
    reference = TemplateRegistry().get("reference_proposal_draft")
    with pytest.raises(AuthoringError, match="AUTHORING_SOURCE_ROLE_CONFLICT"):
        session.apply_answers(reference, session.new_session(reference, mode="agent", notebook_references=True),
                              [{"key": "reference_proposals", "source_version_ids": ["proposal-v1"]},
                               {"key": "outline_document", "source_version_ids": ["proposal-v1"]}])


def test_generation_versions_include_outline_document():
    template = TemplateRegistry().get("rfp_response_proposal")
    current = session.new_session(template, mode="agent", notebook_references=True)
    updated = session.apply_answers(template, current, [{"key": "rfp_document", "source_version_ids": ["rfp-v1"]},
                                                        {"key": "reference_proposals", "source_version_ids": ["proposal-v1"]},
                                                        {"key": "outline_document", "source_version_ids": ["outline-v1"]}], skip_remaining=True)
    assert session.generation_versions(template, updated) == ["rfp-v1", "proposal-v1", "outline-v1"]
    # 목차 파일은 학습 문서가 아니다.
    assert session.reference_versions(template, updated) == ["proposal-v1"]


PROPOSAL = "시범 운영에서는 단계별 인수 목록을 사용한다."
GROUNDED_PROPOSAL = "시범 운영 기간에는 각 단계에서 인수할 항목을 목록으로 확인한다."
RFP = "서비스 전환 계획을 제출해야 한다."
TERMS = ("별빛 자동차보험 약관\n제1장 총칙\n계약자는 보험계약의 내용을 확인할 수 있다.\n"
         "제2장 보장내용\n보장 범위는 보험증권에 적는다.\n제3장 보험금의 지급\n"
         "보험금은 서류를 받은 후 심사한다. 지급이 늦어지면 서면으로 통지한다. 증서는 인편으로 배달한다.\n"
         "제4장 면책\n계약이 정한 면책 사유를 통지한다.")
MODIFIED = "지급이 늦어지면 전자우편으로 통지한다."
ADDED = "계약자는 온라인 창구에서 진행 상태를 확인할 수 있다."
RETAINED = "증서는 인편으로 배달한다."
EDITORIAL = "증서의 인편 배달 조항을 삭제한다."
PATH = "/api/v1/workspaces/ws-test/notebooks/nb-test/studio/authoring/sessions"


class FixtureSources:
    documents = {
        "rfp-v1": ("요구서.pdf", RFP),
        "proposal-v1": ("기존 제안서.docx", PROPOSAL),
        "terms-v1": ("기준 약관.txt", TERMS),
        "slides-v1": ("기존 발표.pptx", PROPOSAL),
    }

    def read(self, context, ids, **options):
        return tuple(SourceText(version, version, self.documents[version][0],
                                (SourceSection(version, None, "page", "7", None, self.documents[version][1]),), False)
                     for version in ids)


class FixtureModel:
    def __init__(self):
        self.prompts = []
        self.conflicting_terms = False
        self.repair_terms = False
        self.review_unavailable = False
        self.unmatched_review_quotes = 0
        self.split_payment = False
        self.repeat_chapter_heading = False
        self.facts_unavailable = False  # 사실 목록을 만들지 못해 앞선 방식(authoring_unit)으로 쓰는 경우

    def generate(self, context, prompt, cancel_check=None):
        self.prompts.append(prompt)
        name = prompt.schema_name
        if name == "authoring_facts" and self.facts_unavailable:
            raise StudioError("STUDIO_PROVIDER_UNAVAILABLE", 503)
        if name == "authoring_outline":
            data = {"sections": [{"key": "payment", "title": "보험금의 지급", "subsections": [
                {"title": "청구 절차", "purpose": "청구 서류 심사"},
                {"title": "지급 지연 통지", "purpose": "전자우편 통지"},
            ]}] if self.split_payment else []}
        elif name == "authoring_unit":
            if "[선택된 원문 근거]\n" in prompt.user:
                options = json.loads(prompt.user.split("[선택된 원문 근거]\n", 1)[1])
                assert options[0]["text"] == PROPOSAL
                return SimpleNamespace(data={"paragraphs": [{"text": GROUNDED_PROPOSAL, "refs": [options[0]["id"]]}]},
                                       provider_code="FIXTURE", model_id="fixture", connection_short_code="FIXTURE")
            if "[선택 가능한 근거 발췌]\n" in prompt.user:
                options = json.loads(prompt.user.split("[선택 가능한 근거 발췌]\n", 1)[1])
                excerpt = next(item for item in options if item["text"] == PROPOSAL)
                return SimpleNamespace(data={"excerpt_ids": [excerpt["id"]]}, provider_code="FIXTURE",
                                       model_id="fixture", connection_short_code="FIXTURE")
            def ref(text):
                return re.search(r'<source id="(S[0-9]+)"[^>]*>\n[^<]*' + re.escape(text), prompt.user).group(1)

            if "[기준 약관 구간]" in prompt.user:
                assert "전자우편" in prompt.user
                cited = ref(TERMS)
                paragraphs = [{"text": text, "refs": [cited]} for text in ("보험금은 서류를 받은 후 심사한다.", MODIFIED, ADDED)]
                if self.repeat_chapter_heading:
                    paragraphs[0]["text"] = "### 제 3 장 보험금의 지급\n" + paragraphs[0]["text"]
                if self.conflicting_terms and not (self.repair_terms and "[검수 결과와 고쳐 쓸 본문]" in prompt.user):
                    paragraphs.extend({"text": text, "refs": [cited]} for text in (RETAINED, EDITORIAL))
            else:
                paragraphs = [{"text": PROPOSAL, "refs": [ref(PROPOSAL)]}]
                if "요구서.pdf" in prompt.user:
                    paragraphs.append({"text": RFP, "refs": [ref(RFP)]})
            data = {"paragraphs": paragraphs, "summary": "작성 완료", "terms": []}
        elif name == "authoring_outline_requirements":
            # 목차 세션(WO-N12): 요구사항을 모두 첫 잎에 잇는다.
            leaf = re.search(r"^- \[(o[0-9]+)\]", prompt.user, re.M).group(1)
            requirements = prompt.user.split("<requirements>\n", 1)[1].split("</requirements>", 1)[0]
            data = {"rows": [{"requirement_id": rid, "leaf_key": leaf} for rid in re.findall(r"^- ([^:\n]+):", requirements, re.M)]}
        elif name == "authoring_terms_body_review":
            if self.review_unavailable:
                raise StudioError("STUDIO_VALIDATION_FAILED", 502)
            rows = json.loads(prompt.user.split("[검사할 본문]\n", 1)[1])
            assert rows and {row["section_title"] for row in rows} == {"제3장 보험금의 지급"}
            assert "확정한 각 문단의 section_title" in prompt.system
            if self.unmatched_review_quotes:
                self.unmatched_review_quotes -= 1
                data = {"issues": [{"unit_key": rows[0]["unit_key"], "quote": "기준 문서에만 있는 문장",
                                    "reason": "저장된 초안과 대조할 수 없는 인용"}]}
                return SimpleNamespace(data=data)
            data = {"issues": [{"unit_key": row["unit_key"], "quote": row["text"], "reason": "삭제 요청한 인편 배달을 본문에 유지했습니다."}
                               for row in rows if row["text"] == RETAINED]}
        else:
            data = {"items": []}
        return SimpleNamespace(data=data, provider_code="FIXTURE", model_id="fixture", connection_short_code="FIXTURE")


class FixtureRepository:
    """라우트·작성 서비스·워커 간 계약의 저장소 및 큐 대역."""

    output_id = "output-fixture"

    def __init__(self):
        self.content, self.revision, self.status = {}, 0, "completed"
        self.jobs, self.allowed = [], set(FixtureSources.documents)
        self.evidence, self.sources = [], []
        self.error_code = None

    def create_authoring_session(self, context, title, content, idempotency_key):
        self.add_revision(context, self.output_id, "generated", content)
        return {"output_id": self.output_id}

    def latest_content(self, context, output_id):
        content = copy.deepcopy(self.content)
        if self.error_code:
            content["error_code"] = self.error_code
        return self.revision, self.status, content

    def source_version_filenames(self, context, version_ids):
        return {version: FixtureSources.documents[version][0] for version in version_ids if version in self.allowed}

    def require_scope(self, connection, context, versions):
        if not set(versions) <= self.allowed:
            raise StudioError("NOTEBOOK_SCOPE_MISMATCH", 409)

    def authoring_apply(self, context, output_id, expected_revision, mutate, *, enqueue_step=None,
                        source_version_ids=(), reference_version_ids=()):
        assert expected_revision == self.revision
        versions = source_version_ids if enqueue_step else reference_version_ids
        self.require_scope(None, context, versions)
        self.authoring_merge(context, output_id, mutate)
        if enqueue_step:
            self.status = "queued"
            request = {"notebook_id": context.notebook_id, "source_version_ids": list(versions), "mode": "authoring",
                       "type_id": "authored_document", "settings": {"step": enqueue_step}}
            self.jobs.append(StudioV2Job(context.tenant_id, context.workspace_id, enqueue_step, output_id, context.actor_id, 1, 3, 1, request))
        return {"revision_no": self.revision, "queued": bool(enqueue_step), "state": self.content["state"]}

    def authoring_merge(self, context, output_id, mutate):
        self.add_revision(context, output_id, "generated", mutate(copy.deepcopy(self.content)))
        return copy.deepcopy(self.content)

    def add_revision(self, context, output_id, revision_type, content, *, sources=(), evidence=(), **kwargs):
        self.revision += 1
        self.content, self.sources, self.evidence = copy.deepcopy(content), list(sources), list(evidence)

    def get_customization(self, context):
        return {"instruction": ""}


@pytest.fixture
def writing(monkeypatch):
    app = FastAPI()
    monkeypatch.setattr(runtime, "_principal", lambda request, deps: SimpleNamespace(tenant_id="tenant-test", user_id="actor-test"))
    dependencies = SimpleNamespace(settings=SimpleNamespace(policy_version="test"),
                                   authorization_service=SimpleNamespace(authorize_action=lambda **_: None))

    @app.middleware("http")
    async def trace(request: Request, call_next):
        request.state.trace_id = "trace-authoring-fixture"
        return await call_next(request)

    @app.exception_handler(StudioError)
    async def studio_error(request: Request, error: StudioError):
        return runtime._error_response(error.status, error.code, request.state.trace_id)

    repository, model = FixtureRepository(), FixtureModel()
    templates, generators = TemplateRegistry(), GeneratorRegistry()
    pipeline = AuthoringPipeline(templates, FixtureSources(), model, None, repository.latest_content, checkpoint=repository.authoring_merge)
    generators.register(AuthoringGenerator(pipeline))
    register_authoring_routes(app, dependencies, AuthoringService(repository, templates))

    def finish(job, worker_id, *, state, error_code=None, after=None):
        repository.status, repository.error_code = state, error_code

    queue = SimpleNamespace(start=lambda job, worker_id: job, heartbeat=lambda *args, **kwargs: False, finish=finish)
    worker = StudioV2Worker(queue, repository, generators, SimpleNamespace(_transaction=lambda _: nullcontext()), worker_id="test-worker")
    with TestClient(app, headers={"Idempotency-Key": "test-authoring-flow-key"}) as client:
        yield client, repository, model, worker


def _chapter(outline, title=None):
    """목차에서 장 하나(1단계 항목과 그 하위)만 남긴다. 목차 세션(WO-N12)은 확인 단계에서 목차를 고쳐 확정한다."""
    start = next(index for index, item in enumerate(outline) if item["level"] == 1 and (title is None or item["title"] == title))
    end = next((index for index in range(start + 1, len(outline)) if outline[index]["level"] == 1), len(outline))
    return outline[start:end]


@pytest.mark.parametrize(("template", "answers", "versions"), [
    ("reference_proposal_draft", [{"key": "reference_proposals", "source_version_ids": ["proposal-v1"]},
                                 {"key": "purpose", "value": "새 고객의 운영 절차를 제안"}], ["proposal-v1"]),
    ("rfp_response_proposal", [{"key": "rfp_document", "source_version_ids": ["rfp-v1"]},
                               {"key": "reference_proposals", "source_version_ids": ["proposal-v1"]}], ["rfp-v1", "proposal-v1"]),
    ("insurance_terms_draft", [{"key": "base_terms", "source_version_ids": ["terms-v1"]},
                               {"key": "product_type", "value": "자동차보험"},
                               {"key": "changes", "value": "지급 지연 시 전자우편으로 통지하고 온라인 확인 창구를 신설"}], ["terms-v1"]),
])
def test_three_paths_through_routes_worker_reload_references_and_docx(writing, template, answers, versions):
    client, repo, model, worker = writing
    opened = client.post(PATH, json={"template_id": template})
    assert opened.status_code == 201, opened.text
    output = PATH + "/" + opened.json()["data"]["output_id"]
    receipt = client.post(output + "/answers", json={"expected_revision": 1, "answers": answers, "skip_remaining": True})
    assert receipt.status_code == 202, receipt.text
    job = repo.jobs.pop()
    assert job.request_json["source_version_ids"] == versions
    worker._process(job)

    review = client.get(output).json()["data"]
    assert review["state"] == "review", review["error_code"]
    outline_prompt = next(prompt.user for prompt in model.prompts if prompt.schema_name == "authoring_outline")
    # 학습 문서는 목차가 아니라 내용 참고다(WO-N12 §3-3): 제안서 목차 설계에는 학습 문서 글을 넣지 않는다.
    assert (FixtureSources.documents[versions[-1]][1] in outline_prompt) == (template == "insurance_terms_draft")
    assert bool(review["requirements"]) == (template == "rfp_response_proposal")
    if template == "insurance_terms_draft":
        assert review["outline"] is None
        selected = {"plan_sections": [section for section in review["plan"]["sections"] if section["key"] == "payment"]}
    else:
        selected = {"outline": _chapter(review["outline"])}
    receipt = client.put(output + "/review", json={"expected_revision": review["revision_no"], "confirm": True,
                                                 **selected, "output_formats": ["docx"]})
    assert receipt.status_code == 202, receipt.text
    job = repo.jobs.pop()
    assert job.request_json["source_version_ids"] == versions
    worker._process(job)

    completed = client.get(output).json()["data"]
    assert completed["state"] == "completed", completed["error_code"]
    assert [source["source_version_id"] for source in repo.sources] == versions
    assert {item["source_version_id"] for item in repo.evidence} == set(versions)
    assert {item["locator_value"] for item in repo.evidence} == {"7"}
    exported = export_v2("docx", {"output_id": repo.output_id, "title": completed["document"]["title"], "type_id": "authored_document",
                                  "revision": {"content": completed}, "evidence": repo.evidence}).content
    with ZipFile(io.BytesIO(exported)) as archive:
        body = archive.read("word/document.xml").decode()
    if template == "insurance_terms_draft":
        assert completed["document"]["title"] == "보험 약관 초안"
        assert "보험 약관 초안 초안" not in body
        changes = next(check for check in completed["document"]["checks"] if check["id"] == "terms_change_summary")
        assert changes["summary"] == {"unchanged": 1, "modified": 1, "new": 1, "delete_suggested": 1}
        assert completed["document"]["sections"][-1]["delete_suggested"] == ["증서는 인편으로 배달한다."]
        assert "전자우편" in body and "삭제 제안" in body
        # 근거 부록은 위치와 파일명을 가리키며, 작성하지 않은 조항을 본문에 싣지 않는다.
        assert not any(marker in body for marker in ("제1장 총칙", "제2장 보장내용", "제4장 면책"))
    else:
        assert PROPOSAL in body
        assert ("부록 A. 요구사항 대응표" in body) == (template == "rfp_response_proposal")
        assert "가격과 일정 정보: [작성 필요]" in completed["document"]["open_items"]
        assert "미결 항목 없음" not in body
        if template == "rfp_response_proposal":
            coverage = completed["document"]["coverage"]
            assert coverage
            # 목차 세션은 작성 시작 때 요구사항을 목차 잎에 잇는다(WO-N12 작업 4). 가짜 모델이 요구사항을 모두 첫 잎에 이으므로 대응표 행이 모두 작성 단위를 가리킨다(연결 못 한 요구사항이면 section_key None이 정상).
            assert {row["section_key"] for row in coverage} <= {section["key"] for section in completed["document"]["sections"]}


def _declined_extension(prompt, result) -> bool:
    """목차 워드 부분이 짧으면 오는 늘려 쓰기 요청(WO-N12 후속)에 늘리지 못한 답(빈 문단)을 돌려준다 — 처음 답이 남아
    이 파일의 근거 검사 시험이 보는 호출 순서가 그대로다."""
    if prompt.schema_name == "authoring_unit" and "[분량 부족]" in prompt.user:
        result.data["paragraphs"] = []
        return True
    return False


@pytest.mark.parametrize(("claim", "warning"), [
    ("이 사업은 목록 999건을 처리한다.", "ANCHOR_MISMATCH"),
    ("현행 검색과 반출 과정에 일부 불편이 있다.", "UNSUPPORTED_SOURCE_CLAIM"),
    ("현행 검색 절차를 검토하고 개선안을 제안한다.", None),
    ("현행 검색과 반출은 별도 화면에서 처리한다.", None),
    ("현재 운영 현황은 포함하지 않는다.", None),
    ("다만 현재 사업의 일정·가격·담당자는 확정하지 않으며, 이 부분은 미결로 남긴다.", None),
    ("발주 배경은 명시돼 있지 않으며, 시범 운영에서는 단계별 인수 목록을 사용한다.", None),
    ("제안사 정보와 가격은 현재 미결로 둔다.", None),
    ("현재 운영 현황은 불안정하지만 가격은 확정하지 않는다.", "UNSUPPORTED_SOURCE_CLAIM"),
])
def test_proposal_grounding_requires_correction_before_resume(writing, monkeypatch, claim, warning):
    client, repo, model, worker = writing
    model.facts_unavailable = True
    generate = model.generate
    calls = []

    def generate_with_claim(context, prompt, cancel_check=None):
        result = generate(context, prompt, cancel_check)
        if _declined_extension(prompt, result):
            return result
        if prompt.schema_name == "authoring_unit":
            calls.append(prompt.user)
            if "[선택 가능한 근거 발췌]" in prompt.user:
                result.data["excerpt_ids"] = []
            elif len(calls) == 2 or "[근거 검사 후 수정]" in prompt.user or "[근거에 없는 숫자]" in prompt.user:
                result.data["paragraphs"][0]["text"] = claim
        return result

    monkeypatch.setattr(model, "generate", generate_with_claim)
    opened = client.post(PATH, json={"template_id": "reference_proposal_draft"})
    output = PATH + "/" + opened.json()["data"]["output_id"]
    assert client.post(output + "/answers", json={"expected_revision": 1, "skip_remaining": True, "answers": [
        {"key": "reference_proposals", "source_version_ids": ["proposal-v1"]},
        {"key": "purpose", "value": "도서관 업무 절차 개선. 현행 검색과 반출은 별도 화면에서 처리한다."},
    ]}).status_code == 202
    worker._process(repo.jobs.pop())
    review = client.get(output).json()["data"]
    # 목차 세션(WO-N12): 1단계 두 장만 남기고 각 1쪽(작성 단위 하나씩)으로 확정한다.
    chapters = [{**item, "pages": 1} for item in review["outline"] if item["level"] == 1][:2]
    assert client.put(output + "/review", json={"expected_revision": review["revision_no"], "confirm": True,
                                                "outline": chapters}).status_code == 202
    worker._process(repo.jobs.pop())
    current = client.get(output).json()["data"]
    assert len(calls) >= 2
    if warning is None:
        assert current["state"] == "completed"
        return
    # 목차 세션(WO-N12 §3-8): 근거 불일치는 멈추지 않고 flagged로 표시한 채 끝까지 쓴다.
    assert current["state"] == "completed"
    assert current["units"][0]["status"] == "done"
    unit = current["units"][1]
    assert unit["status"] == "flagged"
    # 근거에 없는 값은 본문에서도 확인 필요로 바꾸고 함께 알린다
    assert [item["code"] for item in unit["warnings"]] == [warning, *(["NUMBER_WITHHELD"] if "999건" in claim else [])]
    assert "999건" not in str(unit["paragraphs"])
    flagged = next(check for check in current["document"]["checks"] if check["id"] == "flagged_review")
    assert flagged["summary"] == {"items": 1} and flagged["items"][0]["unit_key"] == unit["key"]
    control = output + "/control"
    assert client.post(control, json={"action": "reopen", "expected_revision": current["revision_no"]}).status_code == 202
    current = client.get(output).json()["data"]
    assert client.put(output + "/units/" + unit["key"], json={"expected_revision": current["revision_no"],
                                                              "paragraphs": [unit["paragraphs"][0]["text"], "다른 문장 추가"]}).status_code == 422
    assert client.put(output + "/units/" + unit["key"], json={"expected_revision": current["revision_no"],
                                                              "paragraphs": [PROPOSAL]}).status_code == 202
    edited = client.get(output).json()["data"]
    assert client.post(control, json={"action": "resume", "expected_revision": edited["revision_no"]}).status_code == 202
    worker._process(repo.jobs.pop())
    final = client.get(output).json()["data"]
    assert final["state"] == "completed"
    assert final["units"][0] == current["units"][0]
    assert final["units"][1]["paragraphs"] == [{"text": PROPOSAL, "refs": [], "origin": "user"}]
    assert not final["units"][1]["warnings"]
    assert len(calls) == (5 if "999건" in claim else 4)  # 근거 없는 숫자는 한 번 더 고쳐 쓰게 한다


@pytest.mark.parametrize("template", ["rfp_response_proposal", "reference_proposal_draft"])
@pytest.mark.parametrize("invalid_attempts", [1, 2])
def test_proposal_automatically_repairs_grounding_before_storing_a_unit(writing, monkeypatch, template, invalid_attempts):
    client, repo, model, worker = writing
    model.facts_unavailable = True
    generate = model.generate
    prompts = []

    def generate_with_claim(context, prompt, cancel_check=None):
        result = generate(context, prompt, cancel_check)
        if _declined_extension(prompt, result):
            return result
        if prompt.schema_name == "authoring_unit":
            prompts.append(prompt.user)
            if len(prompts) <= invalid_attempts:
                result.data["paragraphs"][0]["text"] = "현재 장비 999대가 고장 상태이다."
        return result

    monkeypatch.setattr(model, "generate", generate_with_claim)
    opened = client.post(PATH, json={"template_id": template}).json()["data"]
    output = PATH + "/" + opened["output_id"]
    answers = [{"key": "reference_proposals", "source_version_ids": ["proposal-v1"]}]
    if template == "rfp_response_proposal":
        answers.insert(0, {"key": "rfp_document", "source_version_ids": ["rfp-v1"]})
    else:
        answers.append({"key": "purpose", "value": "도서관 업무 절차 개선"})
    assert client.post(output + "/answers", json={"expected_revision": 1, "answers": answers,
                                                 "skip_remaining": True}).status_code == 202
    worker._process(repo.jobs.pop())
    review = client.get(output).json()["data"]
    assert client.put(output + "/review", json={"expected_revision": review["revision_no"], "confirm": True,
                                                "plan_sections": review["plan"]["sections"][:1]}).status_code == 202
    worker._process(repo.jobs.pop())
    completed = client.get(output).json()["data"]
    assert completed["state"] == "completed"
    assert "[근거 검사 후 수정]" in prompts[1]
    assert "ANCHOR_MISMATCH" in prompts[1]
    assert "UNSUPPORTED_SOURCE_CLAIM" in prompts[1]
    if invalid_attempts == 2:
        assert "[원문만 사용해 다시 작성]" in prompts[2]
        assert "장비 999대" not in prompts[2]
        assert "[선택된 원문 근거]" in prompts[3]
        assert GROUNDED_PROPOSAL in str(completed["document"])
        assert "본문 보완" not in str(completed["document"])
    assert "999대" not in str(completed["document"])


def test_rfp_quantity_anchors_keep_units_when_translating_english_evidence():
    from daon2_user_api.document_understanding_adapter import _evidence_anchors

    source = _evidence_anchors("Digitize 240 catalogue records. Verify 30 samples. Delivery in eight weeks. Retain the three-phase structure.")
    assert _evidence_anchors("목록 240건, 표본 30개, 8주, 3단계").issubset(source)
    assert _evidence_anchors("여덟 주 이내에 최종 인계한다.") == _evidence_anchors("8주 안에 최종 인계한다.")
    assert _evidence_anchors("여덟 주에 인계한다.").issubset(source)
    for wrong in ("목록 241건", "표본 31건", "8개월", "4단계", "아홉 주 안에 인계한다"):
        assert not _evidence_anchors(wrong).issubset(source)
    phases = _evidence_anchors("Phase one: review data. Phase two: build search. Phase three: train staff.")
    assert _evidence_anchors("1단계, 2단계, 3단계").issubset(phases)
    assert not _evidence_anchors("1주, 2주, 3주").issubset(phases)


def test_reference_proposal_prompt_keeps_roles_and_work_without_prior_names():
    from daon2_user_api.authoring.pipeline import _reference_proposal_passage
    from daon2_user_api.studio_context_builder import Passage

    original = Passage("S1", "version", "source", "QA123-fixture.pdf", "span", "page", "1", "old heading", (
        "QA123 synthetic reference proposal - Previous Library catalogue\n"
        "Phase one: review data; phase two: implement search.\n"
        "Delivery owner: Old Delivery Team. Review owner: Old Review Team.\n"
        "Synthetic fixture only. No commercial commitments."
    ))
    prompt = _reference_proposal_passage(original)
    assert "Phase one: review data; phase two: implement search." in prompt.text
    assert all(role in prompt.text for role in ("Delivery owner", "Review owner"))
    assert not any(name in prompt.text for name in ("QA123", "Previous Library", "Old Delivery Team", "Old Review Team", "fixture"))
    assert (prompt.ref, prompt.source_version_id, prompt.evidence_span_id) == (original.ref, original.source_version_id, original.evidence_span_id)
    assert "Old Delivery Team" in original.text


def test_cross_language_rfp_coverage_links_only_paragraphs_present_in_cited_body():
    from daon2_user_api.authoring.pipeline import AuthoringPipeline

    body = "도서관 담당자가 목록을 CSV로 내보내도록 실습을 진행한다."
    sample = "검수 단계에서 표본 31건을 확인한다."
    findings = [
        {"id": "REQ-001", "status": "covered", "paragraph_id": "P1"},
        {"id": "REQ-002", "status": "covered", "paragraph_id": "P999"},
        {"id": "REQ-003", "status": "covered", "paragraph_id": "P2"},
    ]
    llm = SimpleNamespace(generate=lambda *_args, **_kwargs: SimpleNamespace(data={"rows": findings}))
    pipeline = AuthoringPipeline(None, None, llm, None, lambda *_: {})
    ctx = SimpleNamespace(context=None, cancel_check=lambda: None)
    session = {"plan": {"sections": [{"key": "approach", "requirement_ids": ["REQ-001", "REQ-002", "REQ-003"]}]}, "requirements": [
        {"id": "REQ-001", "text": "show the library team how to export CSV", "mandatory": True},
        {"id": "REQ-002", "text": "verify thirty samples", "mandatory": True},
        {"id": "REQ-003", "text": "verify 30 samples", "mandatory": True},
        {"id": "REQ-004", "text": "delivery in eight weeks", "mandatory": True},
    ]}
    rows = pipeline._check_rfp_coverage(ctx, session, [{"key": "approach__u1", "title": "수행 방법",
                                                       "paragraphs": [{"text": text, "refs": ["S1"]} for text in (body, sample)]},
                                                      {"key": "schedule__u1", "title": "납품 일정",
                                                       "paragraphs": [{"text": "여덟 주 안에 인계한다.", "refs": ["S1"]}]}])
    assert [(row["status"], row["section_key"]) for row in rows] == [
        ("covered", "approach__u1"), ("partial", "approach__u1"), ("partial", "approach__u1"), ("covered", "schedule__u1"),
    ]


@pytest.mark.parametrize("invalid", ["unknown_selection", "unknown_citation", "verbatim", "unsupported_number"])
def test_proposal_last_recovery_rejects_unverified_prose(writing, monkeypatch, invalid):
    client, repo, model, worker = writing
    model.facts_unavailable = True
    generate = model.generate

    def non_excerpt(context, prompt, cancel_check=None):
        result = generate(context, prompt, cancel_check)
        if prompt.schema_name == "authoring_unit":
            if "[선택된 원문 근거]" in prompt.user:
                para = result.data["paragraphs"][0]
                if invalid == "unknown_citation":
                    para["refs"] = ["unknown-excerpt"]
                elif invalid == "verbatim":
                    para["text"] = PROPOSAL
                else:
                    para["text"] = "시범 운영에서는 인수 항목 999건을 확인한다."
            elif "[선택 가능한 근거 발췌]" in prompt.user:
                if invalid != "unknown_selection":
                    return result
                result.data["excerpt_ids"] = ["unknown-excerpt"]
            else:
                result.data["paragraphs"][0]["text"] = "현재 사업은 999개 특수 장비를 사용한다."
        return result

    monkeypatch.setattr(model, "generate", non_excerpt)
    opened = client.post(PATH, json={"template_id": "reference_proposal_draft"}).json()["data"]
    path = PATH + "/" + opened["output_id"]
    assert client.post(path + "/answers", json={"expected_revision": 1, "skip_remaining": True, "answers": [
        {"key": "reference_proposals", "source_version_ids": ["proposal-v1"]},
        {"key": "purpose", "value": "도서관 업무 절차 개선"},
    ]}).status_code == 202
    worker._process(repo.jobs.pop())
    review = client.get(path).json()["data"]
    assert client.put(path + "/review", json={"expected_revision": review["revision_no"], "confirm": True,
                                              "plan_sections": review["plan"]["sections"][:1]}).status_code == 202
    worker._process(repo.jobs.pop())
    result = client.get(path).json()["data"]
    assert result["state"] == "completed"  # 목차 세션: 검증을 통과하지 못한 본문은 flagged로 표시하고 계속한다(WO-N12)
    unit = result["units"][0]
    assert unit["status"] == "flagged"
    adopted = " ".join(item["text"] for item in unit["paragraphs"])
    assert "인수 항목 999건" not in adopted and PROPOSAL not in adopted  # 거부한 복구 문장은 본문에 채택되지 않는다
    assert unit["warnings"] or NO_MATERIAL in adopted


def test_proposal_grounding_recognizes_model_written_inline_reference_spellings():
    from daon2_user_api.authoring.pipeline import AuthoringPipeline
    from daon2_user_api.studio_context_builder import ContextPack, Passage

    template = TemplateRegistry().get("reference_proposal_draft")
    pack = ContextPack((Passage("S1", "1", "1", "fixture", None, "page", "1", None, PROPOSAL),
                        Passage("S2", "2", "2", "fixture", None, "page", "1", None, RFP)), False, 2)
    data = {"paragraphs": [{"text": f"{PROPOSAL} ref:S1,ref:S2", "refs": []},
                           {"text": f"{RFP} (S2)", "refs": []},
                           {"text": f"{RFP} [근거 라벨: S2]", "refs": []}]}
    paragraphs, warnings, _ = AuthoringPipeline._checked_unit_paragraphs(
        data, template, {"key": "background", "title": "사업 배경"}, pack, [], {})
    assert not warnings.items
    assert [(p["text"], p["refs"]) for p in paragraphs] == [(PROPOSAL, ["S1", "S2"]), (RFP, ["S2"]), (RFP, ["S2"])]


@pytest.mark.parametrize(("rfp_text", "text", "refs", "rejected"), [
    ("Delivery in eight weeks.", "RFP는 주간 시연을 포함한 8주 일정을 요구한다.", ["S1", "S2"], True),
    ("Delivery in eight weeks.", "참고 제안서의 방법을 채택해 주간 시연을 진행한다.", ["S2"], False),
    ("Delivery in eight weeks. Weekly demonstrations required.", "RFP는 8주 동안 주간 시연을 요구한다.", ["S1"], False),
])
def test_rfp_does_not_turn_reference_demonstrations_into_rfp_requirements(rfp_text, text, refs, rejected):
    from daon2_user_api.authoring.pipeline import AuthoringPipeline
    from daon2_user_api.studio_context_builder import ContextPack, Passage

    rfp = Passage("S1", "1", "1", "rfp", None, "page", "1", None, rfp_text)
    reference = Passage("S2", "2", "2", "proposal", None, "page", "1", None, "Example plan: weekly demonstrations.")
    template = TemplateRegistry().get("rfp_response_proposal")
    _, warnings, _ = AuthoringPipeline._checked_unit_paragraphs(
        {"paragraphs": [{"text": text, "refs": refs}]}, template, {"key": "schedule", "title": "추진 일정"},
        ContextPack((rfp, reference), False, 2), [], {}, rfp_passages=(rfp,))
    assert any(w["code"] == "UNSUPPORTED_SOURCE_CLAIM" for w in warnings.items) is rejected


def test_rfp_preserves_grounded_body_but_moves_explicit_missing_material_to_open_items():
    from daon2_user_api.authoring.pipeline import AuthoringPipeline
    from daon2_user_api.studio_context_builder import ContextPack, Passage

    body = "수행 책임자는 납품을 맡고 검토 책임자는 결과를 확인한다."
    gap = "실제 투입 인원은 [자료 없음]으로 두고 추후 확정한다."
    pack = ContextPack((Passage("S1", "1", "1", "proposal", None, "page", "1", None, body),), False, 1)
    template = TemplateRegistry().get("rfp_response_proposal")
    unit = {"key": "team", "title": "수행 조직과 역할"}
    for data in (
        [{"text": body, "refs": ["S1"]}, {"text": gap, "refs": []}],
        [{"text": f"{body} {gap}", "refs": ["S1"]}],
        [{"text": f"{body} 확정된 조직은 별도 명단이 필요하여 현재 입력 범위에서는 세부 인원을 제시할 수 없다.", "refs": ["S1"]}],
    ):
        paragraphs, warnings, pending = AuthoringPipeline._checked_unit_paragraphs(
            {"paragraphs": data}, template, unit, pack, [], {})
        assert not warnings.items
        assert paragraphs == [{"text": body, "refs": ["S1"], "origin": "sourced"}]
        assert pending == ["수행 조직과 역할: [작성 필요]"]
    paragraphs, _, pending = AuthoringPipeline._checked_unit_paragraphs(
        {"paragraphs": [{"text": gap, "refs": []}]}, template, unit, pack, [], {})
    assert "[자료 없음]" in paragraphs[0]["text"] and not pending


def test_skipped_proposal_price_remains_open_when_automatic_grounding_fails(writing, monkeypatch):
    client, repo, model, worker = writing
    generate = model.generate

    def unsupported_price(context, prompt, cancel_check=None):
        result = generate(context, prompt, cancel_check)
        if prompt.schema_name == "authoring_unit":
            if "excerpt_ids" in result.data:
                result.data["excerpt_ids"] = []
            else:
                result.data["paragraphs"][0]["text"] = "계약 가격은 999원으로 확정했다."
        return result

    monkeypatch.setattr(model, "generate", unsupported_price)
    opened = client.post(PATH, json={"template_id": "reference_proposal_draft"}).json()["data"]
    output = PATH + "/" + opened["output_id"]
    assert client.post(output + "/answers", json={"expected_revision": 1, "skip_remaining": True, "answers": [
        {"key": "reference_proposals", "source_version_ids": ["proposal-v1"]},
        {"key": "purpose", "value": "도서관 업무 절차 개선"},
    ]}).status_code == 202
    worker._process(repo.jobs.pop())
    review = client.get(output).json()["data"]
    assert client.put(output + "/review", json={"expected_revision": review["revision_no"], "confirm": True,
                                                "outline": _chapter(review["outline"], "사업비")}).status_code == 202
    worker._process(repo.jobs.pop())
    result = client.get(output).json()["data"]
    assert result["state"] == "completed"
    assert "가격과 일정 정보: [작성 필요]" in result["document"]["open_items"]
    assert "999원" not in str(result["document"])


def test_proposal_keeps_grounded_body_and_moves_unreferenced_unknowns_to_open_items(writing, monkeypatch):
    client, repo, model, worker = writing
    model.facts_unavailable = True
    generate = model.generate

    def with_pending(context, prompt, cancel_check=None):
        result = generate(context, prompt, cancel_check)
        if prompt.schema_name == "authoring_unit":
            result.data["paragraphs"].append({"text": "추가 검증 절차는 제공된 자료에 없다. [자료 없음]", "refs": []})
        return result

    monkeypatch.setattr(model, "generate", with_pending)
    opened = client.post(PATH, json={"template_id": "rfp_response_proposal"}).json()["data"]
    output = PATH + "/" + opened["output_id"]
    assert client.post(output + "/answers", json={"expected_revision": 1, "skip_remaining": True, "answers": [
        {"key": "rfp_document", "source_version_ids": ["rfp-v1"]},
        {"key": "reference_proposals", "source_version_ids": ["proposal-v1"]},
    ]}).status_code == 202
    worker._process(repo.jobs.pop())
    review = client.get(output).json()["data"]
    assert client.put(output + "/review", json={"expected_revision": review["revision_no"], "confirm": True,
                                                "plan_sections": review["plan"]["sections"][:1]}).status_code == 202
    worker._process(repo.jobs.pop())
    result = client.get(output).json()["data"]
    assert result["state"] == "completed"
    assert any(item.endswith("[작성 필요]") and result["units"][0]["title"] in item
               for item in result["document"]["open_items"])
    assert all("추가 검증 절차" not in p["text"] for s in result["document"]["sections"] for p in s["paragraphs"])


def test_docx_uses_existing_subsection_for_legacy_coverage():
    sections = [
        {"key": "schedule__u1", "title": "운영 개요", "paragraphs": [{"text": "사용자를 안내한다."}]},
        {"key": "schedule__u2", "title": "검수 일정", "paragraphs": [{"text": "8주 안에 납품을 완료한다."}]},
    ]
    doc = {"title": "제안서", "sections": sections, "coverage": [
        {"requirement_id": "REQ-001", "text": "8주 안에 납품한다.", "section_key": "schedule", "status": "covered"},
    ]}
    output = {"type_id": "authored_document", "output_id": "fixture", "title": doc["title"], "revision": {"content": {"document": doc}}}
    table = next(entry[1] for entry in authored_elements(output) if entry[0] == "table")
    assert table[1][2] == "검수 일정"
    view = _view({"document": doc}, 37, "completed")["document"]
    assert view["coverage"][0]["section_key"] == "schedule__u2"
    assert doc["coverage"][0]["section_key"] == "schedule"
    with ZipFile(io.BytesIO(export_v2("docx", output).content)) as archive:
        body = archive.read("word/document.xml").decode()
    assert "검수 일정</w:t>" in body
    assert "<w:tblHeader/>" in body
    assert "<w:cantSplit/>" in body
    assert "<w:pageBreakBefore/>" in body
    assert '<w:br w:type="page"/>' not in body


@pytest.mark.parametrize(("analysis", "key"), [("rfp_requirements", "proposer_profile"), ("base_document", "price_schedule")])
def test_legacy_proposal_docx_keeps_skipped_inputs_open(analysis, key):
    doc = {"title": "제안서", "analysis": analysis, "sections": [], "open_items": [],
           "assumptions": [{"key": key, "reason": "user_skipped", "default": "[작성 필요]"}]}
    output = {"type_id": "authored_document", "output_id": "fixture", "title": doc["title"], "revision": {"content": {"document": doc}}}
    with ZipFile(io.BytesIO(export_v2("docx", output).content)) as archive:
        body = archive.read("word/document.xml").decode()
    assert f"{session.INPUT_NAMES[key]}: [작성 필요]" in body
    assert body.count(f"{session.INPUT_NAMES[key]}:") == 1 and f"{key}:" not in body
    assert "미결 항목 없음" not in body
    view = _view({"document": doc}, 37, "completed")["document"]
    assert view["open_items"] == [f"{session.INPUT_NAMES[key]}: [작성 필요]"]
    assert doc["open_items"] == []


def _generate_payment_terms(writing):
    client, repo, _, worker = writing
    opened = client.post(PATH, json={"template_id": "insurance_terms_draft"})
    assert opened.status_code == 201, opened.text
    output = PATH + "/" + opened.json()["data"]["output_id"]
    receipt = client.post(output + "/answers", json={"expected_revision": 1, "skip_remaining": True, "answers": [
        {"key": "base_terms", "source_version_ids": ["terms-v1"]},
        {"key": "product_type", "value": "자동차보험"},
        {"key": "changes", "value": "전자우편으로 통지하고 인편 배달을 삭제"},
    ]})
    assert receipt.status_code == 202, receipt.text
    worker._process(repo.jobs.pop())
    review = client.get(output).json()["data"]
    sections = [section for section in review["plan"]["sections"] if section["key"] == "payment"]
    receipt = client.put(output + "/review", json={"expected_revision": review["revision_no"], "confirm": True,
                                                 "plan_sections": sections, "output_formats": ["docx"]})
    assert receipt.status_code == 202, receipt.text
    worker._process(repo.jobs.pop())
    return output, client.get(output).json()["data"]


def test_notebook_terms_writes_selected_chapter_once_even_if_outline_splits_it(writing):
    _, _, model, _ = writing
    model.split_payment = True
    _, completed = _generate_payment_terms(writing)

    assert completed["state"] == "completed"
    assert [unit["section_key"] for unit in completed["units"]] == ["payment"]
    body = [p["text"] for unit in completed["units"] for p in unit["paragraphs"]]
    assert body.count(MODIFIED) == 1


def test_terms_chapter_heading_only_appears_as_the_section_title(writing):
    _, repo, model, _ = writing
    model.repeat_chapter_heading = True

    _, completed = _generate_payment_terms(writing)

    assert completed["state"] == "completed"
    section, = completed["document"]["sections"]
    assert section["title"] == "제3장 보험금의 지급"
    assert section["paragraphs"][0]["text"] == "보험금은 서류를 받은 후 심사한다."
    assert section["delete_suggested"] == ["증서는 인편으로 배달한다."]
    exported = export_v2("docx", {"output_id": repo.output_id, "title": completed["document"]["title"],
                                  "type_id": "authored_document", "revision": {"content": completed},
                                  "evidence": repo.evidence}).content
    with ZipFile(io.BytesIO(exported)) as archive:
        docx = archive.read("word/document.xml").decode()
    assert "제 3 장 보험금의 지급" not in docx
    assert "보험금은 서류를 받은 후 심사한다." in docx


def test_terms_chapter_heading_strips_joined_article_prefix_but_preserves_references():
    from daon2_user_api.authoring.diff import strip_repeated_chapter_heading

    title = "제3장 보험금의 지급"
    assert strip_repeated_chapter_heading("제3장 보험금의 지급 제11조 보험금 청구", title) == "제11조 보험금 청구"
    paragraph = "제3장 보험금의 지급 규정을 따릅니다."
    assert strip_repeated_chapter_heading(paragraph, title) == paragraph
    assert strip_repeated_chapter_heading("제4장 면책", title) == "제4장 면책"


def test_terms_review_detects_repeated_numbered_headings_without_model_findings():
    from daon2_user_api.authoring.terms_review import review_terms_body

    ctx = SimpleNamespace(context=None, cancel_check=lambda: None)
    model = SimpleNamespace(generate=lambda *args, **kwargs: SimpleNamespace(data={"issues": []}))
    unit = {"key": "payment-1", "section_title": "보험금의 지급", "title": "지급",
            "paragraphs": [{"text": "제11조(보험금 청구)\n서류를 확인한다."},
                           {"text": "제11조의2(지급 절차)\n절차를 안내한다."},
                           {"text": "제11조 (청구 서류 심사)\n서류를 심사한다."},
                           {"text": "제11조에 따른 서류를 제출한다."}]}
    findings = review_terms_body(ctx, model, changes="기준 약관의 심사 절차를 유지한다.",
                                 units=[unit], context_chars=10000)
    assert [(issue["unit_key"], issue["quote"]) for issue in findings] == [
        ("payment-1", "제11조 (청구 서류 심사)"),
    ]


def test_terms_body_conflict_pauses_until_edited_and_rechecked(writing):
    client, repo, model, worker = writing
    model.conflicting_terms = True
    output, paused = _generate_payment_terms(writing)
    assert (paused["state"], paused["pause_reason"], paused["document"]) == ("paused", "terms_review", None)
    issue, = paused["terms_review"]
    assert issue["quote"] == RETAINED
    receipt = client.post(output + "/control", json={"action": "resume", "expected_revision": paused["revision_no"]})
    assert receipt.status_code == 409, receipt.text
    assert "AUTHORING_TERMS_REVIEW_REQUIRED" in receipt.text
    assert not repo.jobs
    receipt = client.put(output + "/units/" + issue["unit_key"],
                         json={"expected_revision": paused["revision_no"], "paragraphs": [MODIFIED]})
    assert receipt.status_code == 202, receipt.text
    edited = client.get(output).json()["data"]
    receipt = client.post(output + "/control", json={"action": "resume", "expected_revision": edited["revision_no"]})
    assert receipt.status_code == 202, receipt.text
    worker._process(repo.jobs.pop())
    completed = client.get(output).json()["data"]
    assert completed["state"] == "completed"
    assert not completed["terms_review"]
    assert [prompt.schema_name for prompt in model.prompts].count("authoring_terms_body_review") == 3
    exported = export_v2("docx", {"output_id": repo.output_id, "title": completed["document"]["title"],
                                  "type_id": "authored_document", "revision": {"content": completed},
                                  "evidence": repo.evidence}).content
    with ZipFile(io.BytesIO(exported)) as archive:
        body = archive.read("word/document.xml").decode()
    assert MODIFIED in body
    # 기준 조항은 변경 추적에 표시될 수 있지만 편집 지시 문장은 내보내지 않는다.
    assert EDITORIAL not in body


def test_terms_body_repair_is_checked_before_completing(writing):
    _, _, model, _ = writing
    model.conflicting_terms = True
    model.repair_terms = True
    _, completed = _generate_payment_terms(writing)
    assert completed["state"] == "completed"
    assert not completed["terms_review"]
    assert [prompt.schema_name for prompt in model.prompts].count("authoring_terms_body_review") == 2
    assert all(RETAINED not in p["text"] and EDITORIAL not in p["text"]
               for unit in completed["units"] for p in unit["paragraphs"])


def test_terms_review_accepts_only_matching_words_when_the_model_flattens_whitespace():
    from daon2_user_api.authoring.terms_review import review_terms_body

    original = "제13조 청구 결과\n인편으로 전달한다."
    context = SimpleNamespace(context=None, cancel_check=lambda: None)
    model = SimpleNamespace(generate=lambda *args, **kwargs: SimpleNamespace(data={"issues": [
        {"unit_key": "payment-1", "quote": "제13조 청구 결과 인편으로 전달한다.", "reason": "삭제 요청과 충돌"},
    ]}))
    units = [{"key": "payment-1", "section_title": "보험금의 지급", "title": "청구 결과",
              "paragraphs": [{"text": original}]}]
    issues = review_terms_body(context, model, changes="인편 전달을 삭제한다.", units=units, context_chars=10000)
    assert issues == [{"unit_key": "payment-1", "quote": original, "reason": "삭제 요청과 충돌"}]


def test_terms_review_does_not_require_obsolete_delivery_method_in_the_current_clause():
    from daon2_user_api.authoring.terms_review import review_terms_body

    current = "제12조 지급 지연 안내\n지급이 늦어지면 이메일로 안내한다."
    outdated = "제13조 청구 결과\n청구 결과는 인편으로 배달한다."
    context = SimpleNamespace(context=None, cancel_check=lambda: None)
    model = SimpleNamespace(generate=lambda *args, **kwargs: SimpleNamespace(data={"issues": [
        {"unit_key": "payment-1", "quote": current, "reason": "변경 전 방식이 본문에 없어 전후 대조가 어렵습니다.",
         "kind": "before_value_missing", "previous_text": "우편", "replacement_text": "이메일"},
        {"unit_key": "payment-1", "quote": outdated, "reason": "삭제 요청한 인편 배달을 본문에 유지했습니다."},
    ]}))
    unit = {"key": "payment-1", "section_title": "제3장 보험금의 지급", "title": "지급",
            "paragraphs": [{"text": current}, {"text": outdated}]}
    findings = review_terms_body(context, model, changes="우편 대신 이메일로 안내하고 인편 배달은 삭제한다.",
                                 units=[unit], context_chars=10000)
    assert [issue["quote"] for issue in findings] == [outdated]


def test_terms_body_review_retries_saved_text_when_verifier_unavailable(writing):
    client, repo, model, worker = writing
    model.review_unavailable = True
    output, paused = _generate_payment_terms(writing)
    assert (paused["state"], paused["pause_reason"], paused["document"]) == ("paused", "terms_review_unavailable", None)
    model.review_unavailable = False
    count = [prompt.schema_name for prompt in model.prompts].count("authoring_unit")
    receipt = client.post(output + "/control", json={"action": "resume", "expected_revision": paused["revision_no"]})
    assert receipt.status_code == 202, receipt.text
    worker._process(repo.jobs.pop())
    assert client.get(output).json()["data"]["state"] == "completed"
    assert [prompt.schema_name for prompt in model.prompts].count("authoring_unit") == count


@pytest.mark.parametrize(("invalid_replies", "expected_state"), [(1, "completed"), (2, "paused")])
def test_terms_body_review_rechecks_unmatched_quote_once(writing, invalid_replies, expected_state):
    _, _, model, _ = writing
    model.unmatched_review_quotes = invalid_replies

    _, result = _generate_payment_terms(writing)

    assert result["state"] == expected_state
    assert result["units"][0]["locked"] is False
    assert [prompt.schema_name for prompt in model.prompts].count("authoring_unit") == 1
    assert [prompt.schema_name for prompt in model.prompts].count("authoring_terms_body_review") == 2
    if expected_state == "paused":
        assert (result["pause_reason"], result["document"]) == ("terms_review_unavailable", None)


def test_review_route_accepts_style_source_version_id(writing):
    client, repo, model, worker = writing
    opened = client.post(PATH, json={"template_id": "general_document"}).json()["data"]
    output = PATH + "/" + opened["output_id"]
    assert client.post(output + "/answers", json={"expected_revision": 1, "skip_remaining": True, "answers": [
        {"key": "document_goal", "value": "운영 보고"},
        {"key": "style_references", "source_version_ids": ["proposal-v1", "slides-v1"]},
    ]}).status_code == 202
    repo.jobs.clear()
    repo.status = "completed"
    repo.content.update({"state": "review", "requirements": [], "units": [],
                         "plan": {"sections": [{"key": "a", "title": "A", "purpose": "", "requirement_ids": []}], "assumptions": []}})
    data = client.get(output).json()["data"]
    assert data["format_question"] == "학습 문서에 PPTX와 DOCX가 함께 있습니다. 어떤 형식으로 만들까요?"
    blocked = client.put(output + "/review", json={"expected_revision": data["revision_no"], "confirm": True})
    assert blocked.status_code == 422
    assert blocked.json()["error"]["code"] == "AUTHORING_FORMAT_REQUIRED"  # 공개 오류 코드로 그대로 나간다
    receipt = client.put(output + "/review", json={"expected_revision": data["revision_no"], "confirm": True,
                                                 "output_formats": ["pptx"], "style_source_version_id": "slides-v1"})
    assert receipt.status_code == 202, receipt.text
    assert repo.content["output_formats"] == ["pptx"]
    assert repo.content["style_source_version_id"] == "slides-v1"
    assert repo.content["state"] == "generating"


def test_worker_rechecks_access_revoked_after_queue(writing):
    client, repo, model, worker = writing
    opened = client.post(PATH, json={"template_id": "reference_proposal_draft"}).json()["data"]
    output = PATH + "/" + opened["output_id"]
    response = client.post(output + "/answers", json={"expected_revision": 1, "skip_remaining": True, "answers": [
        {"key": "reference_proposals", "source_version_ids": ["proposal-v1"]}, {"key": "purpose", "value": "새 제안서"},
    ]})
    assert response.status_code == 202
    repo.allowed.clear()
    worker._process(repo.jobs.pop())
    snapshot = client.get(output).json()["data"]
    assert snapshot["job_status"] == "failed"
    assert snapshot["error_code"] == "NOTEBOOK_SCOPE_MISMATCH"
    assert model.prompts == []


def test_docx_reference_reads_real_original_and_reopens_its_locator(monkeypatch):
    from daon2_user_api.authorization import Action
    from daon2_user_api.studio_original_reader import StudioOriginalReader

    sample = docx_bytes("<w:p><w:r><w:t>앞부분 제안</w:t></w:r></w:p><w:p><w:r><w:t>후반부 운영 인수</w:t></w:r></w:p>")
    calls = []

    def read_original(self, context, version, *, action, connection):
        calls.append((version, action))
        return sample

    class Connection:
        def execute(self, sql, args):
            return SimpleNamespace(fetchone=lambda: ("source-id", "기존 제안서.docx", {"block_evidence": []}), fetchall=lambda: [])

    monkeypatch.setattr(StudioOriginalReader, "read_docx", read_original)
    store = SimpleNamespace(_transaction=lambda _: nullcontext(Connection()))
    reader = StudioSourceReader(store, object_storage=object())
    context = StudioContext("tenant", "workspace", "actor", "trace", "policy", "notebook")
    source, = reader.read(context, ["docx-v1"], require_body=True)
    assert [section.text for section in source.sections] == ["앞부분 제안", "후반부 운영 인수"]
    later = source.sections[-1]
    assert reader.read_section(context, "docx-v1", later.locator_kind, later.locator_value) == ("기존 제안서.docx", "후반부 운영 인수")
    assert calls == [("docx-v1", Action.GENERATE), ("docx-v1", Action.VIEW)]


def _office_reader(filename, parser):
    class Connection:
        def execute(self, sql, args):
            return SimpleNamespace(fetchone=lambda: ("source-id", filename, parser), fetchall=lambda: [])

    store = SimpleNamespace(_transaction=lambda _: nullcontext(Connection()))
    return StudioSourceReader(store, object_storage=None), StudioContext("tenant", "workspace", "actor", "trace", "policy", "notebook")


def _office_parser(*pages):
    text = "\n\n".join(text for _, text in pages)
    return {"role": "office_text_layer", "text": text, "markdown": text,
            "pages": [page for page, _ in pages], "page_texts": [{"page": page, "text": text} for page, text in pages]}


def test_pptx_reference_reads_full_text_by_slide():
    long_slide = "긴 슬라이드 " * 800
    reader, context = _office_reader("기존 제안.pptx", _office_parser((1, "표지 제안"), (3, long_slide.strip())))
    source, = reader.read(context, ["pptx-v1"], require_body=True)
    assert [(s.locator_kind, s.locator_value) for s in source.sections] == [("pptx_slide", '{"slide":1}'), ("pptx_slide", '{"slide":3}')]
    assert source.sections[1].text == long_slide.strip()
    assert reader.read_section(context, "pptx-v1", "pptx_slide", '{"slide":3}') == ("기존 제안.pptx", long_slide.strip())


def test_docx_reference_reads_parts():
    reader, context = _office_reader("기존 제안서.docx", _office_parser((1, "첫 부분"), (2, "  "), (4, "넷째 부분")))
    source, = reader.read(context, ["docx-v1"], require_body=True)
    assert [(s.locator_kind, s.locator_value, s.text) for s in source.sections] == [
        ("docx_part", '{"part":1}', "첫 부분"), ("docx_part", '{"part":4}', "넷째 부분")]
    assert reader.read_section(context, "docx-v1", "docx_part", '{"part":4}') == ("기존 제안서.docx", "넷째 부분")


def test_old_docx_fallback_still_works(monkeypatch):
    from daon2_user_api.studio_original_reader import StudioOriginalReader

    sample = docx_bytes("<w:p><w:r><w:t>옛 결과의 본문</w:t></w:r></w:p>")
    monkeypatch.setattr(StudioOriginalReader, "read_docx", lambda self, context, version, *, action, connection: sample)
    reader, context = _office_reader("기존 제안서.docx", {"role": "validation_only", "page_texts": []})
    reader._storage = object()
    source, = reader.read(context, ["docx-v1"], require_body=True)
    assert [(s.locator_kind, s.text) for s in source.sections] == [("docx_block", "옛 결과의 본문")]
    assert reader.read_section(context, "docx-v1", "docx_block", source.sections[0].locator_value) == ("기존 제안서.docx", "옛 결과의 본문")


@pytest.mark.parametrize(("filename", "kind", "value"), [("기존 제안.pptx", "pptx_slide", '{"slide":1}'), ("기존 제안서.docx", "docx_part", '{"part":1}')])
def test_office_first_section_over_budget_is_truncated_not_dropped(filename, kind, value):
    first = " ".join(f"문장{i}" for i in range(1200))
    assert len(first) > 5000
    reader, context = _office_reader(filename, _office_parser((1, first), (2, "뒤쪽")))
    source, = reader.read(context, ["office-v1"], max_chars_per_source=4000, require_body=True)
    assert [(s.locator_kind, s.locator_value) for s in source.sections] == [(kind, value)]
    assert 0 < len(source.sections[0].text) <= 4000 and source.truncated
    assert first.startswith(source.sections[0].text) and not source.sections[0].text.endswith(" ")


@pytest.mark.parametrize(("filename", "kind", "key"), [("큰 제안.pptx", "pptx_slide", "slide"), ("큰 제안서.docx", "docx_part", "part")])
def test_large_office_reference_reopens_late_sections_with_same_text(filename, kind, key):
    # 작성 예산(960,000자)으로 읽은 뒤쪽 섹션이 근거 보기에서도 같은 글로 열려야 한다(기본 예산 120,000자와 무관).
    pages = [(n, f"{n}번 내용 " + "가나다라마바사 " * 250) for n in range(1, 151)]
    assert sum(len(text) for _, text in pages) > 240_000
    reader, context = _office_reader(filename, _office_parser(*pages))
    source, = reader.read(context, ["office-v1"], max_chars_per_source=960_000, require_body=True)
    late = source.sections[-1]
    assert late.locator_value == f'{{"{key}":150}}'
    assert reader.read_section(context, "office-v1", kind, late.locator_value) == (filename, late.text)
    # 첫 섹션이 작성 예산에서 잘렸다면 다시 열 때는 전체 글이고, 잘린 글은 그 앞부분이다.
    first = " ".join(f"문장{i}" for i in range(30000))
    reader, context = _office_reader(filename, _office_parser((1, first), (2, "뒤쪽")))
    cut, = reader.read(context, ["office-v1"], max_chars_per_source=4000, require_body=True)
    reopened = reader.read_section(context, "office-v1", kind, cut.sections[0].locator_value)
    assert reopened == (filename, first) and first.startswith(cut.sections[0].text)


def test_office_locator_out_of_range_is_a_studio_error():
    reader, context = _office_reader("기존 제안.pptx", _office_parser((9999, "범위 밖")))
    with pytest.raises(StudioError) as caught:
        reader.read(context, ["pptx-v1"], require_body=True)
    assert caught.value.code == "AUTHORING_REFERENCE_UNAVAILABLE"


def test_office_result_without_text_sections_is_unavailable():
    reader, context = _office_reader("기존 제안.pptx", _office_parser((1, "  ")))
    with pytest.raises(StudioError) as caught:
        reader.read(context, ["pptx-v1"], require_body=True)
    assert caught.value.code == "AUTHORING_REFERENCE_UNAVAILABLE"


def test_terms_diff_excludes_unseen_clauses_and_tracks_changed_numbers():
    parts = (SourceSection("terms-v1", None, "page", "1", None, "표준계약에서 연체 이율은 연 5.5퍼센트로 정한다."),
             SourceSection("terms-v1", None, "page", "2", None, "구두 배서는 별도 심사를 받는다."))
    references = build_pack([SourceText("terms", "terms-v1", "기준약관.pdf", parts, True)], stable_ref_offset=0)
    sections = [{"paragraphs": [{"text": "표준계약에서 연체 이율은 연 55퍼센트로 정한다."}]}]
    check = AuthoringPipeline._compare_terms({"units": [{"reference_refs": ["S1"]}]}, sections, references)
    assert check["summary"] == {"unchanged": 0, "modified": 1, "new": 0, "delete_suggested": 0}
    assert check["source_truncated"] and check["uncompared_passages"] == 1


def test_terms_deletion_scope_tracks_boundaries_in_unconsulted_passages():
    parts = (
        SourceSection("terms-v1", None, "page", "1", None, "제3장 보험금의 지급\n증서는 인편으로 배달한다."),
        SourceSection("terms-v1", None, "page", "2", None, "제4장 면책\n다른 절의 첫 조항이다."),
        SourceSection("terms-v1", None, "page", "3", None, "다른 절의 후속 조항이다."),
    )
    references = build_pack([SourceText("terms", "terms-v1", "기준약관.pdf", parts, False)], stable_ref_offset=0)
    selected = {"key": "payment", "title": "제3장 보험금의 지급"}
    current = {"plan": {"sections": [selected]}, "units": [{"section_key": "payment", "reference_refs": ["S1", "S3"]}]}
    sections = [{"paragraphs": [{"text": "온라인 진행 상황 확인 창구를 연다."}]}]
    AuthoringPipeline._compare_terms(current, sections, references)
    assert sections[0]["delete_suggested"] == ["증서는 인편으로 배달한다."]


def test_terms_deletion_scope_requires_a_matching_source_chapter():
    source = SourceSection("terms-v1", None, "page", "1", None, "증서는 인편으로 배달한다.")
    references = build_pack([SourceText("terms", "terms-v1", "기준약관.pdf", (source,), False)])
    selected = {"key": "payment", "title": "제3장 보험금의 지급"}
    current = {"plan": {"sections": [selected]}, "units": [{"section_key": "payment", "reference_refs": ["S1"]}]}
    sections = [{"paragraphs": [{"text": "온라인 진행 상황 확인 창구를 연다."}]}]
    check = AuthoringPipeline._compare_terms(current, sections, references)
    assert check["summary"]["delete_suggested"] == 0
    assert "delete_suggested" not in sections[0]


# -- WO-N11 ③-0 작업 2: 템플릿 파일(.potx·.dotx) 소스 ------------------------------------

def test_template_source_not_in_question_or_style_sample():
    from dataclasses import replace
    from daon2_user_api.question_answering_postgres import PostgresQuestionAnsweringRepository, QuestionContext, QuestionRepositoryError
    from test_document_processing_postgres import FakeObjectStorage
    from test_question_answering_postgres import FakeCloudStore as QuestionCloud
    from test_source_ingest import DOTX_MIME, POTX_MIME

    # 작성 학습 문서 표본(StudioSourceReader)에는 템플릿 소스가 나오지 않는다(글자가 저장돼 있어도).
    rows = {"tpl-v1": ("tpl-1", "회사양식.potx", {"text": "한빛공사 양식 글", "markdown": "", "page_texts": []}),
            "dot-v1": ("dot-1", "양식.DOTX", {"text": "옛 양식 글", "markdown": "", "page_texts": []}),
            "pdf-v1": ("pdf-1", "a.pdf", {"text": "본문 글", "markdown": "", "page_texts": []})}

    class Connection:
        def execute(self, sql, args=()):
            if sql.startswith("SELECT sv.source_id"):
                return SimpleNamespace(fetchone=lambda: rows[args[2]], fetchall=lambda: [])
            return SimpleNamespace(fetchone=lambda: None, fetchall=lambda: [("span-1", {"page": 1, "text": "근거 글"})])

    store = SimpleNamespace(_transaction=lambda _: nullcontext(Connection()))
    reader = StudioSourceReader(store)
    context = StudioContext("tenant", "workspace", "actor", "trace", "policy", "notebook")
    texts = reader.read(context, ["tpl-v1", "dot-v1", "pdf-v1"])
    assert [item.source_version_id for item in texts] == ["pdf-v1"]
    for only in (["tpl-v1"], ["dot-v1"]):
        for require_body in (False, True):
            with pytest.raises(StudioError):
                reader.read(context, only, require_body=require_body)

    # 질문 근거 소스: 준비 완료여도 템플릿 소스는 질문에 쓸 수 없다(선택 묶음에서는 빠진다).
    cloud = QuestionCloud()
    repository = PostgresQuestionAnsweringRepository(cloud, FakeObjectStorage())
    question = QuestionContext("tenant-cp3", "workspace-cp3", "actor-cp3", "trace-cp3", "policy-v1")
    for filename, mime in (("회사양식.potx", POTX_MIME), ("양식.dotx", DOTX_MIME)):
        row = list(cloud.connection.ready_row)
        row[3] = filename
        row[8] = mime
        cloud.connection.ready_row = tuple(row)
        with pytest.raises(QuestionRepositoryError) as raised:
            repository.load_ready_source(replace(question), "source-cp3", "source-version-cp3")
        assert raised.value.code == "QUESTION_SOURCE_UNAVAILABLE"


def test_read_pptx_original_scoped():
    from daon2_user_api.authorization import Action
    from test_data_aggregation_generator import CTX as AGG_CTX, SVID, make_reader
    from test_source_ingest import DOTX_MIME, POTX_MIME, dotx_bytes, potx_bytes
    from test_pptx_source import pptx_bytes

    pptx_mime = "application/vnd.openxmlformats-officedocument.presentationml.presentation"
    for name, mime, content in (("deck.pptx", pptx_mime, pptx_bytes()), ("회사양식.potx", POTX_MIME, potx_bytes())):
        reader, _, storage, _ = make_reader(content, file_name=name, content_type=mime)
        assert reader.read_pptx(AGG_CTX, SVID, action=Action.GENERATE) == content
        # 다른 노트북: 범위 검사가 먼저 거부하고 원본을 읽지 않는다(read_docx와 같은 오류).
        other = StudioContext(AGG_CTX.tenant_id, AGG_CTX.workspace_id, AGG_CTX.actor_id, AGG_CTX.trace_id, AGG_CTX.policy_version, "notebook-2")
        reader, _, storage, _ = make_reader(content, file_name=name, content_type=mime)
        with pytest.raises(StudioError) as raised:
            reader.read_pptx(other, SVID, action=Action.GENERATE)
        assert raised.value.code == "NOTEBOOK_SCOPE_MISMATCH"
        assert storage.gets == []
        reader, _, _, _ = make_reader(content, file_name=name, content_type=mime, scope_notebook="notebook-2")
        with pytest.raises(StudioError) as raised:
            reader.read_pptx(other, SVID, action=Action.GENERATE)
        assert raised.value.code == "STUDIO_SOURCE_UNAVAILABLE"
        # sha256이 다르면 거부한다.
        reader, _, _, _ = make_reader(content, file_name=name, content_type=mime, digest="0" * 64)
        with pytest.raises(StudioError) as raised:
            reader.read_pptx(AGG_CTX, SVID, action=Action.GENERATE)
        assert raised.value.code == "STUDIO_SOURCE_UNAVAILABLE"
    # read_docx는 .dotx도 읽고, read_pptx는 DOCX를 받지 않는다.
    content = dotx_bytes()
    reader, _, _, _ = make_reader(content, file_name="양식.dotx", content_type=DOTX_MIME)
    assert reader.read_docx(AGG_CTX, SVID, action=Action.GENERATE) == content
    reader, _, storage, _ = make_reader(content, file_name="양식.dotx", content_type=DOTX_MIME)
    with pytest.raises(StudioError) as raised:
        reader.read_pptx(AGG_CTX, SVID, action=Action.GENERATE)
    assert raised.value.code == "STUDIO_INPUT_INVALID"
    assert storage.gets == []


def test_mixed_question_selection_uses_only_non_template_source():
    """검토 M1: 템플릿과 PDF를 함께 골라 질문하면 PDF만 근거로 찾는다."""
    from daon2_user_api.document_index_postgres import IndexedEvidenceChunk
    from daon2_user_api.question_answering_postgres import QuestionContext, QuestionRepositoryError, ReadyQuestionSource
    from daon2_user_api.question_answering_service import QuestionAnsweringService, QuestionInputSource
    from daon2_user_api.template_source import is_template_filename
    from test_question_answering_service import (
        FakeCredential, FakeEgress, FakeIndex as QuestionIndex, FakeProviderSettings, FakeRepository, FakeTransport,
    )
    names = {"tpl-v1": "회사양식.potx", "dot-v1": "양식.dotx", "pdf-v1": "공고.pdf"}
    searched = []

    class Repository(FakeRepository):
        def load_ready_source(self, context, source_id, source_version_id):
            # 실제 저장소(load_ready_source)와 같은 규칙: 템플릿 이름이면 질문에 쓸 수 없는 소스다.
            if is_template_filename(names[source_version_id]):
                raise QuestionRepositoryError("QUESTION_SOURCE_UNAVAILABLE", status=404)
            return ReadyQuestionSource(source_id, source_version_id, names[source_version_id])

    class Index(QuestionIndex):
        def search(self, context, **kwargs):
            searched.append(kwargs["source_version_id"])
            return super().search(context, **kwargs)

    chunk = IndexedEvidenceChunk("chunk-1", "pdf-1", "pdf-v1", 1, "공고 근거", "span-1", 0.9)
    service = QuestionAnsweringService(FakeProviderSettings(), Repository(), Index({"pdf-v1": (chunk,)}),
                                       FakeCredential(), FakeTransport(), FakeEgress())
    context = QuestionContext("tenant-cp3", "workspace-cp3", "actor-cp3", "trace-cp3", "policy-v1")
    mixed = (QuestionInputSource("raw_source", "tpl-1", "tpl-1", "tpl-v1"), QuestionInputSource("raw_source", "pdf-1", "pdf-1", "pdf-v1"),
             QuestionInputSource("raw_source", "dot-1", "dot-1", "dot-v1"))
    service.prepare_authorization(context, source_id="tpl-1", source_version_id="tpl-v1", question="공고 마감일은?",
                                  context_sources=mixed)
    assert searched == ["pdf-v1"]


def test_a_proposal_written_from_facts_can_be_reopened_edited_and_finished(writing):
    """새 방식(WO-N16)도 화면 경로에서 근거 문장을 쓰고, 다시 열어 고친 문단을 지킨 채 끝낸다."""
    client, repo, model, worker = writing
    opened = client.post(PATH, json={"template_id": "rfp_response_proposal"}).json()["data"]
    output = PATH + "/" + opened["output_id"]
    client.post(output + "/answers", json={"expected_revision": 1, "skip_remaining": True, "answers": [
        {"key": "rfp_document", "source_version_ids": ["rfp-v1"]}, {"key": "reference_proposals", "source_version_ids": ["proposal-v1"]}]})
    worker._process(repo.jobs.pop())
    review = client.get(output).json()["data"]
    chapters = [{**item, "pages": 1} for item in review["outline"] if item["level"] == 1][:2]
    assert client.put(output + "/review", json={"expected_revision": review["revision_no"], "confirm": True, "outline": chapters}).status_code == 202
    worker._process(repo.jobs.pop())
    current = client.get(output).json()["data"]
    names = [prompt.schema_name for prompt in model.prompts]
    assert current["state"] == "completed" and "authoring_fact_unit" in names and "authoring_unit" not in names
    unit = next(unit for unit in current["units"] if unit["paragraphs"] and unit["paragraphs"][0]["refs"])
    assert client.post(output + "/control", json={"action": "reopen", "expected_revision": current["revision_no"]}).status_code == 202
    current = client.get(output).json()["data"]
    assert client.put(output + "/units/" + unit["key"], json={"expected_revision": current["revision_no"], "paragraphs": ["직접 고친 문단"]}).status_code == 202
    edited = client.get(output).json()["data"]
    assert client.post(output + "/control", json={"action": "resume", "expected_revision": edited["revision_no"]}).status_code == 202
    worker._process(repo.jobs.pop())
    final = client.get(output).json()["data"]
    assert final["state"] == "completed"
    assert next(row for row in final["units"] if row["key"] == unit["key"])["paragraphs"][0]["text"] == "직접 고친 문단"
