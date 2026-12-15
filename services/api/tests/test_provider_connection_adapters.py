from __future__ import annotations

from dataclasses import dataclass
from typing import Mapping

import pytest
from unittest.mock import patch

from daon2_user_api.provider_connection_adapters import (
    AdapterError,
    AdapterRegistry,
    TransportResponse,
)
from daon2_user_api.provider_credentials import ProviderConnection
from daon2_user_api.provider_settings import ProviderSettingsError, validate_provider_base_url


TEST_CREDENTIAL = "fixture-credential-never-real"


def test_native_asr_registration_is_pinned_metadata_only():
    transport = FakeTransport()
    base = "http://asr-base:8080"
    metadata = {"model_id": "faster-whisper-base",
        "model_digest": "d01c3014881c9c6f3133c182f3d2887eb6ca1c789a7538c5c007196857a0a6a9",
        "revision": "ebe41f70d5b6dfa9166e2c581c45c9c0cfc57b66",
        "capability": "speech_to_text", "runtime": "cpu-int8-local"}
    transport.responses[base + "/v1/metadata"] = TransportResponse(200, metadata)
    transport.responses[base + "/health/ready"] = TransportResponse(200, {"status": "ready"})
    adapter = AdapterRegistry(transport=transport).adapter("CUSTOM", "asr_base_native")
    profile = connection("CUSTOM", base_url=base)
    models = adapter.discover_models(profile, None)
    assert models[0].reported_capabilities == ("speech_to_text",)
    assert adapter.verify(profile, None).status == "ready"
    assert all(r.method == "GET" and r.body is None and not r.headers for r in transport.requests)
    assert all(r.timeout_seconds <= 5 and not r.follow_redirects for r in transport.requests)
    transport.requests.clear()
    for bad in (base + "/v1", "https://other.example"):
        with pytest.raises(AdapterError):
            adapter.discover_models(connection("CUSTOM", base_url=bad), None)
    with pytest.raises(AdapterError):
        adapter.discover_models(profile, TEST_CREDENTIAL)
    assert transport.requests == []


def test_ollama_metadata_is_bounded_and_remote_tags_never_show():
    transport = FakeTransport()
    base = "http://192.168.220.180:11434"
    rows = [{"name": "remote", "digest": "a" * 64, "remote_host": "https://cloud.example"}]
    rows += [{"name": f"opaque-{i}", "digest": "a" * 64} for i in range(20)]
    transport.responses[base + "/api/tags"] = TransportResponse(200, {"models": rows})
    transport.responses[base + "/api/show"] = TransportResponse(200, {"capabilities": ["vision"], "model_info": {"architecture": "x"}})
    with patch("time.monotonic", return_value=0):
        models = AdapterRegistry(transport=transport).adapter("OLLAMA").discover_models(connection("OLLAMA"), None)
    shows = [r for r in transport.requests if r.method == "POST"]
    assert len(shows) == 8
    assert all(r.body["model"] != "remote" for r in shows)
    assert len(models) == 21
    assert sum("image_understanding" in m.reported_capabilities for m in models) == 8


def test_ollama_metadata_total_budget_caps_individual_timeout():
    transport = FakeTransport()
    base = "http://192.168.220.180:11434"
    transport.responses[base + "/api/tags"] = TransportResponse(200, {"models": [{"name": f"m{i}", "digest": "a" * 64} for i in range(5)]})
    transport.responses[base + "/api/show"] = TransportResponse(200, {"capabilities": ["vision"], "model_info": {"architecture": "x"}})
    with patch("time.monotonic", side_effect=[0, 0, 4, 5, 6, 7]):
        AdapterRegistry(transport=transport).adapter("OLLAMA").discover_models(connection("OLLAMA"), None)
    shows = [r for r in transport.requests if r.method == "POST"]
    assert [r.timeout_seconds for r in shows] == [5, 1]


def test_ollama_discovery_budget_includes_tags_before_metadata():
    transport = FakeTransport()
    base = "http://192.168.220.180:11434"
    transport.responses[base + "/api/tags"] = TransportResponse(200, {"models": [{"name": "m", "digest": "a" * 64}]})
    transport.responses[base + "/api/show"] = TransportResponse(200, {"capabilities": ["vision"], "model_info": {"architecture": "x"}})
    with patch("time.monotonic", side_effect=[0, 4.5]):
        AdapterRegistry(transport=transport).adapter("OLLAMA").discover_models(connection("OLLAMA"), None)
    shows = [r for r in transport.requests if r.method == "POST"]
    assert [r.timeout_seconds for r in shows] == [0.5]


def test_ollama_image_family_candidate_is_shown_before_eight_recent_text_models():
    transport = FakeTransport()
    base = "http://192.168.220.180:11434"
    rows = [{"name": f"probe-{i}", "digest": "a" * 64, "details": {"family": "bert", "families": ["bert"]}} for i in range(10)]
    rows.append({"name": "qwen3-vl:latest", "digest": "b" * 64, "details": {"family": "qwen3vl", "families": ["qwen3vl"]}})
    transport.responses[base + "/api/tags"] = TransportResponse(200, {"models": rows})
    transport.responses[base + "/api/show"] = TransportResponse(200, {"capabilities": ["vision"], "model_info": {
        "general.architecture": "qwen3vl", "tokenizer.ggml.add_eos_token": True,
        "tokenizer.ggml.add_bos_token": False, "tokenizer.ggml.add_padding_token": False,
        "tokenizer.ggml.add_unknown_token": True}})
    with patch("time.monotonic", return_value=0):
        models = AdapterRegistry(transport=transport).adapter("OLLAMA").discover_models(connection("OLLAMA"), None)
    shows = [r for r in transport.requests if r.method == "POST"]
    assert len(shows) == 8
    assert shows[0].body["model"] == "qwen3-vl:latest"
    assert len(models) == 11
    assert next(m for m in models if m.model_id == "qwen3-vl:latest").reported_capabilities == ("image_understanding", "text_generation")
    assert next(m for m in models if m.model_id == "probe-9").reported_capabilities == ("text_generation",)


@pytest.mark.parametrize("metadata", [{"capabilities": ["completion"], "model_info": {"architecture": "x"}},
    {"capabilities": ["vision"], "model_info": {"architecture": "x"}, "remote_model": "remote"}])
def test_ollama_candidate_family_alone_never_grants_image_capability(metadata):
    transport = FakeTransport()
    base = "http://192.168.220.180:11434"
    transport.responses[base + "/api/tags"] = TransportResponse(200, {"models": [{"name": "opaque", "digest": "a" * 64, "details": {"family": "qwen3vl"}}]})
    transport.responses[base + "/api/show"] = TransportResponse(200, metadata)
    models = AdapterRegistry(transport=transport).adapter("OLLAMA").discover_models(connection("OLLAMA"), None)
    assert models[0].reported_capabilities == ("text_generation",)


