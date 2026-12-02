"""WO-N11 ③-0 작업 4: 쓸 문서 템플릿 정하기(확인 단계)와 생성 때 학습 문서로 템플릿 만들기."""
from __future__ import annotations

import hashlib
from contextlib import nullcontext
from datetime import datetime, timezone
from types import SimpleNamespace

import pytest
from fastapi import FastAPI, Request
from fastapi.testclient import TestClient

from daon2_user_api import runtime
from daon2_user_api.authoring import template_choice as TC
from daon2_user_api.authoring.pipeline import AuthoringPipeline
from daon2_user_api.authoring.service import AuthoringGenerator, AuthoringService
from daon2_user_api.authoring.template_maker import TemplateResult
from daon2_user_api.authoring.templates import AuthoringError, TemplateRegistry
from daon2_user_api.document_template_store import DocumentTemplate
from daon2_user_api.studio_v2_generation import GeneratorRegistry
from daon2_user_api.studio_v2_routes import register_authoring_routes
from daon2_user_api.studio_v2_worker import StudioV2Worker
from daon2_user_api.studio_workspace import StudioError
from test_notebook_source_authoring import PATH, FixtureModel, FixtureRepository, FixtureSources

LEARNING_ORIGINAL = b"learning-original"
LEARNING_DIGEST = hashlib.sha256(LEARNING_ORIGINAL).hexdigest()  # 객체 기록의 digest = 생성 때 원본 sha256


def template(template_id: str, *, fmt: str = "pptx", scope: str = "org", name: str = "조직 덱", origin: str = "upload",
             source_sha256: str | None = None, default: bool = False) -> DocumentTemplate:
    return DocumentTemplate(id=template_id, scope=scope, format=fmt, name=name, origin=origin, source_version_id=None,
                            source_sha256=source_sha256, sha256="b" * 64, byte_size=10, info={}, is_org_default=default,
                            created_at=datetime.now(timezone.utc))


class FakeTemplateStore:
    """PostgresDocumentTemplateStore 대역(메모리). 테넌트·작업공간 범위와 생성 템플릿 멱등을 흉내 낸다."""

    def __init__(self) -> None:
        self.rows: dict[str, tuple[str, str, DocumentTemplate]] = {}  # id → (tenant, workspace, template)
        self.saved = 0
        self.deletes: list[tuple] = []

    def add(self, tenant: str, workspace: str, item: DocumentTemplate) -> DocumentTemplate:
        self.rows[item.id] = (tenant, workspace, item)
        return item

    def delete(self, *args) -> None:
        """시험에서는 delete(template_id), 저장소 모양은 delete(tenant_id, actor_id, workspace_id, template_id)."""
        self.deletes.append(args)
        self.rows.pop(args[-1])

    def org_default(self, tenant_id, fmt):
        return next((t for tenant, _, t in self.rows.values() if tenant == tenant_id and t.scope == "org" and t.format == fmt
                     and t.is_org_default), None)

    def find_generated(self, context, fmt, source_sha256):
        return next((t for tenant, ws, t in self.rows.values() if (tenant, ws) == (context.tenant_id, context.workspace_id)
                     and t.origin == "generated" and t.format == fmt and t.source_sha256 == source_sha256), None)

    def save_generated(self, context, *, fmt, name, source_version_id, source_sha256, result):
        assert isinstance(result, TemplateResult) and result.format == fmt
        existing = self.find_generated(context, fmt, source_sha256)
        if existing is not None:
            return existing
        self.saved += 1
        made = DocumentTemplate(id=f"dt-gen{self.saved}", scope="workspace", format=fmt, name=name, origin="generated",
                                source_version_id=source_version_id, source_sha256=source_sha256, sha256="c" * 64,
                                byte_size=len(result.content), info=dict(result.info), is_org_default=False, created_at=None)
        return self.add(context.tenant_id, context.workspace_id, made)

    def get(self, tenant_id, workspace_id, template_id):
        row = self.rows.get(template_id)
        if row is None or row[0] != tenant_id or (row[2].scope != "org" and row[1] != workspace_id):
            return None
        return row[2]

    def list_for_workspace(self, tenant_id, workspace_id):
        visible = [t for tenant, ws, t in self.rows.values() if tenant == tenant_id and (t.scope == "org" or ws == workspace_id)]
        return sorted(visible, key=lambda t: (0 if t.scope == "org" else 1, t.id))


