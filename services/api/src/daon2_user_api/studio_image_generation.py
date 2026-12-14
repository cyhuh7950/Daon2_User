"""Studio 삽화용 이미지 어댑터(Gemini generateContent + 시험용 가짜). 디자인 3단계.

- Gemini는 이 배포에서 openai_compatible 사용자 지정 연결(base_url 호스트 generativelanguage.googleapis.com)로 등록된다.
  그 호스트이면 이미지 생성은 네이티브 generateContent 엔드포인트로 직접 부른다. 다른 공급자는 지원하지 않는다.
- API Key는 연결을 해석하는 동안에만 읽어 클라이언트 안에 문자열로 둔다. 로그·예외 메시지에는 넣지 않는다.
- 외부 전송은 StudioEgressGate로 판정한다(내부 종류는 항상 허용).
"""

from __future__ import annotations

import base64
import hashlib
import http.client
import io
import json
import os
import urllib.error
import urllib.request
from types import SimpleNamespace
from typing import Any, Mapping, Protocol
from urllib.parse import urlsplit

from .studio_egress import INTERNAL_KINDS, mask_text
from .studio_workspace import StudioContext
from .workspace_model_defaults import WorkspaceModelContext, WorkspaceModelUnavailable

CAPABILITY = "image_generation"
GEMINI_HOST = "generativelanguage.googleapis.com"
MAX_IMAGE_RESPONSE_BYTES = 20 * 1024 * 1024
FAKE_SIZE = (1376, 768)  # Gemini 1K 16:9 크기
_FAKE_ENV = "DAON_STUDIO_FAKE_IMAGE"


def drawable_endpoint(base_url: str | None) -> bool:
    """이 주소의 모델로 그릴 수 있는가. 그리기와 설정 화면 후보 목록이 함께 쓴다."""
    return (urlsplit(base_url or "").hostname or "").lower() == GEMINI_HOST


class ImageUnavailable(Exception):
    """연결 없음·외부 전송 거부·공급자 오류·응답 이상. code만 담는다(비밀값 금지)."""

    def __init__(self, code: str) -> None:
        self.code = code
        super().__init__(code)


class ImageClient(Protocol):
    def draw(self, prompt: str, *, aspect: str = "16:9", timeout_s: int = 120) -> bytes: ...

    def inspect(self, png: bytes, question: str, *, timeout_s: int = 60) -> Mapping[str, Any] | None: ...


class UrlLibImageTransport:
    """작은 HTTP 전송: 리다이렉트를 따르지 않고 응답을 MAX_IMAGE_RESPONSE_BYTES로 제한한다."""

    class _NoRedirect(urllib.request.HTTPRedirectHandler):
        def redirect_request(self, *args, **kwargs):  # type: ignore[no-untyped-def]
            return None

    def post(self, url: str, headers: Mapping[str, str], body: bytes, timeout_s: float) -> bytes:
        request = urllib.request.Request(url, data=body, headers=dict(headers), method="POST")
        opener = urllib.request.build_opener(self._NoRedirect)
        try:
            with opener.open(request, timeout=timeout_s) as response:
                data = response.read(MAX_IMAGE_RESPONSE_BYTES + 1)
                declared = response.headers.get("Content-Length")
                if (declared is not None and declared.isdigit() and len(data) < int(declared)
                        and len(data) <= MAX_IMAGE_RESPONSE_BYTES):
                    raise ImageUnavailable("IMAGE_PROVIDER_UNREACHABLE")  # 응답이 중간에 끊김
        except urllib.error.HTTPError as error:
            error.close()  # 응답 소켓을 닫는다
            raise ImageUnavailable("IMAGE_PROVIDER_ERROR") from None
        except (urllib.error.URLError, TimeoutError, OSError, http.client.HTTPException):
            raise ImageUnavailable("IMAGE_PROVIDER_UNREACHABLE") from None
        if len(data) > MAX_IMAGE_RESPONSE_BYTES:
            raise ImageUnavailable("IMAGE_RESPONSE_TOO_LARGE")
        return data


def _to_png(raw: bytes) -> bytes:
    from PIL import Image
    try:
        with Image.open(io.BytesIO(raw)) as image:
            image.load()
            out = io.BytesIO()
            image.convert("RGB").save(out, format="PNG")
            return out.getvalue()
    except Exception:
        raise ImageUnavailable("IMAGE_RESPONSE_INVALID") from None


