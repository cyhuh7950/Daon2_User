"""스튜디오 삽화(3단계 작업 4, 기본형 보강 작업 9): /types의 illustration 덧씌움과 접수 때 사용자 그림 설정 채우기."""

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
        self.calls = []

    def available(self, context, **kwargs):
        self.calls.append(kwargs)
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
    assert data["illustration"] == {"available": True, "inspect_available": True, "max_images": 10, "expression": "basic"}
    store.put_user("tenant-t", "actor-t", on_failure="skip", inspect=False, max_images=6)
    data = client.get(BASE + "/types").json()["data"]
    assert data["illustration"] == {"available": True, "inspect_available": False, "max_images": 6, "expression": "basic"}
    client, _ = make_client(monkeypatch, FakeImages(False, False), store)
    assert client.get(BASE + "/types").json()["data"]["illustration"] == {"available": False, "inspect_available": False, "max_images": 6,
                                                                          "expression": "basic"}


def test_types_without_image_service_is_unavailable_with_default_max(monkeypatch):
    client, _ = make_client(monkeypatch)
    assert client.get(BASE + "/types").json()["data"]["illustration"] == {"available": False, "inspect_available": False, "max_images": 10,
                                                                          "expression": "basic"}


def test_types_illustration_reports_expression(monkeypatch):
    store = ReferenceStudioImageSettingsStore()
    images = FakeImages(True, True)
    client, _ = make_client(monkeypatch, images, store)
    store.put_user("tenant-t", "actor-t", on_failure="skip", inspect=True, max_images=5, expression="editable")
    assert client.get(BASE + "/types").json()["data"]["illustration"]["expression"] == "editable"
    assert images.calls[-1] == {}  # 모델을 고르지 않았으면 Workspace 기본 모델로 가능 여부를 본다
    store.put_user("tenant-t", "actor-t", on_failure="skip", inspect=True, max_images=5, expression="editable",
                   image_connection_id="conn-g", image_model_id="models/img")
    client.get(BASE + "/types")
    assert images.calls[-1] == {"connection_id": "conn-g", "model_id": "models/img"}


def test_create_uses_user_expression_not_request(monkeypatch):
    # 설정 행이 없는 사용자는 「기본형」이다. 창이 보낸 expression은 거절하지 않고 서버 값으로 덮는다.
    client, service = make_client(monkeypatch, FakeImages(True, True), ReferenceStudioImageSettingsStore())
    response = client.post(BASE + "/outputs", json={"type_id": "slides", "settings": {"expression": "editable"}})
    assert response.status_code == 202
    assert service.enqueued[-1]["settings"]["expression"] == "basic"
    response = client.post(BASE + "/outputs/sv2-abc/regenerate", json={"settings": {"expression": "editable"}})
    assert response.status_code == 202 and service.regenerated[-1]["expression"] == "basic"
    # 그림 설정 저장소가 없어도 기본형으로 채운다
    client, service = make_client(monkeypatch, None, None)
    assert client.post(BASE + "/outputs", json={"type_id": "slides", "settings": {"expression": "editable"}}).status_code == 202
    assert service.enqueued[-1]["settings"]["expression"] == "basic"


def test_create_with_editable_pref_fills_editable(monkeypatch):
    store = ReferenceStudioImageSettingsStore()
    store.put_user("tenant-t", "actor-t", on_failure="skip", inspect=True, max_images=5, expression="editable")
    client, service = make_client(monkeypatch, FakeImages(True, True), store)
    assert client.post(BASE + "/outputs", json={"type_id": "slides", "settings": {"art_style": "clean"}}).status_code == 202
    none = {"image_connection_id": None, "image_model_id": None}  # 모델을 고르지 않음(생성 때 Workspace 기본 모델)
    assert service.enqueued[-1]["settings"] == {"art_style": "clean", "expression": "editable", **none}
    assert client.post(BASE + "/outputs", json={"type_id": "video_overview"}).status_code == 202
    assert service.enqueued[-1]["settings"] == {"expression": "editable", **none}
    # 다시 생성은 그 시점의 사용자 설정을 쓴다(설정 본문이 없어도)
    assert client.post(BASE + "/outputs/sv2-abc/regenerate", json={}).status_code == 202
    assert service.regenerated[-1] == {"expression": "editable", **none}
    # 삽화 설정이 없는 유형은 건드리지 않는다
    assert client.post(BASE + "/outputs", json={"type_id": "report", "settings": {}}).status_code == 202
    assert "expression" not in service.enqueued[-1].get("settings", {})
    # 슬라이드에서 만드는 동영상은 그림을 다시 그리지 않으므로 채우지 않는다
    response = client.post(BASE + "/outputs", json={"type_id": "video_overview", "settings": {"from_slides_output_id": "sv2-s"}})
    assert response.status_code == 202 and service.enqueued[-1]["settings"] == {"from_slides_output_id": "sv2-s"}


