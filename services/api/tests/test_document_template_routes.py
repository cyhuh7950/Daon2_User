"""문서 템플릿 API 경로(WO-N11 ③-0 작업 5): 조직 템플릿(시스템 관리자), 작업공간 목록·내려받기·이름 바꾸기·지우기·올리기.

저장소는 실제 저장소와 같은 범위 규칙(테넌트·작업공간, workspace_id None = 조직)을 지키는 메모리 대역을 쓴다.
"""

from __future__ import annotations

import secrets
from dataclasses import dataclass, replace
from types import SimpleNamespace
from urllib.parse import quote

import pytest
from fastapi import FastAPI, Request
from fastapi.testclient import TestClient

from daon2_user_api import runtime
from daon2_user_api.authoring.templates import AuthoringError
from daon2_user_api.document_template_routes import register_document_template_routes
from daon2_user_api.source_ingest import SourceRejected

ORG = "org-templates"
PPTX = "application/vnd.openxmlformats-officedocument.presentationml.presentation"


@dataclass(frozen=True)
class Template:
    id: str
    scope: str
    format: str
    name: str
    origin: str
    source_version_id: str | None
    source_sha256: str | None
    sha256: str
    byte_size: int
    info: dict
    is_org_default: bool
    created_at: str


class FakeStore:
    """테넌트·작업공간 범위를 지키는 메모리 저장소. rows: id -> (tenant, workspace, Template, bytes, deleted)."""

    def __init__(self) -> None:
        self.rows: dict[str, dict] = {}
        self.uploads: list[tuple] = []

    def _new(self, tenant: str, workspace: str, *, scope: str, fmt: str, name: str, origin: str, content: bytes) -> Template:
        template = Template("dt-" + secrets.token_hex(16), scope, fmt, name, origin, None, None, "0" * 64, len(content), {}, False, "2026-12-01T00:00:00Z")
        self.rows[template.id] = {"tenant": tenant, "workspace": workspace, "template": template, "content": content, "deleted": False}
        return template

    def add_workspace(self, tenant: str, workspace: str, name: str = "보고서 기반 템플릿", fmt: str = "pptx") -> Template:
        return self._new(tenant, workspace, scope="workspace", fmt=fmt, name=name, origin="generated", content=b"PK-workspace")

    def _live(self, template_id: str) -> dict | None:
        row = self.rows.get(template_id)
        return None if row is None or row["deleted"] else row

    def upload_org(self, tenant_id, actor_id, *, fmt, name, content):
        self.uploads.append((tenant_id, actor_id, fmt, name, content))
        if content.startswith(b"MACRO"):
            raise SourceRejected("MACRO_NOT_ALLOWED")
        first = not any(r["tenant"] == tenant_id and r["workspace"] == ORG and r["template"].format == fmt and r["template"].is_org_default
                        for r in self.rows.values() if not r["deleted"])
        template = self._new(tenant_id, ORG, scope="org", fmt=fmt, name=name, origin="upload", content=content)
        if first:
            template = replace(template, is_org_default=True)
            self.rows[template.id]["template"] = template
        return template

    def set_org_default(self, tenant_id, actor_id, template_id):
        row = self._live(template_id)
        if row is None or row["tenant"] != tenant_id or row["workspace"] != ORG:
            raise AuthoringError("TEMPLATE_UNKNOWN", 404)
        fmt = row["template"].format
        for other in self.rows.values():
            if other["tenant"] == tenant_id and other["workspace"] == ORG and other["template"].format == fmt:
                other["template"] = replace(other["template"], is_org_default=False)
        row["template"] = replace(row["template"], is_org_default=True)
        return row["template"]

    def list_org(self, tenant_id):
        return [r["template"] for r in self.rows.values() if not r["deleted"] and r["tenant"] == tenant_id and r["workspace"] == ORG]

    def list_for_workspace(self, tenant_id, workspace_id):
        return [r["template"] for r in self.rows.values()
                if not r["deleted"] and r["tenant"] == tenant_id and r["workspace"] in (ORG, workspace_id)]

    def _visible(self, tenant_id, workspace_id, template_id):
        row = self._live(template_id)
        if row is None or row["tenant"] != tenant_id or row["workspace"] not in (ORG, workspace_id):
            return None
        return row

    def get(self, tenant_id, workspace_id, template_id):
        row = self._visible(tenant_id, workspace_id, template_id)
        return None if row is None else row["template"]

    def read_bytes(self, tenant_id, workspace_id, template_id):
        row = self._visible(tenant_id, workspace_id, template_id)
        if row is None:
            raise AuthoringError("TEMPLATE_UNKNOWN", 404)
        return row["content"]

    def _own(self, tenant_id, workspace_id, template_id):
        row = self._live(template_id)
        if row is None or row["tenant"] != tenant_id or row["workspace"] != (ORG if workspace_id is None else workspace_id):
            raise AuthoringError("TEMPLATE_UNKNOWN", 404)
        return row

    def rename(self, tenant_id, actor_id, workspace_id, template_id, name):
        row = self._own(tenant_id, workspace_id, template_id)
        row["template"] = replace(row["template"], name=name)
        return row["template"]

    def delete(self, tenant_id, actor_id, workspace_id, template_id):
        row = self._own(tenant_id, workspace_id, template_id)
        row["deleted"] = True

    def promote(self, tenant_id, actor_id, workspace_id, template_id):
        row = self._own(tenant_id, workspace_id, template_id)
        for other in self.rows.values():
            if other["tenant"] == tenant_id and other["workspace"] == ORG and other["template"].format == row["template"].format:
                other["template"] = replace(other["template"], is_org_default=False)
        made = self._new(tenant_id, ORG, scope="org", fmt=row["template"].format, name=row["template"].name, origin="upload", content=row["content"])
        made = replace(made, is_org_default=True)
        self.rows[made.id]["template"] = made
        return made