class GeminiImageClient:
    def __init__(self, model_id: str, api_key: str, transport, authorize=None, info=None) -> None:  # type: ignore[no-untyped-def]
        self._model = model_id.removeprefix("models/")
        # 결과물 기록(generated_with)에 남길 공급자·모델·연결 이름. 비밀값은 넣지 않는다.
        self.info = dict(info or {"provider": "", "model": model_id, "connection": ""})
        self._key = api_key
        self._transport = transport
        # authorize(size_bytes) -> masked. 호출 직전 실제 요청 크기로 외부 전송을 판정한다(거부면 ImageUnavailable).
        self._authorize = authorize or (lambda size: False)

    def _call(self, payload: Mapping[str, Any], timeout_s: float) -> Mapping[str, Any]:
        url = f"https://{GEMINI_HOST}/v1beta/models/{self._model}:generateContent"
        headers = {"x-goog-api-key": self._key, "Content-Type": "application/json"}
        data = self._transport.post(url, headers, json.dumps(payload).encode("utf-8"), timeout_s)  # 응답 상한은 전송이 강제한다
        try:
            value = json.loads(data)
        except ValueError:
            raise ImageUnavailable("IMAGE_RESPONSE_INVALID") from None
        if not isinstance(value, dict):
            raise ImageUnavailable("IMAGE_RESPONSE_INVALID")
        return value

    @staticmethod
    def _parts(response: Mapping[str, Any]) -> list[Mapping[str, Any]]:
        try:
            parts = response["candidates"][0]["content"]["parts"]
        except (KeyError, IndexError, TypeError):
            raise ImageUnavailable("IMAGE_RESPONSE_INVALID") from None
        if not isinstance(parts, list):
            raise ImageUnavailable("IMAGE_RESPONSE_INVALID")
        return [part for part in parts if isinstance(part, dict)]

    def draw(self, prompt: str, *, aspect: str = "16:9", timeout_s: int = 120) -> bytes:
        def body(text: str) -> dict[str, Any]:
            return {"contents": [{"parts": [{"text": text}]}],
                    "generationConfig": {"responseModalities": ["IMAGE"], "imageConfig": {"aspectRatio": aspect}}}

        if self._authorize(len(json.dumps(body(prompt)).encode("utf-8"))):
            prompt = mask_text(prompt)  # 정책이 마스킹을 요구하면 개인 식별 패턴을 가린 문구만 보낸다
        response = self._call(body(prompt), timeout_s)
        for part in self._parts(response):
            inline = part.get("inlineData") or part.get("inline_data")
            if isinstance(inline, dict) and isinstance(inline.get("data"), str):
                try:
                    raw = base64.b64decode(inline["data"], validate=False)
                except ValueError:
                    raise ImageUnavailable("IMAGE_RESPONSE_INVALID") from None
                return _to_png(raw)
        raise ImageUnavailable("IMAGE_RESPONSE_INVALID")

    def inspect(self, png: bytes, question: str, *, timeout_s: int = 60) -> Mapping[str, Any] | None:
        payload = {
            "contents": [{"parts": [
                {"inlineData": {"mimeType": "image/jpeg" if png[:3] == bytes([0xFF, 0xD8, 0xFF]) else "image/png",  # 검사용 축소본은 JPEG일 수 있다
                                "data": base64.b64encode(png).decode("ascii")}},
                {"text": question}]}],
            "generationConfig": {"responseMimeType": "application/json"},
        }
        if self._authorize(len(json.dumps(payload).encode("utf-8"))):
            return None  # 이미지는 마스킹할 수 없으므로 마스킹 정책에서는 검사하지 않는다(호출자는 건너뜀으로 처리)
        response = self._call(payload, timeout_s)
        text = "".join(part["text"] for part in self._parts(response) if isinstance(part.get("text"), str))
        try:
            value = json.loads(text)
        except ValueError:
            raise ImageUnavailable("IMAGE_RESPONSE_INVALID") from None
        if not isinstance(value, dict):
            raise ImageUnavailable("IMAGE_RESPONSE_INVALID")
        return value


class FakeImageClient:
    """시험용: 문구 해시 색 그라데이션과 도형. 글자는 넣지 않고 결과는 결정적이다."""

    info = {"provider": "FAKE", "model": "fake-image", "connection": ""}

    def draw(self, prompt: str, *, aspect: str = "16:9", timeout_s: int = 120) -> bytes:
        from PIL import Image, ImageDraw
        digest = hashlib.sha256(prompt.encode("utf-8")).digest()
        top, bottom = tuple(digest[0:3]), tuple(digest[3:6])
        width, height = FAKE_SIZE
        image = Image.new("RGB", FAKE_SIZE)
        draw = ImageDraw.Draw(image)
        for y in range(height):
            t = y / (height - 1)
            draw.line([(0, y), (width, y)], fill=tuple(int(top[i] + (bottom[i] - top[i]) * t) for i in range(3)))
        shape = tuple(255 - c for c in digest[6:9])
        cx, cy, r = width * (0.3 + digest[9] / 600), height * (0.3 + digest[10] / 600), 90 + digest[11] % 120
        draw.ellipse([cx - r, cy - r, cx + r, cy + r], fill=shape)
        draw.rectangle([width * 0.55, height * 0.5, width * 0.55 + 160 + digest[12], height * 0.5 + 120 + digest[13] % 80],
                       outline=shape, width=8)
        out = io.BytesIO()
        image.save(out, format="PNG")
        return out.getvalue()

    def inspect(self, png: bytes, question: str, *, timeout_s: int = 60) -> Mapping[str, Any] | None:
        return {"has_text": False, "has_numbers_or_logos": False}