def connection(
    provider_code: str,
    *,
    connection_id: str | None = None,
    base_url: str | None = None,
) -> ProviderConnection:
    defaults = {
        "GROQ": "https://api.groq.com/openai/v1",
        "MISTRAL": "https://api.mistral.ai/v1",
        "UPSTAGE": "https://api.upstage.ai/v1",
        "OLLAMA": "http://192.168.220.180:11434",
        "OPENROUTER": "https://openrouter.ai/api/v1",
        "OMNIROUTE": "https://omniroute.example/v1",
        "EOUL_GATEWAY": "http://eoul-gateway:8080",
        "MEDIA_BRIDGE": "http://media-bridge.internal:8080/v1",
        "SENTENCE_TRANSFORMERS": "http://sentence-transformers:8080",
    }
    return ProviderConnection(
        connection_id=connection_id or provider_code.lower(),
        provider_code=provider_code,
        display_name=connection_id or provider_code,
        base_url=base_url or defaults[provider_code],
        credential=None,
        enabled=True,
        version=1,
    )


@dataclass(frozen=True)
class RequestRecord:
    method: str
    url: str
    headers: Mapping[str, str]
    body: Mapping[str, object] | None
    timeout_seconds: float
    follow_redirects: bool


class FakeTransport:
    def __init__(self) -> None:
        self.requests: list[RequestRecord] = []
        self.responses: dict[str, TransportResponse | Exception] = {
            "http://192.168.220.180:11434/api/tags": TransportResponse(
                200,
                {"models": [{"name": "qwen3"}]},
            ),
            "https://ollama-api.sinsan.kr/api/tags": TransportResponse(
                200,
                {"models": [{"name": "qwen3"}]},
            ),
            "https://openrouter.ai/api/v1/models": TransportResponse(
                200,
                {
                    "data": [
                        {
                            "id": "openai/gpt-4.1",
                            "architecture": {
                                "input_modalities": ["text", "image"],
                                "output_modalities": ["text"],
                            },
                        }
                    ]
                },
            ),
            "https://api.groq.com/openai/v1/models": TransportResponse(200, {"data": [{"id": "llama-3.3-70b-versatile"}]}),
            "https://api.mistral.ai/v1/models": TransportResponse(200, {"data": [{"id": "mistral-large-latest"}]}),
            "https://api.upstage.ai/v1/models": TransportResponse(200, {"data": [{"id": "solar-pro3"}]}),
            "https://omniroute.example/v1/responses": TransportResponse(200, {"output_text": "ready"}),
            "http://eoul-gateway:8080/v1/chat/completions": TransportResponse(200, {}),
            "http://eoul-gateway:8080/v1/models": TransportResponse(200, {"object": "list", "has_more": False, "data": [
                {"id": "assistant-default", "object": "model", "type": "model", "owned_by": "eoul"},
                {"id": "auto", "object": "model", "type": "model", "owned_by": "eoul"},
            ]}),
            "http://media-bridge.internal:8080/v1/models": TransportResponse(
                200, {"data": [{"id": "media-bridge-vision"}]}
            ),
        }

    def request(
        self,
        method: str,
        url: str,
        headers: Mapping[str, str],
        body: Mapping[str, object] | None,
        timeout_seconds: float,
        *,
        follow_redirects: bool,
    ) -> TransportResponse:
        self.requests.append(
            RequestRecord(
                method,
                url,
                dict(headers),
                dict(body) if body is not None else None,
                timeout_seconds,
                follow_redirects,
            )
        )
        response = self.responses[url]
        if isinstance(response, Exception):
            raise response
        return response


@pytest.fixture
def fake_transport() -> FakeTransport:
    return FakeTransport()


def test_custom_openai_compatible_endpoint_uses_non_generating_probe() -> None:
    transport = FakeTransport()
    transport.responses["https://models.example.com/v1/models"] = TransportResponse(
        200, {"data": [{"id": "sample-model"}]},
    )
    profile = ProviderConnection(
        "custom-1", "CUSTOM", "My provider", "https://models.example.com/v1",
        None, True, 1,
    )

    result = AdapterRegistry(transport).adapter("CUSTOM").verify(profile, "".join(chr(n) for n in range(97, 101)))

    assert result.status == "ready"
    assert [(item.method, item.url) for item in transport.requests] == [
        ("GET", "https://models.example.com/v1/models")
    ]
    with pytest.raises(ProviderSettingsError, match="^PROVIDER_BASE_URL_INVALID$"):
        validate_provider_base_url("CUSTOM", "http://127.0.0.1:9000/v1")


@pytest.fixture
def registry(fake_transport: FakeTransport) -> AdapterRegistry:
    return AdapterRegistry(
        fake_transport,
        logical_models={
            "omniroute": ("assistant-route",),
            "eoul_gateway": ("assistant-default",),
        },
    )


@pytest.mark.parametrize("code", ["OPENROUTER", "OMNIROUTE", "EOUL_GATEWAY", "MEDIA_BRIDGE"])
def test_gateway_credentials_never_escape_safe_result(
    code: str,
    registry: AdapterRegistry,
) -> None:
    result = registry.adapter(code).verify(connection(code), TEST_CREDENTIAL)

    assert result.status == "ready"
    assert TEST_CREDENTIAL not in repr(result)


def test_ollama_catalog_is_scoped_by_named_connection(
    registry: AdapterRegistry,
) -> None:
    left = registry.adapter("OLLAMA").discover_models(
        connection("OLLAMA", connection_id="lan"),
        None,
    )
    right = registry.adapter("OLLAMA").discover_models(
        connection(
            "OLLAMA",
            connection_id="public",
            base_url="https://ollama-api.sinsan.kr",
        ),
        None,
    )

    assert {(model.connection_id, model.model_id) for model in left + right} == {
        ("lan", "qwen3"),
        ("public", "qwen3"),
    }


def test_media_bridge_catalog_and_verification_do_not_require_api_key(
    registry: AdapterRegistry,
    fake_transport: FakeTransport,
) -> None:
    result = registry.adapter("MEDIA_BRIDGE").verify(connection("MEDIA_BRIDGE"), None)

    assert [(request.method, request.url, request.headers) for request in fake_transport.requests] == [
        ("GET", "http://media-bridge.internal:8080/v1/models", {})
    ]
    assert result.status == "ready"


def test_media_bridge_failed_probe_never_returns_verified(fake_transport: FakeTransport) -> None:
    local_endpoint = "http://127.0.0.1:8642/v1/models"
    fake_transport.responses[local_endpoint] = TimeoutError(
        TEST_CREDENTIAL
    )
    adapter = AdapterRegistry(fake_transport).adapter("MEDIA_BRIDGE")

    with pytest.raises(AdapterError, match="^PROVIDER_CATALOG_UNAVAILABLE$") as captured:
        adapter.verify(connection("MEDIA_BRIDGE", base_url="http://127.0.0.1:8642/v1"), None)

    assert len(fake_transport.requests) == 1
    assert fake_transport.requests[0].url == local_endpoint
    assert TEST_CREDENTIAL not in repr(captured.value)