class FakeOriginalReader:
    def __init__(self) -> None:
        self.reads: list[tuple[str, str]] = []
        self.checks: list[tuple[str, str]] = []
        self.unreadable: set[str] = set()

    def check_named(self, context, source_version_id, fmt, *, action):
        self.checks.append((source_version_id, fmt))
        if source_version_id in self.unreadable:
            raise StudioError("STUDIO_SOURCE_UNAVAILABLE", 409)
        return "회사 양식.potx"

    def read_named(self, context, source_version_id, fmt, *, action):
        self.reads.append((source_version_id, fmt))
        return LEARNING_ORIGINAL, FixtureSources.documents[source_version_id][0]


class DigestRepository(FixtureRepository):
    def source_version_digests(self, context, version_ids):
        return {v: LEARNING_DIGEST for v in version_ids if v in self.allowed}


@pytest.fixture
def made(monkeypatch):
    calls = []

    def fake_make(content, fmt):
        calls.append((content, fmt))
        info = {"removed_texts": [], "kept_pictures": 0}
        if fmt == "pptx":  # make_template은 PPTX 정보에 패턴 판 번호를 넣는다
            info.update({"pattern_version": 1, "patterns": []})
        else:  # DOCX 정보에는 DOCX 패턴 판 번호(④)
            info.update({"docx_pattern_version": 1, "patterns": []})
        return TemplateResult(content=b"template-" + fmt.encode(), format=fmt, info=info)

    monkeypatch.setattr(TC, "make_template", fake_make)
    return calls


@pytest.fixture
def build(monkeypatch):
    monkeypatch.setattr(runtime, "_principal", lambda request, deps: SimpleNamespace(tenant_id="tenant-test", user_id="actor-test"))
    clients = []

    def make(store, reader):
        app = FastAPI()
        dependencies = SimpleNamespace(settings=SimpleNamespace(policy_version="test"),
                                       authorization_service=SimpleNamespace(authorize_action=lambda **_: None))

        @app.middleware("http")
        async def trace(request: Request, call_next):
            request.state.trace_id = "trace-template-choice"
            return await call_next(request)

        @app.exception_handler(StudioError)
        async def studio_error(request: Request, error: StudioError):
            return runtime._error_response(error.status, error.code, request.state.trace_id)

        @app.exception_handler(AuthoringError)
        async def authoring_error(request: Request, error: AuthoringError):
            return runtime._error_response(error.status, error.code, request.state.trace_id)

        repository, model = DigestRepository(), FixtureModel()
        templates, generators = TemplateRegistry(), GeneratorRegistry()
        pipeline = AuthoringPipeline(templates, FixtureSources(), model, None, repository.latest_content, checkpoint=repository.authoring_merge,
                                     templates=store, original_reader=reader)
        generators.register(AuthoringGenerator(pipeline))
        register_authoring_routes(app, dependencies, AuthoringService(repository, templates, store))

        def finish(job, worker_id, *, state, error_code=None, after=None):
            repository.status, repository.error_code = state, error_code

        notes = []
        cancel = SimpleNamespace(after_make=None)

        def heartbeat(*args, **kwargs):
            if "note" in kwargs:
                notes.append(kwargs["note"])
            return bool(cancel.after_make and cancel.after_make())

        queue = SimpleNamespace(start=lambda job, worker_id: job, heartbeat=heartbeat, finish=finish)
        worker = StudioV2Worker(queue, repository, generators, SimpleNamespace(_transaction=lambda _: nullcontext()), worker_id="test-worker")
        client = TestClient(app, headers={"Idempotency-Key": "test-template-choice-key"})
        client.__enter__()
        clients.append(client)
        return SimpleNamespace(client=client, repo=repository, worker=worker, notes=notes, cancel=cancel)

    yield make
    for client in clients:
        client.__exit__(None, None, None)


def to_review(env, references=("slides-v1",)):
    """학습 문서를 고른 범용 문서 세션을 확인 단계로 옮긴다. 출력 경로를 돌려준다."""
    opened = env.client.post(PATH, json={"template_id": "general_document"}).json()["data"]
    output = PATH + "/" + opened["output_id"]
    response = env.client.post(output + "/answers", json={"expected_revision": 1, "skip_remaining": True, "answers": [
        {"key": "document_goal", "value": "운영 보고"}, {"key": "style_references", "source_version_ids": list(references)}]})
    assert response.status_code == 202, response.text
    env.repo.jobs.clear()
    env.repo.status = "completed"
    env.repo.content.update({"state": "review", "requirements": [], "units": [],
                             "plan": {"sections": [{"key": "a", "title": "운영 현황", "purpose": "", "requirement_ids": []}], "assumptions": []}})
    return output


def confirm(env, output, **extra):
    data = env.client.get(output).json()["data"]
    return env.client.put(output + "/review", json={"expected_revision": data["revision_no"], "confirm": True, **extra})


def generate(env):
    env.worker._process(env.repo.jobs.pop())
    return env.repo.content


# -- 순수 함수 ---------------------------------------------------------------

