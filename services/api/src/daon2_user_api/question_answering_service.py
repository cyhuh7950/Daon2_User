"""Application service for immutable multi-source grounded question runs."""

from __future__ import annotations

from contextlib import contextmanager
import copy
import json
import logging
import hashlib
import re
import threading
import time
import unicodedata
from itertools import zip_longest
from dataclasses import dataclass, replace
from typing import ContextManager, Mapping, Protocol, cast

from .answer_process import blocked_answer_process, build_answer_process, policy_ref
from .cloud_storage import CloudDatabaseError
from .data_canon import canonical_json_bytes
from .mcp_connections import McpConnectionError
from .question_mcp import related
from .document_processing import DocumentProcessingContext
from .question_answerability import (
    ANSWERABLE, DOCUMENT_AGAIN_RULE, DOCUMENT_REASON, DOCUMENT_SOURCE_RULE, EXCLUDED_PAGE_REASON, EXTRACT_SYSTEM, FAILED, GUARD_FAILED_NOTICE, JUDGED_ANSWER_RULE, MISSING, MISSING_ANSWER_RULE, NO_BASIS, NO_BASIS_ANSWER_RULE, NO_BASIS_NOTICE, PROCEDURE_ANSWER_RULE, PROCEDURE_REASON, Extraction, Verdict, answer_guard, discarded_because, shown_document_answer, strip_dangling_citation_key, GatedEvidence, PreCallNotAllowed, extraction_prompt, failed, parse_extraction, is_procedure_question, pending_questions, reply_rows, standalone_question, withdrawal_period_answer,
)
from .question_parts import PART_RULE, confirmed_part_answer, covered_parts, evidence_lines, quoted_evidence
from .question_external_evidence import (
    ANSWER_FORMAT_RULE, PLAN_OUTPUT_TOKENS, PRIORITY_RULE, ExternalEvidence, ExternalEvidenceError, MCP_ORIGIN, MCP_RULE, answer_retry_rule, append_system_rule, build_plan_prompt, replace_system_rule, run_planned, system_text,
    default_requests, evidence_shares, merge_evidence, parse_plan, rewrite_plan_payload, FACTS_SYSTEM, build_facts_prompt, parse_facts,
)
from .question_authoring_guide import PROPOSAL_GUIDE, is_proposal_request
from .operations_telemetry import reported_cost_from_usage
from .model_selection import default_grounded_reasoning_level
from .question_cited_headings import on_subject_citations
from .question_broken_words import BROKEN_WORD_RULE, has_broken_word
from .question_followup import question_for_answer, question_for_search, refers_back
from .document_coverage import CANNOT_ANSWER, COVERAGE_RULE, asked_pages, copied_note, copied_partial, copied_refusal, only_refusal, page_refusal, points_at_same_page, process_rows, refusal, scope_note, without_absence
from .document_index_postgres import IndexedEvidenceChunk
from .document_understanding_adapter import DocumentUnderstandingError, _evidence_anchors
from .question_answering import (
    AnthropicMessagesTextGenerationAdapter, EoulGatewayTextGenerationAdapter,
    GeneralConversationRequest, GroundedQuestionRequest, GroundedTextResult, TextGenerationTransport,
    OllamaTextGenerationAdapter, OpenAICompatibleTextGenerationAdapter,
    TextModelSelection, UnsupportedValues,
    _append_provider_path, cited_anchors, drop_leaked_fields, name_leaked_ids,
)
from .question_answering_postgres import (
    PostgresQuestionAnsweringRepository, QuestionContext, QuestionRepositoryError,
    StoredQuestionAnswer, OpenLawQuestionAccessError,
)
from .question_timing import FIRST_ANSWER, REWRITE, SEARCH, AnswerTiming, MeteredTransport, error_code
from .workspace_model_defaults import (
    ResolvedModel, WorkspaceModelContext, WorkspaceModelUnavailable,
)

# N08: 승인 근거 없음 뒤 문서로 답할 때 빼는 규칙 기록(계획 종류, 그리고 근거 제목 앞머리와 판본 칸 모양).
RULE_RECORD_KINDS = frozenset({"judgment", "ruleset"})
RULE_RECORD_TITLES = ("규칙 · ", "규칙 판정 · ")
_RULE_RECORD_VERSION = re.compile(r"(?:judgment-|answerability-|criterion-)?rev-\S*")


def _rule_record(item: ExternalEvidence) -> bool:
    """기존 규칙 근거 경로가 만든 규칙 기록인가. 제목만 보면 「규칙 · 」로 시작하는 올린 문서까지 빠지므로 판본 칸도 본다."""
    return (item.document_name or "").startswith(RULE_RECORD_TITLES) and bool(_RULE_RECORD_VERSION.fullmatch(item.document_version_id or ""))


_GENERAL_CONVERSATION_INTENTS = frozenset({
    "안녕", "안녕하세요", "반가워", "반갑습니다", "고마워", "고마워요", "감사합니다",
    "도움말", "daon 사용법 알려줘", "daon 사용법을 알려줘", "다온 사용법 알려줘",
    "다온 사용법을 알려줘", "이 제품 사용법 알려줘", "이 제품 사용법을 알려줘",
})


def _normalized_intent(value: str) -> str:
    normalized = unicodedata.normalize("NFKC", value)
    if normalized != value:
        return ""
    normalized = normalized.strip().casefold()
    normalized = re.sub(r"[.!?。！？]+$", "", normalized).strip()
    return re.sub(r"\s+", " ", normalized)


def is_general_conversation_intent(value: str) -> bool:
    return isinstance(value, str) and _normalized_intent(value) in _GENERAL_CONVERSATION_INTENTS


# 비서에게 하는 말(「뭘 할 수 있어」「누구야」「사용법」)은 짧은 말 전체가 그 말일 때만 일반 대화로 본다.
# 앞에는 인사·부름말(「안녕」「저기요」「너는」「Daon」) 두 개까지, 뒤에는 문장부호만 허용한다.
# 문장 일부만 보면 「청약을 철회할 수 있는 기간」「보험수익자는 누구인가요」「보험금 청구 좀 도와줘」 같은
# 지식 질문이 근거 없이 일반 대화로 답해진다(설계 27절).
_CHAT_LEAD = r"(?:(?:안녕\S*|저기요?|여보세요|너|넌|네가|니가|당신|daon|다온)(?:은|는|아|야|이|가|님)?[\s,.!?~]*){0,2}"
_CHAT_ASK = (
    r"(?:뭐|뭘|무엇을|무얼|어떤\s?(?:걸|것을?|게))\s?(?:할 수 있|도와\s?줄 수 있|해\s?줄 수 있|도와\s?줄|해\s?줘|하니|해)\S*"
    r"|할 수 있는\s?(?:게|거|것|일|기능)\S*(?:\s?(?:뭐|무엇)\S*)?"
    r"|(?:무슨|어떤) (?:일|도움)\S*\s?(?:해|하니|할 수 있|줄 수 있|해\s?줄 수 있|돼)\S*"
    r"|누구\S*|이름이 뭐\S*|자기소개\S*|도와줘\S*"
    r"|(?:(?:이 앱|앱|이 제품|제품|서비스|화면)\S*\s?)?(?:사용법|사용 방법|도움말)\S*(?:\s?(?:알려|보여)\S*)?"
    r"|(?:(?:이거|이건|이 제품|이 앱|앱|daon|다온)\S*\s?)?어떻게 (?:써|쓰|사용)\S*"
)
_CHAT_PATTERNS = re.compile(
    r"^(안녕\S*|하이|헬로|반가\S*|반갑\S*|ㅎㅇ|hello|hi|hey|고마워\S*|고맙\S*|감사\S*|수고\S*|잘\s?가\S*)[\s,.!?~]*$"
    rf"|^{_CHAT_LEAD}(?:{_CHAT_ASK})[\s,.!?~]*$",
    re.IGNORECASE,
)


def is_chat_question(value: str) -> bool:
    """지식 질문이 아닌 일반 대화(인사·감사·할 수 있는 일·사용법)인가. 소스 없이 모델이 답해도 되는 범위다."""
    if not isinstance(value, str):
        return False
    text = unicodedata.normalize("NFKC", value).strip()
    return is_general_conversation_intent(value) or (0 < len(text) <= 80 and _CHAT_PATTERNS.search(text) is not None)


def question_request_fingerprint(
    context: QuestionContext, *, run_id: str, idempotency_key: str,
    request_payload: Mapping[str, object],
) -> str:
    """Bind replay only to the safe logical request and its exact scoped identity."""
    return "sha256:" + hashlib.sha256(canonical_json_bytes({
        "tenant_id": context.tenant_id,
        "workspace_id": context.workspace_id,
        "notebook_id": context.notebook_id,
        "actor_id": context.actor_id,
        "run_id": run_id,
        "idempotency_key": idempotency_key,
        "request": dict(request_payload),
    })).hexdigest()
class CredentialResolver(Protocol):
    def resolve(self, provider_code: str) -> str: ...


class WorkspaceModelResolver(Protocol):
    def resolve(
        self, context: WorkspaceModelContext, capability: str,
    ) -> ContextManager[ResolvedModel]: ...


class DocumentIndexPort(Protocol):
    def search(self, context: DocumentProcessingContext, **kwargs): ...  # type: ignore[no-untyped-def]


class QuestionEgressPort(Protocol):
    def authorize(self, context: QuestionContext, **kwargs): ...  # type: ignore[no-untyped-def]


# 추론 수준이 높은 답은 1분을 넘기도 한다. 모델 앞단 중계 서버(115초)가 먼저 끊도록 그보다 길게 둔다.
ANSWER_TIMEOUT_SECONDS = 120.0
ANSWER_TOTAL_SECONDS = 180.0  # 다시 쓰기까지 합친 시간
# 자료 찾기부터 답까지 요청 전체의 시간. 앞단의 제한(앱 중계 240초, 화면 300초)보다 먼저 끝나 진짜 이유를 알리게 한다.
REQUEST_TOTAL_SECONDS = 230.0
REQUEST_CALLS_KEPT_SECONDS = 1800.0  # 비밀번호 확인이 늦어져도 그 전에 부른 모델 호출을 이 질문에 함께 센다
_answer_clock = time.monotonic


def _within_answer_time(prepared, deadline: float):  # type: ignore[no-untyped-def]
    """답 호출은 마감까지 남은 만큼만 기다린다. 제한 시간이 없는 로컬 모델은 그대로 둔다."""
    limit = getattr(getattr(prepared, "adapter", None), "_timeout_seconds", None)
    if limit is None:
        return prepared
    adapter = copy.copy(prepared.adapter)
    adapter._timeout_seconds = max(1.0, min(limit, deadline - _answer_clock()))
    return replace(prepared, adapter=adapter)


class _PlanCallRecorder:
    """Run 생성 전의 자료 계획 호출을 나중에 비용 장부에 올리려고 URL·요청·응답만 잠시 들고 있는다. 자격은 보관하지 않는다."""

    def __init__(self, transport: TextGenerationTransport) -> None:
        self._transport = transport
        self.call: tuple[str, object, object] | None = None

    def post_json(self, *, url, api_key, payload, timeout_seconds):  # type: ignore[no-untyped-def]
        response = self._transport.post_json(url=url, api_key=api_key, payload=payload, timeout_seconds=timeout_seconds)
        self.call = (url, payload, response)
        return response

    def __getattr__(self, name):  # type: ignore[no-untyped-def]
        return getattr(self._transport, name)


_RECORDED_PLAN_CALL = "plan-call-already-sent"  # 다시 전송하지 않으므로 실제 자격이 필요 없다


class _RecordedPlanResponse:
    """이미 끝난 계획 호출의 응답을 돌려준다. 다시 전송하지 않는다."""

    def __init__(self, response) -> None:  # type: ignore[no-untyped-def]
        self._response = response

    def post_json(self, *, url, api_key, payload, timeout_seconds):  # type: ignore[no-untyped-def]
        return self._response


class QuestionAdapterRegistry:
    """Selects the grounded generator; local fixture is explicit and never calls a provider."""

    @staticmethod
    def _validate_custom_adapter_type(selection: ResolvedModel) -> None:
        if selection.provider_code == "CUSTOM" and selection.adapter_type not in {
            "", "CUSTOM", "openai_compatible", "anthropic_compatible",
        }:
            raise ValueError("TEXT_PROVIDER_UNAVAILABLE")

    @dataclass(frozen=True, slots=True)
    class Prepared:
        request: GroundedQuestionRequest | GeneralConversationRequest
        selection: object
        adapter: object
        provider_payload: dict[str, object]

    def prepare(
        self, selection: ResolvedModel, evidence, question: str, trace_id: str,  # type: ignore[no-untyped-def]
        transport: TextGenerationTransport,
    ) -> "QuestionAdapterRegistry.Prepared":
        request = GroundedQuestionRequest(question.strip(), evidence, trace_id)
        self._validate_custom_adapter_type(selection)
        if selection.provider_code == "OLLAMA":
            adapter = OllamaTextGenerationAdapter(transport=transport)
            return self.Prepared(request, selection, adapter, adapter.provider_payload(request, selection))
        if selection.provider_code == "OMNIROUTE":
            adapter = _OmniRouteTextGenerationAdapter(
                transport=transport, api_key=cast(str, selection.credential_text()), timeout_seconds=ANSWER_TIMEOUT_SECONDS,
            )
            return self.Prepared(request, selection, adapter, adapter.provider_payload(request, selection))
        if selection.provider_code not in {
            "GROQ", "MISTRAL", "UPSTAGE", "OPENROUTER", "EOUL_GATEWAY", "CUSTOM",
        }:
            raise ValueError("TEXT_PROVIDER_UNAVAILABLE")
        api_key = selection.credential_text(required=selection.provider_code != "CUSTOM")
        adapter_type = (
            AnthropicMessagesTextGenerationAdapter
            if selection.provider_code == "CUSTOM" and selection.adapter_type == "anthropic_compatible"
            else EoulGatewayTextGenerationAdapter if selection.provider_code == "EOUL_GATEWAY"
            else OpenAICompatibleTextGenerationAdapter
        )
        external_adapter = adapter_type(
            transport=transport, api_key=api_key, timeout_seconds=ANSWER_TIMEOUT_SECONDS,
        )
        return self.Prepared(
            request,
            selection,
            external_adapter,
            external_adapter.provider_payload(request, selection),
        )

    def generate_prepared(self, prepared: "QuestionAdapterRegistry.Prepared") -> GroundedTextResult:
        return prepared.adapter.generate(  # type: ignore[attr-defined]
            prepared.request, prepared.selection, provider_payload=prepared.provider_payload,
        )

    def prepare_general(
        self, selection: ResolvedModel, question: str, trace_id: str,
        transport: TextGenerationTransport,
    ) -> "QuestionAdapterRegistry.Prepared":
        request = GeneralConversationRequest(question.strip(), trace_id)
        self._validate_custom_adapter_type(selection)
        if selection.provider_code == "OLLAMA":
            adapter = OllamaTextGenerationAdapter(transport=transport)
        elif selection.provider_code == "OMNIROUTE":
            adapter = _OmniRouteTextGenerationAdapter(
                transport=transport, api_key=cast(str, selection.credential_text()),
            )
        elif selection.provider_code in {
            "GROQ", "MISTRAL", "UPSTAGE", "OPENROUTER", "EOUL_GATEWAY", "CUSTOM",
        }:
            adapter_type = (
                AnthropicMessagesTextGenerationAdapter
                if selection.provider_code == "CUSTOM" and selection.adapter_type == "anthropic_compatible"
                else EoulGatewayTextGenerationAdapter if selection.provider_code == "EOUL_GATEWAY"
                else OpenAICompatibleTextGenerationAdapter
            )
            adapter = adapter_type(
                transport=transport, api_key=selection.credential_text(required=selection.provider_code != "CUSTOM"),
            )
        else:
            raise ValueError("TEXT_PROVIDER_UNAVAILABLE")
        return self.Prepared(
            request, selection, adapter, adapter.general_provider_payload(request, selection),
        )

    def generate_general(self, prepared: "QuestionAdapterRegistry.Prepared") -> GroundedTextResult:
        return prepared.adapter.generate_general(  # type: ignore[attr-defined]
            prepared.request, prepared.selection, provider_payload=prepared.provider_payload,
        )


