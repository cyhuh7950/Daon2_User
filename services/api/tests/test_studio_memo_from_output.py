"""카드 메뉴 「메모로 저장」(S1-13): 글로 바꿀 수 있는 산출물을 내보내기와 같은 마크다운으로 메모에 복사한다."""
from __future__ import annotations

from types import SimpleNamespace

import pytest
from fastapi import FastAPI, Request
from fastapi.testclient import TestClient

from daon2_user_api import runtime
from daon2_user_api.studio_v2_export import render_markdown
from daon2_user_api.studio_v2_service import StudioV2Service
from daon2_user_api.studio_v2_routes import register_studio_v2_routes
from daon2_user_api.studio_workspace import StudioContext, StudioError

CTX = StudioContext("tenant-test", "ws-1", "actor-test", "trace-1", "test", "nb-1")
REPORT = {
    "output_id": "sv2-report", "type_id": "report", "title": "분기 보고서", "status": "completed",
    "revision": {"content": {"body": {"title": "분기 보고서", "sections": [
        {"heading": "요약", "blocks": [{"type": "paragraph", "text": "매출이 늘었다.", "refs": ["S1"]}]}]}}},
    "evidence": [{"ref_id": "S1", "source_name": "실적.pdf", "locator_kind": "page", "locator_value": "3"}],
}


class MemoService(StudioV2Service):
    """DB 없이 get_output·create_memo만 바꿔 끼운다."""

    def __init__(self, outputs):  # type: ignore[no-untyped-def]
        self.outputs, self.created = outputs, []

    def _require_notebook(self, context):  # type: ignore[no-untyped-def]
        return context.notebook_id

    def get_output(self, context, output_id, revision=None):  # type: ignore[no-untyped-def]
        if output_id not in self.outputs:
            raise StudioError("RESOURCE_UNAVAILABLE", 404)
        return self.outputs[output_id]

    def create_memo(self, context, title, markdown, idempotency_key, *, refs=()):  # type: ignore[no-untyped-def]
        self.created.append({"title": title, "markdown": markdown, "key": idempotency_key})
        return {"output_id": "sv2-memo", "status": "completed", "replayed": False}


def test_report_is_copied_as_export_markdown_with_its_title():
    service = MemoService({"sv2-report": REPORT})
    result = service.create_memo_from_output(CTX, "sv2-report", None, "key-memo-000000001")
    assert result["output_id"] == "sv2-memo"
    created = service.created[0]
    assert created["markdown"] == render_markdown(REPORT)
    assert "매출이 늘었다." in created["markdown"]
    assert created["title"] == "분기 보고서"
    assert created["key"] == "key-memo-000000001"


def test_given_title_wins():
    service = MemoService({"sv2-report": REPORT})
    service.create_memo_from_output(CTX, "sv2-report", "내 메모", "key-memo-000000002")
    assert service.created[0]["title"] == "내 메모"


@pytest.mark.parametrize("type_id", ["audio_overview", "video_overview", "mind_map", "infographic", "memo", "web_page", "data_aggregation"])
def test_non_text_types_are_rejected(type_id):
    service = MemoService({"sv2-x": {**REPORT, "type_id": type_id}})
    with pytest.raises(StudioError, match="STUDIO_INPUT_INVALID"):
        service.create_memo_from_output(CTX, "sv2-x", None, "key-memo-000000003")
    assert service.created == []


def test_unfinished_output_is_rejected():
    service = MemoService({"sv2-x": {**REPORT, "status": "running"}})
    with pytest.raises(StudioError, match="STUDIO_INPUT_INVALID"):
        service.create_memo_from_output(CTX, "sv2-x", None, "key-memo-000000004")


def test_outline_review_is_rejected():
    pending = {**REPORT, "revision": {"content": {"body": {"outline_review": [{"title": "1장"}]}}}}
    service = MemoService({"sv2-x": pending})
    with pytest.raises(StudioError, match="OUTLINE_REVIEW_PENDING"):
        service.create_memo_from_output(CTX, "sv2-x", None, "key-memo-000000005")


def test_too_long_output_says_memo_too_large():
    huge = {**REPORT, "revision": {"content": {"body": {"title": "긴 보고서", "summary": "가" * 70_000, "sections": []}}}}
    service = MemoService({"sv2-x": huge})
    with pytest.raises(StudioError, match="MEMO_TOO_LARGE") as raised:
        service.create_memo_from_output(CTX, "sv2-x", None, "key-memo-000000007")
    assert raised.value.status == 413
    assert service.created == []


def test_other_notebook_output_stays_hidden():
    with pytest.raises(StudioError, match="RESOURCE_UNAVAILABLE"):
        MemoService({}).create_memo_from_output(CTX, "sv2-missing", None, "key-memo-000000006")


@pytest.fixture
def client(monkeypatch):
    app = FastAPI()
    monkeypatch.setattr(runtime, "_principal", lambda request, deps: SimpleNamespace(tenant_id="tenant-test", user_id="actor-test"))
    dependencies = SimpleNamespace(settings=SimpleNamespace(policy_version="test"),
                                   authorization_service=SimpleNamespace(authorize_action=lambda **_: None))

    @app.middleware("http")
    async def trace(request: Request, call_next):  # type: ignore[no-untyped-def]
        request.state.trace_id = "trace-memo-fixture"
        return await call_next(request)

    @app.exception_handler(StudioError)
    async def studio_error(request: Request, error: StudioError):  # type: ignore[no-untyped-def]
        return runtime._error_response(error.status, error.code, request.state.trace_id)

    service = MemoService({"sv2-report": REPORT})
    register_studio_v2_routes(app, dependencies, service)
    with TestClient(app, headers={"Idempotency-Key": "test-memo-route-key-1"}) as test_client:
        yield test_client, service


URL = "/api/v1/workspaces/ws-1/notebooks/nb-1/studio/memos"


def test_route_accepts_from_output_id(client):
    test_client, service = client
    response = test_client.post(URL, json={"from_output_id": "sv2-report"})
    assert response.status_code == 201, response.text
    assert response.json()["data"]["output_id"] == "sv2-memo"
    assert service.created[0]["markdown"] == render_markdown(REPORT)


def test_route_rejects_markdown_with_output(client):
    test_client, service = client
    response = test_client.post(URL, json={"from_output_id": "sv2-report", "markdown": "다른 글"})
    assert response.status_code == 400
    assert service.created == []


def test_route_rejects_two_origins_at_once(client):
    test_client, service = client
    response = test_client.post(URL, json={"from_output_id": "sv2-report", "from_run_result_id": "rr-1"})
    assert response.status_code == 400
    assert service.created == []