NOTEBOOK_SESSION = {"template_source_version_id": "sv-t", "template_file": {"source_version_id": "sv-t", "format": "pptx"},
                    "style_source_version_id": "sv-l"}


def test_choice_order():
    org = template("dt-org", default=True)
    saved = template("dt-saved", scope="workspace", origin="generated", name="보고서 기반 템플릿", source_sha256=LEARNING_DIGEST)
    choice = TC.choose(NOTEBOOK_SESSION, fmt="pptx", org_default=org, saved=saved, learning_name="보고서.pptx", notebook_name="회사 양식.potx")
    assert choice == {"origin": "notebook", "format": "pptx", "template_id": None, "source_version_id": "sv-t", "name": "회사 양식.potx"}
    session = {"template_source_version_id": None, "style_source_version_id": "sv-l"}
    assert TC.choose(session, fmt="pptx", org_default=org, saved=saved, learning_name="보고서.pptx") == {
        "origin": "org", "format": "pptx", "template_id": "dt-org", "source_version_id": None, "name": "조직 덱"}
    assert TC.choose(session, fmt="pptx", org_default=None, saved=saved, learning_name="보고서.pptx") == {
        "origin": "saved", "format": "pptx", "template_id": "dt-saved", "source_version_id": "sv-l", "name": "보고서 기반 템플릿"}
    assert TC.choose(session, fmt="pptx", org_default=None, saved=None, learning_name="보고서.pptx") == {
        "origin": "generate", "format": "pptx", "template_id": None, "source_version_id": "sv-l", "name": "보고서 기반 템플릿"}
    assert TC.choose({}, fmt="docx", org_default=None, saved=None, learning_name=None) == {
        "origin": "none", "format": "docx", "template_id": None, "source_version_id": None, "name": "고정 서식"}
    assert {origin: TC.ORIGIN_LABELS[origin] for origin in ("notebook", "org", "saved", "generate", "none")} == {
        "notebook": "노트북 템플릿", "org": "조직 템플릿", "saved": "학습 문서로 만든 템플릿", "generate": "학습 문서로 만든 템플릿", "none": "고정 서식"}


def test_notebook_template_of_other_format_skipped():
    org_docx = template("dt-docx", fmt="docx", default=True)
    choice = TC.choose(NOTEBOOK_SESSION, fmt="docx", org_default=org_docx, saved=None, learning_name=None)
    assert choice["origin"] == "org" and choice["template_id"] == "dt-docx"
    assert TC.choose(NOTEBOOK_SESSION, fmt="docx", org_default=None, saved=None, learning_name="보고서.docx")["origin"] == "generate"
    # 다른 형식의 조직 기본·저장 템플릿도 건너뛴다
    assert TC.choose({}, fmt="docx", org_default=template("dt-p", default=True), saved=None, learning_name=None)["origin"] == "none"
    assert TC.options(NOTEBOOK_SESSION, "docx", [template("dt-p"), org_docx]) == [{"template_id": "dt-docx", "name": "조직 덱", "origin": "org"},
                                                                               {"template_id": "none", "name": "고정 서식", "origin": "none"}]
    assert TC.options(NOTEBOOK_SESSION, "docx", [], learning_name="보고서.docx")[-2]["template_id"] == "generate:sv-l"


# -- 확인 단계 ---------------------------------------------------------------

def test_review_shows_choice_and_options(build):
    store = FakeTemplateStore()
    store.add("tenant-test", "org-templates", template("dt-org", default=True))
    store.add("tenant-test", "org-templates", template("dt-org2", name="두 번째 덱"))
    store.add("tenant-test", "org-templates", template("dt-orgdocx", fmt="docx", default=True))
    store.add("tenant-test", "ws-test", template("dt-mine", scope="workspace", origin="generated", name="예전 기반 템플릿", source_sha256="d" * 64))
    store.add("tenant-test", "ws-other", template("dt-theirs", scope="workspace", origin="generated", name="남의 것", source_sha256="e" * 64))
    store.add("other-tenant", "org-templates", template("dt-foreign", default=True))
    env = build(store, FakeOriginalReader())
    output = to_review(env)
    data = env.client.get(output).json()["data"]
    assert data["output_formats"] == ["pptx"]
    assert data["template_choice"] == {"origin": "org", "format": "pptx", "template_id": "dt-org", "source_version_id": None, "name": "조직 덱"}
    assert data["template_options"] == [{"template_id": "dt-org", "name": "조직 덱", "origin": "org"},
                                        {"template_id": "dt-org2", "name": "두 번째 덱", "origin": "org"},
                                        {"template_id": "dt-mine", "name": "예전 기반 템플릿", "origin": "saved"},
                                        {"template_id": "generate:slides-v1", "name": "기존 발표 기반 템플릿", "origin": "generate"},
                                        {"template_id": "none", "name": "고정 서식", "origin": "none"}]
    assert "template_choice" not in env.repo.content  # 보기는 아무것도 저장하지 않는다
    store.delete("dt-org")
    store.delete("dt-org2")
    data = env.client.get(output).json()["data"]
    assert data["template_choice"] == {"origin": "generate", "format": "pptx", "template_id": None, "source_version_id": "slides-v1",
                                       "name": "기존 발표 기반 템플릿"}
    assert store.saved == 0