def test_media_bridge_malformed_probe_response_is_not_verified(fake_transport: FakeTransport) -> None:
    fake_transport.responses["http://media-bridge.internal:8080/v1/models"] = TransportResponse(200, {})
    adapter = AdapterRegistry(fake_transport).adapter("MEDIA_BRIDGE")

    with pytest.raises(AdapterError, match="^PROVIDER_CATALOG_RESPONSE_INVALID$"):
        adapter.verify(connection("MEDIA_BRIDGE"), None)


def test_eoul_gateway_reads_its_own_model_list_without_registered_models(fake_transport: FakeTransport) -> None:
    adapter = AdapterRegistry(fake_transport).adapter("EOUL_GATEWAY")

    models = adapter.discover_models(connection("EOUL_GATEWAY"), TEST_CREDENTIAL)
    result = adapter.verify(connection("EOUL_GATEWAY"), TEST_CREDENTIAL)

    assert [model.model_id for model in models] == ["assistant-default", "auto"]
    assert {(model.catalog_origin, model.routing_owner, model.daon_fallback_allowed, model.reported_capabilities) for model in models} == {
        ("upstream", "gateway", False, ("text_generation",))}
    assert result.status == "ready"
    assert {(request.method, request.url) for request in fake_transport.requests} == {("GET", "http://eoul-gateway:8080/v1/models")}
    assert all(request.headers == {"authorization": f"Bearer {TEST_CREDENTIAL}"} for request in fake_transport.requests)


def test_eoul_gateway_base_url_may_already_end_with_v1(fake_transport: FakeTransport) -> None:
    models = AdapterRegistry(fake_transport).adapter("EOUL_GATEWAY").discover_models(
        connection("EOUL_GATEWAY", base_url="http://eoul-gateway:8080/v1"), TEST_CREDENTIAL)

    assert models and fake_transport.requests[-1].url == "http://eoul-gateway:8080/v1/models"


def test_eoul_gateway_probes_every_selected_model_with_an_accepted_output_limit(fake_transport: FakeTransport) -> None:
    registry = AdapterRegistry(fake_transport, logical_models={"eoul_gateway": ("assistant-default", "auto")})

    registry.adapter("EOUL_GATEWAY").verify(connection("EOUL_GATEWAY"), TEST_CREDENTIAL)

    bodies = [request.body for request in fake_transport.requests if request.method == "POST"]
    assert [(body["model"], body["max_tokens"]) for body in bodies if body is not None] == [("assistant-default", 16), ("auto", 16)]


def test_eoul_gateway_names_the_selected_model_the_key_cannot_use(fake_transport: FakeTransport) -> None:
    registry = AdapterRegistry(fake_transport, logical_models={"eoul_gateway": ("gone-model",)})

    with pytest.raises(AdapterError, match="^PROVIDER_ALLOWED_MODEL_UNKNOWN$") as captured:
        registry.adapter("EOUL_GATEWAY").verify(connection("EOUL_GATEWAY"), TEST_CREDENTIAL)

    assert captured.value.details == {"model_id": "gone-model"}


def test_eoul_gateway_model_without_text_is_not_reported_as_a_rejected_key(fake_transport: FakeTransport) -> None:
    fake_transport.responses["http://eoul-gateway:8080/v1/chat/completions"] = TransportResponse(
        403, {"error": {"code": "CAPABILITY_MISMATCH"}})
    registry = AdapterRegistry(fake_transport, logical_models={"eoul_gateway": ("auto",)})

    with pytest.raises(AdapterError, match="^PROVIDER_CAPABILITY_UNSUPPORTED$") as captured:
        registry.adapter("EOUL_GATEWAY").verify(connection("EOUL_GATEWAY"), TEST_CREDENTIAL)

    assert captured.value.details == {"model_id": "auto"}


def test_eoul_gateway_key_without_models_says_so(fake_transport: FakeTransport) -> None:
    fake_transport.responses["http://eoul-gateway:8080/v1/models"] = TransportResponse(200, {"object": "list", "data": []})

    with pytest.raises(AdapterError, match="^PROVIDER_CATALOG_EMPTY$"):
        AdapterRegistry(fake_transport).adapter("EOUL_GATEWAY").verify(connection("EOUL_GATEWAY"), TEST_CREDENTIAL)


def test_omniroute_verification_requires_api_key_even_without_provider_models(
    registry: AdapterRegistry,
    fake_transport: FakeTransport,
) -> None:
    with pytest.raises(AdapterError, match="^PROVIDER_CREDENTIAL_REQUIRED$"):
        registry.adapter("OMNIROUTE").verify(connection("OMNIROUTE"), None)

    assert fake_transport.requests == []


def test_omniroute_model_lookup_uses_authenticated_official_catalog(fake_transport: FakeTransport) -> None:
    fake_transport.responses["https://omniroute.example/v1/models"] = TransportResponse(
        200, {"data": [{"id": "cc/claude-sonnet"}, {"id": "combo-writing"}]},
    )
    adapter = AdapterRegistry(fake_transport).adapter("OMNIROUTE")

    models = adapter.discover_models(connection("OMNIROUTE"), TEST_CREDENTIAL)

    assert [item.model_id for item in models] == ["cc/claude-sonnet", "combo-writing"]
    assert [item.routing_owner for item in models] == ["gateway", "gateway"]
    assert [(item.method, item.url, item.headers, item.body) for item in fake_transport.requests] == [
        ("GET", "https://omniroute.example/v1/models", {"authorization": f"Bearer {TEST_CREDENTIAL}"}, None)
    ]
    assert fake_transport.requests[0].follow_redirects is False


def test_omniroute_lookup_keeps_valid_models_when_catalog_has_whitespace_ids(
    fake_transport: FakeTransport,
) -> None:
    fake_transport.responses["https://omniroute.example/v1/models"] = TransportResponse(
        200, {"data": [
            {"id": "aihorde/A Zovya RPG Inpainting", "type": "chat"},
            {"id": "combo-writing", "type": "combo"},
            {"id": "cc/claude-sonnet", "type": "chat"},
        ]},
    )

    models = AdapterRegistry(fake_transport).adapter("OMNIROUTE").discover_models(
        connection("OMNIROUTE"), TEST_CREDENTIAL,
    )

    assert [model.model_id for model in models] == ["cc/claude-sonnet", "combo-writing"]
    assert [request.method for request in fake_transport.requests] == ["GET"]


@pytest.mark.parametrize("specialty_type", ["embedding", "image", "audio"])
def test_omniroute_lookup_excludes_typed_non_chat_models(
    fake_transport: FakeTransport, specialty_type: str,
) -> None:
    fake_transport.responses["https://omniroute.example/v1/models"] = TransportResponse(
        200, {"data": [
            {"id": "cc/claude-sonnet", "type": "chat"},
            {"id": "combo-writing", "type": "combo"},
            {"id": "legacy-chat"},
            {"id": f"specialty-{specialty_type}", "type": specialty_type},
        ]},
    )

    models = AdapterRegistry(fake_transport).adapter("OMNIROUTE").discover_models(
        connection("OMNIROUTE"), TEST_CREDENTIAL,
    )

    assert [model.model_id for model in models] == ["cc/claude-sonnet", "combo-writing", "legacy-chat"]


