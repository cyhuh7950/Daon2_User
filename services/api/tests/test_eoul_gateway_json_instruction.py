"""Eoul Gateway는 JSON 스키마 기능이 확인된 모델에만 response_format을 보내 준다(확인 전이면 403 CAPABILITY_MISMATCH).

그래서 Eoul로 보낼 때만 답 형식을 시스템 지시문에 적는다. 다른 공급자로 보내는 본문은 그대로다.
"""
from __future__ import annotations

import json
from types import SimpleNamespace

import pytest

from daon2_user_api.document_index_postgres import IndexedEvidenceChunk
from daon2_user_api.openai_chat import openai_chat_payload
from daon2_user_api.pdf_text_understanding import PdfTextDocumentAdapter
from daon2_user_api.question_answering_service import QuestionAdapterRegistry
from daon2_user_api.studio_text_generation import StudioPrompt, StudioTextGenerator
from daon2_user_api.text_document_understanding import OpenAICompatibleTextDocumentAdapter
from daon2_user_api.workspace_model_defaults import ResolvedModel

import test_pdf_text_understanding as pdf_case
import test_text_document_understanding as text_case

URL = "https://gateway.example.com/v1/chat/completions"
SCHEMA = {"type": "object", "properties": {"answer": {"type": "string"}}, "required": ["answer"]}
FORMAT = {"type": "json_schema", "json_schema": {"name": "a", "strict": True, "schema": SCHEMA}}


def payload() -> dict[str, object]:
    return {"model": "m", "max_tokens": 64, "response_format": FORMAT,
            "messages": [{"role": "system", "content": "규칙"}, {"role": "user", "content": "질문"}]}


def model(provider: str) -> ResolvedModel:
    return ResolvedModel("c", provider, "m", "text_generation", "https://gateway.example.com/v1", 1, 1, 1,
                         "external_api", "gateway", False, bytearray(b"synthetic-key"))


class Transport:
    def __init__(self, content: object) -> None:
        self.content = content if isinstance(content, str) else json.dumps(content, ensure_ascii=False)
        self.calls: list[tuple[str, dict[str, object]]] = []

    def post_json(self, *, url, api_key, payload, timeout_seconds):  # type: ignore[no-untyped-def]
        self.calls.append((url, payload))
        return {"model": "m", "choices": [{"finish_reason": "stop", "message": {"content": self.content}}]}


def assert_instruction_only(sent: dict[str, object], *keys: str) -> None:
    assert "response_format" not in sent
    system = sent["messages"][0]  # type: ignore[index]
    assert system["role"] == "system"
    for key in keys:
        assert f'"{key}"' in system["content"]


def test_schema_moves_into_the_system_message_for_eoul() -> None:
    original = payload()
    sent = openai_chat_payload(URL, original, provider_code="EOUL_GATEWAY")
    assert_instruction_only(sent, "answer")
    assert sent["messages"][0]["content"].startswith("규칙")
    assert sent["messages"][1:] == [{"role": "user", "content": "질문"}]
    assert sent["max_tokens"] == 64
    assert original == payload(), "원래 요청 본문은 바꾸지 않는다"


def test_system_message_is_added_when_there_is_none() -> None:
    body = {**payload(), "messages": [{"role": "user", "content": "질문"}]}
    sent = openai_chat_payload(URL, body, provider_code="EOUL_GATEWAY")
    assert_instruction_only(sent, "answer")
    assert sent["messages"][1:] == [{"role": "user", "content": "질문"}]


@pytest.mark.parametrize("provider", [None, "UPSTAGE", "CUSTOM", "MEDIA_BRIDGE", "OMNIROUTE"])
def test_other_providers_keep_response_format(provider: str | None) -> None:
    assert openai_chat_payload(URL, payload(), provider_code=provider) == payload()


def test_eoul_payload_without_schema_is_unchanged() -> None:
    body = {"model": "m", "messages": [{"role": "user", "content": "질문"}]}
    assert openai_chat_payload(URL, body, provider_code="EOUL_GATEWAY") == body


EVIDENCE = (IndexedEvidenceChunk("c1", "source-a", "version-a", 1, "휴가 신청은 사용일 5일 전까지 한다.", "span-1"),)
GROUNDED = {"answer": "휴가 신청은 사용일 5일 전까지 합니다.", "cited_chunk_ids": ["c1"], "insufficient": False}