def test_review_accepts_template_id_from_options_only(build, made):
    store = FakeTemplateStore()
    store.add("tenant-test", "org-templates", template("dt-org", default=True))
    store.add("tenant-test", "org-templates", template("dt-orgdocx", fmt="docx"))
    store.add("tenant-test", "ws-other", template("dt-theirs", scope="workspace", origin="generated", name="남의 것", source_sha256="e" * 64))
    store.add("tenant-test", "ws-test", template("dt-mine", scope="workspace", origin="generated", name="예전 기반 템플릿", source_sha256="d" * 64))
    env = build(store, FakeOriginalReader())
    output = to_review(env)
    for wrong in ("dt-orgdocx", "dt-theirs", "dt-unknown", "notebook:slides-v1"):
        response = confirm(env, output, template_id=wrong)
        assert response.status_code == 422, wrong
        assert response.json()["error"]["code"] == "AUTHORING_INPUT_INVALID"
    assert env.repo.content["state"] == "review"
    response = confirm(env, output, template_id="dt-mine")
    assert response.status_code == 202, response.text
    assert env.repo.content["state"] == "generating"
    assert env.repo.content["template_choice"] == {"origin": "saved", "format": "pptx", "template_id": "dt-mine",
                                                   "source_version_id": "slides-v1", "name": "예전 기반 템플릿"}
    content = generate(env)
    assert content["template_choice"]["template_id"] == "dt-mine"  # 아직 있으면 그대로 쓴다
    assert made == []


def test_review_without_store_has_no_template_choice(build):
    env = build(None, None)
    output = to_review(env)
    data = env.client.get(output).json()["data"]
    assert data["template_choice"] is None and data["template_options"] == []
    assert confirm(env, output, template_id="dt-org").status_code == 422
    assert confirm(env, output).status_code == 202
    assert "template_choice" not in env.repo.content


# -- 생성 때 -----------------------------------------------------------------

def test_generation_creates_and_saves_template(build, made):
    store, reader = FakeTemplateStore(), FakeOriginalReader()
    env = build(store, reader)
    output = to_review(env)
    assert confirm(env, output).status_code == 202
    assert env.repo.content["template_choice"]["origin"] == "generate"
    assert store.saved == 0  # 확인 단계는 만들지 않는다
    content = generate(env)
    assert store.saved == 1 and made == [(LEARNING_ORIGINAL, "pptx")]
    assert reader.reads == [("slides-v1", "pptx")]
    saved = store.get("tenant-test", "ws-test", "dt-gen1")
    assert saved.name == "기존 발표 기반 템플릿" and saved.source_sha256 == LEARNING_DIGEST
    assert content["template_choice"] == {"origin": "saved", "format": "pptx", "template_id": "dt-gen1", "source_version_id": "slides-v1",
                                          "name": "기존 발표 기반 템플릿"}
    assert content["state"] == "completed"
    assert "템플릿 준비" in env.notes
    assert "TEMPLATE_UNAVAILABLE" not in (content.get("analysis_warnings") or [])


def test_second_generation_reuses_saved_template(build, made):
    store, reader = FakeTemplateStore(), FakeOriginalReader()
    first = build(store, reader)
    assert confirm(first, to_review(first)).status_code == 202
    generate(first)
    assert store.saved == 1 and len(made) == 1
    second = build(store, reader)
    output = to_review(second)
    data = second.client.get(output).json()["data"]
    assert data["template_choice"] == {"origin": "saved", "format": "pptx", "template_id": "dt-gen1", "source_version_id": "slides-v1",
                                       "name": "기존 발표 기반 템플릿"}
    # 같은 학습 문서로 저장한 템플릿이 있으면 "새로 만들기" 선택지는 없다(작업공간 항목으로 나온다)
    assert [o["template_id"] for o in data["template_options"]] == ["dt-gen1", "none"]
    assert confirm(second, output).status_code == 202
    content = generate(second)
    assert content["template_choice"]["template_id"] == "dt-gen1"
    assert store.saved == 1 and len(made) == 1  # 두 번째는 만들지 않는다
    assert len(reader.reads) == 1


