import base64
import io
import json
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer
from contextlib import contextmanager
from types import SimpleNamespace

import pytest
from PIL import Image

from daon2_user_api.studio_egress import EgressDecision
from daon2_user_api.studio_image_generation import ImageUnavailable, StudioImageService, UrlLibImageTransport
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


def test_gemini_large_response_under_20mib_ok():
    big = Image.effect_noise((1200, 900), 100)  # 잡음 이미지는 압축이 안 돼 PNG가 커진다
    out = io.BytesIO()
    big.save(out, format="PNG")
    padding = "x" * (3 * 1024 * 1024)
    ok = json.dumps({"candidates": [{"content": {"parts": [
        {"inlineData": {"mimeType": "image/png", "data": base64.b64encode(out.getvalue()).decode()}}]}}],
        "pad": padding}).encode()
    assert 3 * 1024 * 1024 < len(ok) < 20 * 1024 * 1024
    assert _service(Transport(ok)).client(CONTEXT).draw("p")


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


def test_gemini_inspect_labels_jpeg_bytes_as_jpeg():
    """검사용으로 줄인 그림은 JPEG일 수 있다. 실제 형식과 다른 mimeType을 보내면 공급자가 거절해 검사가 조용히 꺼진다."""
    body = json.dumps({"candidates": [{"content": {"parts": [{"text": '{"has_text": false}'}]}}]}).encode()
    transport = Transport(body)
    jpeg = bytes([0xFF, 0xD8, 0xFF, 0xE0]) + b"0" * 32
    _service(transport).client(CONTEXT).inspect(jpeg, "q")
    assert transport.calls[0][2]["contents"][0]["parts"][0]["inlineData"]["mimeType"] == "image/jpeg"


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


class SizeGate:
    def __init__(self, limit, masked=False):
        self.limit, self.masked, self.sizes = limit, masked, []

    def authorize(self, context, model, size_bytes):
        self.sizes.append(size_bytes)
        if size_bytes > self.limit:
            return EgressDecision(False, "EGRESS_MAX_BYTES_EXCEEDED")
        return EgressDecision(True, "policy_allowed", masked=self.masked)


def test_masked_decision_masks_draw_prompt_and_skips_inspect():
    transport = Transport(_response(_png()))
    client = _service(transport, gate=SizeGate(10**9, masked=True)).client(CONTEXT)
    client.draw("연락처 010-1234-5678 로고")
    sent = transport.calls[0][2]["contents"][0]["parts"][0]["text"]
    assert "010-1234-5678" not in sent and "[전화번호]" in sent
    assert client.inspect(_png(), "q") is None
    assert len(transport.calls) == 1  # inspect는 외부 호출을 하지 않았다


def test_max_bytes_enforced_at_call_time_with_real_request_size():
    transport = Transport(_response(_png()))
    client = _service(transport, gate=SizeGate(2000)).client(CONTEXT)
    client.draw("small")  # 작은 요청은 허용
    big = io.BytesIO()
    Image.effect_noise((200, 200), 100).save(big, format="PNG")
    with pytest.raises(ImageUnavailable) as raised:
        client.inspect(big.getvalue(), "q")
    assert raised.value.code == "EGRESS_MAX_BYTES_EXCEEDED"
    assert len(transport.calls) == 1


class _Handler(BaseHTTPRequestHandler):
    mode = "ok"

    def do_POST(self):
        self.rfile.read(int(self.headers.get("Content-Length", 0)))
        if self.mode == "redirect":
            self.send_response(302)
            self.send_header("Location", "http://127.0.0.1:1/x")
            self.end_headers()
        elif self.mode == "error":
            self.send_response(500)
            self.end_headers()
            self.wfile.write(b"boom")
        elif self.mode == "big":
            size = 21 * 1024 * 1024
            self.send_response(200)
            self.send_header("Content-Length", str(size))
            self.end_headers()
            try:
                self.wfile.write(b" " * size)
            except OSError:
                pass
        elif self.mode == "short":
            self.send_response(200)
            self.send_header("Content-Length", "100")
            self.end_headers()
            self.wfile.write(b"abc")
        else:
            self.send_response(200)
            self.end_headers()
            self.wfile.write(b"{}")

    def log_message(self, *args):
        pass