def test_chosen_image_model_missing_still_accepts(monkeypatch):
    # 이전의 409 STUDIO_IMAGE_MODEL_REQUIRED 대신 접수하고, 생성에서 실패 정책(그림 없음 경고 또는 멈춤)으로 처리한다.
    store = ReferenceStudioImageSettingsStore()
    store.put_user("tenant-t", "actor-t", on_failure="skip", inspect=True, max_images=5, expression="editable",
                   image_connection_id="conn-gone", image_model_id="models/gone")
    for images in (None, FakeImages(False, False)):
        client, service = make_client(monkeypatch, images, store)
        response = client.post(BASE + "/outputs", json={"type_id": "slides", "settings": {"expression": "editable"}})
        assert response.status_code == 202 and service.enqueued[-1]["settings"]["expression"] == "editable"
        response = client.post(BASE + "/outputs/sv2-abc/regenerate", json={"settings": {"expression": "editable"}})
        assert response.status_code == 202 and service.regenerated[-1]["expression"] == "editable"


def test_regenerate_drops_server_expression_for_types_without_illustration():
    from datetime import datetime, timezone

    from test_data_aggregation_type import AGG, _repo
    from test_studio_v2_generation import CTX
    now = datetime(2026, 12, 11, tzinfo=timezone.utc)
    row = ("sv2-" + "a" * 32, "data_aggregation", None, "데이터 집계", "completed", None, dict(AGG), ["ver-1"], 1, CTX.actor_id, now, now)
    repo, store = _repo([row, None])
    receipt = repo.regenerate(CTX, "sv2-" + "a" * 32, {"aggregation_request": "다시", "expression": "basic"}, "agg-regen-key-00009")
    assert receipt["status"] == "queued"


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


def _editable_store(model=None):
    store = ReferenceStudioImageSettingsStore()
    store.put_user("tenant-t", "actor-t", on_failure="skip", inspect=True, max_images=5, expression="editable",
                   image_connection_id=model[0] if model else None, image_model_id=model[1] if model else None)
    return store


def test_intake_stores_chosen_model_in_job_settings(monkeypatch):
    client, service = make_client(monkeypatch, FakeImages(True, True), _editable_store(("conn-g", "models/img")))
    assert client.post(BASE + "/outputs", json={"type_id": "slides", "settings": {}}).status_code == 202
    assert service.enqueued[-1]["settings"] == {"expression": "editable", "image_connection_id": "conn-g", "image_model_id": "models/img"}
    assert client.post(BASE + "/outputs/sv2-abc/regenerate", json={}).status_code == 202
    assert service.regenerated[-1] == {"expression": "editable", "image_connection_id": "conn-g", "image_model_id": "models/img"}
    # 고르지 않았으면 둘 다 None(생성 때 Workspace 기본 모델)
    client, service = make_client(monkeypatch, FakeImages(True, True), _editable_store())
    client.post(BASE + "/outputs", json={"type_id": "slides", "settings": {}})
    assert service.enqueued[-1]["settings"] == {"expression": "editable", "image_connection_id": None, "image_model_id": None}
    # 기본형이면 모델 키를 넣지 않는다
    client, service = make_client(monkeypatch, FakeImages(True, True), ReferenceStudioImageSettingsStore())
    client.post(BASE + "/outputs", json={"type_id": "slides", "settings": {}})
    client.post(BASE + "/outputs/sv2-abc/regenerate", json={})
    assert service.enqueued[-1]["settings"] == {"expression": "basic"} and service.regenerated[-1] == {"expression": "basic"}
    # 슬라이드에서 만드는 동영상은 채우지 않는다
    client, service = make_client(monkeypatch, FakeImages(True, True), _editable_store(("conn-g", "models/img")))
    client.post(BASE + "/outputs", json={"type_id": "video_overview", "settings": {"from_slides_output_id": "sv2-s"}})
    assert service.enqueued[-1]["settings"] == {"from_slides_output_id": "sv2-s"}