def test_omniroute_lookup_excludes_generic_sibling_of_typed_specialty(
    fake_transport: FakeTransport,
) -> None:
    fake_transport.responses["https://omniroute.example/v1/models"] = TransportResponse(
        200, {"data": [
            {"id": "openai/whisper-1"},
            {"id": "cc/claude-sonnet", "type": "chat"},
            {"id": "openai/whisper-1", "type": "audio", "subtype": "transcription"},
            {"id": "veo-free/veo"},
            {"id": "veo-free/veo", "type": "video"},
        ]},
    )

    models = AdapterRegistry(fake_transport).adapter("OMNIROUTE").discover_models(
        connection("OMNIROUTE"), TEST_CREDENTIAL,
    )

    assert [model.model_id for model in models] == ["cc/claude-sonnet"]


def test_omniroute_omitted_model_probes_provider_default_without_catalog_lookup(fake_transport: FakeTransport) -> None:
    adapter = AdapterRegistry(fake_transport).adapter("OMNIROUTE")

    result = adapter.verify(connection("OMNIROUTE"), TEST_CREDENTIAL)

    assert result.status == "ready"
    assert [(item.method, item.url, item.body) for item in fake_transport.requests] == [
        ("POST", "https://omniroute.example/v1/responses", {
            "input": "Reply OK.", "max_output_tokens": 16, "stream": False,
        }),
    ]


def test_omniroute_explicit_auto_is_a_model_id_without_reasoning_fields(fake_transport: FakeTransport) -> None:
    fake_transport.responses["https://omniroute.example/v1/responses"] = TransportResponse(
        200, {"output_text": "ready"},
    )
    adapter = AdapterRegistry(fake_transport, logical_models={"omniroute": ("auto",)}).adapter("OMNIROUTE")

    result = adapter.verify(connection("OMNIROUTE"), TEST_CREDENTIAL)

    assert result.status == "ready"
    assert [(item.method, item.url, item.body) for item in fake_transport.requests] == [
        ("POST", "https://omniroute.example/v1/responses", {
            "input": "Reply OK.", "max_output_tokens": 16, "stream": False, "model": "auto",
        }),
    ]


def test_omniroute_verification_probes_every_allowed_model(fake_transport: FakeTransport) -> None:
    fake_transport.responses["https://omniroute.example/v1/responses"] = TransportResponse(
        200, {"output_text": "ready"},
    )
    adapter = AdapterRegistry(fake_transport, logical_models={
        "omniroute": ("cc/claude-sonnet", "combo-writing"),
    }).adapter("OMNIROUTE")

    result = adapter.verify(connection("OMNIROUTE"), TEST_CREDENTIAL)

    assert result.status == "ready"
    assert [request.body["model"] for request in fake_transport.requests] == [
        "cc/claude-sonnet", "combo-writing",
    ]
    assert [request.body["max_output_tokens"] for request in fake_transport.requests] == [16, 16]


def test_omniroute_verification_probes_all_five_legacy_allowed_models(fake_transport: FakeTransport) -> None:
    fake_transport.responses["https://omniroute.example/v1/responses"] = TransportResponse(
        200, {"output_text": "ready"},
    )
    adapter = AdapterRegistry(fake_transport, logical_models={
        "omniroute": ("m1", "m2", "m3", "m4", "m5"),
    }).adapter("OMNIROUTE")

    result = adapter.verify(connection("OMNIROUTE"), TEST_CREDENTIAL)

    assert result.status == "ready"
    assert [request.body["model"] for request in fake_transport.requests] == ["m1", "m2", "m3", "m4", "m5"]


def test_omniroute_verification_legacy_auto_plus_four_explicit_probes_all_five(fake_transport: FakeTransport) -> None:
    fake_transport.responses["https://omniroute.example/v1/responses"] = TransportResponse(
        200, {"output_text": "ready"},
    )
    adapter = AdapterRegistry(fake_transport, logical_models={
        "omniroute": ("auto", "m1", "m2", "m3", "m4"),
    }).adapter("OMNIROUTE")

    result = adapter.verify(connection("OMNIROUTE"), TEST_CREDENTIAL)

    assert result.status == "ready"
    assert [request.body["model"] for request in fake_transport.requests] == ["auto", "m1", "m2", "m3", "m4"]


@pytest.mark.parametrize("body", [{}, {"output_text": ""}, {"output_text": "  "}, {"output_text": 123}])
def test_omniroute_verification_rejects_empty_or_non_text_responses(
    fake_transport: FakeTransport, body: object,
) -> None:
    fake_transport.responses["https://omniroute.example/v1/responses"] = TransportResponse(200, body)

    with pytest.raises(AdapterError, match="^PROVIDER_PROBE_RESPONSE_INVALID$"):
        AdapterRegistry(fake_transport).adapter("OMNIROUTE").verify(
            connection("OMNIROUTE"), TEST_CREDENTIAL,
        )


def test_omniroute_catalog_failure_hides_secret(fake_transport: FakeTransport) -> None:
    fake_transport.responses["https://omniroute.example/v1/models"] = TimeoutError(TEST_CREDENTIAL)

    with pytest.raises(AdapterError, match="^PROVIDER_CATALOG_UNAVAILABLE$") as captured:
        AdapterRegistry(fake_transport).adapter("OMNIROUTE").discover_models(
            connection("OMNIROUTE"), TEST_CREDENTIAL,
        )

    assert TEST_CREDENTIAL not in repr(captured.value)


def test_omniroute_catalog_rejects_model_id_containing_secret(fake_transport: FakeTransport) -> None:
    fake_transport.responses["https://omniroute.example/v1/models"] = TransportResponse(
        200, {"data": [{"id": f"model-{TEST_CREDENTIAL}"}]},
    )

    with pytest.raises(AdapterError, match="^PROVIDER_CATALOG_RESPONSE_INVALID$") as captured:
        AdapterRegistry(fake_transport).adapter("OMNIROUTE").discover_models(
            connection("OMNIROUTE"), TEST_CREDENTIAL,
        )

    assert TEST_CREDENTIAL not in repr(captured.value)


@pytest.mark.parametrize(
    ("code", "expected_url", "expected_model"),
    [
        ("OMNIROUTE", "https://omniroute.example/v1/responses", "assistant-route"),
        ("EOUL_GATEWAY", "http://eoul-gateway:8080/v1/chat/completions", "assistant-default"),
    ],
)
def test_routing_gateway_uses_data_api_logical_model_and_owns_fallback(
    code: str,
    expected_url: str,
    expected_model: str,
    registry: AdapterRegistry,
    fake_transport: FakeTransport,
) -> None:
    adapter = registry.adapter(code)

    result = adapter.verify(connection(code), TEST_CREDENTIAL)

    request = fake_transport.requests[-1]
    assert request.method == "POST"
    assert request.url == expected_url
    assert request.body is not None and request.body["model"] == expected_model
    assert request.headers == {"authorization": f"Bearer {TEST_CREDENTIAL}"}
    assert "cookie" not in {name.lower() for name in request.headers}
    assert request.timeout_seconds == 5.0
    assert request.follow_redirects is False
    assert result.routing_owner == "gateway"
    assert result.daon_fallback_allowed is False