def test_deleted_template_falls_back_at_generation(build, made):
    store, reader = FakeTemplateStore(), FakeOriginalReader()
    store.add("tenant-test", "org-templates", template("dt-org", default=True))
    env = build(store, reader)
    assert confirm(env, to_review(env)).status_code == 202
    assert env.repo.content["template_choice"]["origin"] == "org"
    store.delete("dt-org")  # 확인 뒤, 생성 전에 관리자가 지움
    content = generate(env)
    assert content["template_choice"]["origin"] == "saved"
    assert content["template_choice"]["template_id"] == "dt-gen1"
    assert content["template_choice"]["name"] == "기존 발표 기반 템플릿"
    assert len(made) == 1
    # 새 조직 기본이 있으면 다음 순서로 그것을 쓴다
    store.add("tenant-test", "org-templates", template("dt-org-new", name="새 기본", default=True))
    again = build(store, reader)
    assert confirm(again, to_review(again)).status_code == 202
    again.repo.content["template_choice"] = {"origin": "org", "format": "pptx", "template_id": "dt-gone", "source_version_id": None, "name": "지움"}
    assert generate(again)["template_choice"] == {"origin": "org", "format": "pptx", "template_id": "dt-org-new", "source_version_id": None,
                                                 "name": "새 기본"}


def test_template_failure_does_not_stop_generation(build, monkeypatch):
    def broken(content, fmt):
        raise RuntimeError("열 수 없는 파일")

    monkeypatch.setattr(TC, "make_template", broken)
    store = FakeTemplateStore()
    env = build(store, FakeOriginalReader())
    assert confirm(env, to_review(env)).status_code == 202
    content = generate(env)
    assert content["template_choice"] == {"origin": "none", "format": "pptx", "template_id": None, "source_version_id": None, "name": "고정 서식"}
    assert "TEMPLATE_UNAVAILABLE" in content["analysis_warnings"]
    assert content["state"] == "completed"
    assert all(unit["status"] == "done" for unit in content["units"])
    assert store.saved == 0


def test_template_store_failure_does_not_stop_generation(build, made):
    class Failing(FakeTemplateStore):
        def save_generated(self, context, **kwargs):
            raise AuthoringError("TEMPLATE_UNAVAILABLE", 503)

    env = build(Failing(), FakeOriginalReader())
    assert confirm(env, to_review(env)).status_code == 202
    content = generate(env)
    assert content["template_choice"]["origin"] == "none"
    assert content["analysis_warnings"].count("TEMPLATE_UNAVAILABLE") == 1
    assert content["state"] == "completed"


def test_generation_without_original_reader_falls_back(build, made):
    env = build(FakeTemplateStore(), None)  # 작업자에 원본 저장소가 없다
    assert confirm(env, to_review(env)).status_code == 202
    content = generate(env)
    assert content["template_choice"]["origin"] == "none"
    assert "TEMPLATE_UNAVAILABLE" in content["analysis_warnings"]
    assert made == []


def test_legacy_session_without_choice(build, made):
    store, reader = FakeTemplateStore(), FakeOriginalReader()
    env = build(store, reader)
    assert confirm(env, to_review(env)).status_code == 202
    env.repo.content.pop("template_choice")  # 이 기능 전에 확정한 세션
    content = generate(env)
    assert "template_choice" not in content
    assert made == [] and reader.reads == [] and store.saved == 0
    assert content["state"] == "completed"
    assert "템플릿 준비" not in env.notes


# -- 학습 문서 원본 sha256·이름 있는 원본 읽기 -----------------------------------

def test_source_version_digests_scoped_without_download():
    from contextlib import contextmanager

    from daon2_user_api.studio_v2_postgres import PostgresStudioV2Repository
    from daon2_user_api.studio_workspace import StudioContext

    ctx = StudioContext("tenant-1", "workspace-1", "actor-1", "trace-1", "policy-1", "notebook-1")
    seen = []

    class Connection:
        def execute(self, statement, params):
            seen.append((statement, params))
            return SimpleNamespace(fetchall=lambda: [("sv-a", "sha256:" + "F" * 64)])

    @contextmanager
    def transaction(scope):
        assert scope.capability == "studio.v2.read"
        yield Connection()

    repo = PostgresStudioV2Repository(SimpleNamespace(_transaction=transaction), object_storage=None)
    assert repo.source_version_digests(ctx, ["sv-a", "sv-a"]) == {"sv-a": "f" * 64}
    assert repo.source_version_digests(ctx, []) == {}
    statement, params = seen[0]
    assert params == ("tenant-1", "workspace-1", "notebook-1", ["sv-a"])
    for text in ("o.digest_sha256", "binding_kind='source'", "notebook_source_unbindings", "d.source_active=false",
                 "s.state='ready'", "o.status='completed'"):
        assert text in statement


