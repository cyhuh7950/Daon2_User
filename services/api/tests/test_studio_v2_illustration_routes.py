"""스튜디오 삽화(3단계 작업 4): /types의 illustration 덧씌움과 편집형 접수 거부."""

from types import SimpleNamespace

import pytest
from fastapi import FastAPI, Request
from fastapi.testclient import TestClient

from daon2_user_api import runtime
from daon2_user_api.studio_image_settings import ReferenceStudioImageSettingsStore
from daon2_user_api.studio_v2_routes import register_studio_v2_routes
from daon2_user_api.studio_workspace import StudioError

BASE = "/api/v1/workspaces/ws-1/notebooks/nb-1/studio"


class FakeImages:
    def __init__(self, draw=True, inspect=True):
        self.draw, self.inspect = draw, inspect

    def available(self, context):
        return self.draw, self.inspect


class FakeService:
    def __init__(self):
        self.enqueued, self.regenerated = [], []

    def enqueue(self, ctx, request, key):
        self.enqueued.append(request)
        return {"output_id": "sv2-x", "job_id": "svj-x", "status": "queued", "replayed": False}

    def regenerate(self, ctx, output_id, settings, key, *, format_id=None):
        self.regenerated.append(settings)
        return {"output_id": output_id, "job_id": "svj-y", "status": "queued", "replayed": False}


def make_client(monkeypatch, images=None, store=None):
    app = FastAPI()
    monkeypatch.setattr(runtime, "_principal", lambda request, deps: SimpleNamespace(tenant_id="tenant-t", user_id="actor-t"))
    dependencies = SimpleNamespace(settings=SimpleNamespace(policy_version="test"),
                                   authorization_service=SimpleNamespace(authorize_action=lambda **_: None),
                                   audit_store=SimpleNamespace(append=lambda *_: None))

    @app.middleware("http")
    async def trace(request: Request, call_next):  # type: ignore[no-untyped-def]
        request.state.trace_id = "trace-illustration"
        return await call_next(request)

    @app.exception_handler(StudioError)
    async def studio_error(request: Request, error: StudioError):  # type: ignore[no-untyped-def]
        return runtime._error_response(error.status, error.code, request.state.trace_id)

    service = FakeService()
    register_studio_v2_routes(app, dependencies, service, image_service=images, image_settings=store)
    return TestClient(app, headers={"Idempotency-Key": "k" * 20}), service


def test_types_overlay_reports_illustration_availability(monkeypatch):
    store = ReferenceStudioImageSettingsStore()
    client, _ = make_client(monkeypatch, FakeImages(True, True), store)
    data = client.get(BASE + "/types").json()["data"]
    assert data["illustration"] == {"available": True, "inspect_available": True, "max_images": 10}
    store.put_user("tenant-t", "actor-t", on_failure="skip", inspect=False, max_images=6)
    data = client.get(BASE + "/types").json()["data"]
    assert data["illustration"] == {"available": True, "inspect_available": False, "max_images": 6}
    client, _ = make_client(monkeypatch, FakeImages(False, False), store)
    assert client.get(BASE + "/types").json()["data"]["illustration"] == {"available": False, "inspect_available": False, "max_images": 6}


def test_types_without_image_service_is_unavailable_with_default_max(monkeypatch):
    client, _ = make_client(monkeypatch)
    assert client.get(BASE + "/types").json()["data"]["illustration"] == {"available": False, "inspect_available": False, "max_images": 10}


def test_enqueue_editable_without_image_model_409(monkeypatch):
    for images in (None, FakeImages(False, False)):
        client, service = make_client(monkeypatch, images)
        response = client.post(BASE + "/outputs", json={"type_id": "slides", "settings": {"expression": "editable"}})
        assert response.status_code == 409
        assert response.json()["error"]["code"] == "STUDIO_IMAGE_MODEL_REQUIRED"
        assert service.enqueued == []
        response = client.post(BASE + "/outputs/sv2-abc/regenerate", json={"settings": {"expression": "editable"}})
        assert response.status_code == 409 and service.regenerated == []


def test_enqueue_editable_with_image_model_and_basic_pass(monkeypatch):
    client, service = make_client(monkeypatch, FakeImages(True, True))
    assert client.post(BASE + "/outputs", json={"type_id": "slides", "settings": {"expression": "editable"}}).status_code == 202
    client, service = make_client(monkeypatch, None)
    assert client.post(BASE + "/outputs", json={"type_id": "slides", "settings": {"expression": "basic"}}).status_code == 202
    assert client.post(BASE + "/outputs", json={"type_id": "report", "settings": {}}).status_code == 202
    # 슬라이드에서 만드는 동영상은 그림을 새로 그리지 않으므로 이미지 모델이 없어도 접수한다(설정은 서버가 지운다).
    response = client.post(BASE + "/outputs", json={"type_id": "video_overview", "settings": {"expression": "editable", "from_slides_output_id": "sv2-s"}})
    assert response.status_code == 202


def test_build_studio_image_needs_resolver_or_fake_env(monkeypatch):
    from daon2_user_api.studio_image_wiring import build_studio_image
    assert build_studio_image(None, object()) == (None, None)
    monkeypatch.delenv("DAON_STUDIO_FAKE_IMAGE", raising=False)
    service, store = build_studio_image(object(), None)
    assert service is None and store is not None
    assert build_studio_image(object(), object())[0] is not None
    monkeypatch.setenv("DAON_STUDIO_FAKE_IMAGE", "1")
    service, _ = build_studio_image(object(), None)
    assert service.available(SimpleNamespace()) == (True, True)