@pytest.fixture
def env(monkeypatch):
    who = SimpleNamespace(user_id="admin-1")
    monkeypatch.setattr(runtime, "_principal", lambda request, deps: SimpleNamespace(tenant_id="tenant-a", user_id=who.user_id))
    store = FakeStore()
    audits: list = []
    authorized: list = []
    app = FastAPI()
    dependencies = SimpleNamespace(
        settings=SimpleNamespace(policy_version="test", system_admin_user_ids=frozenset({"admin-1"})),
        authorization_service=SimpleNamespace(authorize_action=lambda **kwargs: authorized.append((kwargs["workspace_id"], kwargs["action"].value))),
        audit_store=SimpleNamespace(append=audits.append))

    @app.middleware("http")
    async def trace(request: Request, call_next):
        request.state.trace_id = "trace-document-templates"
        return await call_next(request)

    register_document_template_routes(app, dependencies, store)
    with TestClient(app) as client:
        yield SimpleNamespace(client=client, store=store, audits=audits, who=who, authorized=authorized)


def upload(client, filename="회사 서식.pptx", content=b"PK-org", content_type=PPTX):
    return client.post("/api/v1/admin/document-templates", content=content,
                       headers={"Content-Type": content_type, "X-Template-Filename": "UTF-8''" + quote(filename)})


def test_admin_routes_require_system_admin(env):
    env.who.user_id = "member-1"
    template = env.store.add_workspace("tenant-a", "ws-1")
    assert env.client.get("/api/v1/admin/document-templates").status_code == 403
    assert upload(env.client).status_code == 403
    assert env.client.post(f"/api/v1/admin/document-templates/{template.id}/default").status_code == 403
    assert env.client.delete(f"/api/v1/admin/document-templates/{template.id}").status_code == 403
    assert env.client.post(f"/api/v1/workspaces/ws-1/document-templates/{template.id}/promote").status_code == 403
    assert env.store.uploads == []
    assert env.audits == []