def _fake_env() -> bool:
    return os.environ.get(_FAKE_ENV, "").strip() == "1"


class StudioImageService:
    def __init__(self, resolver, gate, *, transport=None, fake: bool = False) -> None:  # type: ignore[no-untyped-def]
        self._resolver = resolver
        self._gate = gate
        self._transport = transport or UrlLibImageTransport()
        self._fake = fake

    def _is_fake(self) -> bool:
        return self._fake or _fake_env()

    @staticmethod
    def _model_context(context: StudioContext) -> WorkspaceModelContext:
        return WorkspaceModelContext(context.tenant_id, context.workspace_id, context.actor_id, "system")

    @staticmethod
    def _is_gemini(model) -> bool:  # type: ignore[no-untyped-def]
        return drawable_endpoint(model.base_url)

    def _resolve(self, context: StudioContext, connection_id: str | None, model_id: str | None):  # type: ignore[no-untyped-def]
        """사용자가 고른 그림 모델(둘 다 있을 때)은 그 후보로, 아니면 Workspace 「이미지 생성 기본 모델」로 해석한다."""
        if connection_id is not None and model_id is not None:
            return self._resolver.resolve(self._model_context(context), CAPABILITY, connection_id=connection_id, model_id=model_id)
        return self._resolver.resolve(self._model_context(context), CAPABILITY)

    def available(self, context: StudioContext, *, connection_id: str | None = None,
                  model_id: str | None = None) -> tuple[bool, bool]:
        """(그리기 가능, 검사 가능). 해석할 이미지 모델이 없거나 지원하지 않는 공급자면 (False, False).
        고른 모델을 해석하지 못해도 기본 모델로 대신하지 않는다."""
        if self._is_fake():
            return True, True
        try:
            with self._resolve(context, connection_id, model_id) as model:
                supported = self._is_gemini(model)
        except WorkspaceModelUnavailable:
            return False, False
        return supported, supported

    def client(self, context: StudioContext, *, connection_id: str | None = None, model_id: str | None = None) -> ImageClient:
        """고른 모델을 해석하지 못하면(연결 해제·이미지 생성 기능 없음·허용 안 됨) ImageUnavailable("IMAGE_MODEL_UNAVAILABLE").
        다른 모델로 몰래 바꾸면 비용과 결과가 사용자 모르게 달라지므로 기본 모델로 대신하지 않는다."""
        if self._is_fake():
            return FakeImageClient()
        chosen = connection_id is not None and model_id is not None
        try:
            with self._resolve(context, connection_id, model_id) as model:
                if not self._is_gemini(model):
                    raise ImageUnavailable("IMAGE_PROVIDER_UNSUPPORTED")
                # 해제될 자격증명 객체를 붙들지 않도록 게이트 판정에 필요한 값만 복사한다.
                snapshot = SimpleNamespace(
                    provider_kind=getattr(model, "provider_kind", "external_api"), base_url=model.base_url,
                    model_id=model.model_id, provider_code=getattr(model, "provider_code", ""),
                    connection_id=getattr(model, "connection_id", ""))
                info = {"provider": str(snapshot.provider_code or ""), "model": str(model.model_id),
                        "connection": str(getattr(model, "connection_name", None) or "")}
                authorize = self._authorizer(context, snapshot)
                authorize(0)  # 크기 검사가 아니라 대상·정책 사전 판정(목적지 거부 등)이다. 크기는 호출 때 실제 요청 크기로 판정한다.
                key = model.credential_text(required=True)
                return GeminiImageClient(model.model_id, key or "", self._transport, authorize, info)
        except WorkspaceModelUnavailable as error:
            # 일시 장애(retryable, 예: DB 연결)는 원래 코드 그대로 둔다. 「그림 모델 없음」은 고른 모델을 정말 쓸 수 없을 때만.
            raise ImageUnavailable("IMAGE_MODEL_UNAVAILABLE" if chosen and not error.retryable else error.code) from None

    def _authorizer(self, context: StudioContext, model):  # type: ignore[no-untyped-def]
        def authorize(size_bytes: int) -> bool:
            if model.provider_kind in INTERNAL_KINDS:
                return False
            decision = self._gate.authorize(context, model, size_bytes) if self._gate is not None else None
            if decision is None or not decision.allowed:
                raise ImageUnavailable(decision.reason if decision is not None else "EGRESS_POLICY_UNAVAILABLE")
            return bool(decision.masked)
        return authorize