def ask(provider: str, content: object):  # type: ignore[no-untyped-def]
    transport = Transport(content)
    registry = QuestionAdapterRegistry()
    prepared = registry.prepare(model(provider), EVIDENCE, "휴가는 며칠 전까지 신청하나요?", "trace", transport)
    return transport, lambda: registry.generate_prepared(prepared)


def test_question_goes_to_eoul_without_response_format() -> None:
    transport, run = ask("EOUL_GATEWAY", GROUNDED)
    assert run().cited_chunk_ids == ("c1",)
    assert transport.calls[0][0] == URL
    assert_instruction_only(transport.calls[0][1], "answer", "cited_chunk_ids", "insufficient")


def test_question_answer_in_a_code_fence_is_read_for_eoul() -> None:
    _, run = ask("EOUL_GATEWAY", "```json\n" + json.dumps(GROUNDED, ensure_ascii=False) + "\n```")
    assert run().answer == GROUNDED["answer"]


@pytest.mark.parametrize("broken", [
    {**GROUNDED, "insufficient": "false"}, {**GROUNDED, "cited_chunk_ids": "c1"}, {"answer": "값"}, "형식이 아닌 글",
])
def test_question_answer_with_wrong_shape_is_rejected_for_eoul(broken: object) -> None:
    """형식을 강제하지 않으므로 "false" 같은 글자를 참으로 읽지 않게 값의 종류까지 확인한다."""
    _, run = ask("EOUL_GATEWAY", broken)
    with pytest.raises(ValueError, match="TEXT_GENERATION_RESPONSE_INVALID"):
        run()


def test_general_conversation_goes_to_eoul_without_response_format() -> None:
    transport = Transport({"answer": "안녕하세요."})
    registry = QuestionAdapterRegistry()
    prepared = registry.prepare_general(model("EOUL_GATEWAY"), "안녕", "trace", transport)
    assert registry.generate_general(prepared).answer == "안녕하세요."
    assert_instruction_only(transport.calls[0][1], "answer")


def test_question_to_upstage_keeps_response_format() -> None:
    transport = Transport(GROUNDED)
    selected = ResolvedModel("c", "UPSTAGE", "m", "text_generation", "https://api.upstage.ai/v1", 1, 1, 1,
                             "external_api", "provider", True, bytearray(b"synthetic-key"))
    registry = QuestionAdapterRegistry()
    registry.generate_prepared(registry.prepare(selected, EVIDENCE, "질문입니다", "trace", transport))
    assert "response_format" in transport.calls[0][1]


@pytest.mark.parametrize("provider", ["EOUL_GATEWAY", "MEDIA_BRIDGE"])
def test_studio_call(provider: str) -> None:
    transport = Transport({"answer": "값"})
    generator = StudioTextGenerator(None, SimpleNamespace(), transport=transport)
    prompt = StudioPrompt(system="규칙", user="자료", json_schema=SCHEMA, max_output_tokens=100,
                          prompt_version="v1", schema_name="a")
    assert generator._call(model(provider), "EG", prompt).data == {"answer": "값"}  # noqa: SLF001
    if provider == "EOUL_GATEWAY":
        assert_instruction_only(transport.calls[0][1], "answer")
    else:
        assert "response_format" in transport.calls[0][1]


@pytest.mark.parametrize("provider", ["EOUL_GATEWAY", "UPSTAGE"])
def test_text_layer_document_call(provider: str) -> None:
    transport = pdf_case.Transport(pdf_case.reply())
    PdfTextDocumentAdapter(transport).understand(
        pdf_case.stored(pdf_case.pdf(pdf_case.FIRST, pdf_case.SECOND)), pdf_case.model(provider=provider),
        pdf_case.CONTEXT, authorize_egress=lambda size: None)
    if provider == "EOUL_GATEWAY":
        assert_instruction_only(transport.calls[0][1], "title", "summary", "key_facts")
    else:
        assert "response_format" in transport.calls[0][1]


@pytest.mark.parametrize("provider", ["EOUL_GATEWAY", "UPSTAGE"])
def test_text_document_call(provider: str) -> None:
    document = text_case._document()  # noqa: SLF001
    line = next(item for item in document.content.decode("utf-8").splitlines() if item.strip())
    transport = Transport({"title": "제목", "summary": "요약", "key_facts": [line]})
    OpenAICompatibleTextDocumentAdapter(transport).understand(document, model(provider), text_case._context())  # noqa: SLF001
    if provider == "EOUL_GATEWAY":
        assert_instruction_only(transport.calls[0][1], "title", "summary", "key_facts")
    else:
        assert "response_format" in transport.calls[0][1]