def test_org_upload_and_default_routes(env):
    first = upload(env.client)
    assert first.status_code == 201
    body = first.json()
    assert body["meta"]["trace_id"] == "trace-document-templates"
    assert body["data"]["name"] == "회사 서식"
    assert body["data"]["format"] == "pptx"
    assert env.store.uploads[0][2:4] == ("pptx", "회사 서식")
    second = upload(env.client, filename="새 서식.potx", content_type="application/vnd.openxmlformats-officedocument.presentationml.template")
    assert second.status_code == 201
    second_id = second.json()["data"]["template_id"]
    made = env.client.post(f"/api/v1/admin/document-templates/{second_id}/default")
    assert made.status_code == 200
    listed = {item["template_id"]: item for item in env.client.get("/api/v1/admin/document-templates").json()["data"]["templates"]}
    assert listed[second_id]["is_org_default"] is True
    assert [item["is_org_default"] for key, item in listed.items() if key != second_id] == [False]


def test_org_upload_rejects_unsupported_files(env):
    assert upload(env.client, filename="서식.pdf", content_type="application/pdf").status_code == 422
    assert upload(env.client, content=b"MACRO").json()["error"]["code"] == "MACRO_NOT_ALLOWED"
    assert upload(env.client, content_type="application/pdf").status_code == 422
    assert upload(env.client, content=b"").status_code == 422


def test_template_routes_enforce_scope(env):
    mine = env.store.add_workspace("tenant-a", "ws-1")
    other = env.store.add_workspace("tenant-a", "ws-2", name="남의 템플릿")
    foreign_org = env.store._new("tenant-b", ORG, scope="org", fmt="pptx", name="다른 조직", origin="upload", content=b"PK")
    listed = env.client.get("/api/v1/workspaces/ws-1/document-templates").json()["data"]["templates"]
    assert [item["template_id"] for item in listed] == [mine.id]
    assert env.client.get(f"/api/v1/workspaces/ws-1/document-templates/{other.id}/content").status_code == 404
    assert env.client.get(f"/api/v1/workspaces/ws-1/document-templates/{foreign_org.id}/content").status_code == 404
    renamed = env.client.patch(f"/api/v1/workspaces/ws-1/document-templates/{other.id}", json={"name": "바꾼 이름"})
    assert renamed.status_code == 404
    assert env.store.rows[other.id]["template"].name == "남의 템플릿"
    assert env.client.delete(f"/api/v1/workspaces/ws-1/document-templates/{other.id}").status_code == 404
    # 작업공간 경로로 조직 템플릿을 바꾸거나 지우지 못한다(조직 쓰기는 관리자 경로만)
    org = upload(env.client).json()["data"]["template_id"]
    assert env.client.patch(f"/api/v1/workspaces/ws-1/document-templates/{org}", json={"name": "바꿈"}).status_code == 404
    assert env.client.delete(f"/api/v1/workspaces/ws-1/document-templates/{org}").status_code == 404
    # 목록·내려받기는 보기, 이름 바꾸기·지우기는 편집 권한을 확인한다
    env.authorized.clear()
    env.client.get("/api/v1/workspaces/ws-1/document-templates")
    env.client.patch(f"/api/v1/workspaces/ws-1/document-templates/{mine.id}", json={"name": "새 이름"})
    assert env.authorized == [("ws-1", "view"), ("ws-1", "edit")]


def test_rename_validates_name_length(env):
    mine = env.store.add_workspace("tenant-a", "ws-1")
    assert env.client.patch(f"/api/v1/workspaces/ws-1/document-templates/{mine.id}", json={"name": "   "}).status_code == 422
    assert env.client.patch(f"/api/v1/workspaces/ws-1/document-templates/{mine.id}", json={"name": "가" * 81}).status_code == 422
    done = env.client.patch(f"/api/v1/workspaces/ws-1/document-templates/{mine.id}", json={"name": " 새 이름 "})
    assert done.status_code == 200 and done.json()["data"]["name"] == "새 이름"