def test_openrouter_catalog_probe_is_bounded_and_does_not_follow_redirects(
    registry: AdapterRegistry,
    fake_transport: FakeTransport,
) -> None:
    models = registry.adapter("OPENROUTER").discover_models(
        connection("OPENROUTER"),
        TEST_CREDENTIAL,
    )

    request = fake_transport.requests[-1]
    assert request.url == "https://openrouter.ai/api/v1/models"
    assert request.timeout_seconds == 5.0
    assert request.follow_redirects is False
    assert models[0].model_id == "openai/gpt-4.1"


def test_media_bridge_discovers_models_from_its_openai_compatible_catalog(
    registry: AdapterRegistry,
    fake_transport: FakeTransport,
) -> None:
    models = registry.adapter("MEDIA_BRIDGE").discover_models(
        connection("MEDIA_BRIDGE"), TEST_CREDENTIAL
    )

    assert [model.model_id for model in models] == ["media-bridge-vision"]
    assert [(request.method, request.url, request.headers) for request in fake_transport.requests] == [
        ("GET", "http://media-bridge.internal:8080/v1/models", {"authorization": f"Bearer {TEST_CREDENTIAL}"})
    ]


@pytest.mark.parametrize(
    ("code", "endpoint"),
    [
        ("GROQ", "https://api.groq.com/openai/v1/models"),
        ("MISTRAL", "https://api.mistral.ai/v1/models"),
        ("UPSTAGE", "https://api.upstage.ai/v1/models"),
    ],
)
def test_migrated_provider_credential_verification_uses_fixed_official_endpoint(
    code: str, endpoint: str, registry: AdapterRegistry, fake_transport: FakeTransport,
) -> None:
    result = registry.adapter(code).verify(connection(code), TEST_CREDENTIAL)
    assert result.status == "ready"
    assert fake_transport.requests[-1].url == endpoint
    assert fake_transport.requests[-1].headers == {"authorization": f"Bearer {TEST_CREDENTIAL}"}
    with pytest.raises(AdapterError, match="^PROVIDER_BASE_URL_INVALID$"):
        registry.adapter(code).verify(connection(code, base_url="https://attacker.example/v1"), TEST_CREDENTIAL)


@pytest.mark.parametrize(
    ("status", "safe_code"),
    [
        (302, "PROVIDER_REDIRECT_BLOCKED"),
        (401, "PROVIDER_AUTHENTICATION_FAILED"),
        (429, "PROVIDER_RATE_LIMITED"),
        (503, "PROVIDER_CATALOG_UNAVAILABLE"),
    ],
)
def test_adapter_maps_upstream_status_to_safe_error_without_secret(
    status: int,
    safe_code: str,
    fake_transport: FakeTransport,
) -> None:
    fake_transport.responses["https://openrouter.ai/api/v1/models"] = TransportResponse(
        status,
        {"error": TEST_CREDENTIAL},
    )
    adapter = AdapterRegistry(fake_transport).adapter("OPENROUTER")

    with pytest.raises(AdapterError, match=f"^{safe_code}$") as captured:
        adapter.verify(connection("OPENROUTER"), TEST_CREDENTIAL)

    assert TEST_CREDENTIAL not in repr(captured.value)


def test_transport_timeout_is_fail_closed_without_secret(
    fake_transport: FakeTransport,
) -> None:
    fake_transport.responses["https://openrouter.ai/api/v1/models"] = TimeoutError(
        TEST_CREDENTIAL
    )
    adapter = AdapterRegistry(fake_transport).adapter("OPENROUTER")

    with pytest.raises(AdapterError, match="^PROVIDER_CATALOG_UNAVAILABLE$") as captured:
        adapter.verify(connection("OPENROUTER"), TEST_CREDENTIAL)

    assert TEST_CREDENTIAL not in repr(captured.value)


def test_endpoint_validation_allows_named_ollama_and_internal_gateway_but_blocks_ssrf() -> None:
    assert (
        validate_provider_base_url("OLLAMA", "http://192.168.220.180:11434")
        == "http://192.168.220.180:11434"
    )
    assert (
        validate_provider_base_url("OLLAMA", "https://ollama-api.sinsan.kr/")
        == "https://ollama-api.sinsan.kr"
    )
    assert (
        validate_provider_base_url("EOUL_GATEWAY", "http://eoul-gateway:8080")
        == "http://eoul-gateway:8080"
    )
    assert (
        validate_provider_base_url("MEDIA_BRIDGE", "http://127.0.0.1:8642/v1")
        == "http://127.0.0.1:8642/v1"
    )
    for value in (
        "http://127.0.0.1:11434",
        "http://169.254.169.254/latest/meta-data",
        "http://192.168.220.180:0",
        "http://192.168.220.180:bad",
        "http://gateway.example.com",
        "http://user:password@ollama.internal:11434",
        "https://gateway.example/path?client_key=value",
    ):
        with pytest.raises(ProviderSettingsError, match="^PROVIDER_BASE_URL_INVALID$"):
            validate_provider_base_url("OLLAMA", value)


def test_sentence_transformers_is_a_local_logical_model_provider() -> None:
    adapter = AdapterRegistry(
        logical_models={"sentence-local": ("all-MiniLM-L6-v2",)},
    ).adapter("SENTENCE_TRANSFORMERS")

    connection_value = connection("SENTENCE_TRANSFORMERS", connection_id="sentence-local")
    assert adapter.verify(connection_value, None).routing_owner == "local_runtime"
    assert adapter.discover_models(connection_value, None)[0].model_id == "all-MiniLM-L6-v2"


@pytest.mark.parametrize(
    ("adapter_type", "expected_headers"),
    [
        ("openai_compatible", {"authorization": f"Bearer {TEST_CREDENTIAL}"}),
        ("anthropic_compatible", {"x-api-key": TEST_CREDENTIAL, "anthropic-version": "2023-06-01"}),
    ],
)
def test_compatible_catalog_uses_protocol_headers_and_models_path(
    adapter_type: str, expected_headers: dict[str, str], fake_transport: FakeTransport,
) -> None:
    fake_transport.responses["https://models.example/v1/models"] = TransportResponse(
        200, {"data": [{"id": "listed-model"}]},
    )
    profile = connection("CUSTOM", base_url="https://models.example/v1")

    models = AdapterRegistry(fake_transport).adapter("CUSTOM", adapter_type).discover_models(
        profile, TEST_CREDENTIAL,
    )

    assert [item.model_id for item in models] == ["listed-model"]
    assert [(item.method, item.url, item.headers, item.follow_redirects) for item in fake_transport.requests] == [
        ("GET", "https://models.example/v1/models", expected_headers, False),
    ]