class _OmniRouteTextGenerationAdapter(OpenAICompatibleTextGenerationAdapter):
    """Single-attempt OpenAI Responses adapter for the OmniRoute gateway."""

    @staticmethod
    def _url(selection: ResolvedModel) -> str:
        return _append_provider_path(selection.base_url, "/v1/responses")

    @staticmethod
    def _with_json_instruction(messages, schema):  # type: ignore[no-untyped-def]
        """라우터(auto)는 text.format(JSON 스키마)을 강제하지 않을 수 있어, 같은 요구를 시스템 지시에도 적는다."""
        instruction = (
            "\n\nReturn ONLY one JSON object that matches this JSON Schema. No markdown, code fences or text outside the JSON. "
            "JSON Schema:\n" + canonical_json_bytes(schema).decode("utf-8")
        )
        out = [dict(message) for message in messages]
        for message in out:
            if message.get("role") == "system" and isinstance(message.get("content"), str):
                message["content"] += instruction
                break
        return out

    @classmethod
    def provider_payload(cls, request, selection):  # type: ignore[no-untyped-def]
        chat = super().provider_payload(request, selection)
        schema = cast(dict[str, object], chat["response_format"])["json_schema"]
        return {
            "model": selection.model_id, "input": cls._with_json_instruction(chat["messages"], schema),
            "text": {"format": schema},
        }

    @classmethod
    def general_provider_payload(cls, request, selection):  # type: ignore[no-untyped-def]
        chat = super().general_provider_payload(request, selection)
        schema = cast(dict[str, object], chat["response_format"])["json_schema"]
        return {
            "model": selection.model_id, "input": cls._with_json_instruction(chat["messages"], schema),
            "text": {"format": schema},
        }

    def _call(self, selection: ResolvedModel, payload: dict[str, object]) -> dict[str, object]:
        return self._transport.post_json(
            url=self._url(selection), api_key=self._api_key, payload=payload,
            timeout_seconds=self._timeout_seconds,
        )

    @staticmethod
    def _parsed(response: Mapping[str, object]) -> dict[str, object]:
        raw = response.get("output_text")
        try:
            value = json.loads(raw) if isinstance(raw, str) else raw
        except json.JSONDecodeError:
            # 라우터가 JSON 스키마를 강제하지 않고 코드 펜스·설명을 덧붙이는 경우: 가장 바깥 JSON 객체만 꺼낸다.
            start, end = (raw.find("{"), raw.rfind("}")) if isinstance(raw, str) else (-1, -1)
            try:
                value = json.loads(raw[start:end + 1]) if 0 <= start < end else None
            except json.JSONDecodeError:
                value = None
            if value is None:
                raise ValueError("TEXT_GENERATION_RESPONSE_INVALID") from None
        if not isinstance(value, dict):
            raise ValueError("TEXT_GENERATION_RESPONSE_INVALID")
        return cast(dict[str, object], value)

    def generate_general(self, request, selection, *, provider_payload=None):  # type: ignore[no-untyped-def]
        response = self._call(
            selection, provider_payload or self.general_provider_payload(request, selection),
        )
        try:
            parsed = self._parsed(response)
        except ValueError:
            # 일반 대화는 JSON이 아니어도 본문 텍스트 자체를 답으로 쓴다(라우터가 스키마를 강제하지 않는 경우).
            text = response.get("output_text")
            if not isinstance(text, str) or not text.strip():
                raise
            parsed = {"answer": text}
        if set(parsed) != {"answer"}:
            raise ValueError("TEXT_GENERATION_RESPONSE_INVALID")
        answer = str(parsed["answer"]).strip()
        if not answer or len(answer) > 8_000:
            raise ValueError("TEXT_GENERATION_RESPONSE_INVALID")
        return GroundedTextResult(answer, (), False, {})

    @staticmethod
    def _log_unreadable(kind: str, response: Mapping[str, object], parsed: object = None) -> None:
        """OmniRoute 응답을 읽지 못한 이유와 모양만 남긴다(값·글은 남기지 않음). 칸 이름은 영문 소문자·밑줄만."""
        raw = response.get("output_text") if isinstance(response, Mapping) else None
        def names(value: object) -> str:
            if not isinstance(value, Mapping):
                return "-"
            safe = sorted(key for key in value if isinstance(key, str) and re.fullmatch(r"[a-z_]{1,30}", key))
            return ",".join(safe[:12]) or "-"
        logging.getLogger(__name__).warning(
            "omniroute_response_invalid kind=%s output_text=%s chars=%d response_keys=%s parsed_type=%s parsed_keys=%s",
            kind, type(raw).__name__, len(raw) if isinstance(raw, str) else -1, names(response),
            type(parsed).__name__, names(parsed))

    def generate(self, request, selection, *, provider_payload=None):  # type: ignore[no-untyped-def]
        response = self._call(selection, provider_payload or self.provider_payload(request, selection))
        try:
            parsed = self._parsed(response)
        except ValueError:
            raw = response.get("output_text") if isinstance(response, Mapping) else None
            kind = "no_output_text" if not isinstance(raw, str) else "not_object" if raw.strip().startswith("[") else "not_json"
            self._log_unreadable(kind, response)
            raise
        try:
            answer = str(parsed["answer"]).strip()
            cited = tuple(str(item) for item in cast(list[object], parsed["cited_chunk_ids"]))
            insufficient = bool(parsed["insufficient"])
        except (KeyError, TypeError):
            self._log_unreadable("missing_keys", response, parsed)
            raise ValueError("TEXT_GENERATION_RESPONSE_INVALID") from None
        # 기본 경로와 같은 근거 검증·보정(N1-B01·B08·B14)과 실패 이유 로그를 쓴다.
        return self._grounded_result(request, answer, cited, insufficient, {}, response.get("usage") if isinstance(response, Mapping) else None)


class QuestionAnsweringError(RuntimeError):
    def __init__(self, code: str, *, status: int = 400, retryable: bool = False) -> None:
        self.code = code
        self.status = status
        self.retryable = retryable
        # 외부 전송 차단 오류에만 싣는 답변 과정 블록(N1-1). 응답의 error.details.process로 나간다.
        self.process: Mapping[str, object] | None = None
        super().__init__(code)


@dataclass(frozen=True, slots=True)
class PreparedQuestionAuthorization:
    selection: object
    provider_payload: bytes
    evidence_count: int
    # 답변 과정의 scope·evidence·model 초안. 질문 경로의 정책 차단 오류에 blocked 블록으로 싣는다.
    process_draft: Mapping[str, object] | None = None


class _QaMediaBridgeDiagnosticAdapter(OpenAICompatibleTextGenerationAdapter):
    """Transient, exact-QA response structure only; never retain response values."""
    _repair_insufficient_with_citation = False
    _reconcile_citations = False

    _INSUFFICIENT_ANSWER = "선택한 원문 근거에 질문에 답할 정보가 없습니다."
    _RESULT_SCHEMA = {
        "type": "object", "properties": {"result": {"anyOf": [
            {"type": "object", "properties": {
                "answer": {"type": "string", "enum": [_INSUFFICIENT_ANSWER]},
                "cited_chunk_ids": {"type": "array", "items": {"type": "string"}, "maxItems": 0},
                "insufficient": {"type": "boolean", "enum": [True]},
            }, "required": ["answer", "cited_chunk_ids", "insufficient"], "additionalProperties": False},
            {"type": "object", "properties": {
                "answer": {"type": "string"},
                "cited_chunk_ids": {"type": "array", "items": {"type": "string"}, "minItems": 1},
                "insufficient": {"type": "boolean", "enum": [False]},
            }, "required": ["answer", "cited_chunk_ids", "insufficient"], "additionalProperties": False},
        ]}}, "required": ["result"], "additionalProperties": False,
    }

    def __init__(
        self, *, transport: TextGenerationTransport, api_key: str | None,
        timeout_seconds: float,
        evidence: tuple[IndexedEvidenceChunk, ...] | None,
    ) -> None:
        super().__init__(transport=transport, api_key=api_key, timeout_seconds=timeout_seconds)
        self._diagnostic_evidence = evidence

    def _grounding_failure(self, parsed: object) -> str:
        # Diagnostic only: the inherited generate() still executes its original
        # parser and validator. Use its actual request evidence, not masked wire text.
        if self._diagnostic_evidence is None:
            return "not_grounded"
        try:
            value = cast(dict[str, object], parsed)
            answer = str(value["answer"]).strip()
            cited = tuple(str(item) for item in cast(list[object], value["cited_chunk_ids"]))
            insufficient = bool(value["insufficient"])
        except (KeyError, IndexError, TypeError):
            return "response_invalid"
        if not answer:
            return "answer_empty"
        if len(answer) > 8_000:
            return "answer_too_long"
        if len(cited) != len(set(cited)):
            return "duplicate_citation"
        if not set(cited).issubset({item.chunk_id for item in self._diagnostic_evidence}):
            return "unknown_citation"
        if insufficient and cited:
            return "insufficient_with_citations"
        if not insufficient and not cited:
            return "sufficient_without_citations"
        if not _evidence_anchors(answer).issubset(cited_anchors(item.text for item in self._diagnostic_evidence if item.chunk_id in set(cited))):
            return "unsupported_anchor"
        return "none"

    @staticmethod
    def _shape(value: object) -> str:
        if value is None:
            return "null"
        if isinstance(value, bool):
            return "boolean"
        if isinstance(value, str):
            return "string"
        if isinstance(value, dict):
            return "object"
        if isinstance(value, list):
            return "array"
        if isinstance(value, (int, float)):
            return "number"
        return "other"

    @staticmethod
    def _count(value: object) -> int:
        return value if type(value) is int and 0 <= value <= 2_147_483_647 else -1

    def _post(self, selection, payload):  # type: ignore[no-untyped-def]
        request_bytes = len(json.dumps(payload, separators=(",", ":")).encode("utf-8"))
        if request_bytes > 65536:
            logging.getLogger(__name__).warning(
                "s18_media_bridge_structure cap=%d request_bytes=%d response_type=not_sent",
                self._count(payload.get("max_tokens")), request_bytes,
            )
            raise ValueError("TEXT_GENERATION_FAILED")
        try:
            response = super()._post(selection, payload)
        except Exception:
            logging.getLogger(__name__).warning(
                "s18_media_bridge_structure cap=%d request_bytes=%d response_type=unavailable",
                self._count(payload.get("max_tokens")), request_bytes,
            )
            raise
        choices = response.get("choices") if isinstance(response, dict) else None
        first = choices[0] if isinstance(choices, list) and choices else None
        message = first.get("message") if isinstance(first, dict) else None
        content = message.get("content") if isinstance(message, dict) else None
        reason = first.get("finish_reason") if isinstance(first, dict) else None
        finish = (reason if isinstance(reason, str) and reason in {
            "stop", "length", "tool_calls", "content_filter", "function_call",
        } else "none" if reason is None else "other")
        parsed = content
        json_ok = False
        if isinstance(content, str):
            try:
                parsed = json.loads(content)
                json_ok = True
            except (ValueError, RecursionError):
                parsed = None
        envelope_valid = True
        if self._diagnostic_evidence is not None:
            inner = parsed.get("result") if isinstance(parsed, dict) else None
            envelope_valid = bool(
                isinstance(parsed, dict) and set(parsed) == {"result"}
                and isinstance(inner, dict) and set(inner) == {"answer", "cited_chunk_ids", "insufficient"}
                and isinstance(inner["answer"], str)
                and isinstance(inner["cited_chunk_ids"], list)
                and all(isinstance(item, str) for item in inner["cited_chunk_ids"])
                and type(inner["insufficient"]) is bool
            )
            parsed = inner
        usage = response.get("usage") if isinstance(response, dict) else None
        usage = usage if isinstance(usage, dict) else {}
        parsed_object = parsed if isinstance(parsed, dict) else {}
        answer = parsed_object.get("answer")
        cited = parsed_object.get("cited_chunk_ids")
        insufficient = parsed_object.get("insufficient")
        insufficient_answer_invalid = bool(
            self._diagnostic_evidence is not None and envelope_valid
            and insufficient is True and cited == [] and answer != self._INSUFFICIENT_ANSWER
        )
        # Every interpolated value is a fixed enum, bool, or bounded count.
        # No trace/input/model/credential/URL, arbitrary key, or exception text.
        logging.getLogger(__name__).warning(
            "s18_media_bridge_structure cap=%d request_bytes=%d response_type=%s choices_type=%s choices_count=%d "
            "finish_reason=%s message_type=%s content_type=%s content_chars=%d json_ok=%s json_type=%s "
            "answer_type=%s answer_chars=%d cited_count=%d insufficient_type=%s "
            "insufficient_value=%s failure_reason=%s "
            "prompt_tokens=%d completion_tokens=%d total_tokens=%d",
            self._count(payload.get("max_tokens")), request_bytes, self._shape(response), self._shape(choices),
            len(choices) if isinstance(choices, list) else -1, finish,
            self._shape(message), self._shape(content), len(content) if isinstance(content, str) else -1,
            json_ok, self._shape(parsed), self._shape(answer), len(answer) if isinstance(answer, str) else -1,
            len(cited) if isinstance(cited, list) else -1, self._shape(insufficient),
            insufficient if type(insufficient) is bool else "unknown",
            "response_invalid" if not envelope_valid else "insufficient_answer_invalid"
            if insufficient_answer_invalid else self._grounding_failure(parsed),
            self._count(usage.get("prompt_tokens")), self._count(usage.get("completion_tokens")),
            self._count(usage.get("total_tokens")),
        )
        if self._diagnostic_evidence is not None:
            if not envelope_valid or insufficient_answer_invalid:
                raise ValueError("TEXT_GENERATION_RESPONSE_INVALID")
            # Unwrap only the transport envelope. Do not repair answers/citations
            # or mutate the original response. Inherited generate() still applies
            # all grounding checks against the original request evidence.
            return {**response, "choices": [
                {**first, "message": {**message, "content": json.dumps(parsed)}},
                *choices[1:],
            ]}
        return response


EXTERNAL_EVIDENCE_REUSE_SECONDS = 180.0


@dataclass(frozen=True, slots=True)
class QuestionInputSource:
    origin: str
    context_item_id: str
    source_id: str
    source_version_id: str
    digest_sha256: str | None = None
    knowledge_registration_id: str | None = None

    def __post_init__(self) -> None:
        if self.origin not in {"raw_source", "daon_knowledge"}:
            raise QuestionAnsweringError("QUESTION_CONTEXT_INVALID")
        if not all((self.context_item_id, self.source_id, self.source_version_id)):
            raise QuestionAnsweringError("QUESTION_CONTEXT_INVALID")


@dataclass(frozen=True, slots=True)
class _FinalQuestionFailure:
    code: str
    selection: TextModelSelection
    authorization: Mapping[str, object]
    sources: tuple[QuestionInputSource, ...]
    actual_context_mode: str


def _with_both_costs(chosen: GroundedTextResult, first: GroundedTextResult, again: GroundedTextResult) -> GroundedTextResult:
    """어느 답을 쓰든 두 호출의 토큰과 공급자가 알려 준 비용을 합쳐 남긴다. 한쪽 비용을 모르면 비용은 모름으로 둔다."""
    usage = {key: first.usage.get(key, 0) + again.usage.get(key, 0) for key in {**first.usage, **again.usage}}
    costs, cost = (first.reported_cost, again.reported_cost), None
    if all(costs) and costs[0].currency == costs[1].currency:
        cost = reported_cost_from_usage({**usage, "cost": format(costs[0].amount + costs[1].amount, "f"), "currency": costs[0].currency})
    return replace(chosen, usage=usage, reported_cost=cost)