def test_download_returns_file_with_name(env):
    mine = env.store.add_workspace("tenant-a", "ws-1", name="Report")
    response = env.client.get(f"/api/v1/workspaces/ws-1/document-templates/{mine.id}/content")
    assert response.status_code == 200
    assert response.content == b"PK-workspace"
    assert response.headers["content-type"].startswith(PPTX)
    assert "Report.pptx" in response.headers["content-disposition"]
    korean = env.store.add_workspace("tenant-a", "ws-1", name="보고서 기반 템플릿", fmt="docx")
    disposition = env.client.get(f"/api/v1/workspaces/ws-1/document-templates/{korean.id}/content").headers["content-disposition"]
    assert quote("보고서 기반 템플릿.docx") in disposition


def test_writes_are_audited(env):
    org = upload(env.client).json()["data"]["template_id"]
    assert [a.action for a in env.audits] == ["document_template.upload"]
    env.client.post(f"/api/v1/admin/document-templates/{org}/default")
    env.client.delete(f"/api/v1/admin/document-templates/{org}")
    mine = env.store.add_workspace("tenant-a", "ws-1")
    env.client.patch(f"/api/v1/workspaces/ws-1/document-templates/{mine.id}", json={"name": "새 이름"})
    env.client.post(f"/api/v1/workspaces/ws-1/document-templates/{mine.id}/promote")
    env.client.delete(f"/api/v1/workspaces/ws-1/document-templates/{mine.id}")
    assert [a.action for a in env.audits] == [
        "document_template.upload", "document_template.set_default", "document_template.delete",
        "document_template.rename", "document_template.promote", "document_template.delete"]
    assert [a.workspace_id for a in env.audits] == [None, None, None, "ws-1", "ws-1", "ws-1"]
    assert all(a.target_type == "document_template" and a.trace_id == "trace-document-templates" for a in env.audits)
    # 실패한 쓰기는 기록하지 않는다
    before = len(env.audits)
    env.client.delete(f"/api/v1/workspaces/ws-1/document-templates/{mine.id}")
    assert len(env.audits) == before


def test_routes_answer_unavailable_without_store(monkeypatch):
    monkeypatch.setattr(runtime, "_principal", lambda request, deps: SimpleNamespace(tenant_id="tenant-a", user_id="admin-1"))
    app = FastAPI()
    audits: list = []
    dependencies = SimpleNamespace(
        settings=SimpleNamespace(policy_version="test", system_admin_user_ids=frozenset({"admin-1"})),
        authorization_service=SimpleNamespace(authorize_action=lambda **kwargs: None), audit_store=SimpleNamespace(append=audits.append))

    @app.middleware("http")
    async def trace(request: Request, call_next):
        request.state.trace_id = "trace-document-templates"
        return await call_next(request)

    register_document_template_routes(app, dependencies, None)
    with TestClient(app) as client:
        response = client.get("/api/v1/workspaces/ws-1/document-templates")
        assert response.status_code == 503
        assert response.json()["error"]["code"] == "TEMPLATE_UNAVAILABLE"
        assert upload(client).status_code == 503
    assert audits == []


@pytest.mark.parametrize("bad", ["a\nb", "a\x7fb", "\x01이름", "탭\t이름"])
def test_rename_rejects_control_characters(env, bad):
    mine = env.store.add_workspace("tenant-a", "ws-1")
    response = env.client.patch(f"/api/v1/workspaces/ws-1/document-templates/{mine.id}", json={"name": bad})
    assert response.status_code == 422
    assert env.store.rows[mine.id]["template"].name == "보고서 기반 템플릿"


def test_upload_rejects_control_characters_in_filename(env):
    assert upload(env.client, filename="서식\x7f.pptx").status_code == 422
    assert upload(env.client, filename="서식\n이름.pptx").status_code == 422
    assert env.store.uploads == []