@pytest.mark.parametrize(
    ("adapter_type", "probe_path", "probe_payload", "expected_headers"),
    [
        (
            "openai_compatible", "/chat/completions",
            {"choices": [{"message": {"content": "ready"}}]},
            {"authorization": f"Bearer {TEST_CREDENTIAL}"},
        ),
        (
            "anthropic_compatible", "/messages",
            {"content": [{"type": "text", "text": "ready"}]},
            {"x-api-key": TEST_CREDENTIAL, "anthropic-version": "2023-06-01"},
        ),
    ],
)
@pytest.mark.parametrize("catalog_status", [404, 405])
def test_manual_model_works_without_catalog(
    adapter_type: str, probe_path: str, probe_payload: object,
    expected_headers: dict[str, str], catalog_status: int, fake_transport: FakeTransport,
) -> None:
    fake_transport.responses["https://models.example/v1/models"] = TransportResponse(catalog_status, {})
    fake_transport.responses[f"https://models.example/v1{probe_path}"] = TransportResponse(200, probe_payload)
    profile = connection("CUSTOM", base_url="https://models.example/v1")
    adapter = AdapterRegistry(fake_transport).adapter("CUSTOM", adapter_type)

    with pytest.raises(AdapterError):
        adapter.discover_models(profile, TEST_CREDENTIAL)
    models = adapter.verify_models(profile, TEST_CREDENTIAL, ("manual-model",))

    assert [item.model_id for item in models] == ["manual-model"]
    probe = fake_transport.requests[-1]
    assert (probe.method, probe.url, probe.headers) == (
        "POST", f"https://models.example/v1{probe_path}", expected_headers,
    )
    assert probe.timeout_seconds == 5.0 and probe.follow_redirects is False
    assert probe.body is not None
    assert probe.body["model"] == "manual-model"
    assert probe.body["messages"] == [{"role": "user", "content": "connection test"}]
    # 생각하는 모델(Gemini 3 등)은 생각에도 출력 한도를 쓰므로 16이면 글이 비어 저장이 막힌다.
    assert probe.body["max_tokens"] == 1024
    assert probe.body["stream"] is False


@pytest.mark.parametrize(
    ("adapter_type", "path", "bad_payload"),
    [
        ("openai_compatible", "/chat/completions", {"choices": [{"message": {"content": ""}}]}),
        ("openai_compatible", "/chat/completions", {"choices": []}),
        ("openai_compatible", "/chat/completions", {"choices": [{"message": {"content": None}}]}),
        ("openai_compatible", "/chat/completions", {"choices": [{"message": {"content": "  "}}]}),
        ("anthropic_compatible", "/messages", {"content": [{"type": "tool_use", "text": "hidden"}]}),
        ("anthropic_compatible", "/messages", {"content": [{"type": "text", "text": " "}]}),
        ("anthropic_compatible", "/messages", {"content": [{"type": "text", "text": None}]}),
        ("anthropic_compatible", "/messages", {"content": {"type": "text", "text": "ready"}}),
    ],
)
def test_compatible_probe_rejects_2xx_without_nonempty_text(
    adapter_type: str, path: str, bad_payload: object, fake_transport: FakeTransport,
) -> None:
    fake_transport.responses[f"https://models.example/v1{path}"] = TransportResponse(200, bad_payload)
    adapter = AdapterRegistry(fake_transport).adapter("CUSTOM", adapter_type)

    with pytest.raises(AdapterError, match="^PROVIDER_PROBE_RESPONSE_INVALID$"):
        adapter.verify_models(connection("CUSTOM", base_url="https://models.example/v1"), TEST_CREDENTIAL, ("manual",))

    assert len(fake_transport.requests) == 1


def test_probe_all_models_fails_closed() -> None:
    class SecondModelFails(FakeTransport):
        def request(self, method, url, headers, body, timeout_seconds, *, follow_redirects):
            self.requests.append(RequestRecord(method, url, dict(headers), dict(body) if body else None,
                                               timeout_seconds, follow_redirects))
            if body and body["model"] == "second":
                return TransportResponse(401, {"error": TEST_CREDENTIAL})
            return TransportResponse(200, {"choices": [{"message": {"content": "ready"}}]})

    transport = SecondModelFails()
    adapter = AdapterRegistry(transport).adapter("CUSTOM", "openai_compatible")

    with pytest.raises(AdapterError, match="^PROVIDER_AUTHENTICATION_FAILED$") as captured:
        adapter.verify_models(connection("CUSTOM", base_url="https://models.example/v1"), TEST_CREDENTIAL,
                              ("first", "second"))

    assert [item.body["model"] for item in transport.requests if item.body] == ["first", "second"]
    assert TEST_CREDENTIAL not in repr(captured.value)




@pytest.mark.parametrize(
    ("adapter_type", "path"),
    [("openai_compatible", "/chat/completions"), ("anthropic_compatible", "/messages")],
)
def test_compatible_probe_auth_failure_is_safe(
    adapter_type: str, path: str, fake_transport: FakeTransport,
) -> None:
    fake_transport.responses[f"https://models.example/v1{path}"] = TransportResponse(
        401, {"error": TEST_CREDENTIAL},
    )
    adapter = AdapterRegistry(fake_transport).adapter("CUSTOM", adapter_type)

    with pytest.raises(AdapterError, match="^PROVIDER_AUTHENTICATION_FAILED$") as captured:
        adapter.verify_models(connection("CUSTOM", base_url="https://models.example/v1"),
                              TEST_CREDENTIAL, ("manual",))

    assert len(fake_transport.requests) == 1
    assert TEST_CREDENTIAL not in repr(captured.value)


@pytest.mark.parametrize("status", [302, 307])
def test_compatible_probe_blocks_redirect_without_retry(status: int, fake_transport: FakeTransport) -> None:
    fake_transport.responses["https://models.example/v1/messages"] = TransportResponse(status, {})
    adapter = AdapterRegistry(fake_transport).adapter("CUSTOM", "anthropic_compatible")

    with pytest.raises(AdapterError, match="^PROVIDER_REDIRECT_BLOCKED$"):
        adapter.verify_models(connection("CUSTOM", base_url="https://models.example/v1"), TEST_CREDENTIAL, ("manual",))

    assert len(fake_transport.requests) == 1
    assert fake_transport.requests[0].follow_redirects is False


def test_compatible_probe_timeout_is_safe_and_does_not_retry(fake_transport: FakeTransport) -> None:
    fake_transport.responses["https://models.example/v1/chat/completions"] = TimeoutError(TEST_CREDENTIAL)
    adapter = AdapterRegistry(fake_transport).adapter("CUSTOM", "openai_compatible")

    with pytest.raises(AdapterError, match="^PROVIDER_CATALOG_UNAVAILABLE$") as captured:
        adapter.verify_models(connection("CUSTOM", base_url="https://models.example/v1"), TEST_CREDENTIAL, ("manual",))

    assert len(fake_transport.requests) == 1
    assert TEST_CREDENTIAL not in repr(captured.value)