class QuestionAnsweringService:
    def __init__(
        self, model_resolver: WorkspaceModelResolver,
        repository: PostgresQuestionAnsweringRepository,
        document_index: DocumentIndexPort, credential_resolver: CredentialResolver,
        transport: TextGenerationTransport, egress: QuestionEgressPort,
        *, adapter_registry: QuestionAdapterRegistry | None = None,
        concurrent_wait_seconds: float = 2.0,
        concurrent_poll_seconds: float = 0.02,
        qa_structured_ollama_workspace_id: str = "",
        run_cost_sessions=None,
    ) -> None:
        self._model_resolver = model_resolver
        self._repository = repository
        self._document_index = document_index
        # Retained in the constructor until callers are migrated; credentials are
        # resolved exclusively from the selected encrypted connection.
        del credential_resolver
        self._egress = egress
        self._adapter_registry = adapter_registry or QuestionAdapterRegistry()
        self._concurrent_wait_seconds = max(0.0, concurrent_wait_seconds)
        self._concurrent_poll_seconds = max(0.001, concurrent_poll_seconds)
        self._qa_structured_ollama_workspace_id = qa_structured_ollama_workspace_id
        self._run_cost_sessions = run_cost_sessions
        self._transport = MeteredTransport(transport)  # 답을 버리거나 실패해도 모든 모델 호출을 센다
        self._customization_provider = None
        self._pre_calls = threading.local()  # 이 질문에서 답변 전 LLM을 실제로 불렀는지(답변 과정 표시용)
        self._external_cache: dict[tuple[str, ...], tuple[float, tuple[ExternalEvidence, ...], set[str]]] = {}
        self._mcp_cache: dict[tuple[str, ...], tuple[float, tuple[ExternalEvidence, ...], tuple[str, ...], bool]] = {}
        self._followup_turns: dict[tuple[str, ...], tuple[float, tuple[tuple[str, str], ...]]] = {}
        self._related_cache: dict[tuple[str, ...], tuple[float, frozenset[str], bool]] = {}
        self._external_lock = threading.Lock()
        self._request_started: dict[tuple[str, str, str, str], AnswerTiming] = {}  # 승인 확인부터 잰 시간. 답 쓸 시간을 정하고 단계별로 남긴다

    _timing_audit = None
    _mcp = None
    _external_search = None
    _external_planner = None
    _external_history = None
    _all_history = None
    _external_plan_audit = None
    _external_plan_dropped_audit = None
    _answerability_audit = None
    _answer_guard_audit = None
    _external_plan_calls: dict[tuple[str, ...], tuple[float, tuple[tuple[str, object, object], ...]]] | None = None

    def set_external_evidence(self, search, *, planner=None, history=None, plan_audit=None, plan_dropped_audit=None, answerability_audit=None,
                              answer_guard_audit=None) -> None:
        """search(context, question) -> 선택한 업무 패키지의 승인 근거. 설정하지 않으면 지금까지처럼 소스만 쓴다.

        planner를 주면 검색 전에 LLM에 필요한 자료를 묻고(WO-K4), history는 최근 대화, plan_audit은 그 전송 기록이다.
        """
        self._external_search = search
        self._external_planner = planner
        self._keep_history(history)
        self._external_plan_audit = plan_audit
        self._external_plan_dropped_audit = plan_dropped_audit
        self._answerability_audit = answerability_audit
        self._answer_guard_audit = answer_guard_audit  # 안전장치가 걸렸을 때만 부른다(종류·실행 번호·바꾼 답 종류)
        self._external_plan_calls = {}

    def set_timing_audit(self, audit) -> None:  # type: ignore[no-untyped-def]
        """audit(context, record): 질문마다 검색·첫 답변·재작성 시간과 처음 난 오류를 남긴다."""
        self._timing_audit = audit

    def _record_timing(self, context: QuestionContext, run_id: str, timing: AnswerTiming, error: Exception | None = None) -> None:
        if self._timing_audit is None or not (timing.stages or timing._calls):  # 저장된 답을 다시 주는 등 찾거나 쓰지 않은 질문
            return
        try:
            self._timing_audit(context, timing.record(run_id, "completed" if error is None else error_code(error)))
        except Exception:  # noqa: BLE001 — 진단 기록이라 저장이 실패해도 답과 원래 오류는 그대로 둔다
            logging.getLogger(__name__).warning("answer_timing_audit_failed run_id=%s", run_id)

    def _searching(self, timing: AnswerTiming, work):  # type: ignore[no-untyped-def]
        """검색 단계. 안에서 부른 모델이 실패하면 다른 방법으로 이어 가므로 그 이유를 따로 적어 둔다."""
        self._pre_calls.timing = timing
        try:
            return timing.run(SEARCH, work)
        finally:
            self._pre_calls.timing = None

    def _note_search_error(self, error: Exception) -> None:
        timing = getattr(self._pre_calls, "timing", None)
        if timing is not None:
            timing.note_error(SEARCH, error)

    def _keep_history(self, history) -> None:  # type: ignore[no-untyped-def]
        """history(context) -> 시간순 (질문, 답). 계획과 판정은 바로 앞 세 개만 보고, 이어 묻기는 처음 질문까지 거슬러 간다."""
        self._all_history = history
        self._external_history = None if history is None else lambda context: tuple(history(context))[-3:]

    def set_mcp(self, mcp, *, history=None, plan_audit=None) -> None:  # type: ignore[no-untyped-def]
        """노트북에서 선택한 MCP(WO-N14). 승인 지식 연결과 따로 동작하며 승인 지식을 꺼도 쓴다."""
        self._mcp = mcp
        self._external_plan_calls = self._external_plan_calls if self._external_plan_calls is not None else {}
        if self._external_history is None:
            self._keep_history(history)
        self._external_plan_audit = self._external_plan_audit or plan_audit

    def set_question_tools_reader(self, reader) -> None:
        """노트북·사용자별 질문 도구(NB2-F1, reader(tenant, workspace, notebook, actor) -> 적용 상태). 없으면 지금처럼 모두 쓴다."""
        self._question_tools_reader = reader

    def _question_tools(self, context: QuestionContext):  # type: ignore[no-untyped-def]
        """서버 저장값으로 정한 질문 도구 상태. 화면이 보낸 값은 쓰지 않는다. 읽지 못하면 꺼 둔 도구를 모르므로 질문을 멈춘다."""
        reader = getattr(self, "_question_tools_reader", None)
        if reader is None or not getattr(context, "notebook_id", None):
            return None
        try:
            return reader(context.tenant_id, context.workspace_id, context.notebook_id, context.actor_id)
        except Exception:
            raise QuestionAnsweringError("QUESTION_TOOLS_UNAVAILABLE", status=503, retryable=True) from None

    @staticmethod
    def _tool_sources(sources: tuple[QuestionInputSource, ...], tools) -> tuple[QuestionInputSource, ...]:  # type: ignore[no-untyped-def]
        """승인 지식 도구를 껐으면 지식 패키지(daon_knowledge) 입력은 검색·근거에 쓰지 않는다."""
        if tools is None or tools.approved_knowledge:
            return sources
        return tuple(item for item in sources if item.origin != "daon_knowledge")

    def _external_evidence(self, context: QuestionContext, question: str, tools=None, *, answer_run_id: str | None = None) -> tuple[ExternalEvidence, ...]:  # type: ignore[no-untyped-def]
        approved = self._approved_evidence(context, question, tools, answer_run_id=answer_run_id)
        chosen = tuple(sorted(getattr(tools, "mcp_connections", ()) or ()))
        if (self._mcp is None or not chosen or context.notebook_id is None or is_chat_question(question)
                or self._blocking_verdict(approved) is not None):
            return approved
        # 승인 확인과 실제 질문이 같은 근거를 쓰도록 승인 지식과 같은 시간 동안 재사용한다.
        key = (*self._external_key(context, question), *chosen, self._turns_fingerprint(context))
        now = time.monotonic()
        with self._external_lock:
            self._mcp_cache = {k: v for k, v in self._mcp_cache.items() if v[0] > now}
            cached = self._mcp_cache.get(key)
        if cached is None:
            history = self._recent_turns(context)

            def ask(system: str, text: str) -> str | None:
                try:
                    return self._ask_pre_call(context, question, system, text)
                except PreCallNotAllowed:
                    return None  # 전송 정책이 계획 호출을 허용하지 않으면 질문 글로 찾는다.

            self._pre_calls.seen = False
            try:
                found, failed_names = self._mcp.gather(context, question, chosen, history, ask)
            except (CloudDatabaseError, McpConnectionError):
                raise QuestionAnsweringError("QUESTION_TOOLS_UNAVAILABLE", status=503, retryable=True) from None
            cached = (now + EXTERNAL_EVIDENCE_REUSE_SECONDS, found, failed_names, bool(self._pre_calls.seen))
            with self._external_lock:
                self._mcp_cache[key] = cached
        merged = GatedEvidence.of((*approved, *cached[1]), getattr(approved, "verdict", None), bool(getattr(approved, "pre_called", False)) or cached[3],
                                  getattr(approved, "packages", ()))
        merged.mcp_used, merged.mcp_failed = True, cached[2]
        merged.documents = getattr(approved, "documents", None)
        return merged

    def _related_evidence(self, context: QuestionContext, question: str, asked: str, local, external):  # type: ignore[no-untyped-def]
        """다른 근거가 있을 때 MCP가 찾은 것 가운데 질문과 관계있는 것만 남긴다. asked는 앞 질문을 붙인 글이다."""
        reached = tuple(item for item in external if item.origin == MCP_ORIGIN)
        if not reached or not local and len(reached) == len(external):
            return external
        # 승인 확인과 실제 질문이 같은 근거를 쓰도록 고른 결과를 다시 쓴다.
        key, now = (*self._external_key(context, question), asked, *(item.chunk.chunk_id for item in reached)), time.monotonic()
        with self._external_lock:
            self._related_cache = {k: v for k, v in self._related_cache.items() if v[0] > now}
            cached = self._related_cache.get(key)
        if cached is None:
            self._pre_calls.seen = False
            try:
                kept = related(asked, reached, lambda system, text: self._ask_pre_call(context, question, system, text))
            except PreCallNotAllowed:
                kept = reached  # 전송 정책이 허용하지 않으면 고르지 않고 모두 쓴다.
            cached = (now + EXTERNAL_EVIDENCE_REUSE_SECONDS, frozenset(item.chunk.chunk_id for item in kept), bool(self._pre_calls.seen))
        with self._external_lock:  # 다시 쓸 때마다 늘려, 승인 확인과 실제 질문 사이에 끝나지 않게 한다
            cached = (now + EXTERNAL_EVIDENCE_REUSE_SECONDS, *self._related_cache.get(key, cached)[1:])
            self._related_cache[key] = cached
        out = GatedEvidence.of([item for item in external if item.origin != MCP_ORIGIN or item.chunk.chunk_id in cached[1]], getattr(external, "verdict", None),
                               bool(getattr(external, "pre_called", False)) or cached[2], getattr(external, "packages", ()))
        out.mcp_used, out.mcp_failed = getattr(external, "mcp_used", False), getattr(external, "mcp_failed", ())
        out.documents = getattr(external, "documents", None)
        return out

    @staticmethod
    def _mcp_failure_note(external) -> str | None:  # type: ignore[no-untyped-def]
        names = getattr(external, "mcp_failed", ())
        return f"{', '.join(names)}에서 자료를 받지 못했습니다. 설정의 「MCP 연결」에서 상태를 확인해 주세요." if names else None

    @staticmethod
    def _limited_scope(external):  # type: ignore[no-untyped-def]
        """확인되지 않은 쪽이 있는 문서가 범위에 있으면 그 승인 범위. 이때는 찾지 못한 것을 「없음」이라고 하지 않는다."""
        scope = getattr(external, "documents", None)
        return scope if scope is not None and scope.limited else None

    def _within_named_pages(self, context: QuestionContext, question: str, external, sources: Sequence[QuestionInputSource], run_id: str | None):  # type: ignore[no-untyped-def]
        """질문이 직접 말한 쪽이 모두 제외 쪽이면 모델에 묻지 않고 끝낸다. 다른 쪽의 글로 대신 답하지 않게 한다."""
        scope = getattr(external, "documents", None)
        if scope is None or not scope.partial:
            return external
        if points_at_same_page(question):
            turns = self._turns_pointed_to(context, question, run_id)
            question = turns[-1][0] if turns else question
        names: list[str] = []
        if asked_pages(question):
            for item in sources:
                name = getattr(self._repository.load_ready_source(context, item.source_id, item.source_version_id), "filename", None)
                names += [name] if isinstance(name, str) else []
        notice = page_refusal(question, scope, other_sources=bool(sources), other_names=names)
        if not notice:
            return external
        out = GatedEvidence.of((), Verdict(NO_BASIS, reason=EXCLUDED_PAGE_REASON, unanswered=notice), bool(getattr(external, "pre_called", False)), getattr(external, "packages", ()))
        out.documents = scope
        return out

    def _blocked_answer(self, external, verdict) -> str:  # type: ignore[no-untyped-def]
        scope = self._limited_scope(external)
        return refusal(scope) if scope is not None and verdict.state == NO_BASIS and verdict.reason != EXCLUDED_PAGE_REASON else verdict.notice()

    @staticmethod
    def _copied_partial(trace: Mapping[str, object]) -> tuple[str, ...]:
        """질문한 소스 가운데 부분 승인 문서를 복사해 온 것의 이름."""
        return copied_partial(cast(Mapping[object, str], trace.get("titles") or {}).values())

    def _nothing_found_answer(self, external, default: str, copied: tuple[str, ...] = ()) -> str:  # type: ignore[no-untyped-def]
        scope = self._limited_scope(external)
        if scope is not None:
            note = self._mcp_failure_note(external)
            return refusal(scope) + (f"\n\n{note}" if note else "")
        default = copied_refusal(copied) if copied else default
        if not getattr(external, "mcp_used", False):
            return default
        return self._mcp_failure_note(external) or self.NO_MCP_ANSWER

    def _approved_evidence(self, context: QuestionContext, question: str, tools=None, *, answer_run_id: str | None = None) -> tuple[ExternalEvidence, ...]:  # type: ignore[no-untyped-def]
        if self._external_search is None or context.notebook_id is None or is_chat_question(question):
            return ()
        if tools is not None and not tools.approved_knowledge:
            return ()  # 승인 지식을 껐으면 지식 연결로 승인 근거를 찾지 않는다(호출 0).
        disabled = frozenset(tools.disabled_connectors) if tools is not None else frozenset()
        # 인증 확인과 실제 질문이 같은 근거를 쓰도록 짧게 재사용한다. 근거가 달라지면 전송 내용 지문이 어긋난다.
        # 질문 도구나 최근 대화가 바뀌면 다른 근거이므로 다시 찾는다(「네」 같은 짧은 답이 앞 확인 결과를 다시 쓰지 않게 한다).
        key = (*self._external_key(context, question), *sorted(disabled), self._turns_fingerprint(context))
        now = time.monotonic()
        with self._external_lock:
            self._external_cache = {k: v for k, v in self._external_cache.items() if v[0] > now}
            cached = self._external_cache.get(key)
        if cached is not None:
            if answer_run_id is not None:
                with self._external_lock:
                    # 처음 보는 실행일 때만 센다. 같은 실행의 승인 확인과 답 만들기는 기록을 한 번만 남긴다.
                    other_runs = answer_run_id not in cached[2] and bool(cached[2])
                    cached[2].add(answer_run_id)
                verdict = getattr(cached[1], "verdict", None)
                if other_runs and verdict is not None and self._answerability_audit is not None:
                    # 다른 실행(승인 확인만 하고 끝난 실행 포함)이 이미 쓴 판정을 처음 보는 실행이 또 쓰면 다른 질문이 다시 쓴 것이다(설계 16.2·24절).
                    # 같은 실행 번호의 승인 확인·답 만들기·재시도는 다시 씀이 아니다.
                    self._answerability_audit(context, {**verdict.trace, "reused": True})
            return cached[1]
        try:
            options = {"disabled_connectors": disabled} if disabled else {}
            found = (self._planned_evidence(context, question, options) if self._external_planner is not None
                     else tuple(self._external_search(context, question, **options)))
        except ExternalEvidenceError as error:
            raise QuestionAnsweringError(error.code, status=error.status, retryable=error.retryable) from None
        if getattr(getattr(found, "verdict", None), "state", None) == FAILED:
            return found  # 확인 실패는 재사용하지 않는다. 다시 물으면 다시 확인한다.
        with self._external_lock:
            self._external_cache[key] = (now + EXTERNAL_EVIDENCE_REUSE_SECONDS, found, set() if answer_run_id is None else {answer_run_id})
        return found

    def _recent_turns(self, context: QuestionContext) -> tuple[tuple[str, str], ...]:
        try:
            return tuple(self._all_history(context)) if self._all_history is not None and context.notebook_id is not None else ()
        except Exception:  # noqa: BLE001  최근 대화는 보조 자료라 없어도 질문은 진행한다.
            return ()

    def _turns_pointed_to(self, context: QuestionContext, question: str, run_id: str | None) -> tuple[tuple[str, str], ...]:
        """이어 묻는 질문이 가리키는 앞 대화. 같은 실행은 승인 확인 때 읽은 것을 그대로 써서 승인받은 글과 보내는 글이 달라지지 않게 한다."""
        if not refers_back(question):
            return ()
        if run_id is None:
            return self._recent_turns(context)
        key, now = (*self._external_key(context, question), run_id), time.monotonic()
        with self._external_lock:
            self._followup_turns = {k: v for k, v in self._followup_turns.items() if v[0] > now}
            kept = self._followup_turns.get(key)
        if kept is None:
            kept = (now + EXTERNAL_EVIDENCE_REUSE_SECONDS, self._recent_turns(context))
            with self._external_lock:
                kept = self._followup_turns.setdefault(key, kept)
        return kept[1]

    def _turns_fingerprint(self, context: QuestionContext) -> str:
        return hashlib.sha256(repr(self._recent_turns(context)[-3:]).encode("utf-8")).hexdigest()

    @staticmethod
    def _external_key(context: QuestionContext, question: str) -> tuple[str, ...]:
        return (context.tenant_id, context.workspace_id, context.notebook_id, context.actor_id, question)

    def _charge_plan_call(self, context: QuestionContext, selection, run_id: str, question: str) -> None:  # type: ignore[no-untyped-def]
        """자료 계획은 Run이 생기기 전에 호출되므로, Run이 생긴 뒤 같은 Run의 비용 장부에 올린다."""
        if self._run_cost_sessions is None or not self._external_plan_calls:
            return
        with self._external_lock:
            recorded = self._external_plan_calls.pop(self._external_key(context, question), None)
        if recorded is None:
            return
        for index, (url, payload, response) in enumerate(recorded[1]):
            session = self._run_cost_sessions.for_call(
                context, selection, run_kind="question", run_id=run_id,
                attempt_key=PostgresQuestionAnsweringRepository._opaque_id("plan-attempt", run_id, selection.deployment_id, *([str(index)] if index else [])),
                transport=_RecordedPlanResponse(response))
            if session is not None:
                session.post_json(url=url, api_key=_RECORDED_PLAN_CALL, payload=payload, timeout_seconds=1)
                session.finish(outcome="succeeded")

    def _record_plan_call(self, context: QuestionContext, question: str, call) -> None:  # type: ignore[no-untyped-def]
        with self._external_lock:
            now, key = time.monotonic(), self._external_key(context, question)
            self._external_plan_calls = {k: v for k, v in (self._external_plan_calls or {}).items() if v[0] > now}
            earlier = self._external_plan_calls[key][1] if key in self._external_plan_calls else ()
            self._external_plan_calls[key] = (now + EXTERNAL_EVIDENCE_REUSE_SECONDS, (*earlier, call))

    def _generate_answer(self, context, prepared, cost_session, uses_knowledge: bool, trace=None, verdict=None, recheck=None, timing: AnswerTiming | None = None, limited: bool = False):  # type: ignore[no-untyped-def]
        """승인 지식 답변이 검증에 걸리면 같은 근거로 1회만 다시 요청한다. 검증 기준은 바꾸지 않는다."""
        timing = timing or AnswerTiming(_answer_clock)
        deadline = min(_answer_clock() + ANSWER_TOTAL_SECONDS, timing.started + REQUEST_TOTAL_SECONDS)
        try:
            generated = timing.run(FIRST_ANSWER, lambda: self._generate_with_run_cost(_within_answer_time(prepared, deadline), general=False, session=cost_session))
        except ValueError as error:
            if (not uses_knowledge or cost_session is not None
                    or str(error) not in {"TEXT_GENERATION_GROUNDING_INVALID", "TEXT_GENERATION_RESPONSE_INVALID"}):
                raise
            if trace is not None:
                trace["first_error"] = error_code(error)
            # 사실 부족으로 멈춘 질문에서 빈 답·맞지 않는 인용이 오면 같은 엄격한 지시로 또 묻지 않고 문서만 볼 때처럼 묻는다. 값이 근거와 다른 답은 지시를 그대로 두고 값만 고치게 한다.
            swapped = (replace_system_rule(prepared.provider_payload, MISSING_ANSWER_RULE, DOCUMENT_AGAIN_RULE)
                       if verdict is not None and verdict.reason == DOCUMENT_REASON and not isinstance(error, UnsupportedValues) else None)
            retry = replace(prepared, provider_payload=append_system_rule(swapped or prepared.provider_payload, answer_retry_rule(error)))
            authorize = getattr(self._egress, "authorize_plan", None)
            if not callable(authorize) or not authorize(context, prepared.selection, canonical_json_bytes(retry.provider_payload)):
                raise
            if trace is not None:
                trace["retried"] = True
            try:
                generated = timing.run(REWRITE, lambda: self._generate_with_run_cost(_within_answer_time(retry, deadline), general=False, session=None))
            except UnsupportedValues as second:
                if isinstance(error, UnsupportedValues):  # 두 답이 고른 근거를 모두 보인다
                    second.confirmed, second.cited = second.confirmed | error.confirmed, tuple(dict.fromkeys((*second.cited, *error.cited)))
                raise
            if limited:
                generated = self._answer_confirmed_parts(context, prepared, generated, trace, recheck, deadline=deadline, timing=timing, again=False)
            if trace is not None and verdict is not None and verdict.reason == DOCUMENT_REASON:
                trace["discarded"] = {"kind": error_code(error), "again": discarded_because(prepared.request.question, generated, reason=DOCUMENT_REASON) or "answered"}
            return generated
        unsettled = cost_session is None and verdict is not None and verdict.reason == DOCUMENT_REASON
        # 버려질 답의 깨진 낱말을 고치느라 한 번뿐인 다시 답하기를 쓰지 않는다.
        if cost_session is None and not (unsettled and discarded_because(prepared.request.question, generated, reason=DOCUMENT_REASON)):
            generated = self._rewrite_broken_words(context, prepared, generated, trace, verdict, recheck, deadline=deadline, timing=timing)
        if limited:
            again = cost_session is None and not (trace or {}).get("retried")
            generated = self._answer_confirmed_parts(context, prepared, generated, trace, recheck, deadline=deadline, timing=timing, again=again)
        if unsettled:
            generated = self._answer_again_before_asking(context, prepared, generated, trace if trace is not None else {}, recheck, deadline=deadline, timing=timing)
        return generated

    def _answer_again_before_asking(self, context, prepared, generated, trace, recheck, *, deadline: float, timing: AnswerTiming):  # type: ignore[no-untyped-def]
        """규칙이 사실 부족으로 멈춰 문서로 쓴 답이 버려질 것이면, 되묻기 전에 같은 근거로 1회만 더 답한다(M02).

        문서만 볼 때처럼 답하게 지시만 바꾼다. 새 답도 같은 검사를 통과할 때만 쓰고, 아니면 첫 결과대로 되묻는다."""
        question = prepared.request.question
        kind = discarded_because(question, generated, reason=DOCUMENT_REASON)
        if kind is None:
            return generated
        outcome = "already_retried" if trace.get("retried") else "not_tried"
        try:
            payload = None if trace.get("retried") else replace_system_rule(prepared.provider_payload, MISSING_ANSWER_RULE, DOCUMENT_AGAIN_RULE)
            if payload is not None:
                outcome = "not_allowed"
                if recheck is not None:
                    recheck()  # 첫 호출 중에 소스 권한이 풀렸으면 근거를 다시 보내지 않는다
                again = replace(prepared, provider_payload=payload)
                authorize = getattr(self._egress, "authorize_plan", None)
                if callable(authorize) and authorize(context, prepared.selection, canonical_json_bytes(payload)):
                    trace["retried"] = True
                    before, generated = generated, replace(generated, reported_cost=None)  # 두 번째 호출이 실패하면 전체 비용을 알 수 없다
                    second = timing.run(REWRITE, lambda: self._generate_with_run_cost(_within_answer_time(again, deadline), general=False, session=None))
                    left = discarded_because(question, second, reason=DOCUMENT_REASON)
                    outcome = left or "answered"
                    generated = _with_both_costs(before if left else second, before, second)
        except Exception as error:  # noqa: BLE001 — 물을 사실은 이미 안다. 다시 답하기 실패로 질문을 실패시키지 않는다
            outcome = error_code(error)  # 정해진 코드나 오류 종류 이름만 남긴다
        trace["discarded"] = {"kind": kind, "again": outcome}
        return generated

    def _answer_confirmed_parts(self, context, prepared, generated, trace, recheck, *, deadline: float, timing: AnswerTiming, again: bool):  # type: ignore[no-untyped-def]
        """부분 승인 문서에 여러 가지를 함께 물었을 때 확인된 부분까지 거절하지 않게 한다.

        근거 부족으로 표시한 답에 확인된 부분이 있으면 그 답을 쓰고, 없는데 확인된 근거에 그대로 적힌 부분이 있으면 같은 근거로 1회만 다시 묻는다.
        새 답도 확인된 부분만 답했을 때만 쓴다. 아니면 첫 답대로 거절한다."""
        if not (generated.insufficient or generated.repaired):
            return generated
        question, texts = prepared.request.question, {item.chunk_id: item.text for item in prepared.request.evidence}

        def kept(result):  # type: ignore[no-untyped-def]
            answer = confirmed_part_answer(question, result.answer, [texts[chunk_id] for chunk_id in result.cited_chunk_ids if chunk_id in texts])
            return replace(result, answer=answer, insufficient=False, repaired=False) if answer else None

        if (first := kept(generated)) is not None:
            return first
        parts = covered_parts(question, tuple(texts.values())) if again else ()
        if not parts:
            return generated
        outcome = "not_allowed"
        try:
            if recheck is not None:
                recheck()  # 첫 호출 중에 소스 권한이 풀렸으면 근거를 다시 보내지 않는다
            retry = replace(prepared, provider_payload=append_system_rule(prepared.provider_payload, PART_RULE.format(parts=", ".join(f"「{part}」" for part in parts))))
            authorize = getattr(self._egress, "authorize_plan", None)
            if callable(authorize) and authorize(context, prepared.selection, canonical_json_bytes(retry.provider_payload)):
                if trace is not None:
                    trace["retried"] = True
                before, generated = generated, replace(generated, reported_cost=None)  # 두 번째 호출이 실패하면 전체 비용을 알 수 없다
                second = timing.run(REWRITE, lambda: self._generate_with_run_cost(_within_answer_time(retry, deadline), general=False, session=None))
                better = kept(second)
                outcome = "answered" if better is not None else "not_better"
                generated = _with_both_costs(better or before, before, second)
        except Exception as error:  # noqa: BLE001 — 첫 답(거절)이 있으므로 다시 묻기 실패로 질문을 실패시키지 않는다
            outcome = f"error_{type(error).__name__}"
        logging.getLogger(__name__).warning("answer_confirmed_parts outcome=%s", outcome)  # 결과 종류만 남긴다
        return generated

    def _rewrite_broken_words(self, context, prepared, generated, trace=None, verdict=None, recheck=None, *, deadline: float, timing: AnswerTiming):  # type: ignore[no-untyped-def]
        """깨진 낱말이 있는 답은 같은 근거로 1회만 다시 받는다. 새 답이 더 낫지 않거나 받지 못하면 이미 검증된 첫 답을 쓴다."""
        known = "\n".join([prepared.request.question, *(item.text for item in prepared.request.evidence), system_text(prepared.provider_payload)])
        if not has_broken_word(generated.answer, known):
            return generated
        first, outcome = generated, "not_allowed"
        try:
            if recheck is not None:
                recheck()  # 첫 호출 중에 소스 권한이 풀렸으면 근거를 다시 보내지 않는다
            retry = replace(prepared, provider_payload=append_system_rule(prepared.provider_payload, BROKEN_WORD_RULE))
            authorize = getattr(self._egress, "authorize_plan", None)
            if callable(authorize) and authorize(context, prepared.selection, canonical_json_bytes(retry.provider_payload)):
                if trace is not None:
                    trace["retried"] = True
                generated = replace(first, reported_cost=None)  # 두 번째 호출이 실패하면 전체 비용을 알 수 없다
                again = timing.run(REWRITE, lambda: self._generate_with_run_cost(_within_answer_time(retry, deadline), general=False, session=None))
                better = (not has_broken_word(again.answer, known)
                          and len(again.answer) * 2 >= len(first.answer)  # 내용이 크게 줄어든 답은 쓰지 않는다
                          # 뒤에서 안전장치에 걸려 버려질 답으로 바꾸지 않는다
                          and not (verdict is not None and answer_guard(strip_dangling_citation_key(again.answer), searched=verdict.searched))
                          and (again.insufficient, again.repaired) == (first.insufficient, first.repaired))
                outcome = "rewritten" if better else "not_better"
                generated = _with_both_costs(again if better else first, first, again)
        except Exception as error:  # noqa: BLE001 — 이미 받은 답이 있으므로 다시 쓰기 실패로 질문을 실패시키지 않는다
            outcome = f"error_{type(error).__name__}"
        # 결과 종류만 남긴다. 답 글과 낱말은 남기지 않는다.
        logging.getLogger(__name__).warning("answer_broken_word outcome=%s", outcome)
        return generated

    @staticmethod
    def _knowledge_answer_payload(payload, mixed: bool, external=()):  # type: ignore[no-untyped-def]
        payload = append_system_rule(payload, ANSWER_FORMAT_RULE)
        reached = any(item.origin == MCP_ORIGIN for item in external)
        approved = any(item.origin != MCP_ORIGIN for item in external)
        payload = append_system_rule(payload, PRIORITY_RULE) if approved and (mixed or reached) else payload
        payload = append_system_rule(payload, MCP_RULE) if reached else payload
        verdict = getattr(external, "verdict", None)
        if verdict is not None and verdict.searched:
            # N06: 승인 근거 없음 뒤 문서로 답할 때만 예/아니오 조건을 더한다. 승인(prepare_authorization)과
            # 실제 전송(ask)이 같은 payload를 쓰도록 이 한 곳에서만 붙인다.
            payload = append_system_rule(payload, {PROCEDURE_REASON: PROCEDURE_ANSWER_RULE, DOCUMENT_REASON: MISSING_ANSWER_RULE}.get(verdict.reason or "", NO_BASIS_ANSWER_RULE))
            # 45절: 문서 이름·쪽수를 본문에서 잘못 짝짓지 않게 한다. 근거 칩이 따로 보인다.
            payload = append_system_rule(payload, DOCUMENT_SOURCE_RULE)
        elif verdict is not None and verdict.state == ANSWERABLE:
            # 38절: 판정 근거의 「사용한 사실: 이름 = 값」 줄(41절부터 「질문에서 확인한 내용: 이름은 값」)을 그대로 옮기지 않게 한다. 위와 같은 까닭으로 여기서만 붙인다.
            payload = append_system_rule(payload, JUDGED_ANSWER_RULE)
        if QuestionAnsweringService._limited_scope(external) is not None:  # 다른 답 규칙과 엇갈리면 이것을 따르게 끝에 둔다
            payload = append_system_rule(payload, COVERAGE_RULE)
        return payload

    def _planned_evidence(self, context: QuestionContext, question: str, options=None) -> tuple[ExternalEvidence, ...]:  # type: ignore[no-untyped-def]
        target = self._external_planner.prepare(context, **(options or {}))
        if target is None:
            return ()
        with_documents = getattr(self._external_planner, "with_documents", None)
        target = with_documents(target) if callable(with_documents) else target
        self._pre_calls.seen = False
        names = [str(package.get("work_package_name") or "") for package in target.packages]
        found = self._gated_evidence(context, question, target)
        gathered = GatedEvidence.of(found, getattr(found, "verdict", None), bool(self._pre_calls.seen), names)
        gathered.documents = getattr(target, "documents", None)
        return gathered

    def _gated_evidence(self, context: QuestionContext, question: str, target) -> tuple[ExternalEvidence, ...]:  # type: ignore[no-untyped-def]
        from .question_answerability import is_withdrawal_period_question

        rule_lists: dict = {}
        if getattr(target, "answerability", False) and is_withdrawal_period_question(question):
            try:
                evidence = self._external_planner.withdrawal_period_evidence(target, rule_lists)
            except ExternalEvidenceError:
                evidence = ()
            if evidence:  # 기간 규칙이 없거나 확인하지 못하면 아래의 원래 확인 흐름으로 답한다.
                verdict = Verdict(NO_BASIS, searched=True, reason="withdrawal_period_guidance", evidence=evidence,
                                  trace={"state": NO_BASIS, "reason": "withdrawal_period_guidance", "searched": len(evidence)})
                if self._answerability_audit is not None:
                    self._answerability_audit(context, dict(verdict.trace))
                return GatedEvidence.of(evidence, verdict)
        extraction, message, gated = None, question, False
        if getattr(target, "answerability", False):
            try:
                extraction, message = self._extract_terms(context, question)
                gated = True
            except PreCallNotAllowed:
                gated = False  # 전송 정책이 사전 호출을 허용하지 않으면 확인을 시도할 수 없어 기존대로 한다.
        if extraction is not None and extraction.judgment:
            return self._answerability(context, question, target, extraction, message, rule_lists=rule_lists)
        requests = self._plan_requests(context, question, target)
        if gated:
            # 자료 계획이 규칙 판정을 고르면 그것도 먼저 확인한다. 용어도 계획도 읽지 못했으면 판정이 필요한지 알 수 없어 끝낸다.
            planned_judgment = requests is not None and any(len(item) > 2 and item[2] == "judgment" for item in requests)
            if planned_judgment or (extraction is None and requests is None):
                return self._answerability(context, question, target, extraction, message, requests, rule_lists=rule_lists)
        fallback = default_requests(target, question)
        chosen = fallback if requests is None else requests
        judging = any(len(item) > 2 and item[2] == "judgment" for item in chosen)
        options = {"extract_facts": self._fact_reader(context, question)} if judging else {}
        return run_planned(self._external_planner, target, chosen, fallback, with_documents=True, **options)

    def _ask_pre_call(self, context: QuestionContext, question: str, system: str, user_text: str) -> str | None:
        """답변 전에 LLM에 묻는다. 전송 승인을 따로 받고 비용 장부에 올린다. 답을 받지 못하면 None."""
        model_context = WorkspaceModelContext(context.tenant_id, context.workspace_id, context.actor_id)
        try:
            with self._resolve_selected(context, model_context) as (selection, _explicit):
                charged = self._run_cost_sessions is not None and self._run_cost_sessions.applies(context, selection, run_kind="question")
                recorder = _PlanCallRecorder(self._transport) if charged else None
                prepared = self._adapter_registry.prepare_general(selection, question, context.trace_id, recorder or self._transport)
                prepared = replace(prepared, provider_payload=rewrite_plan_payload(prepared.provider_payload, user_text, system))
                if charged:
                    prepared = replace(prepared, provider_payload={**prepared.provider_payload, "max_tokens": PLAN_OUTPUT_TOKENS})
                authorize = getattr(self._egress, "authorize_plan", None)
                if not callable(authorize) or not authorize(context, selection, canonical_json_bytes(prepared.provider_payload)):
                    raise PreCallNotAllowed
                self._pre_calls.seen = True
                if self._external_plan_audit is not None:
                    self._external_plan_audit(context, selection)
                try:
                    return self._adapter_registry.generate_general(prepared).answer
                finally:
                    if recorder is not None and recorder.call is not None:
                        self._record_plan_call(context, question, recorder.call)
        except (ValueError, DocumentUnderstandingError, WorkspaceModelUnavailable, QuestionAnsweringError) as error:
            self._note_search_error(error)
            return None

    def _extract_terms(self, context: QuestionContext, question: str) -> tuple[Extraction | None, str]:
        """질문에서 용어를 뽑는다(읽지 못하면 한 번 더). 직전에 사실을 물었고 이번이 그 답이면 앞선 질문과 합친 문장을 돌려준다."""
        try:
            history = tuple(self._external_history(context)) if self._external_history is not None else ()
        except Exception:  # noqa: BLE001  최근 대화는 이어지는 답을 알아보는 보조 자료라 없어도 질문은 진행한다.
            history = ()
        pending = () if standalone_question(question) else pending_questions(history)  # 모델이 새 질문을 이어지는 답으로 잘못 보는 일을 막는다.
        joined = "\n".join((*pending, question))
        prompt = extraction_prompt(question, pending, history[-1][1] if pending else "")
        for _ in range(2):
            raw = self._ask_pre_call(context, question, EXTRACT_SYSTEM, prompt)
            extraction = parse_extraction(raw, joined)
            if extraction is None:
                continue
            if pending and extraction.follow_up:
                return replace(extraction, replies=reply_rows(history, pending, question)), joined
            return parse_extraction(raw, question), question  # 새 질문이면 앞선 질문의 용어를 쓰지 않는다.
        return None, question

    def _answerability(self, context: QuestionContext, question: str, target, extraction: Extraction | None, message: str, requests=None, rule_lists=None) -> GatedEvidence:  # type: ignore[no-untyped-def]
        if extraction is None:
            verdict = failed("unreadable")
        else:
            verdict = self._external_planner.answerability(
                target, extraction, message, lambda system, text: self._ask_pre_call(context, question, system, text), **({"rule_lists": rule_lists} if rule_lists else {}))
        evidence = () if verdict.blocking else verdict.evidence
        # 절차를 묻는 일반 질문에는 말한 사실이 없는 것이 당연하다. 사실을 되묻고 끝내지 않고 승인 지식에서 찾아 답한다.
        # 앞 대화를 가리키는 질문은 앞에서 말한 사정이 있을 수 있어 넣지 않는다.
        alone = message == question and not refers_back(question)
        procedure = verdict.unstated and alone and is_procedure_question(question)
        # 규칙이 사실 부족으로 멈춰도 문서는 그 질문에 바로 답할 수 있다(A05·A08·A10). 되묻기 전에 문서를 보고, 문서로도 정해지지 않으면 원래대로 묻는다.
        # 비용 장부를 쓰는 실행은 답 만들기에 실패하면 오류로 끝난다. 물을 수 있던 것을 오류로 바꾸지 않도록 넣지 않는다.
        unsettled = procedure or (verdict.state == MISSING and alone and not self._charged(context))
        if verdict.state == NO_BASIS or unsettled:
            # 승인 규칙이 없으면 승인 지식에서 찾아 답한다. 규칙 판정은 하지 않고, 찾은 것이 없으면 「승인 근거 없음」으로 끝낸다.
            planned = self._plan_requests(context, question, target) if requests is None else requests
            fallback = default_requests(target, question)
            # N08: 규칙 쪽이 이미 「해당 규칙 없음」으로 판정했으므로 규칙 기록(내부 ID가 든 JSON)은 문서 근거가 아니다.
            # 찾지도 넘기지도 않는다. 기존 규칙 근거 경로(_rulesets·_judgment)는 바꾸지 않는다.
            chosen = tuple(item for item in planned or () if len(item) < 3 or item[2] not in RULE_RECORD_KINDS) or fallback
            if unsettled and not procedure:
                # M09: 줄인 검색어에서 묻는 대상이 빠져 비슷한 다른 대상의 조항만 찾았다. 혼자 뜻이 통하는 질문이므로 원래 문장으로도 함께 찾는다.
                chosen = tuple(dict.fromkeys((*fallback, *chosen)))
            try:
                evidence = tuple(item for item in run_planned(self._external_planner, target, chosen, fallback, with_documents=True) if not _rule_record(item))
            except ExternalEvidenceError as error:
                if not unsettled or error.code == "KNOWLEDGE_CONNECTOR_NOT_CONFIGURED":
                    raise
                evidence = ()  # 문서를 찾지 못한 것과 같이 원래 안내로 끝낸다. 연결을 다시 해야 하는 경우만 그대로 알린다.
            if unsettled and evidence:
                reason = PROCEDURE_REASON if procedure else DOCUMENT_REASON
                verdict = Verdict(NO_BASIS, missing=verdict.missing, reason=reason, unanswered=verdict.notice(),
                                  trace={**verdict.trace, "state": NO_BASIS, "reason": reason, "judged_state": verdict.state, "judged_reason": verdict.reason or ""})
            verdict = replace(verdict, searched=bool(evidence), trace={**verdict.trace, "searched": len(evidence)})
        if self._answerability_audit is not None:
            self._answerability_audit(context, dict(verdict.trace))
        return GatedEvidence.of(evidence, verdict)

    def _charged(self, context: QuestionContext) -> bool:
        """이 질문의 모델 호출을 비용 장부에 올리는가. 모델을 고르지 못하면 올린다고 본다."""
        if self._run_cost_sessions is None:
            return False
        try:
            with self._resolve_selected(context, WorkspaceModelContext(context.tenant_id, context.workspace_id, context.actor_id)) as (selection, _explicit):
                return bool(self._run_cost_sessions.applies(context, selection, run_kind="question"))
        except (ValueError, WorkspaceModelUnavailable, QuestionAnsweringError):
            return True

    @staticmethod
    def _blocking_verdict(external):  # type: ignore[no-untyped-def]
        verdict = getattr(external, "verdict", None)
        return verdict if verdict is not None and verdict.blocking else None

    def _fact_reader(self, context: QuestionContext, question: str):  # type: ignore[no-untyped-def]
        """규칙 판정용 사실을 질문에서 LLM으로 읽는 함수. 전송 승인을 따로 받고, 실패하면 사실 없이 판정한다.

        비용 장부가 붙은 실행은 자료 계획 호출만 장부에 올리므로 사실 읽기를 하지 않는다(판정 결과는 확인 필요).
        """
        def read(_query: str, conditions):  # type: ignore[no-untyped-def]
            model_context = WorkspaceModelContext(context.tenant_id, context.workspace_id, context.actor_id)
            try:
                with self._resolve_selected(context, model_context) as (selection, _explicit):
                    if self._run_cost_sessions is not None and self._run_cost_sessions.applies(context, selection, run_kind="question"):
                        return {}
                    prepared = self._adapter_registry.prepare_general(selection, question, context.trace_id, self._transport)
                    prepared = replace(prepared, provider_payload=rewrite_plan_payload(prepared.provider_payload, build_facts_prompt(question, conditions), FACTS_SYSTEM))
                    authorize = getattr(self._egress, "authorize_plan", None)
                    if not callable(authorize) or not authorize(context, selection, canonical_json_bytes(prepared.provider_payload)):
                        return {}
                    if self._external_plan_audit is not None:
                        self._external_plan_audit(context, selection)
                    return parse_facts(self._adapter_registry.generate_general(prepared).answer, conditions)
            except (ValueError, DocumentUnderstandingError, WorkspaceModelUnavailable, QuestionAnsweringError) as error:
                self._note_search_error(error)
                return {}
        return read

    def _plan_requests(self, context: QuestionContext, question: str, target):  # type: ignore[no-untyped-def]
        """LLM에 필요한 자료를 묻는다. 답을 받지 못하면 None이고 호출자는 사용자 문장으로 검색한다."""
        try:
            history = tuple(self._external_history(context)) if self._external_history is not None else ()
        except Exception:  # noqa: BLE001  최근 대화는 검색어를 다듬는 보조 자료라 없어도 질문은 진행한다.
            history = ()
        model_context = WorkspaceModelContext(context.tenant_id, context.workspace_id, context.actor_id)
        try:
            with self._resolve_selected(context, model_context) as (selection, _explicit):
                charged = self._run_cost_sessions is not None and self._run_cost_sessions.applies(context, selection, run_kind="question")
                recorder = _PlanCallRecorder(self._transport) if charged else None
                prepared = self._adapter_registry.prepare_general(selection, question, context.trace_id, recorder or self._transport)
                prepared = replace(prepared, provider_payload=rewrite_plan_payload(prepared.provider_payload, build_plan_prompt(question, history, target)))
                if charged:
                    prepared = replace(prepared, provider_payload={**prepared.provider_payload, "max_tokens": PLAN_OUTPUT_TOKENS})
                authorize = getattr(self._egress, "authorize_plan", None)
                if not callable(authorize) or not authorize(context, selection, canonical_json_bytes(prepared.provider_payload)):
                    return None
                self._pre_calls.seen = True
                if self._external_plan_audit is not None:
                    self._external_plan_audit(context, selection)
                generated = self._adapter_registry.generate_general(prepared)
                if recorder is not None and recorder.call is not None:
                    self._record_plan_call(context, question, recorder.call)
                dropped: dict[str, int] = {}
                requests = parse_plan(generated.answer, target, dropped)
                if dropped and self._external_plan_dropped_audit is not None:
                    self._external_plan_dropped_audit(context, selection, dropped)
        except (ValueError, DocumentUnderstandingError, WorkspaceModelUnavailable, QuestionAnsweringError) as error:
            self._note_search_error(error)
            return None
        return requests

    def set_model_selection_reader(self, reader) -> None:
        """노트북·사용자별 모델 선택(reader(tenant, workspace, notebook, actor) -> dict|None). 없으면 작업공간 기본 모델."""
        self._model_selection_reader = reader

    def _selected_model(self, context: QuestionContext) -> dict[str, object] | None:
        reader = getattr(self, "_model_selection_reader", None)
        if reader is None or not getattr(context, "notebook_id", None):
            return None
        try:
            return reader(context.tenant_id, context.workspace_id, context.notebook_id, context.actor_id)
        except Exception:
            # 선택을 읽지 못하면 다른 모델로 바꿔 실행하지 않고 실패시킨다.
            raise QuestionAnsweringError("SELECTED_MODEL_UNAVAILABLE", status=503, retryable=True) from None

    @staticmethod
    def _with_default_level(resolved):  # type: ignore[no-untyped-def]
        """작업공간 기본 모델로 답할 때만 부른다. 사용자가 직접 고른 모델에는 붙이지 않는다."""
        if isinstance(resolved, ResolvedModel):
            resolved.grounded_reasoning_level = default_grounded_reasoning_level(resolved.base_url, resolved.provider_code, resolved.model_id)
        return resolved

    @contextmanager
    def _resolve_selected(self, context: QuestionContext, model_context: WorkspaceModelContext):
        """(선택 모델, 사용자가 직접 고른 모델인지). 직접 고른 모델이 막히면 기본 모델로 바꾸지 않는다."""
        chosen = self._selected_model(context)
        if chosen is None:
            with self._model_resolver.resolve(model_context, "text_generation") as resolved:
                yield self._with_default_level(resolved), False
            return
        try:
            with self._model_resolver.resolve(
                model_context, "text_generation",
                connection_id=str(chosen["connection_id"]), model_id=str(chosen["model_id"]),
            ) as resolved:
                resolved.reasoning_level = chosen.get("reasoning_level")  # type: ignore[assignment]
                yield resolved, True
        except WorkspaceModelUnavailable as error:
            raise QuestionAnsweringError("SELECTED_MODEL_UNAVAILABLE", status=409, retryable=error.retryable) from None

    def _with_reasoning(self, context: QuestionContext, prepared):  # type: ignore[no-untyped-def]
        selection = getattr(prepared, "selection", None)
        level = getattr(selection, "reasoning_level", None)
        if not level and isinstance(prepared.request, GroundedQuestionRequest) and prepared.request.evidence:
            costs = getattr(self, "_run_cost_sessions", None)
            # 비용 장부 실행과 QA 진단 실행은 출력 한도가 작아 추론이 길어지면 답이 잘린다.
            limited = self._qa_media_selection(context, selection) or costs is not None and costs.applies(context, selection, run_kind="question")
            level = None if limited else getattr(selection, "grounded_reasoning_level", None)
        if not level or not isinstance(prepared.provider_payload, Mapping):
            return prepared
        payload = dict(prepared.provider_payload)
        # OmniRoute를 포함해 표준 필드 reasoning_effort를 그대로 쓴다(OmniRoute가 상위 모델 규격에 맞게 변환한다).
        payload["reasoning_effort"] = level
        return replace(prepared, provider_payload=payload)

    def set_customization_provider(self, provider) -> None:
        """노트북 맞춤설정(F3-01): provider(context) -> 지시문 문자열. 비어 있으면 요청은 그대로 나간다."""
        self._customization_provider = provider

    def _with_customization(self, context: QuestionContext, prepared):
        messages = prepared.provider_payload.get("messages") if isinstance(prepared.provider_payload, Mapping) else None
        if not isinstance(messages, list) or not messages or messages[0].get("role") != "system":
            return prepared
        extra = ""
        provider = getattr(self, "_customization_provider", None)
        if provider is not None and getattr(context, "notebook_id", None):
            try:
                instruction = str(provider(context) or "").strip()
            except Exception:
                instruction = ""  # 맞춤설정을 읽지 못해도 질문 자체는 막지 않는다
            if instruction:
                extra += "\n\n[노트북 맞춤설정 — 사용자 지시]\n" + instruction[:4000]
        if not extra:
            return prepared
        first = {**messages[0], "content": str(messages[0]["content"]) + extra}
        return replace(prepared, provider_payload={**prepared.provider_payload, "messages": [first, *messages[1:]]})

    def _generate_with_run_cost(self,prepared,*,general,session):
        try:
            result=(self._adapter_registry.generate_general(prepared) if general
                else self._adapter_registry.generate_prepared(prepared))
        except BaseException as error:
            if session is not None:
                session.finish(outcome='failed' if isinstance(error,Exception) else 'cancelled')
            raise
        if session is not None:
            receipt=session.finish(outcome='succeeded')
            if receipt is None:raise ValueError('RUN_COST_CALL_UNCONFIRMED')
            result=replace(result,price_card_receipt=receipt)
        return result

    def _qa_media_selection(self, context: QuestionContext, selection: object) -> bool:
        return bool(
            self._qa_structured_ollama_workspace_id == context.workspace_id
            and (context.tenant_id, context.workspace_id, context.actor_id) == (
                "tenant-PvH_pofxPyDtfk3wWBrn3ru3", "workspace-2edb96cb84a252046e67307d",
                "usr-fwYlLlWlcP_GvvpPoZIkadvr",
            )
            and getattr(selection, "provider_code", None) == "CUSTOM"
            and getattr(selection, "provider_kind", None) == "external_api"
            and getattr(selection, "capability", None) == "text_generation"
            and getattr(selection, "connection_id", None) == "provider-90efb3fd4ea99fd3ff24edc767ca2800"
            and getattr(selection, "adapter_type", None) == "openai_compatible"
            and getattr(selection, "base_url", None) == "https://media-bridge-gateway.sinsan.kr/v1"
            and getattr(selection, "model_id", None) == "uss/solar-pro4"
        )

    def _prepare_qa_structured_payload(
        self, context: QuestionContext, prepared: QuestionAdapterRegistry.Prepared,
    ) -> QuestionAdapterRegistry.Prepared:
        prepared = self._with_customization(context, prepared)
        prepared = self._with_reasoning(context, prepared)
        cost_sessions=getattr(self,'_run_cost_sessions',None)
        if cost_sessions is not None and cost_sessions.applies(
            context,prepared.selection,run_kind='question'):
            prepared=replace(prepared,provider_payload={**prepared.provider_payload,
                'max_tokens':prepared.provider_payload.get('max_tokens',512)})
        if (
            self._qa_media_selection(context, getattr(prepared, "selection", None))
            and isinstance(prepared.request, (GroundedQuestionRequest, GeneralConversationRequest))
            and type(prepared.adapter) is OpenAICompatibleTextGenerationAdapter
        ):
            payload = {**prepared.provider_payload, "max_tokens": 512}
            payload.pop("max_completion_tokens", None)
            if isinstance(prepared.request, GroundedQuestionRequest):
                response_format = payload["response_format"]
                payload["response_format"] = {**response_format, "json_schema": {
                    **response_format["json_schema"], "schema": _QaMediaBridgeDiagnosticAdapter._RESULT_SCHEMA,
                }}
            schema = payload["response_format"]["json_schema"]["schema"]
            instruction = (
                "\n\nReturn ONLY JSON object; no markdown, prose, or code fences. "
                "Use exactly the keys and value types in this existing JSON Schema; no additional keys. "
                "JSON Schema:\n" + canonical_json_bytes(schema).decode("utf-8")
            )
            if isinstance(prepared.request, GroundedQuestionRequest):
                instruction += (
                    "\nThe root result envelope takes precedence over all earlier flat output-shape instructions; "
                    "put exactly answer, cited_chunk_ids, and insufficient inside result. "
                    "Preserve the supplied evidence and question; decide sufficiency from that evidence. "
                    "When you choose insufficient=true, use the exact insufficient answer in the schema and no citations. "
                    "\nCite only supplied chunk_id values. If the supplied evidence cannot answer the question, "
                    "return insufficient=true and cited_chunk_ids=[]; explain the evidence limitation "
                    "briefly without inventing facts; do not repeat question or Source numbers or identifiers "
                    "in that insufficient answer. Decide sufficiency from the supplied evidence."
                    " Only when you choose insufficient=true, this rule takes precedence over the earlier Source scope explanation: "
                    "return cited_chunk_ids=[] and a brief information-absence notice only, "
                    "without restating Source scope, question details, numbers or identifiers. "
                    "For example: 선택한 원문 근거에 질문에 답할 정보가 없습니다. "
                    "If evidence supports an answer, answer normally and cite only supplied chunk_id values."
                )
            payload["messages"] = [
                {**message, "content": message["content"] + instruction}
                if message["role"] == "system" else message
                for message in payload["messages"]
            ]
            adapter = _QaMediaBridgeDiagnosticAdapter(
                transport=prepared.adapter._transport, api_key=prepared.adapter._api_key,
                timeout_seconds=prepared.adapter._timeout_seconds,
                evidence=prepared.request.evidence if isinstance(prepared.request, GroundedQuestionRequest) else None,
            )
            return replace(prepared, provider_payload=payload, adapter=adapter)
        if (
            self._qa_structured_ollama_workspace_id
            and context.workspace_id == self._qa_structured_ollama_workspace_id
            and isinstance(prepared.adapter, OllamaTextGenerationAdapter)
            and isinstance(prepared.request, GroundedQuestionRequest)
        ):
            try:
                return replace(prepared, provider_payload=prepared.adapter.prepare_qa_structured_payload(
                    prepared.request, prepared.selection, prepared.provider_payload,
                ))
            except ValueError:
                raise QuestionAnsweringError("TEXT_GENERATION_RESPONSE_INVALID", status=502) from None
        return prepared

    def _wait_for_provider_owner(
        self, context: QuestionContext, run_id: str, request_fingerprint: str,
    ) -> StoredQuestionAnswer:
        deadline = time.monotonic() + self._concurrent_wait_seconds
        while True:
            completed = self._repository.load_completed(context, run_id)
            if completed is not None:
                replay = self._repository.load_completed_for_replay(
                    context, run_id, request_fingerprint,
                )
                if replay is None:
                    raise QuestionAnsweringError(
                        "QUESTION_RESULT_INVALID", status=500,
                    )
                return replay
            failed_replay = getattr(self._repository, "load_failed_for_replay", None)
            if callable(failed_replay) and failed_replay(context, run_id, request_fingerprint):
                raise QuestionAnsweringError("QUESTION_NEW_RUN_REQUIRED", status=409, retryable=True)
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise QuestionAnsweringError(
                    "QUESTION_NEW_RUN_REQUIRED", status=409, retryable=True,
                )
            time.sleep(min(self._concurrent_poll_seconds, remaining))

    @staticmethod
    def _context_sources(
        source_id: str, source_version_id: str,
        context_sources: tuple[QuestionInputSource, ...] | None,
    ) -> tuple[QuestionInputSource, ...]:
        return context_sources or (
            QuestionInputSource(
                "raw_source", source_id, source_id, source_version_id,
            ),
        )

    # ------------------------------------------------------------ 답변 과정(N1-1)
    @staticmethod
    def _process_scope(
        sources: tuple[QuestionInputSource, ...], external: tuple[ExternalEvidence, ...], trace: Mapping[str, object],
        tools=None,  # type: ignore[no-untyped-def]
    ) -> dict[str, object]:
        """질문 범위. 소스 수는 실제로 검색한 원문 소스만, 승인 지식은 이름만 남긴다.

        scope.tools는 켜진 질문 도구 라벨 목록(NB2-F1, 조회 응답의 enabled=true와 같다)이다. 질문 도구를 읽지 않은 경로는 None이다.
        """
        titles = cast(Mapping[tuple[str, str], str], trace.get("titles") or {})
        packages = [{"name": titles.get((item.source_id, item.source_version_id))}
                    for item in sources if item.origin == "daon_knowledge"]
        packages += [{"name": item.work_package_name} for item in external if item.origin != MCP_ORIGIN]
        return {"source_count": sum(1 for item in sources if item.origin == "raw_source"),
                "knowledge_packages": packages, "tools": None if tools is None else list(tools.labels)}

    @staticmethod
    def _process_evidence(
        evidence: tuple[IndexedEvidenceChunk, ...], sources: tuple[QuestionInputSource, ...],
        external: tuple[ExternalEvidence, ...], trace: Mapping[str, object],
    ) -> dict[str, object]:
        """근거 찾기. searched는 검색이 돌려준 구간 수, selected는 모델에 넘긴 구간(이름·쪽·출처)이다."""
        titles = cast(Mapping[tuple[str, str], str], trace.get("titles") or {})
        origins = {(item.source_id, item.source_version_id): item.origin for item in sources}
        external_by_id = {item.chunk.chunk_id: item for item in external}
        selected = []
        for chunk in evidence:
            found = external_by_id.get(chunk.chunk_id)
            if found is not None:
                selected.append({"title": found.document_name or found.work_package_name, "page": None if found.origin == MCP_ORIGIN else found.page,
                                 "origin": found.origin, "source_id": None, "source_version_id": None})
                continue
            key = (chunk.source_id, chunk.source_version_id)
            selected.append({"title": titles.get(key), "page": chunk.page if chunk.locator_kind == "page" else None,
                             "origin": origins.get(key, "raw_source"), "source_id": chunk.source_id,
                             "source_version_id": chunk.source_version_id})
        return {"searched": int(cast(int, trace.get("searched", 0))) + int(cast(int, trace.get("external", len(external)))), "selected": selected}

    @staticmethod
    def _process_coverage(external, evidence) -> list[dict[str, object]] | None:  # type: ignore[no-untyped-def]
        """문서별 승인 범위. evidence(답이 인용한 근거)의 문서와 부분 승인 문서를 적는다. 범위를 주지 않는 연결이면 적지 않는다."""
        given = {chunk.chunk_id for chunk in evidence}
        return process_rows(getattr(external, "documents", None), {item.document_id for item in external if item.chunk.chunk_id in given})

    @staticmethod
    def _process_model(selection: object, payload: object = None) -> dict[str, object]:
        """payload를 주면 실제로 보내는 추론 수준을 적는다."""
        sent = payload.get("reasoning_effort") if isinstance(payload, Mapping) else None
        return {"connection": getattr(selection, "connection_name", None),
                "model": getattr(selection, "model_id", None),
                "reasoning": sent or getattr(selection, "reasoning_level", None)}

    @staticmethod
    def _process_egress(selection: object, authorization: Mapping[str, object], *, no_external_payload: bool = False, pre_called: bool = False) -> dict[str, object]:
        if no_external_payload and pre_called and getattr(selection, "provider_kind", None) == "external_api":
            # 답변 모델은 부르지 않았지만 답변 전 확인에서 질문을 외부 모델에 보냈다(가림·삭제 변환은 거치지 않는다).
            return {"decision": "allowed", "masked": False, "redacted": False, "policy_ref": policy_ref(authorization.get("policy_fingerprint"))}
        external = getattr(selection, "provider_kind", None) == "external_api" and not no_external_payload
        frozen = authorization.get("frozen_routing_context")
        frozen = frozen if isinstance(frozen, Mapping) else {}
        return {"decision": "allowed" if external else "not_needed",
                "masked": external and frozen.get("masking_required") is True,
                "redacted": external and frozen.get("redaction_required") is True,
                "policy_ref": policy_ref(authorization.get("policy_fingerprint"))}

    @staticmethod
    def _answer_process(draft: Mapping[str, object], egress: Mapping[str, object],
                        verification: Mapping[str, object] | None, *, model_called: bool = True):  # type: ignore[no-untyped-def]
        """블록을 만들지 못해도 답변은 막지 않는다(과정 기록 없음 = None)."""
        try:
            return build_answer_process(
                scope=cast(Mapping[str, object], draft["scope"]), evidence=cast("Mapping[str, object] | None", draft.get("evidence")),
                egress=egress, model=cast(Mapping[str, object], draft.get("model")) if model_called else None,
                verification=verification, coverage=cast("list[Mapping[str, object]] | None", draft.get("coverage")))
        except (ValueError, TypeError, KeyError, AttributeError):
            return None

    @staticmethod
    def _blocking(draft: Mapping[str, object], call):  # type: ignore[no-untyped-def]
        """외부 전송 판정·변환이 막으면 기존 오류는 그대로 두고 blocked 과정 블록만 붙인다."""
        try:
            return call()
        except QuestionAnsweringError as error:
            if error.status == 403 and error.code.startswith("EGRESS_"):
                error.process = blocked_answer_process(draft)
            raise

    def _search_context(
        self, context: QuestionContext, sources: tuple[QuestionInputSource, ...], question: str,
        trace: dict[str, object] | None = None, joined: str | None = None,
    ) -> tuple[IndexedEvidenceChunk, ...]:
        processing_context = DocumentProcessingContext(
            context.tenant_id, context.workspace_id, context.actor_id,
            context.trace_id, context.policy_version,
        )
        queries = tuple(dict.fromkeys((question, joined or question)))  # 이어 묻는 질문이면 앞 질문을 붙인 글로도 찾는다
        found: list[dict[str, IndexedEvidenceChunk]] = [{} for _ in queries]
        titles: dict[tuple[str, str], str] = {}
        for item in sources:
            ready = self._repository.load_ready_source(context, item.source_id, item.source_version_id)
            if isinstance(getattr(ready, "filename", None), str):
                titles[(item.source_id, item.source_version_id)] = ready.filename
            try:
                for query, chunks in zip(queries, found):
                    for chunk in self._document_index.search(
                        processing_context, source_id=item.source_id,
                        source_version_id=item.source_version_id, query=query, limit=10,
                    ):
                        chunks.setdefault(chunk.chunk_id, chunk)
            except DocumentUnderstandingError as error:
                if error.code == 'SOURCE_NOT_FOUND' and error.status == 404:
                    raise QuestionAnsweringError('QUESTION_SOURCE_UNAVAILABLE', status=404) from None
                raise
        if trace is not None:
            trace["searched"] = len({chunk_id for chunks in found for chunk_id in chunks})
            trace["titles"] = titles
        ranked = [sorted(chunks.values(), key=lambda item: (-float(item.score), int(item.page), str(item.chunk_id))) for chunks in found]
        # 앞 질문이 길면 그 근거만 남으므로, 이번 질문만으로 찾은 것부터 번갈아 남긴다.
        turns = [chunk for row in zip_longest(*ranked) for chunk in row if chunk is not None]
        kept: dict[str, IndexedEvidenceChunk] = {}
        for chunk in turns:
            kept.setdefault(chunk.chunk_id, chunk)
        return tuple(kept.values())[:10]

    def _ready_context_sources(
        self, context: QuestionContext, sources: tuple[QuestionInputSource, ...],
    ) -> tuple[QuestionInputSource, ...]:
        """Keep unavailable sources visible to the caller, but never search them.

        A stale browser selection can legitimately contain a source that became
        unavailable after the list was loaded.  That source must not poison a
        mixed context: only the ready subset is sent to retrieval and grounding.
        Database failures and other repository errors still propagate.
        """
        ready: list[QuestionInputSource] = []
        aggregation_only = 0
        for item in sources:
            try:
                loaded = self._repository.load_ready_source(
                    context, item.source_id, item.source_version_id,
                )
            except QuestionRepositoryError as error:
                if isinstance(error, OpenLawQuestionAccessError):
                    raise QuestionAnsweringError(error.code, status=error.status) from None
                if error.code == "QUESTION_SOURCE_UNAVAILABLE":
                    continue
                raise
            if getattr(loaded, "aggregation_only", False) is True:
                # WO-N9: 집계 전용 표는 근거가 없으므로 질문 근거에서 뺀다.
                aggregation_only += 1
                continue
            ready.append(item)
        if aggregation_only and not ready:
            raise QuestionAnsweringError("SOURCE_AGGREGATION_ONLY", status=409)
        return tuple(ready)

    def _note_request_start(self, context: QuestionContext, run_id: str) -> AnswerTiming:
        key, now = (context.tenant_id, context.workspace_id, context.actor_id, run_id), _answer_clock()
        with self._external_lock:
            # 승인 확인에서 끝난 요청은 시간이 지나면 지우고, 그때까지 부른 모델 호출을 남긴다.
            left = [(k[3], v) for k, v in self._request_started.items() if now - v.started >= REQUEST_CALLS_KEPT_SECONDS]
            self._request_started = {k: v for k, v in self._request_started.items() if now - v.started < REQUEST_CALLS_KEPT_SECONDS}
            earlier = self._request_started.get(key)
            # 비밀번호 확인 때 이미 찾아 둔 근거를 다시 쓰므로, 그때 걸린 검색 시간을 따로 남긴다.
            timing = AnswerTiming(_answer_clock, None if earlier is None or now - earlier.started >= REQUEST_TOTAL_SECONDS else earlier.seconds(SEARCH), earlier)
            timing.context = context
            self._request_started[key] = timing
        for left_run, old in left:
            self._record_timing(old.context, left_run, old, QuestionAnsweringError("QUESTION_NOT_CONTINUED"))
        return timing

    @staticmethod
    def _with_spent(timing: AnswerTiming, generated, cost_session):  # type: ignore[no-untyped-def]
        """버린 답에 쓴 토큰도 이 질문의 사용량이다. 비용 장부를 쓰는 실행은 그대로 둔다."""
        spent = timing.answer_usage() if cost_session is None else None
        return generated if spent is None else replace(generated, usage=spent[0], reported_cost=spent[1])

    def _drop_request_start(self, timing: AnswerTiming) -> None:
        """자기 것만 지운다. 같은 실행 번호로 겹친 다른 요청의 시작 시각은 남긴다."""
        with self._external_lock:
            self._request_started = {k: v for k, v in self._request_started.items() if v is not timing}

    def _take_request_start(self, context: QuestionContext, run_id: str) -> AnswerTiming:
        with self._external_lock:
            timing = self._request_started.pop((context.tenant_id, context.workspace_id, context.actor_id, run_id), None)
        return timing or AnswerTiming(_answer_clock)

    def prepare_authorization(
        self, context: QuestionContext, *, source_id: str | None,
        source_version_id: str | None, question: str,
        context_mode: str = "raw_only",
        context_sources: tuple[QuestionInputSource, ...] | None = None,
        run_id: str | None = None,
    ) -> PreparedQuestionAuthorization:
        timing = AnswerTiming(_answer_clock) if run_id is None else self._note_request_start(context, run_id)
        try:
            return self._prepare_authorization(context, timing, source_id=source_id, source_version_id=source_version_id, question=question,
                                               context_sources=context_sources, run_id=run_id)
        except Exception as error:
            if run_id is not None:  # 여기서 끝나면 ask까지 가지 않으므로 지금 남긴다
                self._drop_request_start(timing)
                self._record_timing(context, run_id, timing, error)
            raise

    def _prepare_authorization(
        self, context: QuestionContext, timing: AnswerTiming, *, source_id: str | None,
        source_version_id: str | None, question: str,
        context_sources: tuple[QuestionInputSource, ...] | None, run_id: str | None,
    ) -> PreparedQuestionAuthorization:
        guide = is_proposal_request(question)  # 문서 작성 안내만 하므로 자료를 찾지도 모델에 보내지도 않는다
        general = guide or is_general_conversation_intent(question) or (source_id is None and source_version_id is None)
        if (source_id is None) != (source_version_id is None):
            raise QuestionAnsweringError("QUESTION_CONTEXT_INVALID")
        sources = () if general and source_id is None else self._context_sources(
            source_id or "", source_version_id or "", context_sources,
        )
        tools = self._question_tools(context)
        if not general:
            sources = self._ready_context_sources(context, self._tool_sources(sources, tools))
            if not sources:
                general = True
        turns = self._turns_pointed_to(context, question, run_id)
        evidence = ()
        search_trace: dict[str, object] = {}
        if not general:
            # Freeze authorization against the same evidence that `ask` will
            # use.  Otherwise the later grounded payload changes its digest
            # and the egress authorizer rejects an otherwise valid approval.
            evidence = self._searching(timing, lambda: self._search_context(context, sources, question, search_trace, question_for_search(question, turns)))
            if not evidence:
                general = True
        # 승인 확인도 그 질문의 실행 번호를 넘긴다. 승인 확인에서 끝난 질문의 판정을 다른 질문이 다시 쓰면 기록이 남는다(설계 16.2 Minor B).
        external = () if guide else self._searching(timing, lambda: self._external_evidence(context, question, tools, answer_run_id=run_id))
        external = self._within_named_pages(context, question, external, sources, run_id)
        if self._blocking_verdict(external) is None:
            search_trace["external"] = len(external)  # 관계없어 뺀 것도 찾은 수에는 넣는다
            external = self._searching(timing, lambda: self._related_evidence(context, question, question_for_search(question, turns), evidence, external))
        mixed = bool(evidence) and bool(external)
        evidence = merge_evidence(evidence, external)
        use_general = general and not external
        used_sources = () if general else sources
        model_context = WorkspaceModelContext(
            context.tenant_id, context.workspace_id, context.actor_id,
        )
        try:
            with self._resolve_selected(context, model_context) as (selection, _explicit):
                if self._blocking_verdict(external) is not None or (use_general and not is_chat_question(question)):
                    # 답변 가능 여부 확인에서 끝났거나 지식 질문인데 근거가 없으면 모델을 호출하지 않으므로 전송할 payload도 없다.
                    return PreparedQuestionAuthorization(selection, b"", 0)
                prepared = (
                    self._adapter_registry.prepare_general(
                        selection, question, context.trace_id, self._transport,
                    )
                    if use_general else self._adapter_registry.prepare(
                        selection, evidence, question_for_answer(question, turns), context.trace_id, self._transport,
                    )
                )
                if external or (evidence and getattr(external, "mcp_used", False)):
                    prepared = replace(prepared, provider_payload=self._knowledge_answer_payload(prepared.provider_payload, mixed, external))
                if not use_general and self._limited_scope(external) is None and self._copied_partial(search_trace):
                    prepared = replace(prepared, provider_payload=append_system_rule(prepared.provider_payload, COVERAGE_RULE))
                prepared = self._prepare_qa_structured_payload(context, prepared)
                wire = canonical_json_bytes(prepared.provider_payload)
                transformer = getattr(self._egress, "prepare_payload", None)
                if callable(transformer):
                    wire = transformer(context, wire)
                draft = {
                    "scope": self._process_scope(used_sources, external, search_trace, tools),
                    "evidence": None if use_general else self._process_evidence(evidence, used_sources, external, search_trace),
                    "coverage": self._process_coverage(external, evidence),
                    "model": self._process_model(selection, prepared.provider_payload),
                }
                return PreparedQuestionAuthorization(selection, wire, len(evidence), draft)
        except WorkspaceModelUnavailable as error:
            raise QuestionAnsweringError(error.code, status=503, retryable=error.retryable) from None

    def ask(self, context: QuestionContext, *, run_id: str, **options) -> StoredQuestionAnswer:  # type: ignore[no-untyped-def]
        """질문에 답하고, 성공하든 실패하든 단계별 시간을 남긴다."""
        timing = self._take_request_start(context, run_id)
        try:
            stored = self._ask(context, timing=timing, run_id=run_id, **options)
        except Exception as error:
            self._record_timing(context, run_id, timing, error)
            raise
        self._record_timing(context, run_id, timing)
        return stored

    def _ask(
        self, context: QuestionContext, *, timing: AnswerTiming, source_id: str | None,
        source_version_id: str | None, question: str, run_id: str,
        approved_authorization: Mapping[str, str] | None = None,
        context_mode: str = "raw_only",
        context_sources: tuple[QuestionInputSource, ...] | None = None,
        request_fingerprint: str | None = None,
        replay_checked: bool = False,
        request_payload: Mapping[str, object] | None = None,
        idempotency_key: str | None = None,
    ) -> StoredQuestionAnswer:
        if (request_payload is None) != (idempotency_key is None):
            raise QuestionAnsweringError("QUESTION_CONTEXT_INVALID")
        logical_payload = dict(request_payload) if request_payload is not None else None
        logical_key = idempotency_key
        if request_fingerprint is None:
            if logical_payload is None:
                # 기존 직접 호출의 지문 생성에 실제 사용하던 body/key만 결속한다.
                logical_payload = {
                    "question": question.strip(), "source_id": source_id,
                    "source_version_id": source_version_id, "context_mode": context_mode,
                }
                logical_key = run_id
            request_fingerprint = question_request_fingerprint(
                context, run_id=run_id, idempotency_key=cast(str, logical_key),
                request_payload=logical_payload,
            )
        if not replay_checked:
            replay = self.replay(
                context, run_id=run_id, request_fingerprint=request_fingerprint,
            )
            if replay is not None:
                return replay
        guide = is_proposal_request(question)
        general = guide or is_general_conversation_intent(question) or (source_id is None and source_version_id is None)
        if general and ((source_id is None) != (source_version_id is None)):
            raise QuestionAnsweringError("QUESTION_CONTEXT_INVALID")
        sources = () if guide or general and source_id is None else self._context_sources(
            source_id or "", source_version_id or "", context_sources,
        )
        resolved_sources = sources
        tools = self._question_tools(context)
        if not general:
            sources = self._ready_context_sources(context, self._tool_sources(sources, tools))
            if not sources:
                general = True
                source_id = None
                source_version_id = None
            else:
                source_id = sources[0].source_id
                source_version_id = sources[0].source_version_id
        external = () if guide else self._searching(timing, lambda: self._external_evidence(context, question, tools, answer_run_id=run_id))
        external = self._within_named_pages(context, question, external, sources, run_id)
        model_context = WorkspaceModelContext(
            context.tenant_id, context.workspace_id, context.actor_id,
        )
        # 명시 지문만 받은 호출은 원 body/key를 추정하지 않는다. 선택 자료가 있는 general/zero-evidence는 후속 범위다.
        final_failure: list[_FinalQuestionFailure] = []
        raw_resources = logical_payload.get("knowledge_context") if logical_payload is not None else None
        raw_resource_items = raw_resources.get("resources") if isinstance(raw_resources, Mapping) else None
        raw_resources_match = (
            isinstance(raw_resources, Mapping) and set(raw_resources) == {"mode", "resources"}
            and raw_resources.get("mode") == "raw_only" and isinstance(raw_resource_items, list)
            and 1 <= len(raw_resource_items) <= 8
            and all(isinstance(item, Mapping) and set(item) == {"resource_kind", "resource_id", "version_id"}
                and item.get("resource_kind") == "source"
                and all(isinstance(item.get(key), str) and re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._:-]{0,127}", item[key])
                    for key in ("resource_id", "version_id")) for item in raw_resource_items)
            and len({(item["resource_id"], item["version_id"]) for item in raw_resource_items}) == len(raw_resource_items)
            and not ({"source_id", "source_version_id", "context_mode"} & set(logical_payload))
            and tuple(QuestionInputSource("raw_source", item["resource_id"], item["resource_id"], item["version_id"])
                for item in raw_resource_items) == resolved_sources
            and context_mode == "raw_only" and not general
        )
        raw_used_subset_match = (
            raw_resources_match and bool(sources)
            and tuple(item for item in resolved_sources if item in sources) == sources
        )
        capture = final_failure if (
            logical_payload is not None and logical_key is not None
            and logical_payload.get("context_mode", "raw_only") in ("raw_only", "general_ungrounded")
            and (logical_payload.get("context_mode", "raw_only") == "raw_only" or general)
            and (logical_payload.get("knowledge_context") is None or raw_resources_match)
            and (general or sources == resolved_sources or raw_used_subset_match)
            and (general or raw_resources_match or len(sources) == 1)
            and (not general or source_id is None and source_version_id is None and not sources and not context_sources
                and logical_payload.get("source_id") is None and logical_payload.get("source_version_id") is None)
            and callable(getattr(self._repository, "persist_failed", None))
        ) else None
        try:
            with self._resolve_selected(context, model_context) as (selection, explicit):
                try:
                    return self._ask_resolved(
                        context, selection=selection, sources=sources, general=general,
                        source_id=source_id, source_version_id=source_version_id,
                        question=question, run_id=run_id,
                        approved_authorization=approved_authorization,
                        context_mode=context_mode, request_fingerprint=request_fingerprint,
                        failure_capture=capture, external=external, tools=tools, timing=timing,
                    )
                except QuestionAnsweringError as error:
                    if self._run_cost_sessions is not None and self._run_cost_sessions.applies(
                        context,selection,run_kind='question'):
                        # 명시 Run 비용 경로는 실패/불확정 뒤 자동 credential 재전송을 하지 않는다.
                        raise
                    if explicit or not getattr(self._model_resolver, "supports_user_credential_fallback", False) or error.code not in {
                        "TEXT_PROVIDER_UNAVAILABLE", "TEXT_GENERATION_PROVIDER_UNAVAILABLE",
                        "TEXT_GENERATION_FAILED",
                    }:
                        raise
                    user_context = WorkspaceModelContext(
                        context.tenant_id, context.workspace_id, context.actor_id, "user",
                    )
                    try:
                        with self._model_resolver.resolve(user_context, "text_generation") as fallback:
                            return self._ask_resolved(
                                context, selection=self._with_default_level(fallback), sources=sources, general=general,  # 승인한 payload와 같아야 한다
                                source_id=source_id, source_version_id=source_version_id,
                                question=question, run_id=run_id,
                                approved_authorization=approved_authorization,
                                context_mode=context_mode, request_fingerprint=request_fingerprint,
                                failure_capture=capture, external=external, tools=tools, timing=timing,
                            )
                    except WorkspaceModelUnavailable:
                        raise error
                    except QuestionAnsweringError as second:
                        # 첫 시도가 이 실행의 전송 권한을 이미 써서 다시 보내지 못했다. 원래 실패 이유를 알린다.
                        if second.code == "QUESTION_NEW_RUN_REQUIRED":
                            raise error from None
                        raise
        except WorkspaceModelUnavailable as error:
            raise QuestionAnsweringError(error.code, status=503, retryable=error.retryable) from None
        except QuestionAnsweringError as error:
            # 기존 fallback 판단/성공 경로가 모두 끝난 뒤에만 한 번 저장한다.
            persist_failed = getattr(self._repository, "persist_failed", None)
            if final_failure and callable(persist_failed):
                failed = final_failure[0]
                if failed.code == error.code and not error.retryable:
                    persist_failed(
                        context, run_id=run_id, request_fingerprint=request_fingerprint,
                        request_payload=logical_payload, idempotency_key=logical_key,
                        context_sources=failed.sources, selection=failed.selection,
                        egress_authorization=failed.authorization,
                        question=question,
                        actual_context_mode=failed.actual_context_mode,
                        **({"resolved_context_sources": resolved_sources} if raw_resources_match else {}),
                    )
            raise

    NO_KNOWLEDGE_ANSWER = (
        "이 노트북에는 질문에 답할 수 있는 지식이 제공되지 않았습니다. 소스(문서, 웹 페이지, 파일 등)를 추가하고 "
        "처리가 끝난 뒤 다시 질문해 주세요."
    )
    NO_MCP_ANSWER = "선택한 MCP에서 이 질문과 관련된 내용을 찾지 못했습니다. 찾을 대상의 이름을 넣어 더 구체적으로 질문해 주세요."
    NO_EVIDENCE_ANSWER = (
        "선택한 소스에서 이 질문과 관련된 내용을 찾지 못했습니다. 질문에 답하는 데 필요한 자료를 소스로 추가하거나, "
        "질문을 소스에 있는 용어로 더 구체적으로 바꿔 주세요."
    )

    def _complete_without_model(
        self, context: QuestionContext, *, selection: ResolvedModel, run_id: str, question: str,
        answer: str, request_fingerprint: str, approved_authorization: Mapping[str, str] | None,
        access_options: Mapping[str, object], recheck, insufficient: bool = True,
        process_draft: Mapping[str, object] | None = None, charge_pre_calls: bool = False, pre_called: bool = False,
    ) -> StoredQuestionAnswer:
        recheck()
        egress_authorization = self._egress.authorize(
            context, run_id=run_id, source_id=None, source_version_id=None, selection=selection,
            provider_payload=b"", no_external_payload=True,
            approved_authorization=approved_authorization, question=question,
            context_mode="general_ungrounded", request_fingerprint=request_fingerprint,
        )
        if charge_pre_calls:
            self._charge_plan_call(context, selection, run_id, question)
        return self._repository.persist_completed(
            context, run_id=run_id, source_id=None, source_version_id=None,
            question=question, selection=selection, evidence=(),
            result=GroundedTextResult(answer, (), insufficient, {}),
            provider_called=False, egress_authorization=egress_authorization,
            context_mode="general_ungrounded", context_sources=(),
            request_fingerprint=request_fingerprint, **access_options,
            **({} if process_draft is None else {"process": self._answer_process(
                process_draft, self._process_egress(selection, egress_authorization, no_external_payload=True, pre_called=pre_called),
                {"citations": 0, "valid": True, "insufficient": insufficient, "retried": False}, model_called=pre_called)}),
        )

    def _ask_resolved(
        self, context: QuestionContext, *, selection: ResolvedModel,
        sources: tuple[QuestionInputSource, ...], general: bool,
        source_id: str | None, source_version_id: str | None,
        question: str, run_id: str,
        approved_authorization: Mapping[str, str] | None,
        context_mode: str, request_fingerprint: str,
        failure_capture: list[_FinalQuestionFailure] | None = None,
        external: tuple[ExternalEvidence, ...] = (),
        tools=None,  # type: ignore[no-untyped-def]
        timing: AnswerTiming | None = None,
    ) -> StoredQuestionAnswer:
        timing = timing or AnswerTiming(_answer_clock)
        cost_session=None if self._run_cost_sessions is None else self._run_cost_sessions.for_call(
            context,selection,run_kind='question',run_id=run_id,
            attempt_key=PostgresQuestionAnsweringRepository._opaque_id('attempt',run_id,selection.deployment_id),
            transport=self._transport)
        transport=cost_session if cost_session is not None else self._transport
        if failure_capture is not None:
            failure_capture.clear()
        versions = tuple(dict.fromkeys(
            item.source_version_id for item in sources
        ))
        revalidate = getattr(self._repository, 'revalidate_open_law_sources', None)
        def recheck():
            try:
                if callable(revalidate):
                    revalidate(context, versions)
            except QuestionRepositoryError as error:
                raise QuestionAnsweringError(error.code, status=error.status) from None
        # General fallback deliberately stores no evidence, but the selected
        # sources still need an access lock in its result-commit transaction.
        access_options = {'access_source_version_ids': versions} if versions else {}
        model_block = self._process_model(selection)
        # 일반 대화(소스·지식 없이 답함)의 과정: 소스 0개, 근거 찾기 없음.
        general_draft = {"scope": self._process_scope((), (), {}, tools), "evidence": None, "model": model_block}
        pre_called = bool(getattr(external, "pre_called", False))
        if is_proposal_request(question):
            return self._complete_without_model(
                context, selection=selection, run_id=run_id, question=question,
                answer=PROPOSAL_GUIDE, request_fingerprint=request_fingerprint,
                approved_authorization=approved_authorization, access_options=access_options,
                recheck=recheck, insufficient=False, process_draft=general_draft,
            )
        general_draft["coverage"] = self._process_coverage(external, ())
        blocked = self._blocking_verdict(external)
        if blocked is not None or (general and not external and not is_chat_question(question)):
            general_draft["scope"]["knowledge_packages"] = [{"name": name} for name in getattr(external, "packages", ()) if name]
        if blocked is not None:
            # 답변 가능 여부 확인에서 끝났다. 문서나 소스로 대신 답하지 않는다.
            return self._complete_without_model(
                context, selection=selection, run_id=run_id, question=question,
                answer=self._blocked_answer(external, blocked), request_fingerprint=request_fingerprint,
                approved_authorization=approved_authorization, access_options=access_options,
                recheck=recheck, process_draft=general_draft, charge_pre_calls=True, pre_called=pre_called,
            )
        if general and not external and not is_chat_question(question):
            # 소스가 제공한 지식만으로 답한다. 지식 질문인데 지식이 없으면 모델을 호출하지 않고 안내만 저장한다.
            return self._complete_without_model(
                context, selection=selection, run_id=run_id, question=question,
                answer=self._nothing_found_answer(external, self.NO_KNOWLEDGE_ANSWER), request_fingerprint=request_fingerprint,
                approved_authorization=approved_authorization, access_options=access_options,
                recheck=recheck, process_draft=general_draft, pre_called=pre_called, charge_pre_calls=bool(getattr(external, "mcp_used", False)),
            )
        if general and not external:  # 지식 질문이 아닌 일반 대화만 모델이 답한다(소스 없이)
            try:
                prepare_general = getattr(self._adapter_registry, "prepare_general", None)
                prepared = (
                    prepare_general(
                        selection, question, context.trace_id, transport,
                    )
                    if callable(prepare_general)
                    else self._adapter_registry.prepare(
                        selection, (), question, context.trace_id, transport,
                    )
                )
            except (ValueError, DocumentUnderstandingError) as error:
                raw_code = error.code if isinstance(error, DocumentUnderstandingError) else str(error)
                raise QuestionAnsweringError(
                    raw_code if raw_code.startswith("TEXT_") else "TEXT_GENERATION_FAILED",
                    status=503 if raw_code.startswith("TEXT_PROVIDER_") else 502,
                ) from None
            prepared = self._prepare_qa_structured_payload(context, prepared)
            frozen_bytes = canonical_json_bytes(prepared.provider_payload)
            transformer = getattr(self._egress, "prepare_payload", None)
            if callable(transformer):
                frozen_bytes = self._blocking(general_draft, lambda: transformer(context, frozen_bytes))
                prepared = replace(prepared, provider_payload=json.loads(frozen_bytes))
            egress_authorization = self._blocking(general_draft, lambda: self._egress.authorize(
                context, run_id=run_id, source_id=None, source_version_id=None,
                selection=selection, provider_payload=frozen_bytes,
                approved_authorization=approved_authorization,
                question=question, context_mode="general_ungrounded",
                request_fingerprint=request_fingerprint,
            ))
            if egress_authorization.get("provider_owner") is False:
                return self._wait_for_provider_owner(
                    context, run_id, request_fingerprint,
                )
            recheck()
            try:
                self._charge_plan_call(context, selection, run_id, question)
                generated = timing.run(FIRST_ANSWER, lambda: self._generate_with_run_cost(prepared,general=True,session=cost_session))
            except (ValueError, DocumentUnderstandingError) as error:
                if getattr(error, "timed_out", False):
                    raise QuestionAnsweringError("TEXT_GENERATION_TIMEOUT", status=504, retryable=True) from None
                raw_code = error.code if isinstance(error, DocumentUnderstandingError) else str(error)
                if (failure_capture is not None and egress_authorization.get("provider_owner") is True
                    and source_id is None and source_version_id is None and not sources
                    and raw_code in {"TEXT_GENERATION_RESPONSE_INVALID", "TEXT_GENERATION_GROUNDING_INVALID"}):
                    # 보관하는 것은 운영 DTO뿐이다. ResolvedModel/credential/adapter/원예외는 capture하지 않는다.
                    safe_selection = TextModelSelection(
                        provider_code=selection.provider_code, base_url=selection.base_url,
                        profile_id=selection.profile_id, deployment_id=selection.deployment_id,
                        model_id=selection.model_id, binding_version=selection.binding_version,
                        provider_kind=selection.provider_kind, connection_id=selection.connection_id,
                        credential_version=selection.credential_version, catalog_version=selection.catalog_version,
                        routing_owner=selection.routing_owner, daon_fallback_allowed=selection.daon_fallback_allowed,
                    )
                    failure_capture.append(_FinalQuestionFailure(
                        raw_code,safe_selection,dict(egress_authorization),(),"general_ungrounded",
                    ))
                raise QuestionAnsweringError(
                    raw_code if raw_code.startswith("TEXT_") else "TEXT_GENERATION_FAILED", status=502,
                ) from None
            generated = self._with_spent(timing, generated, cost_session)
            recheck()
            return self._repository.persist_completed(
                context, run_id=run_id, source_id=None, source_version_id=None,
                question=question, selection=selection, evidence=(), result=generated,
                provider_called=True, egress_authorization=egress_authorization,
                context_mode="general_ungrounded", context_sources=(),
                request_fingerprint=request_fingerprint,
                **access_options,
                process=self._answer_process(general_draft, self._process_egress(selection, egress_authorization), {
                    "citations": len(generated.cited_chunk_ids), "valid": not generated.cited_chunk_ids,
                    "insufficient": bool(generated.insufficient), "retried": False}),
            )
        turns = self._turns_pointed_to(context, question, run_id)
        search_trace: dict[str, object] = {}
        local_evidence = () if general else self._searching(timing, lambda: self._search_context(context, sources, question, search_trace, question_for_search(question, turns)))
        search_trace["external"] = len(external)
        external = self._searching(timing, lambda: self._related_evidence(context, question, question_for_search(question, turns), local_evidence, external))
        evidence = merge_evidence(local_evidence, external)
        if general:  # 소스 없이 선택한 승인 지식만으로 답한다. 실행 기록은 소스 없는 질문으로 남긴다.
            context_mode, sources, source_id, source_version_id = "general_ungrounded", (), None, None
        process_draft = {
            "scope": self._process_scope(sources, external, search_trace, tools),
            "evidence": self._process_evidence(evidence, sources, external, search_trace),
            "model": model_block,
            "coverage": self._process_coverage(external, evidence),
        }
        if not evidence:
            return self._complete_without_model(
                context, selection=selection, run_id=run_id, question=question,
                answer=self._nothing_found_answer(external, self.NO_EVIDENCE_ANSWER, self._copied_partial(search_trace)), request_fingerprint=request_fingerprint,
                approved_authorization=approved_authorization, access_options=access_options,
                recheck=recheck, process_draft=process_draft, pre_called=pre_called, charge_pre_calls=bool(getattr(external, "mcp_used", False)),
            )
        verdict = getattr(external, "verdict", None)
        if verdict is not None and verdict.reason == "withdrawal_period_guidance":
            guidance = withdrawal_period_answer(verdict.evidence)
            if guidance is not None and any(chunk.chunk_id == guidance[1].chunk.chunk_id for chunk in evidence):
                answer, source = guidance
                recheck()
                egress_authorization = self._egress.authorize(
                    context, run_id=run_id, source_id=source_id, source_version_id=source_version_id,
                    selection=selection, provider_payload=b"", no_external_payload=True,
                    approved_authorization=approved_authorization, question=question,
                    context_mode=context_mode, request_fingerprint=request_fingerprint,
                )
                self._charge_plan_call(context, selection, run_id, question)
                limited = self._limited_scope(external)
                scope_text = "" if limited is None else scope_note(limited, {source.document_id})
                return self._repository.persist_completed(
                    context, run_id=run_id, source_id=source_id, source_version_id=source_version_id,
                    question=question, selection=selection, evidence=(),
                    result=GroundedTextResult(f"{answer}\n\n{verdict.disclosure()}" + (f"\n\n{scope_text}" if scope_text else ""), (), False, {}),
                    external_citations=(source,), provider_called=False, egress_authorization=egress_authorization,
                    context_mode=context_mode, context_sources=sources, request_fingerprint=request_fingerprint,
                    **access_options,
                    process=self._answer_process(
                        process_draft, self._process_egress(selection, egress_authorization, no_external_payload=True, pre_called=pre_called),
                        {"citations": 1, "valid": True, "insufficient": False, "retried": False}, model_called=pre_called),
                )
        try:
            prepared = self._adapter_registry.prepare(
                selection, evidence, question_for_answer(question, turns), context.trace_id, transport,
            )
        except (ValueError, DocumentUnderstandingError) as error:
            raw_code = error.code if isinstance(error, DocumentUnderstandingError) else str(error)
            raise QuestionAnsweringError(
                raw_code if raw_code.startswith("TEXT_") else "TEXT_GENERATION_FAILED",
                status=503 if raw_code.startswith("TEXT_PROVIDER_") else 502,
            ) from None
        looked_up = bool(external) or bool(getattr(external, "mcp_used", False))  # MCP 결과가 모두 빠졌어도 답 형식 규칙과 다시 만들기는 같다
        if looked_up:
            prepared = replace(prepared, provider_payload=self._knowledge_answer_payload(prepared.provider_payload, bool(local_evidence), external))
        if self._limited_scope(external) is None and self._copied_partial(search_trace):
            prepared = replace(prepared, provider_payload=append_system_rule(prepared.provider_payload, COVERAGE_RULE))
        original_format = prepared.provider_payload.get("format")
        prepared = self._prepare_qa_structured_payload(context, prepared)
        process_draft["model"] = self._process_model(selection, prepared.provider_payload)
        # Only the existing verified QA adapter changes section evidence to
        # this choice schema (law); do not repeat its canonical ID/metadata checks.
        qa_law_schema = prepared.provider_payload.get("format") if (
            isinstance(prepared.request, GroundedQuestionRequest)
            and all(item.locator_kind == "section" for item in prepared.request.evidence)
            and prepared.provider_payload.get("format") != original_format
        ) else None
        frozen_bytes = canonical_json_bytes(prepared.provider_payload)
        transformer = getattr(self._egress, "prepare_payload", None)
        if callable(transformer):
            frozen_bytes = self._blocking(process_draft, lambda: transformer(context, frozen_bytes))
            prepared = replace(prepared, provider_payload=json.loads(frozen_bytes))
        egress_authorization = self._blocking(process_draft, lambda: self._egress.authorize(
            context, run_id=run_id, source_id=source_id,
            source_version_id=source_version_id, selection=selection,
            provider_payload=frozen_bytes,
            approved_authorization=approved_authorization,
            question=question, context_mode=context_mode,
            request_fingerprint=request_fingerprint,
        ))
        if egress_authorization.get("provider_owner") is False:
            return self._wait_for_provider_owner(
                context, run_id, request_fingerprint,
            )
        if (
            self._qa_structured_ollama_workspace_id
            and context.workspace_id == self._qa_structured_ollama_workspace_id
            and isinstance(prepared.adapter, OllamaTextGenerationAdapter)
            and isinstance(prepared.request, GroundedQuestionRequest)
            and 1 <= len(prepared.request.evidence) <= 5
            and (all(item.locator_kind == "docx_block" for item in prepared.request.evidence)
                 or all(item.locator_kind == "pptx_block" for item in prepared.request.evidence)
                 or all(item.locator_kind == "audio_segment" for item in prepared.request.evidence)
                 or (qa_law_schema is not None and prepared.provider_payload.get("format") == qa_law_schema))
            and len({(item.source_id, item.source_version_id) for item in prepared.request.evidence}) == 1
        ):
            # Canonical authorization remains sorted and immutable. Restore only
            # grammar property order after transformations, immediately before HTTP.
            schema = prepared.provider_payload.get("format")
            branches = schema.get("anyOf") if isinstance(schema, dict) else None
            order = ("insufficient", "cited_chunk_ids", "answer")
            if (isinstance(branches, list) and len(branches) == 2
                    and all(isinstance(branch, dict) and isinstance(branch.get("properties"), dict)
                            and set(branch["properties"]) == set(order) for branch in branches)):
                ordered_schema = {**schema, "anyOf": [
                    {**branch, "properties": {key: branch["properties"][key] for key in order}}
                    for branch in branches]}
                prepared = replace(prepared, provider_payload={
                    **prepared.provider_payload, "format": ordered_schema})
        recheck()
        try:
            self._charge_plan_call(context, selection, run_id, question)
            generate_trace: dict[str, object] = {}
            generated = self._generate_answer(context, prepared, cost_session, looked_up, generate_trace,
                                              getattr(external, "verdict", None), recheck, timing,
                                              limited=self._limited_scope(external) is not None)
        except (ValueError, DocumentUnderstandingError) as error:
            stopped = getattr(external, "verdict", None)
            asks = stopped is not None and stopped.reason == DOCUMENT_REASON and cost_session is None  # 문서로 답하지 못했을 뿐 물을 사실은 이미 안다
            if getattr(error, "timed_out", False) and not asks:
                raise QuestionAnsweringError("TEXT_GENERATION_TIMEOUT", status=504, retryable=True) from None
            raw_code = error.code if isinstance(error, DocumentUnderstandingError) else str(error)
            if asks:
                generate_trace["discarded"] = {"kind": generate_trace.get("first_error") or error_code(error), "again": error_code(error) if generate_trace.get("retried") else "not_tried"}
            code = (
                "TEXT_PROVIDER_UNAVAILABLE"
                if raw_code.startswith("UNDERSTANDING_PROVIDER_")
                or raw_code == "PROVIDER_CREDENTIAL_NOT_CONFIGURED"
                else raw_code
            )
            retryable = code in {
                "TEXT_PROVIDER_UNAVAILABLE", "TEXT_GENERATION_PROVIDER_UNAVAILABLE",
            }
            if (failure_capture is not None and egress_authorization.get("provider_owner") is True
                and context_mode == "raw_only" and 1 <= len(sources) <= 8
                and all(item.origin == "raw_source" for item in sources)
                and raw_code in {"TEXT_GENERATION_RESPONSE_INVALID", "TEXT_GENERATION_GROUNDING_INVALID"}):
                # credential/adapter/prepared/원예외는 보관하지 않고 운영 식별 필드만 복사한다.
                safe_selection = TextModelSelection(
                    provider_code=selection.provider_code, base_url=selection.base_url,
                    profile_id=selection.profile_id, deployment_id=selection.deployment_id,
                    model_id=selection.model_id, binding_version=selection.binding_version,
                    provider_kind=selection.provider_kind, connection_id=selection.connection_id,
                    credential_version=selection.credential_version, catalog_version=selection.catalog_version,
                    routing_owner=selection.routing_owner, daon_fallback_allowed=selection.daon_fallback_allowed,
                )
                failure_capture.append(_FinalQuestionFailure(
                    raw_code, safe_selection, dict(egress_authorization), sources,"raw_only",
                ))
            unanswered = getattr(getattr(external, "verdict", None), "unanswered", "")
            texts = {item.chunk_id: item.text for item in evidence}
            # 승인 지식 답이 값 검사에 두 번 걸리면 오류로 끝내지 않고 근거 문장을 그대로 보인다. 규칙 판정 답과 비용 장부를 쓰는 실행은 그대로 둔다.
            quoted = (quoted_evidence(question, error.confirmed, [texts[chunk_id] for chunk_id in error.cited if chunk_id in texts])
                      if isinstance(error, UnsupportedValues) and looked_up and cost_session is None and not asks and not unanswered
                      and (stopped is None or stopped.searched) else "")
            # 비용 장부를 쓰는 실행은 실패한 호출의 비용 처리를 바꾸지 않도록 기존대로 오류로 끝낸다.
            if not quoted and not asks and (not unanswered or cost_session is not None or raw_code not in {"TEXT_GENERATION_RESPONSE_INVALID", "TEXT_GENERATION_GROUNDING_INVALID"}):
                raise QuestionAnsweringError(
                    code if code.startswith("TEXT_") else "TEXT_GENERATION_FAILED",
                    status=503 if retryable else 502, retryable=retryable,
                ) from None
            if quoted:  # 인용은 옮긴 문장이 실제로 있는 근거만 남긴다
                shown = quoted.split("\n")
                generated = GroundedTextResult(quoted, tuple(chunk_id for chunk_id in error.cited if any(
                    line.endswith(sentence) for _heading, sentence in evidence_lines(texts.get(chunk_id, "")) for line in shown)), False, {})
            else:
                generated = GroundedTextResult(unanswered, (), True, {})  # 근거에 맞는 답을 만들지 못하면 원래 안내로 끝낸다
        generated = self._with_spent(timing, generated, cost_session)
        recheck()
        verdict = getattr(external, "verdict", None)
        if verdict is not None:
            answer = strip_dangling_citation_key(generated.answer)
            if verdict.searched:
                # 문서로 답할 때: 답 끝의 근거 목록을 지우고(근거는 따로 보인다), 묻지 않은 대상의 제목 아래 근거는 인용에서 뺀다.
                answer = shown_document_answer(question, answer, reason=verdict.reason)
                generated = replace(generated, cited_chunk_ids=on_subject_citations(
                    question, answer, generated.cited_chunk_ids, {item.chunk_id: item.text for item in evidence}))
            generated = replace(generated, answer=answer)
        elif getattr(external, "mcp_used", False):
            generated = replace(generated, answer=name_leaked_ids(drop_leaked_fields(generated.answer)) or generated.answer)
        no_basis = verdict is not None and verdict.searched and (generated.insufficient or generated.repaired)
        guard = answer_guard(generated.answer, searched=verdict.searched) if verdict is not None and not no_basis else None
        if guard:
            # 걸린 종류와 실행 번호만 남긴다. 답 글·값은 남기지 않는다(판정 감사 기록은 답을 만들기 전에 써서 로그로 남긴다).
            logging.getLogger(__name__).warning("answer_guard kind=%s run_id=%s", guard, run_id)
        # 사실 부족으로 멈춘 질문의 문서 답을 버렸으면, 모델이 근거 부족이라 했는지 검사에 걸렸는지와 다시 답한 결과도 남긴다(M02·M06은 기록이 없어 까닭을 확정하지 못했다).
        discarded = generate_trace.get("discarded")
        if discarded:
            logging.getLogger(__name__).warning("document_answer_discarded kind=%s again=%s run_id=%s", discarded["kind"], discarded["again"], run_id)
        if (guard or discarded) and self._answer_guard_audit is not None:
            # 「승인 근거 없음」이 AI 판단인지 안전장치인지 DB로 구별하게 따로 남긴다. 답 글·값은 남기지 않는다.
            # 진단 기록이라 저장이 실패해도 이미 비용을 낸 답(바꾼 답)은 저장한다.
            try:
                self._answer_guard_audit(context, {"kind": discarded["kind"] if discarded else guard, "run_id": run_id,
                                                   "replaced_with": "second_answer" if discarded and discarded["again"] == "answered" else "rule_notice" if verdict.unanswered else "no_basis" if verdict.searched else "guard_failed",
                                                   **({"again": discarded["again"]} if discarded else {})})
            except Exception:  # noqa: BLE001
                logging.getLogger(__name__).warning("answer_guard_audit_failed run_id=%s", run_id)
        if no_basis or (guard and verdict.searched):
            # N06: 모델이 근거 부족이라 했는데 인용 보정(N1-B08)으로 답이 된 경우도 승인 근거 없음으로 둔다.
            # 안전장치: 문서 대답이 예/아니오로 시작하거나 내부 값이 섞여도 승인 근거 없음으로 둔다.
            # 바꾼 답은 근거 부족으로 저장해 답변 과정·메모 저장 표시가 바뀐 답과 맞게 한다.
            generated = replace(generated, answer=verdict.unanswered or NO_BASIS_NOTICE, cited_chunk_ids=(), insufficient=True)
        elif guard:
            # 규칙 판정 답에 내부 값이 섞이면 답을 보여 주지 않는다. 판정 결과를 지어내지 않는다.
            notice = verdict.unjudged_notice()
            generated = replace(generated, answer=GUARD_FAILED_NOTICE + (f"\n\n{notice}" if notice else ""), cited_chunk_ids=(), insufficient=True)
        elif verdict is not None and verdict.disclosure():
            generated = replace(generated, answer=f"{generated.answer}\n\n{verdict.disclosure()}")
        limited = self._limited_scope(external)
        if limited is not None:
            text = without_absence(generated.answer)
            generated = replace(generated, answer=text, insufficient=generated.insufficient or only_refusal(text)) if text != generated.answer or only_refusal(text) else generated
            unanswered = verdict is not None and bool(verdict.unanswered)
            if generated.insufficient and not unanswered and not generated.answer.startswith(GUARD_FAILED_NOTICE):
                generated = replace(generated, answer=refusal(limited), cited_chunk_ids=())
            else:
                # 답하지 않은 부분이 있으면 어느 쪽이 빠졌는지 모두, 아니면 답이 인용한 문서의 범위만 적는다.
                cited = set(generated.cited_chunk_ids)
                used = None if unanswered or CANNOT_ANSWER in generated.answer else {item.document_id for item in external if item.chunk.chunk_id in cited}
                scope_text = scope_note(limited, used)
                if scope_text:
                    generated = replace(generated, answer=f"{generated.answer}\n\n{scope_text}")
        elif copied := self._copied_partial(search_trace):
            text = without_absence(generated.answer)
            if (generated.insufficient or only_refusal(text)) and (verdict is None or not verdict.unanswered) and not generated.answer.startswith(GUARD_FAILED_NOTICE):
                generated = replace(generated, answer=copied_refusal(copied), cited_chunk_ids=(), insufficient=True)
            elif CANNOT_ANSWER in text:
                generated = replace(generated, answer=f"{text}\n\n{copied_note(copied)}")
        note = self._mcp_failure_note(external)
        if note:
            generated = replace(generated, answer=f"{generated.answer}\n\n{note}")
        evidence_ids = {item.chunk_id for item in evidence}
        cited_now = set(generated.cited_chunk_ids)
        process_draft["coverage"] = self._process_coverage(external, tuple(chunk for chunk in evidence if chunk.chunk_id in cited_now))  # 끝낸 답이 인용한 문서로 맞춘다
        process = self._answer_process(process_draft, self._process_egress(selection, egress_authorization), {
            "citations": len(generated.cited_chunk_ids),
            "valid": all(chunk_id in evidence_ids for chunk_id in generated.cited_chunk_ids),
            "insufficient": bool(generated.insufficient), "retried": bool(generate_trace.get("retried")),
        })
        external_storage: dict[str, object] = {}
        if external:
            local_ids = {item.chunk_id for item in local_evidence}
            external_by_id = {item.chunk.chunk_id: item for item in external}
            external_storage = {"external_citations": tuple(external_by_id[chunk_id] for chunk_id in generated.cited_chunk_ids if chunk_id in external_by_id)}
            generated = replace(generated, cited_chunk_ids=tuple(chunk_id for chunk_id in generated.cited_chunk_ids if chunk_id in local_ids))
            evidence = tuple(local_evidence[:evidence_shares(external)[2]])
        return self._repository.persist_completed(
            context, run_id=run_id, source_id=source_id,
            source_version_id=source_version_id, question=question,
            selection=selection, evidence=evidence, result=generated,
            **external_storage,
            provider_called=True,
            egress_authorization=egress_authorization,
            context_mode=context_mode, context_sources=sources,
            request_fingerprint=request_fingerprint,
            process=process,
        )

    def replay(
        self, context: QuestionContext, *, run_id: str, request_fingerprint: str,
    ) -> StoredQuestionAnswer | None:
        completed = self._repository.load_completed_for_replay(
            context, run_id, request_fingerprint,
        )
        if completed is not None:
            return completed
        failed_replay = getattr(self._repository, "load_failed_for_replay", None)
        if callable(failed_replay) and failed_replay(context, run_id, request_fingerprint):
            raise QuestionAnsweringError("QUESTION_NEW_RUN_REQUIRED", status=409, retryable=True)
        return None