def test_client_sent_server_only_model_keys_are_dropped(monkeypatch):
    # 옛 화면·저장 설정 재전송이 실패하지 않도록 거절하지 않고 버린 뒤 서버 값으로 채운다.
    client, service = make_client(monkeypatch, FakeImages(True, True), _editable_store(("conn-g", "models/img")))
    server = {"image_connection_id": "conn-g", "image_model_id": "models/img"}
    for sent in ({"image_connection_id": "x"}, {"image_model_id": None}, {"image_connection_id": "conn-o", "image_model_id": "models/o"}):
        response = client.post(BASE + "/outputs", json={"type_id": "slides", "settings": sent})
        assert response.status_code == 202 and service.enqueued[-1]["settings"] == {"expression": "editable", **server}
        response = client.post(BASE + "/outputs/sv2-abc/regenerate", json={"settings": sent})
        assert response.status_code == 202 and service.regenerated[-1] == {"expression": "editable", **server}
    # 삽화 설정이 없는 유형·기본형 사용자도 버린다
    response = client.post(BASE + "/outputs", json={"type_id": "report", "settings": {"image_connection_id": None, "image_model_id": None}})
    assert response.status_code == 202 and service.enqueued[-1]["settings"] == {}
    client, service = make_client(monkeypatch, FakeImages(True, True), ReferenceStudioImageSettingsStore())
    client.post(BASE + "/outputs/sv2-abc/regenerate", json={"settings": {"image_connection_id": "conn-o", "image_model_id": "models/o"}})
    assert service.regenerated[-1] == {"expression": "basic"}


def test_provenance_resend_of_stored_editable_settings_uses_server_model(monkeypatch):
    # 출처 창 「이 설정으로 다시 생성」은 저장된 설정(모델 키 포함)을 그대로 보낸다.
    client, service = make_client(monkeypatch, FakeImages(True, True), _editable_store(("conn-g", "models/img")))
    stored_variants = (
        {"expression": "editable", "art_style": "watercolor", "illustrate": "all", "image_connection_id": None, "image_model_id": None},
        {"expression": "editable", "art_style": "watercolor", "illustrate": "all", "image_connection_id": "conn-o", "image_model_id": "models/o"},
    )
    for stored in stored_variants:
        response = client.post(BASE + "/outputs/sv2-abc/regenerate", json={"settings": stored})
        assert response.status_code == 202
        assert service.regenerated[-1] == {"expression": "editable", "art_style": "watercolor", "illustrate": "all",
                                           "image_connection_id": "conn-g", "image_model_id": "models/img"}


def test_repo_regenerate_with_server_filled_model_stores_it():
    from datetime import datetime, timezone

    from test_data_aggregation_type import _repo
    from test_studio_v2_generation import CTX
    now = datetime(2026, 12, 11, tzinfo=timezone.utc)
    stored = {"expression": "editable", "image_connection_id": "conn-o", "image_model_id": "models/o"}
    row = ("sv2-" + "c" * 32, "slides", None, "슬라이드", "completed", None, dict(stored), ["ver-1"], 1, CTX.actor_id, now, now)
    repo, store = _repo([row, None])
    seen, execute = [], store.connection.execute
    store.connection.execute = lambda sql, params=None: seen.append((sql, params)) or execute(sql, params)
    override = {"expression": "editable", "image_connection_id": "conn-g", "image_model_id": "models/img"}
    assert repo.regenerate(CTX, "sv2-" + "c" * 32, override, "slides-regen-key-0002")["status"] == "queued"
    update = next(params for sql, params in seen if sql.startswith("UPDATE studio_v2_outputs"))
    assert update[0].obj == override


def test_settings_validator_accepts_model_pair_only():
    from daon2_user_api.studio_v2_types import validate_settings
    ok = {"expression": "editable", "image_connection_id": "conn-g", "image_model_id": "models/img"}
    assert validate_settings("slides", None, ok)[1] == ok
    none = {"expression": "editable", "image_connection_id": None, "image_model_id": None}
    assert validate_settings("slides", None, none)[1] == none
    for bad in ({"image_connection_id": "conn-g"}, {"image_connection_id": "conn-g", "image_model_id": None},
                {"image_connection_id": "", "image_model_id": "m"}):
        with pytest.raises(ValueError):
            validate_settings("slides", None, {"expression": "editable", **bad})
    with pytest.raises(ValueError):
        validate_settings("report", None, ok)  # 삽화 설정이 없는 유형


def test_regenerate_to_basic_drops_stored_model_keys():
    from datetime import datetime, timezone

    from test_data_aggregation_type import _repo
    from test_studio_v2_generation import CTX
    now = datetime(2026, 12, 11, tzinfo=timezone.utc)
    stored = {"expression": "editable", "image_connection_id": "conn-g", "image_model_id": "models/img"}
    row = ("sv2-" + "b" * 32, "slides", None, "슬라이드", "completed", None, dict(stored), ["ver-1"], 1, CTX.actor_id, now, now)
    repo, store = _repo([row, None])
    seen, execute = [], store.connection.execute
    store.connection.execute = lambda sql, params=None: seen.append((sql, params)) or execute(sql, params)
    assert repo.regenerate(CTX, "sv2-" + "b" * 32, {"expression": "basic"}, "slides-regen-key-0001")["status"] == "queued"
    update = next(params for sql, params in seen if sql.startswith("UPDATE studio_v2_outputs"))
    assert update[0].obj == {"expression": "basic"}  # 기본형으로 다시 만들면 저장된 모델 키를 지운다