@pytest.mark.parametrize("base_url", ["http://127.0.0.1:9000/v1", "https://169.254.169.254/v1"])
def test_compatible_probe_rejects_ssrf_before_request(base_url: str, fake_transport: FakeTransport) -> None:
    adapter = AdapterRegistry(fake_transport).adapter("CUSTOM", "anthropic_compatible")

    with pytest.raises(AdapterError, match="^PROVIDER_BASE_URL_INVALID$"):
        adapter.verify_models(connection("CUSTOM", base_url=base_url), TEST_CREDENTIAL, ("manual",))

    assert fake_transport.requests == []


def test_unsupported_adapter_cannot_verify_models(registry: AdapterRegistry) -> None:
    with pytest.raises(AdapterError, match="^PROVIDER_ADAPTER_UNSUPPORTED$"):
        registry.adapter("OPENROUTER").verify_models(connection("OPENROUTER"), TEST_CREDENTIAL, ("manual",))


def test_unknown_custom_protocol_cannot_fall_back_to_openai(registry: AdapterRegistry) -> None:
    with pytest.raises(AdapterError, match="^PROVIDER_ADAPTER_UNSUPPORTED$"):
        registry.adapter("CUSTOM", "unknown_protocol")


def test_migrated_custom_adapter_type_keeps_openai_probe(fake_transport: FakeTransport) -> None:
    fake_transport.responses["https://models.example/v1/chat/completions"] = TransportResponse(
        200, {"choices": [{"message": {"content": "ready"}}]},
    )

    models = AdapterRegistry(fake_transport).adapter("CUSTOM", "CUSTOM").verify_models(
        connection("CUSTOM", base_url="https://models.example/v1"), TEST_CREDENTIAL,
        ("legacy-model",),
    )

    assert [item.model_id for item in models] == ["legacy-model"]
    assert [(item.method, item.url) for item in fake_transport.requests] == [
        ("POST", "https://models.example/v1/chat/completions"),
    ]


# 모델 확인이 거부되면 어느 모델이 무슨 이유로 거부됐는지 남긴다(키·응답 문장은 남기지 않는다).
class _RejectSecondModel(FakeTransport):
    def __init__(self, status: int, error: object) -> None:
        super().__init__()
        self._status = status
        self._error = error

    def request(self, method, url, headers, body, timeout_seconds, *, follow_redirects):
        self.requests.append(RequestRecord(method, url, dict(headers), dict(body) if body else None,
                                           timeout_seconds, follow_redirects))
        if body and body["model"] == "second":
            return TransportResponse(self._status, {"error": self._error})
        return TransportResponse(200, {"choices": [{"message": {"content": "ready"}}]})


def test_rejected_model_probe_reports_model_and_safe_upstream_code() -> None:
    transport = _RejectSecondModel(404, {
        "message": f"The model `second` does not exist or you do not have access to it. {TEST_CREDENTIAL}",
        "type": "invalid_request_error", "code": "model_not_found", "param": None,
    })
    adapter = AdapterRegistry(transport).adapter("CUSTOM", "openai_compatible")

    with pytest.raises(AdapterError, match="^PROVIDER_CONNECTION_FAILED$") as captured:
        adapter.verify_models(connection("CUSTOM", base_url="https://models.example/v1"), TEST_CREDENTIAL,
                              ("first", "second"))

    assert captured.value.details == {
        "model_id": "second", "upstream_status": 404,
        "upstream_code": "model_not_found", "upstream_type": "invalid_request_error",
    }
    assert TEST_CREDENTIAL not in repr(captured.value.details)
    assert "does not exist" not in repr(captured.value.details)


def test_rejected_model_probe_drops_unsafe_upstream_values() -> None:
    transport = _RejectSecondModel(400, {"code": "bad code <script>", "type": "x" * 65, "param": "max_tokens"})
    adapter = AdapterRegistry(transport).adapter("CUSTOM", "openai_compatible")

    with pytest.raises(AdapterError, match="^PROVIDER_CONNECTION_FAILED$") as captured:
        adapter.verify_models(connection("CUSTOM", base_url="https://models.example/v1"), TEST_CREDENTIAL,
                              ("first", "second"))

    assert captured.value.details == {"model_id": "second", "upstream_status": 400, "upstream_param": "max_tokens"}


def test_auth_failure_on_a_model_also_names_the_model() -> None:
    transport = _RejectSecondModel(401, {"code": "invalid_api_key"})
    adapter = AdapterRegistry(transport).adapter("CUSTOM", "openai_compatible")

    with pytest.raises(AdapterError, match="^PROVIDER_AUTHENTICATION_FAILED$") as captured:
        adapter.verify_models(connection("CUSTOM", base_url="https://models.example/v1"), TEST_CREDENTIAL,
                              ("first", "second"))

    assert captured.value.details["model_id"] == "second"


def test_urllib_transport_keeps_only_safe_error_fields_from_http_error_body() -> None:
    import io
    import json as _json
    import urllib.error

    from daon2_user_api.provider_connection_adapters import UrllibAdapterTransport

    body = _json.dumps({"error": {
        "message": f"Unsupported parameter: 'max_tokens'. {TEST_CREDENTIAL}",
        "type": "invalid_request_error", "param": "max_tokens", "code": "unsupported_parameter",
    }}).encode("utf-8")

    class _Opener:
        def open(self, request, timeout):
            raise urllib.error.HTTPError(request.full_url, 400, "Bad Request", {}, io.BytesIO(body))

    with patch("urllib.request.build_opener", return_value=_Opener()):
        response = UrllibAdapterTransport().request(
            "POST", "https://models.example/v1/chat/completions", {}, {"model": "m"}, 5, follow_redirects=False)

    assert response.status_code == 400
    assert response.payload == {"error": {
        "type": "invalid_request_error", "param": "max_tokens", "code": "unsupported_parameter",
    }}
    assert TEST_CREDENTIAL not in repr(response.payload)


class _EmptySecondModel(FakeTransport):
    def request(self, method, url, headers, body, timeout_seconds, *, follow_redirects):
        self.requests.append(RequestRecord(method, url, dict(headers), dict(body) if body else None,
                                           timeout_seconds, follow_redirects))
        if body and body["model"] == "second":
            return TransportResponse(200, {"choices": [{"message": {"content": None}, "finish_reason": "length"}]})
        return TransportResponse(200, {"choices": [{"message": {"content": "ready"}}]})


def test_probe_without_text_reports_which_model_failed() -> None:
    adapter = AdapterRegistry(_EmptySecondModel()).adapter("CUSTOM", "openai_compatible")

    with pytest.raises(AdapterError, match="^PROVIDER_PROBE_RESPONSE_INVALID$") as captured:
        adapter.verify_models(connection("CUSTOM", base_url="https://models.example/v1"), TEST_CREDENTIAL,
                              ("first", "second"))

    assert captured.value.details == {"model_id": "second"}


def _google_error(status: int, reason: str, google_status: str):
    # Google OpenAI 호환 주소는 오류를 배열에 담아 돌려준다(code는 숫자).
    return [{"error": {"code": status, "message": f"API key not valid. {TEST_CREDENTIAL}", "status": google_status,
                       "details": [{"@type": "type.googleapis.com/google.rpc.ErrorInfo", "reason": reason}]}}]