def test_read_named_returns_original_and_file_name():
    from daon2_user_api.authorization import Action
    from test_data_aggregation_generator import CTX as AGG_CTX, SVID, make_reader
    from test_source_ingest import POTX_MIME, potx_bytes
    from test_docx_source import docx_bytes

    content = potx_bytes()
    reader, _, _, _ = make_reader(content, file_name="회사양식.potx", content_type=POTX_MIME)
    assert reader.read_named(AGG_CTX, SVID, "pptx", action=Action.GENERATE) == (content, "회사양식.potx")
    reader, _, storage, _ = make_reader(content, file_name="회사양식.potx", content_type=POTX_MIME)
    assert reader.check_named(AGG_CTX, SVID, "pptx", action=Action.GENERATE) == "회사양식.potx"
    assert storage.gets == []  # 범위·형식만 확인하고 파일은 받지 않는다
    docx = docx_bytes()
    reader, _, _, _ = make_reader(docx, file_name="보고서.docx",
                                  content_type="application/vnd.openxmlformats-officedocument.wordprocessingml.document")
    assert reader.read_named(AGG_CTX, SVID, "docx", action=Action.GENERATE) == (docx, "보고서.docx")
    reader, _, storage, _ = make_reader(docx, file_name="보고서.docx",
                                        content_type="application/vnd.openxmlformats-officedocument.wordprocessingml.document")
    with pytest.raises(StudioError) as raised:
        reader.read_named(AGG_CTX, SVID, "pptx", action=Action.GENERATE)
    assert raised.value.code == "STUDIO_INPUT_INVALID"
    with pytest.raises(StudioError):
        reader.read_named(AGG_CTX, SVID, "xlsx", action=Action.GENERATE)


# -- 수정 1차: 학습 문서로 만들기·고정 서식 선택지, 실패 처리 --------------------------

def test_options_offer_generate_even_with_org_default(build, made):
    store = FakeTemplateStore()
    store.add("tenant-test", "org-templates", template("dt-org", default=True))
    env = build(store, FakeOriginalReader())
    output = to_review(env)
    data = env.client.get(output).json()["data"]
    assert data["template_choice"]["origin"] == "org"
    assert data["template_options"][-2:] == [{"template_id": "generate:slides-v1", "name": "기존 발표 기반 템플릿", "origin": "generate"},
                                             {"template_id": "none", "name": "고정 서식", "origin": "none"}]
    assert confirm(env, output, template_id="generate:slides-v1").status_code == 202
    assert env.repo.content["template_choice"] == {"origin": "generate", "format": "pptx", "template_id": None,
                                                   "source_version_id": "slides-v1", "name": "기존 발표 기반 템플릿"}
    content = generate(env)  # 확인 때 본 선택을 따른다(조직 기본으로 바꾸지 않음)
    assert content["template_choice"]["origin"] == "saved" and content["template_choice"]["template_id"] == "dt-gen1"
    assert store.saved == 1 and len(made) == 1


def test_choosing_fixed_format_makes_no_template(build, made):
    store, reader = FakeTemplateStore(), FakeOriginalReader()
    store.add("tenant-test", "org-templates", template("dt-org", default=True))
    env = build(store, reader)
    assert confirm(env, to_review(env), template_id="none").status_code == 202
    assert env.repo.content["template_choice"] == {"origin": "none", "format": "pptx", "template_id": None, "source_version_id": None,
                                                   "name": "고정 서식"}
    content = generate(env)
    assert content["template_choice"]["origin"] == "none"
    assert made == [] and reader.reads == [] and store.saved == 0
    assert "TEMPLATE_UNAVAILABLE" not in (content.get("analysis_warnings") or [])


def test_store_error_at_confirm_is_503_not_input_invalid(build, made):
    class Down(FakeTemplateStore):
        down = False

        def list_for_workspace(self, tenant_id, workspace_id):
            if self.down:
                raise AuthoringError("TEMPLATE_UNAVAILABLE", 503)
            return super().list_for_workspace(tenant_id, workspace_id)

    store = Down()
    store.add("tenant-test", "org-templates", template("dt-org", default=True))
    env = build(store, FakeOriginalReader())
    output = to_review(env)
    store.down = True
    view = env.client.get(output)
    assert view.status_code == 200  # 보기는 계속 열린다
    for extra in ({"template_id": "dt-org"}, {}):
        response = confirm(env, output, **extra)
        assert response.status_code == 503, extra
        assert response.json()["error"]["code"] == "TEMPLATE_UNAVAILABLE"
    assert env.repo.content["state"] == "review" and "template_choice" not in env.repo.content
    store.down = False
    assert confirm(env, output, template_id="dt-org").status_code == 202