@pytest.mark.parametrize("bad", ["a\nb", "a\x7fb", "a\x00b"])
def test_store_name_rejects_control_characters(bad):
    from daon2_user_api.document_template_store import _name
    with pytest.raises(AuthoringError) as caught:
        _name(bad)
    assert caught.value.code == "DOCUMENT_TEMPLATE_INVALID:name"


# ------------------------------------------------------------ 실제 앱(create_app) 경계: 요청 본문 미들웨어
@pytest.fixture
def real_app(monkeypatch, tmp_path):
    from unittest.mock import patch

    from daon2_user_api import document_template_routes
    from daon2_user_api.audit import AuditEventStore
    from daon2_user_api.authorization import AuthorizationService, SqliteAuthorizationRepository
    from daon2_user_api.identity import IdentityPrincipal
    from daon2_user_api.runtime import WEB_SESSION_COOKIE, RuntimeDependencies, RuntimeSettings, create_app
    from test_identity_support import POLICY_VERSION, create_service, identity_session_view

    store = FakeStore()
    # 클라우드 DB 없는 시험 앱: 저장소 자리에 메모리 저장소를 넣는다.
    monkeypatch.setattr(document_template_routes, "_UnavailableStore", lambda: store)
    db = tmp_path / "runtime.sqlite3"
    audit = AuditEventStore()
    identity, identity_repository, _, clock = create_service(db, audit_store=audit)
    repository = SqliteAuthorizationRepository(db)
    authorization = AuthorizationService(repository=repository, audit_store=audit, clock=clock, identity_service=identity)
    dependencies = RuntimeDependencies(
        settings=RuntimeSettings.for_test(database_path=db, policy_version=POLICY_VERSION), identity_service=identity,
        authorization_service=authorization, audit_store=audit, identity_repository=identity_repository,
        authorization_repository=repository, studio_v2_service=object(), knowledge_connector_service=object())
    app = create_app(dependencies)

    def as_user(user_id):
        principal = IdentityPrincipal(user_id, f"session-{user_id}", f"device-{user_id}", "tenant-001")
        return patch.object(identity, "describe_access", return_value=identity_session_view(principal))

    with TestClient(app, base_url="http://127.0.0.1", cookies={WEB_SESSION_COOKIE: "opaque"}) as client:
        yield SimpleNamespace(client=client, store=store, as_user=as_user)
    dependencies.close()


def _post(client, content, content_type, filename="회사 서식.pptx"):
    return client.post("/api/v1/admin/document-templates", content=content,
                       headers={"Content-Type": content_type, "X-Template-Filename": "UTF-8''" + quote(filename)})


def test_real_app_accepts_org_template_upload_bytes(real_app):
    body = b"PK" + b"\0" * 100_000  # 일반 JSON 상한(64KiB)보다 큼
    with real_app.as_user("admin"):
        created = _post(real_app.client, body, PPTX)
        dotx = _post(real_app.client, b"PK-dotx", "application/vnd.openxmlformats-officedocument.wordprocessingml.template", "양식.dotx")
    assert created.status_code == 201, created.text
    assert dotx.status_code == 201, dotx.text
    assert real_app.store.uploads[0][2:] == ("pptx", "회사 서식", body)


def test_real_app_rejects_wrong_type_large_body_and_non_admin(real_app):
    with real_app.as_user("admin"):
        wrong = _post(real_app.client, b"{}", "application/json")
        pdf = _post(real_app.client, b"%PDF", "application/pdf")
        large = _post(real_app.client, b"\0" * (25 * 1024 * 1024 + 1), PPTX)
    with real_app.as_user("member-1"):
        denied = _post(real_app.client, b"PK", PPTX)
    assert (wrong.status_code, pdf.status_code) == (415, 415)
    assert large.status_code == 413
    assert denied.status_code == 403
    assert real_app.store.uploads == []