def _post(mode):
    _Handler.mode = mode
    server = HTTPServer(("127.0.0.1", 0), _Handler)
    thread = threading.Thread(target=lambda: server.serve_forever(poll_interval=0.05), daemon=True)
    thread.start()
    try:
        return UrlLibImageTransport().post(f"http://127.0.0.1:{server.server_port}/p", {"x-goog-api-key": KEY}, b"{}", 10)
    finally:
        server.shutdown()
        server.server_close()


def test_real_transport_ok():
    assert _post("ok") == b"{}"


@pytest.mark.parametrize("mode,code", [("redirect", "IMAGE_PROVIDER_ERROR"), ("error", "IMAGE_PROVIDER_ERROR"),
                                       ("big", "IMAGE_RESPONSE_TOO_LARGE"), ("short", "IMAGE_PROVIDER_UNREACHABLE")])
def test_real_transport_failures(mode, code):
    with pytest.raises(ImageUnavailable) as raised:
        _post(mode)
    assert raised.value.code == code
    assert KEY not in str(raised.value) and raised.value.__cause__ is None


class RecordingResolver:
    """resolve에 넘어온 후보(connection_id·model_id)를 기록한다. missing이면 그 후보를 해석하지 못한다."""

    def __init__(self, model=Model(), missing=False):
        self.model, self.missing, self.calls = model, missing, []

    @contextmanager
    def resolve(self, context, capability, **kwargs):
        assert capability == "image_generation"
        self.calls.append(kwargs)
        if kwargs.get("connection_id") is not None and self.missing:
            raise WorkspaceModelUnavailable("PROVIDER_CONNECTION_UNAVAILABLE")
        yield self.model


def test_client_uses_chosen_model():
    resolver = RecordingResolver()
    service = StudioImageService(resolver, Gate(), transport=Transport(b""))
    assert service.available(CONTEXT, connection_id="conn-g", model_id="models/img") == (True, True)
    service.client(CONTEXT, connection_id="conn-g", model_id="models/img")
    assert resolver.calls == [{"connection_id": "conn-g", "model_id": "models/img"}] * 2
    # 고르지 않았으면 지금처럼 Workspace 기본 모델(후보 없이 해석)
    service.available(CONTEXT)
    service.client(CONTEXT)
    assert resolver.calls[2:] == [{}, {}]


def test_chosen_model_unresolvable_is_image_model_unavailable_without_fallback():
    resolver = RecordingResolver(missing=True)
    service = StudioImageService(resolver, Gate(), transport=Transport(b""))
    assert service.available(CONTEXT, connection_id="conn-x", model_id="models/gone") == (False, False)
    with pytest.raises(ImageUnavailable) as raised:
        service.client(CONTEXT, connection_id="conn-x", model_id="models/gone")
    assert raised.value.code == "IMAGE_MODEL_UNAVAILABLE"
    assert all(call.get("connection_id") == "conn-x" for call in resolver.calls)  # 기본 모델로 대신하지 않는다


def test_chosen_model_retryable_fault_keeps_original_code():
    class Flaky(RecordingResolver):
        @contextmanager
        def resolve(self, context, capability, **kwargs):
            self.calls.append(kwargs)
            raise WorkspaceModelUnavailable("WORKSPACE_MODEL_RESOLUTION_UNAVAILABLE", retryable=True)
            yield  # pragma: no cover

    service = StudioImageService(Flaky(), Gate(), transport=Transport(b""))
    with pytest.raises(ImageUnavailable) as raised:
        service.client(CONTEXT, connection_id="conn-g", model_id="models/img")
    assert raised.value.code == "WORKSPACE_MODEL_RESOLUTION_UNAVAILABLE"  # 일시 장애는 「그림 모델 없음」으로 바꾸지 않는다