def _notebook_choice(env, version="tpl-v1"):
    env.repo.content["template_choice"] = {"origin": "notebook", "format": "pptx", "template_id": None, "source_version_id": version,
                                           "name": "회사 양식.potx"}


def test_unreadable_notebook_template_falls_back_with_warning(build, made):
    store, reader = FakeTemplateStore(), FakeOriginalReader()
    env = build(store, reader)
    assert confirm(env, to_review(env)).status_code == 202
    _notebook_choice(env)
    reader.unreadable.add("tpl-v1")  # 확인 뒤 노트북에서 템플릿 소스를 뗐다
    content = generate(env)
    assert reader.checks == [("tpl-v1", "pptx")]
    assert content["template_choice"]["origin"] == "saved"  # 다음 순서: 조직 기본 없음 → 학습 문서로 만듦
    assert "TEMPLATE_UNAVAILABLE" in content["analysis_warnings"]
    assert content["state"] == "completed"
    # 조직 기본이 있으면 그것으로
    store.add("tenant-test", "org-templates", template("dt-org", default=True))
    again = build(store, reader)
    assert confirm(again, to_review(again), template_id="none").status_code == 202
    _notebook_choice(again)
    content = generate(again)
    assert content["template_choice"]["template_id"] == "dt-org"
    assert "TEMPLATE_UNAVAILABLE" in content["analysis_warnings"]


def test_readable_notebook_template_kept_without_download(build, made):
    store, reader = FakeTemplateStore(), FakeOriginalReader()
    env = build(store, reader)
    assert confirm(env, to_review(env)).status_code == 202
    _notebook_choice(env)
    content = generate(env)
    assert content["template_choice"]["origin"] == "notebook"
    # 템플릿 준비 단계는 받지 않고 확인만 한다. 받는 것은 슬라이드 구성 단계가 그릴 때 한 번(③ 작업 7).
    assert reader.checks == [("tpl-v1", "pptx")] and reader.reads == [("tpl-v1", "pptx")]
    assert "TEMPLATE_UNAVAILABLE" not in (content.get("analysis_warnings") or [])


def test_worker_without_storage_warns_for_existing_org_template(build, made):
    store = FakeTemplateStore()
    store.add("tenant-test", "org-templates", template("dt-org", default=True))
    env = build(store, None)  # 원본 저장소가 없어 리더가 없다
    assert confirm(env, to_review(env)).status_code == 202
    assert env.repo.content["template_choice"]["origin"] == "org"
    content = generate(env)
    assert content["template_choice"]["origin"] == "none"
    assert "TEMPLATE_UNAVAILABLE" in content["analysis_warnings"]


def test_template_step_checks_cancel_and_keeps_resume_progress(build, made):
    store, reader = FakeTemplateStore(), FakeOriginalReader()
    env = build(store, reader)
    assert confirm(env, to_review(env)).status_code == 202
    env.cancel.after_make = lambda: bool(made)  # 만들기가 끝난 뒤 취소 요청
    env.worker._process(env.repo.jobs.pop())
    assert env.repo.status == "cancelled"
    assert store.saved == 0 and len(made) == 1
    # 재개: 이미 쓴 소목차가 있으면 진행률을 "템플릿 준비"(5)로 되돌리지 않는다
    second = build(store, reader)
    assert confirm(second, to_review(second)).status_code == 202
    second.repo.content["units"][0]["status"] = "done"
    second.repo.content["units"].append(dict(second.repo.content["units"][0], key="b", status="pending"))
    content = generate(second)
    assert content["template_choice"]["origin"] == "saved"
    assert "템플릿 준비" not in second.notes


# -- 패턴 없는 예전 템플릿(③ 개정) --------------------------------------------

CONTEXT = SimpleNamespace(tenant_id="tenant-test", workspace_id="ws-test", actor_id="actor-test")


def old_generated(template_id: str, fmt: str = "pptx", info: dict | None = None) -> DocumentTemplate:
    return DocumentTemplate(id=template_id, scope="workspace", format=fmt, name="예전 기반 템플릿", origin="generated",
                            source_version_id="slides-v1", source_sha256=LEARNING_DIGEST, sha256="d" * 64, byte_size=10,
                            info=dict(info or {}), is_org_default=False, created_at=None)


