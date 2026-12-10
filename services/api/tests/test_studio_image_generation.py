import base64
import io
import json
from contextlib import contextmanager
from types import SimpleNamespace

import pytest
from PIL import Image

from daon2_user_api.studio_egress import EgressDecision
from daon2_user_api.studio_image_generation import ImageUnavailable, StudioImageService
from daon2_user_api.studio_workspace import StudioContext
from daon2_user_api.workspace_model_defaults import WorkspaceModelUnavailable

CONTEXT = StudioContext("t1", "w1", "u1", "trace1", "p1")
KEY = "AIza-secret-key"


def _png(size=(8, 6)) -> bytes:
    out = io.BytesIO()
    Image.new("RGB", size, (10, 120, 200)).save(out, format="PNG")
    return out.getvalue()


class Model:
    provider_kind = "external_api"
    base_url = "https://generativelanguage.googleapis.com/v1beta/openai"
    model_id = "models/gemini-3-pro-image"

    def credential_text(self, *, required=True):
        return KEY


class Resolver:
    def __init__(self, model=None):
        self.model = model

    @contextmanager
    def resolve(self, context, capability, **kwargs):
        assert capability == "image_generation"
        if self.model is None:
            raise WorkspaceModelUnavailable("WORKSPACE_MODEL_DEFAULT_MISSING")
        yield self.model


class Gate:
    def __init__(self, decision=EgressDecision(True, "policy_allowed")):
        self.decision = decision

    def authorize(self, context, model, size_bytes):
        return self.decision


class Transport:
    def __init__(self, body: bytes):
        self.body = body
        self.calls = []

    def post(self, url, headers, body, timeout_s):
        self.calls.append((url, dict(headers), json.loads(body)))
        return self.body


def _response(png: bytes) -> bytes:
    part = {"inlineData": {"mimeType": "image/png", "data": base64.b64encode(png).decode()}}
    return json.dumps({"candidates": [{"content": {"parts": [part]}}]}).encode()


def _service(transport, model=Model(), gate=None):
    return StudioImageService(Resolver(model), gate or Gate(), transport=transport)


def test_gemini_draw_posts_generate_content_with_goog_key():
    png = _png()
    transport = Transport(_response(png))
    result = _service(transport).client(CONTEXT).draw("a mountain")
    url, headers, body = transport.calls[0]
    assert url == "https://generativelanguage.googleapis.com/v1beta/models/gemini-3-pro-image:generateContent"
    assert headers["x-goog-api-key"] == KEY
    assert not any(name.lower() == "authorization" for name in headers)
    assert body["generationConfig"]["responseModalities"] == ["IMAGE"]
    assert body["generationConfig"]["imageConfig"]["aspectRatio"] == "16:9"
    assert body["contents"][0]["parts"][0]["text"] == "a mountain"
    assert Image.open(io.BytesIO(result)).format == "PNG"
    assert Image.open(io.BytesIO(result)).size == (8, 6)


def test_gemini_large_response_under_20mib_ok_and_over_rejected():
    big = Image.effect_noise((1200, 900), 100)  # 잡음 이미지는 압축이 안 돼 PNG가 커진다
    out = io.BytesIO()
    big.save(out, format="PNG")
    padding = "x" * (3 * 1024 * 1024)
    ok = json.dumps({"candidates": [{"content": {"parts": [
        {"inlineData": {"mimeType": "image/png", "data": base64.b64encode(out.getvalue()).decode()}}]}}],
        "pad": padding}).encode()
    assert 3 * 1024 * 1024 < len(ok) < 20 * 1024 * 1024
    assert _service(Transport(ok)).client(CONTEXT).draw("p")
    too_big = b" " * (21 * 1024 * 1024)
    with pytest.raises(ImageUnavailable) as raised:
        _service(Transport(too_big)).client(CONTEXT).draw("p")
    assert raised.value.code == "IMAGE_RESPONSE_TOO_LARGE"


def test_gemini_no_image_part_raises():
    body = json.dumps({"candidates": [{"content": {"parts": [{"text": "sorry"}]}}]}).encode()
    with pytest.raises(ImageUnavailable) as raised:
        _service(Transport(body)).client(CONTEXT).draw("p")
    assert raised.value.code == "IMAGE_RESPONSE_INVALID"


def test_gemini_inspect_sends_image_and_parses_json():
    body = json.dumps({"candidates": [{"content": {"parts": [{"text": '{"has_text": true}'}]}}]}).encode()
    transport = Transport(body)
    result = _service(transport).client(CONTEXT).inspect(_png(), "글자가 있나?")
    assert result == {"has_text": True}
    parts = transport.calls[0][2]["contents"][0]["parts"]
    assert parts[0]["inlineData"]["mimeType"] == "image/png" and parts[1]["text"] == "글자가 있나?"
    assert transport.calls[0][2]["generationConfig"]["responseMimeType"] == "application/json"


def test_egress_denied_raises_image_unavailable_with_reason():
    gate = Gate(EgressDecision(False, "EGRESS_DESTINATION_DENIED"))
    with pytest.raises(ImageUnavailable) as raised:
        _service(Transport(b""), gate=gate).client(CONTEXT)
    assert raised.value.code == "EGRESS_DESTINATION_DENIED"


def test_unsupported_provider_raises():
    model = SimpleNamespace(provider_kind="external_api", base_url="https://api.example.com/v1", model_id="m",
                            credential_text=lambda required=True: "k")
    with pytest.raises(ImageUnavailable) as raised:
        _service(Transport(b""), model=model).client(CONTEXT)
    assert raised.value.code == "IMAGE_PROVIDER_UNSUPPORTED"


def test_no_image_default_means_unavailable():
    service = _service(Transport(b""), model=None)
    assert service.available(CONTEXT) == (False, False)
    with pytest.raises(ImageUnavailable) as raised:
        service.client(CONTEXT)
    assert raised.value.code == "WORKSPACE_MODEL_DEFAULT_MISSING"


def test_available_true_for_gemini_default():
    assert _service(Transport(b"")).available(CONTEXT) == (True, True)


def test_fake_client_deterministic_png(monkeypatch):
    monkeypatch.delenv("DAON_STUDIO_FAKE_IMAGE", raising=False)
    client = StudioImageService(Resolver(None), Gate(), fake=True).client(CONTEXT)
    first, second, other = client.draw("hello"), client.draw("hello"), client.draw("world")
    assert first == second and first != other
    assert Image.open(io.BytesIO(first)).size == (1376, 768)
    assert client.inspect(first, "q") == {"has_text": False, "has_numbers_or_logos": False}


def test_fake_env_makes_available_without_connection(monkeypatch):
    monkeypatch.setenv("DAON_STUDIO_FAKE_IMAGE", "1")
    service = StudioImageService(Resolver(None), Gate())
    assert service.available(CONTEXT) == (True, True)
    assert service.client(CONTEXT).draw("x")