class _StaticTransport:
    def __init__(self, status, payload):
        self.status, self.payload, self.requests = status, payload, []

    def request(self, method, url, headers, body, timeout_seconds, *, follow_redirects):
        self.requests.append(url)
        return TransportResponse(self.status, self.payload)


def test_google_invalid_key_on_model_list_is_reported_as_authentication_failure() -> None:
    adapter = AdapterRegistry(_StaticTransport(400, _google_error(400, "API_KEY_INVALID", "INVALID_ARGUMENT"))).adapter(
        "CUSTOM", "openai_compatible")
    with pytest.raises(AdapterError, match="^PROVIDER_AUTHENTICATION_FAILED$"):
        adapter.discover_models(connection("CUSTOM", base_url="https://generativelanguage.googleapis.com/v1beta/openai"),
                                TEST_CREDENTIAL)


def test_google_array_error_keeps_safe_status_and_reason() -> None:
    adapter = AdapterRegistry(_StaticTransport(400, _google_error(400, "SOME_OTHER_REASON", "FAILED_PRECONDITION"))).adapter(
        "CUSTOM", "openai_compatible")
    with pytest.raises(AdapterError, match="^PROVIDER_CONNECTION_FAILED$") as captured:
        adapter.discover_models(connection("CUSTOM", base_url="https://generativelanguage.googleapis.com/v1beta/openai"),
                                TEST_CREDENTIAL)
    assert captured.value.details == {"upstream_status": 400, "upstream_status_text": "FAILED_PRECONDITION",
                                      "upstream_reason": "SOME_OTHER_REASON"}
    assert TEST_CREDENTIAL not in repr(captured.value.details)


def _google_http_error_adapter(reason: str):
    import io
    import json as _json
    import urllib.error

    from daon2_user_api.provider_connection_adapters import UrllibAdapterTransport

    body = _json.dumps(_google_error(400, reason, "INVALID_ARGUMENT")).encode("utf-8")

    class _Opener:
        def open(self, request, timeout):
            raise urllib.error.HTTPError(request.full_url, 400, "Bad Request", {}, io.BytesIO(body))

    return _Opener, AdapterRegistry(UrllibAdapterTransport()).adapter("CUSTOM", "openai_compatible")


def test_google_invalid_key_through_real_transport_is_authentication_failure() -> None:
    opener, adapter = _google_http_error_adapter("API_KEY_INVALID")
    with patch("urllib.request.build_opener", return_value=opener()):
        with pytest.raises(AdapterError, match="^PROVIDER_AUTHENTICATION_FAILED$"):
            adapter.discover_models(connection("CUSTOM", base_url="https://generativelanguage.googleapis.com/v1beta/openai"),
                                    TEST_CREDENTIAL)


def test_google_reason_through_real_transport_reaches_details() -> None:
    opener, adapter = _google_http_error_adapter("SOME_OTHER_REASON")
    with patch("urllib.request.build_opener", return_value=opener()):
        with pytest.raises(AdapterError, match="^PROVIDER_CONNECTION_FAILED$") as captured:
            adapter.discover_models(connection("CUSTOM", base_url="https://generativelanguage.googleapis.com/v1beta/openai"),
                                    TEST_CREDENTIAL)
    assert captured.value.details == {"upstream_status": 400, "upstream_status_text": "INVALID_ARGUMENT",
                                      "upstream_reason": "SOME_OTHER_REASON"}
    assert TEST_CREDENTIAL not in repr(captured.value.details)


class _ImageModelTransport:
    """목록에는 image-x가 있고, 글 생성 요청에는 image-x만 503을 돌려준다."""

    def __init__(self, *, listed=("text-a", "image-x"), probe_status=503):
        self.listed, self.probe_status, self.requests = listed, probe_status, []

    def request(self, method, url, headers, body, timeout_seconds, *, follow_redirects):
        self.requests.append((method, url, body["model"] if body else None))
        if method == "GET" and url.endswith("/models"):
            return TransportResponse(200, {"data": [{"id": item, "object": "model"} for item in self.listed]})
        if body and body["model"] == "image-x":
            return TransportResponse(self.probe_status, {"error": {"code": "x"}})
        return TransportResponse(200, {"choices": [{"message": {"content": "ready"}}]})


def test_listed_model_that_fails_text_probe_is_kept_without_text_capability() -> None:
    from daon2_user_api.provider_connection_adapters import verify_models_or_listed

    adapter = AdapterRegistry(_ImageModelTransport()).adapter("CUSTOM", "openai_compatible")
    models = verify_models_or_listed(adapter, connection("CUSTOM", base_url="https://models.example/v1"),
                                     TEST_CREDENTIAL, ("text-a", "image-x"))
    assert [(item.model_id, item.reported_capabilities) for item in models] == [
        ("text-a", ("text_generation",)), ("image-x", ()),
    ]


def test_unlisted_model_that_fails_text_probe_still_fails() -> None:
    from daon2_user_api.provider_connection_adapters import verify_models_or_listed

    adapter = AdapterRegistry(_ImageModelTransport(listed=("text-a",))).adapter("CUSTOM", "openai_compatible")
    with pytest.raises(AdapterError, match="^PROVIDER_CATALOG_UNAVAILABLE$") as captured:
        verify_models_or_listed(adapter, connection("CUSTOM", base_url="https://models.example/v1"),
                                TEST_CREDENTIAL, ("text-a", "image-x"))
    assert captured.value.details["model_id"] == "image-x"


def test_rejected_key_on_text_probe_is_never_hidden_by_listing() -> None:
    from daon2_user_api.provider_connection_adapters import verify_models_or_listed

    adapter = AdapterRegistry(_ImageModelTransport(probe_status=401)).adapter("CUSTOM", "openai_compatible")
    with pytest.raises(AdapterError, match="^PROVIDER_AUTHENTICATION_FAILED$"):
        verify_models_or_listed(adapter, connection("CUSTOM", base_url="https://models.example/v1"),
                                TEST_CREDENTIAL, ("text-a", "image-x"))


def test_listed_unprobed_image_model_saved_with_image_generation() -> None:
    from daon2_user_api.provider_connection_adapters import verify_models_or_listed

    class Transport(_ImageModelTransport):
        def request(self, method, url, headers, body, timeout_seconds, *, follow_redirects):
            if body and body["model"] == "gemini-3-pro-image":
                return TransportResponse(200, {"unexpected": "shape"})  # 챗 응답 모양이 아님
            return super().request(method, url, headers, body, timeout_seconds, follow_redirects=follow_redirects)

    transport = Transport(listed=("text-a", "gemini-3-pro-image", "image-x"))
    adapter = AdapterRegistry(transport).adapter("CUSTOM", "openai_compatible")
    models = verify_models_or_listed(adapter, connection("CUSTOM", base_url="https://models.example/v1"),
                                     TEST_CREDENTIAL, ("text-a", "gemini-3-pro-image", "image-x"))
    assert [(item.model_id, item.reported_capabilities) for item in models] == [
        ("text-a", ("text_generation",)), ("gemini-3-pro-image", ("image_generation",)), ("image-x", ()),
    ]