def test_saved_template_without_pattern_version_is_rebuilt(build, made):
    store, reader = FakeTemplateStore(), FakeOriginalReader()
    store.add("tenant-test", "ws-test", old_generated("dt-old"))
    env = build(store, reader)
    output = to_review(env)
    assert env.client.get(output).json()["data"]["template_choice"]["template_id"] == "dt-old"
    assert confirm(env, output).status_code == 202
    content = generate(env)
    assert made == [(LEARNING_ORIGINAL, "pptx")]
    assert content["template_choice"] == {"origin": "saved", "format": "pptx", "template_id": "dt-gen1", "source_version_id": "slides-v1",
                                          "name": "예전 기반 템플릿"}
    assert store.get("tenant-test", "ws-test", "dt-gen1").info["pattern_version"] == 1
    assert store.deletes == [("tenant-test", "actor-test", "ws-test", "dt-old")]
    assert "TEMPLATE_UNAVAILABLE" not in (content.get("analysis_warnings") or [])
    # 다시 만든 템플릿은 다음 작성에서 그대로 쓴다
    again = build(store, reader)
    assert confirm(again, to_review(again)).status_code == 202
    assert generate(again)["template_choice"]["template_id"] == "dt-gen1"
    assert len(made) == 1


def test_generate_choice_rebuilds_old_pptx_and_docx(made):
    session = {"style_source_version_id": "slides-v1"}
    for fmt in ("pptx", "docx"):
        store, reader = FakeTemplateStore(), FakeOriginalReader()
        store.add("tenant-test", "ws-test", old_generated("dt-old", fmt))
        choice = {"origin": "generate", "format": fmt, "template_id": None, "source_version_id": "slides-v1", "name": "보고서 기반 템플릿"}
        new, warn = TC.prepare(CONTEXT, {**session, "template_choice": choice}, store=store, reader=reader)
        assert warn is False
        assert new["template_id"] == "dt-gen1"
        assert store.deletes == [("tenant-test", "actor-test", "ws-test", "dt-old")]
    assert made == [(LEARNING_ORIGINAL, "pptx"), (LEARNING_ORIGINAL, "docx")]


def test_saved_docx_template_without_pattern_version_is_rebuilt(made):
    """③-0 DOCX 저장 템플릿(docx_pattern_version 없음)은 다시 만들고, 판 번호가 있으면 그대로 쓴다."""
    store, reader = FakeTemplateStore(), FakeOriginalReader()
    store.add("tenant-test", "ws-test", old_generated("dt-current", "docx", info={"docx_pattern_version": 1, "patterns": []}))
    choice = {"origin": "saved", "format": "docx", "template_id": "dt-current", "source_version_id": "slides-v1", "name": "예전 기반 템플릿"}
    session = {"style_source_version_id": "slides-v1", "template_choice": choice}
    assert TC.prepare(CONTEXT, session, store=store, reader=reader) == (None, False)
    assert made == [] and store.deletes == []
    store.rows.clear()
    # PPTX 판 번호만 있는 DOCX 정보도 예전 것으로 본다
    store.add("tenant-test", "ws-test", old_generated("dt-old", "docx", info={"pattern_version": 1, "removed_texts": []}))
    session["template_choice"] = {**choice, "template_id": "dt-old"}
    new, warn = TC.prepare(CONTEXT, session, store=store, reader=reader)
    assert warn is False
    assert new == {"origin": "saved", "format": "docx", "template_id": "dt-gen1", "source_version_id": "slides-v1",
                   "name": "예전 기반 템플릿"}
    assert made == [(LEARNING_ORIGINAL, "docx")]
    assert store.deletes == [("tenant-test", "actor-test", "ws-test", "dt-old")]
    assert store.get("tenant-test", "ws-test", "dt-gen1").info["docx_pattern_version"] == 1


def test_rebuild_ignores_delete_failure_and_keeps_current_pattern_template(made):
    class StuckDelete(FakeTemplateStore):
        def delete(self, *args):
            self.deletes.append(args)
            raise AuthoringError("TEMPLATE_UNAVAILABLE", 503)

    store, reader = StuckDelete(), FakeOriginalReader()
    store.add("tenant-test", "ws-test", old_generated("dt-current", info={"pattern_version": 1, "patterns": []}))
    choice = {"origin": "saved", "format": "pptx", "template_id": "dt-current", "source_version_id": "slides-v1", "name": "예전 기반 템플릿"}
    session = {"style_source_version_id": "slides-v1", "template_choice": choice}
    assert TC.prepare(CONTEXT, session, store=store, reader=reader) == (None, False)  # 패턴 판이면 그대로
    assert made == [] and store.deletes == []
    store.rows.clear()
    store.add("tenant-test", "ws-test", old_generated("dt-old", info={"pattern_version": 0}))
    session["template_choice"] = {**choice, "template_id": "dt-old"}
    new, warn = TC.prepare(CONTEXT, session, store=store, reader=reader)
    assert warn is False and new["origin"] == "saved"
    assert store.deletes == [("tenant-test", "actor-test", "ws-test", "dt-old")]  # 지우기 실패는 경고 없이 넘어감
    assert len(made) == 1
