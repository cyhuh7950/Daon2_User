"""Provider-independent original-document understanding with validation-only parsing."""

from __future__ import annotations

import base64
import json
import os
import re
import secrets
import socket
import time
import unicodedata
import urllib.error
import urllib.request
from dataclasses import dataclass, field
from datetime import date
from email.utils import parsedate_to_datetime
from typing import Callable, Mapping, Protocol, cast
from urllib.parse import urlsplit

from .provider_settings import ProviderSettingsSnapshot


_SAFE_ID = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:-]{0,255}$")
_MAX_RESPONSE_BYTES = 2 * 1024 * 1024
_ISO_DATE = re.compile(r"(?<!\d)(\d{4})[-./](\d{1,2})[-./](\d{1,2})(?!\d)")
_KOREAN_DATE = re.compile(r"(?<!\d)(\d{4})\s*년\s*(\d{1,2})\s*월\s*(\d{1,2})\s*일")
_IDENTIFIER = re.compile(r"(?<![a-z0-9])[a-z0-9]+(?:[-_.:/][a-z0-9]+)*(?![a-z0-9])")
_UNIT_KIND = {
    "day": "day", "days": "day", "일": "day",
    "week": "week", "weeks": "week", "주": "week",
    "month": "month", "months": "month", "개월": "month",
    "year": "year", "years": "year", "년": "year",
    "hour": "hour", "hours": "hour", "시간": "hour",
    "minute": "minute", "minutes": "minute", "분": "minute",
    "second": "second", "seconds": "second", "초": "second",
    "item": "item", "items": "item", "건": "item", "개": "item",
    "catalogue record": "item", "catalogue records": "item", "catalog record": "item", "catalog records": "item",
    "sample": "item", "samples": "item",
    "phase": "phase", "phases": "phase", "단계": "phase",
    "%": "percent", "percent": "percent", "퍼센트": "percent",
}
_UNIT_PATTERN = "|".join(sorted((re.escape(unit) for unit in _UNIT_KIND), key=len, reverse=True))
_WORD_NUMBERS = dict(zip("one two three four five six seven eight nine ten eleven twelve".split(), range(1, 13)))
_WORD_QUANTITY = re.compile(
    rf"(?<![a-z0-9_-])(?P<number>{'|'.join(_WORD_NUMBERS)})[ -]+(?P<unit>{_UNIT_PATTERN})(?![a-z])"
)
_PHASE_ORDINAL = re.compile(rf"\bphase\s+(?P<number>\d+|{'|'.join(_WORD_NUMBERS)})\b")
_KOREAN_WEEK_NUMBERS = dict(zip("한 두 세 네 다섯 여섯 일곱 여덟 아홉 열".split(), range(1, 11)))
_KOREAN_WEEK = re.compile(
    rf"(?<![가-힣])(?P<number>{'|'.join(_KOREAN_WEEK_NUMBERS)})\s+주(?=$|[\s\W]|이내|동안|간|에|는|를|부터|까지)"
)
_QUANTITY = re.compile(
    rf"(?<![a-z0-9])(?P<number>\d+(?:[.,]\d+)?)\s*(?P<unit>{_UNIT_PATTERN})(?![a-z])"
)
_NUMBER = re.compile(r"(?<![a-z0-9])\d+(?:[.,]\d+)?(?![a-z0-9])")
_CREDENTIAL_ENV = {
    "CEREBRAS": "CEREBRAS_API_KEY", "GROQ": "GROQ_API_KEY",
    "MISTRAL": "MISTRAL_API_KEY", "OPENAI": "OPENAI_API_KEY",
    "UPSTAGE": "UPSTAGE_API_KEY", "GEMINI": "GEMINI_API_KEY",
    "OPENROUTER": "OPENROUTER_API_KEY", "ANTHROPIC": "ANTHROPIC_API_KEY",
    "OLLAMA": "OLLAMA_BASE_URL",
}


def _canonical_number(value: str) -> str:
    normalized = value.replace(",", "")
    integer, separator, fraction = normalized.partition(".")
    integer = integer.lstrip("0") or "0"
    fraction = fraction.rstrip("0")
    return f"{integer}{separator if fraction else ''}{fraction}"


def _evidence_anchors(value: str) -> frozenset[str]:
    """Extract deterministic material anchors for validation-only reconciliation."""
    remaining = unicodedata.normalize("NFKC", value).casefold()
    anchors: set[str] = set()

    def date_anchor(match: re.Match[str]) -> str:
        year, month, day = (int(part) for part in match.groups())
        anchors.add(f"date:{year:04d}-{month:02d}-{day:02d}")
        return " " * len(match.group(0))

    remaining = _ISO_DATE.sub(date_anchor, remaining)
    remaining = _KOREAN_DATE.sub(date_anchor, remaining)
    remaining = _WORD_QUANTITY.sub(lambda match: f"{_WORD_NUMBERS[match['number']]} {match['unit']}", remaining)
    remaining = _PHASE_ORDINAL.sub(lambda match: f"{_WORD_NUMBERS.get(match['number'], match['number'])} phase", remaining)
    remaining = _KOREAN_WEEK.sub(lambda match: f"{_KOREAN_WEEK_NUMBERS[match['number']]}주", remaining)

    def identifier_anchor(match: re.Match[str]) -> str:
        token = match.group(0)
        if any(character.isalpha() for character in token) and any(character.isdigit() for character in token):
            anchors.add(f"identifier:{token}")
            return " " * len(token)
        return token

    remaining = _IDENTIFIER.sub(identifier_anchor, remaining)

    def quantity_anchor(match: re.Match[str]) -> str:
        anchors.add(
            f"quantity:{_canonical_number(match.group('number'))}:{_UNIT_KIND[match.group('unit')]}"
        )
        return " " * len(match.group(0))

    remaining = _QUANTITY.sub(quantity_anchor, remaining)
    anchors.update(f"number:{_canonical_number(match.group(0))}" for match in _NUMBER.finditer(remaining))
    return frozenset(anchors)


_COMPACT_DATE = re.compile(r"(?<![\w.-])((?:19|20)\d{2})(\d{2})(\d{2})(?![\w-]|\.\d)")


def source_anchors(value: str) -> frozenset[str]:
    """답을 대조할 근거 쪽 값. 공공 API가 주는 20250131 같은 여덟 자리 날짜는 2025-01-31과 같은 날짜로도 본다."""
    dates = set()
    for match in _COMPACT_DATE.finditer(unicodedata.normalize("NFKC", value)):
        try:
            dates.add("date:" + date(*map(int, match.groups())).isoformat())
        except ValueError:
            continue
    return _evidence_anchors(value) | dates


def _has_material_evidence_conflict(key_facts: tuple[str, ...], parser_text: str) -> bool:
    """Detect only missing material anchors; wording differences remain informational."""
    parser_anchors = _evidence_anchors(parser_text)
    return any(
        bool(fact_anchors) and not fact_anchors.issubset(parser_anchors)
        for fact in key_facts
        if (fact_anchors := _evidence_anchors(fact))
    )


@dataclass(frozen=True, slots=True, repr=False)
class DocumentFailureEvidence:
    capability: str | None
    dependency_connection_id: str | None
    failure_kind: str

    def __post_init__(self):
        if ((self.capability is not None and self.capability not in
                ("text_generation", "image_understanding", "document_parsing", "speech_to_text"))
                or (self.dependency_connection_id is not None and (type(self.dependency_connection_id) is not str
                    or _SAFE_ID.fullmatch(self.dependency_connection_id) is None))
                or self.failure_kind not in ("connection_availability", "role_runtime", "non_availability", "unknown")):
            raise ValueError("DOCUMENT_FAILURE_EVIDENCE_INVALID")


class DocumentUnderstandingError(RuntimeError):
    def __init__(self, code: str, *, status: int = 400, retryable: bool = False,
                 failure_evidence: DocumentFailureEvidence | None = None, timed_out: bool = False,
                 rate_limited: bool = False, retry_after: float | None = None) -> None:
        if failure_evidence is not None and type(failure_evidence) is not DocumentFailureEvidence:
            raise ValueError("DOCUMENT_FAILURE_EVIDENCE_INVALID")
        self.code = code
        self.status = status
        self.retryable = retryable
        self.failure_evidence = failure_evidence
        self.timed_out = timed_out  # 제한 시간 안에 응답이 끝나지 않았다(중계 서버의 시간 초과 응답 포함)
        self.rate_limited = rate_limited  # Provider가 사용 한도 초과(429)로 거절했다
        self.retry_after = retry_after  # Provider가 알려 준 재시도까지 남은 초(없거나 못 읽으면 None)
        super().__init__(code)


def _retry_after_seconds(headers: object) -> float | None:
    """Retry-After 헤더(초 또는 HTTP 날짜)를 남은 초로 읽는다. 없거나 읽을 수 없으면 None."""
    raw = str((headers.get("Retry-After") if headers is not None else None) or "").strip()  # type: ignore[attr-defined]
    if raw.isascii() and raw.isdigit() and len(raw) <= 9:
        return float(raw)
    try:
        when = parsedate_to_datetime(raw)
        return max(0.0, when.timestamp() - time.time())
    except (ValueError, TypeError, IndexError, OverflowError):
        return None


def _failure_call(capability, connection_id, call, *, default_kind="unknown"):
    """실제 호출 stage 결속. 공용/재사용 예외를 수정하거나 code에서 kind를 추정하지 않는다."""
    try:
        return call()
    except DocumentUnderstandingError as error:
        previous = error.failure_evidence
        kind = default_kind
        if previous is not None:
            if ((previous.capability, previous.dependency_connection_id) == (None, None)
                    or (previous.capability, previous.dependency_connection_id) == (capability, connection_id)):
                kind = previous.failure_kind
            else:
                kind = "unknown"  # 다른 stage에 이미 결속된 근거를 재사용하지 않는다.
        raise DocumentUnderstandingError(error.code, status=error.status, retryable=error.retryable,
            failure_evidence=DocumentFailureEvidence(capability, connection_id, kind)) from None


def _transport_failure_kind(error, *, response_started):
    """연결 복귀 관측의 근거는 typed connect 실패만. retryable/문자열은 증명이 아니다."""
    if isinstance(error, urllib.error.HTTPError):
        return "role_runtime" if error.code in (408, 429) or 500 <= error.code <= 599 else "non_availability"
    reason = error.reason if isinstance(error, urllib.error.URLError) else error
    if not response_started and isinstance(reason, (socket.gaierror, ConnectionRefusedError)):
        return "connection_availability"
    if response_started and isinstance(reason, TimeoutError):
        return "role_runtime"
    return "unknown"


@dataclass(frozen=True, slots=True)
class DocumentUnderstandingRequest:
    source_id: str
    source_version_id: str
    filename: str
    content: bytes
    trace_id: str
    prompt_version: str
    policy_version: str
    before_send: Callable[[str], None] | None = field(default=None, repr=False, compare=False)

    def __post_init__(self) -> None:
        if self.before_send is not None and not callable(self.before_send):
            raise DocumentUnderstandingError("UNDERSTANDING_REQUEST_INVALID")
        identifiers = (
            self.source_id, self.source_version_id, self.trace_id,
            self.prompt_version, self.policy_version,
        )
        if any(not isinstance(value, str) or not _SAFE_ID.fullmatch(value) for value in identifiers):
            raise DocumentUnderstandingError("UNDERSTANDING_REQUEST_INVALID")
        if (
            not isinstance(self.filename, str) or not self.filename.lower().endswith(".pdf")
            or not isinstance(self.content, bytes) or not self.content.startswith(b"%PDF-")
        ):
            raise DocumentUnderstandingError("UNDERSTANDING_PDF_INVALID")


@dataclass(frozen=True, slots=True)
class DocumentModelSelection:
    provider_code: str
    base_url: str
    semantic_deployment_id: str
    semantic_model_id: str
    parser_deployment_id: str
    parser_model_id: str
    binding_version: int
    semantic_connection_id: str | None = None
    semantic_credential_version: int = 0
    semantic_base_url: str | None = None
    parser_connection_id: str | None = None
    parser_credential_version: int = 0
    parser_base_url: str | None = None


@dataclass(frozen=True, slots=True)
class SemanticUnderstanding:
    title: str
    summary: str
    key_facts: tuple[str, ...]


@dataclass(frozen=True, slots=True)
class ParserValidation:
    text: str
    markdown: str
    html: str
    pages: tuple[int, ...]
    page_texts: tuple[tuple[int, str], ...] = ()
    role: str = "validation_only"
    regions: tuple[dict[str, str], ...] = ()
    cell_evidence: tuple[dict[str, str], ...] = ()
    block_evidence: tuple[dict[str, str], ...] = ()
    slide_evidence: tuple[dict[str, str], ...] = ()
    audio_evidence: tuple[dict[str, str], ...] = ()


@dataclass(frozen=True, slots=True)
class DocumentUnderstandingResult:
    source_id: str
    source_version_id: str
    status: str
    substates: tuple[str, ...]
    semantic: SemanticUnderstanding
    parser: ParserValidation
    lineage: Mapping[str, str]
    conflict: str | None = None


class ProviderCredentialResolver(Protocol):
    def resolve(self, provider_code: str) -> str: ...


class ServerProviderCredentialResolver:
    """Resolve secrets only inside the server process; never serialize them."""

    def resolve(self, provider_code: str) -> str:
        variable = _CREDENTIAL_ENV.get(provider_code)
        value = "" if variable is None else os.environ.get(variable, "").strip()
        if not value:
            raise DocumentUnderstandingError("PROVIDER_CREDENTIAL_NOT_CONFIGURED", status=503)
        return value


def resolve_document_model_selection(snapshot: ProviderSettingsSnapshot) -> DocumentModelSelection:
    semantic_id = snapshot.role_bindings.get("vision")
    parser_id = snapshot.role_bindings.get("document_parser")
    if not semantic_id:
        raise DocumentUnderstandingError("UNDERSTANDING_MODEL_NOT_SELECTED", status=409)
    if not parser_id:
        raise DocumentUnderstandingError("DOCUMENT_PARSER_MODEL_NOT_SELECTED", status=409)
    deployments = {item.deployment_id: item for item in snapshot.deployments}
    semantic = deployments.get(semantic_id)
    parser = deployments.get(parser_id)
    if semantic is None or not semantic.active or "vision" not in semantic.roles:
        raise DocumentUnderstandingError("UNDERSTANDING_MODEL_UNAVAILABLE", status=409)
    if parser is None or not parser.active or "document_parser" not in parser.roles:
        raise DocumentUnderstandingError("DOCUMENT_PARSER_MODEL_UNAVAILABLE", status=409)
    if semantic.provider_code != parser.provider_code:
        raise DocumentUnderstandingError("DOCUMENT_MODEL_PROVIDER_MISMATCH", status=409)
    profiles = {item.profile_id: item for item in snapshot.profiles}
    profile = profiles.get(semantic.profile_id)
    if (
        profile is None or profile.profile_id != parser.profile_id or not profile.active
        or not profile.credential_configured
    ):
        raise DocumentUnderstandingError("DOCUMENT_PROVIDER_UNAVAILABLE", status=409)
    return DocumentModelSelection(
        semantic.provider_code, profile.base_url, semantic.deployment_id, semantic.model_id,
        parser.deployment_id, parser.model_id, snapshot.binding_version,
    )


class DocumentUnderstandingTransport(Protocol):
    def post_json(self, *, url: str, api_key: str, payload: dict[str, object], timeout_seconds: float) -> dict[str, object]: ...
    def post_multipart(self, *, url: str, api_key: str, fields: dict[str, str], filename: str, content: bytes, timeout_seconds: float) -> dict[str, object]: ...


class _NoRedirectHandler(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):  # type: ignore[no-untyped-def]
        return None


class UrlLibDocumentUnderstandingTransport:
    """Bounded HTTPS transport with stable, secret-free upstream errors."""

    def __init__(self, *, disable_environment_proxy: bool = False) -> None:
        self._disable_environment_proxy = disable_environment_proxy

    def _request(self, request: urllib.request.Request, timeout_seconds: float | None) -> dict[str, object]:
        response_started = False
        try:
            handlers = (urllib.request.ProxyHandler({}), _NoRedirectHandler()) if self._disable_environment_proxy else (_NoRedirectHandler(),)
            opener = urllib.request.build_opener(*handlers)
            with opener.open(request, timeout=timeout_seconds) as response:
                response_started = True
                raw = response.read(_MAX_RESPONSE_BYTES + 1)
        except urllib.error.HTTPError as error:
            retryable = error.code in {408, 429} or error.code >= 500
            code = "UNDERSTANDING_PROVIDER_UNAVAILABLE" if retryable else "UNDERSTANDING_PROVIDER_REJECTED"
            kind = _transport_failure_kind(error, response_started=response_started)
            raise DocumentUnderstandingError(code, status=503 if retryable else 502, retryable=retryable,
                failure_evidence=DocumentFailureEvidence(None, None, kind), timed_out=error.code in {408, 504, 524},
                rate_limited=error.code == 429, retry_after=_retry_after_seconds(error.headers) if error.code == 429 else None) from None
        except (urllib.error.URLError, TimeoutError, OSError) as error:
            raise DocumentUnderstandingError(
                "UNDERSTANDING_PROVIDER_UNAVAILABLE", status=503, retryable=True,
                failure_evidence=DocumentFailureEvidence(None, None, _transport_failure_kind(error, response_started=response_started)),
                timed_out=isinstance(error.reason if isinstance(error, urllib.error.URLError) else error, TimeoutError),
            ) from None
        if len(raw) > _MAX_RESPONSE_BYTES:
            raise DocumentUnderstandingError("UNDERSTANDING_PROVIDER_RESPONSE_TOO_LARGE", status=502,
                failure_evidence=DocumentFailureEvidence(None, None, "non_availability"))
        try:
            parsed = json.loads(raw.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError):
            raise DocumentUnderstandingError("UNDERSTANDING_PROVIDER_RESPONSE_INVALID", status=502,
                failure_evidence=DocumentFailureEvidence(None, None, "non_availability")) from None
        if not isinstance(parsed, dict):
            raise DocumentUnderstandingError("UNDERSTANDING_PROVIDER_RESPONSE_INVALID", status=502,
                failure_evidence=DocumentFailureEvidence(None, None, "non_availability"))
        return cast(dict[str, object], parsed)

    def post_json(
        self, *, url: str, api_key: str, payload: dict[str, object], timeout_seconds: float,
    ) -> dict[str, object]:
        request = urllib.request.Request(
            url, data=json.dumps(payload, separators=(",", ":")).encode("utf-8"),
            headers={"Authorization": f"Bearer {api_key}", "Content-Type": "application/json"},
            method="POST",
        )
        return self._request(request, timeout_seconds)

    def post_json_no_auth(
        self, *, url: str, payload: dict[str, object], timeout_seconds: float | None,
    ) -> dict[str, object]:
        request = urllib.request.Request(
            url, data=json.dumps(payload, separators=(",", ":")).encode("utf-8"),
            headers={"Content-Type": "application/json"}, method="POST",
        )
        return self._request(request, timeout_seconds)

    def get_json_no_auth(self, *, url: str, timeout_seconds: float) -> dict[str, object]:
        return self._request(urllib.request.Request(url, method="GET"), timeout_seconds)

    def post_json_headers(
        self, *, url: str, headers: Mapping[str, str], payload: dict[str, object],
        timeout_seconds: float,
    ) -> dict[str, object]:
        if (
            set(headers) not in ({"anthropic-version"}, {"x-api-key", "anthropic-version"})
            or headers.get("anthropic-version") != "2023-06-01"
            or ("x-api-key" in headers and (
                not isinstance(headers["x-api-key"], str)
                or not headers["x-api-key"]
                or len(headers["x-api-key"]) > 16384
                or any(not 33 <= ord(character) <= 126 for character in headers["x-api-key"])
            ))
            or not 1 <= timeout_seconds <= 120
        ):
            raise DocumentUnderstandingError("UNDERSTANDING_PROVIDER_HEADERS_INVALID", status=502)
        request = urllib.request.Request(
            url, data=json.dumps(payload, separators=(",", ":")).encode("utf-8"),
            headers={**headers, "Content-Type": "application/json"}, method="POST",
        )
        return self._request(request, timeout_seconds)

    def post_multipart(
        self, *, url: str, api_key: str, fields: dict[str, str], filename: str,
        content: bytes, timeout_seconds: float,
    ) -> dict[str, object]:
        boundary = f"----daon-{secrets.token_hex(16)}"
        parts: list[bytes] = []
        for name, value in fields.items():
            parts.append(
                f'--{boundary}\r\nContent-Disposition: form-data; name="{name}"\r\n\r\n{value}\r\n'.encode("utf-8")
            )
        safe_filename = filename.replace('"', "_").replace("\r", "_").replace("\n", "_")
        parts.append(
            f'--{boundary}\r\nContent-Disposition: form-data; name="document"; filename="{safe_filename}"\r\nContent-Type: application/pdf\r\n\r\n'.encode("utf-8")
            + content + b"\r\n"
        )
        parts.append(f"--{boundary}--\r\n".encode("ascii"))
        request = urllib.request.Request(
            url, data=b"".join(parts),
            headers={
                "Authorization": f"Bearer {api_key}",
                "Content-Type": f"multipart/form-data; boundary={boundary}",
            },
            method="POST",
        )
        return self._request(request, timeout_seconds)


class UpstageDocumentUnderstandingAdapter:
    _SUBSTATES = (
        "vision_llm_understanding", "parser_ocr_validation", "evidence_reconciliation",
    )
    _SCHEMA: dict[str, object] = {
        "type": "json_schema",
        "json_schema": {
            "name": "daon_document_understanding",
            "strict": True,
            "schema": {
                "type": "object",
                "properties": {
                    "title": {
                        "type": "string",
                        "description": "Document title in the original source language; do not translate",
                    },
                    "summary": {
                        "type": "string",
                        "description": "Summary in the original source language; do not translate",
                    },
                    "key_facts": {
                        "type": "array", "items": {"type": "string"},
                        "description": (
                            "Key facts using the original source language and wording; "
                            "do not translate or paraphrase"
                        ),
                    },
                },
                "required": ["title", "summary", "key_facts"],
                "additionalProperties": False,
            },
        },
    }

    def __init__(
        self, *, transport: DocumentUnderstandingTransport, api_key: str,
        parser_api_key: str | None = None,
        timeout_seconds: float = 60.0,
    ) -> None:
        if not api_key or not 1 <= timeout_seconds <= 120:
            raise DocumentUnderstandingError("UNDERSTANDING_ADAPTER_CONFIG_INVALID")
        self._transport = transport
        self._api_key = api_key
        self._parser_api_key = parser_api_key or api_key
        self._timeout_seconds = timeout_seconds

    def __repr__(self) -> str:
        return f"{type(self).__name__}(credential_configured=True, timeout_seconds={self._timeout_seconds})"

    @staticmethod
    def _base_url(selection: DocumentModelSelection) -> str:
        parsed = urlsplit(selection.base_url)
        if (
            selection.provider_code != "UPSTAGE" or parsed.scheme != "https"
            or parsed.hostname != "api.upstage.ai" or parsed.username is not None
            or parsed.password is not None or parsed.query or parsed.fragment
        ):
            raise DocumentUnderstandingError("UPSTAGE_ENDPOINT_INVALID", status=409)
        return selection.base_url.rstrip("/")

    @staticmethod
    def _semantic(response: Mapping[str, object]) -> tuple[SemanticUnderstanding, str]:
        try:
            choices = cast(list[object], response["choices"])
            message = cast(dict[str, object], cast(dict[str, object], choices[0])["message"])
            raw_content = message["content"]
            content = json.loads(raw_content) if isinstance(raw_content, str) else raw_content
            value = cast(dict[str, object], content)
            title = str(value["title"]).strip()
            summary = str(value["summary"]).strip()
            facts = tuple(str(item).strip() for item in cast(list[object], value["key_facts"]))
            revision = str(response["model"]).strip()
        except (KeyError, IndexError, TypeError, ValueError, json.JSONDecodeError):
            raise DocumentUnderstandingError("UNDERSTANDING_PROVIDER_RESPONSE_INVALID", status=502) from None
        if not title or not summary or not facts or any(not fact for fact in facts) or not revision:
            raise DocumentUnderstandingError("UNDERSTANDING_PROVIDER_RESPONSE_INVALID", status=502)
        return SemanticUnderstanding(title, summary, facts), revision

    @staticmethod
    def _parser(response: Mapping[str, object]) -> tuple[ParserValidation, str]:
        try:
            content = cast(dict[str, object], response["content"])
            text = str(content["text"]).strip()
            markdown = str(content.get("markdown", ""))
            html = str(content.get("html", ""))
            elements = cast(list[object], response["elements"])
            pages = tuple(sorted({
                int(cast(dict[str, object], element)["page"])
                for element in elements if isinstance(element, dict) and "page" in element
            }))
            page_parts: dict[int, list[str]] = {}
            for element in elements:
                if not isinstance(element, dict) or "page" not in element:
                    continue
                element_content = element.get("content")
                if not isinstance(element_content, dict):
                    continue
                part = str(element_content.get("text", "")).strip()
                if part:
                    page_parts.setdefault(int(element["page"]), []).append(part)
            revision = str(response["model"]).strip()
        except (KeyError, TypeError, ValueError):
            raise DocumentUnderstandingError("PARSER_VALIDATION_RESPONSE_INVALID", status=502) from None
        if not text or not pages or any(page < 1 for page in pages) or not revision:
            raise DocumentUnderstandingError("PARSER_VALIDATION_RESPONSE_INVALID", status=502)
        page_texts = (
            ((pages[0], text),)
            if len(pages) == 1
            else tuple(
                (page, "\n".join(page_parts[page]))
                for page in pages if page_parts.get(page)
            )
        )
        return ParserValidation(text, markdown, html, pages, page_texts), revision

    def understand(
        self, request: DocumentUnderstandingRequest, selection: DocumentModelSelection,
    ) -> DocumentUnderstandingResult:
        base_url = self._base_url(selection)
        semantic_base_url = selection.semantic_base_url or base_url
        parser_base_url = selection.parser_base_url or base_url
        if self._base_url(DocumentModelSelection(
            selection.provider_code, semantic_base_url,
            selection.semantic_deployment_id, selection.semantic_model_id,
            selection.parser_deployment_id, selection.parser_model_id,
            selection.binding_version,
        )) != semantic_base_url.rstrip("/"):
            raise DocumentUnderstandingError("UPSTAGE_ENDPOINT_INVALID", status=409)
        if self._base_url(DocumentModelSelection(
            selection.provider_code, parser_base_url,
            selection.semantic_deployment_id, selection.semantic_model_id,
            selection.parser_deployment_id, selection.parser_model_id,
            selection.binding_version,
        )) != parser_base_url.rstrip("/"):
            raise DocumentUnderstandingError("UPSTAGE_ENDPOINT_INVALID", status=409)
        encoded = base64.b64encode(request.content).decode("ascii")
        if request.before_send is not None:
            request.before_send("image_understanding")
        semantic_response = _failure_call("image_understanding", selection.semantic_connection_id, lambda: self._transport.post_json(
            url=f"{semantic_base_url.rstrip('/')}/information-extraction",
            api_key=self._api_key,
            payload={
                "model": selection.semantic_model_id,
                "messages": [{"role": "user", "content": [
                    {
                        "type": "image_url",
                        "image_url": {"url": f"data:application/pdf;base64,{encoded}"},
                    },
                ]}],
                "response_format": self._SCHEMA,
            },
            timeout_seconds=self._timeout_seconds,
        ))
        semantic, semantic_revision = _failure_call("image_understanding", selection.semantic_connection_id,
            lambda: self._semantic(semantic_response), default_kind="non_availability")
        if request.before_send is not None:
            request.before_send("document_parsing")
        parser_response = _failure_call("document_parsing", selection.parser_connection_id, lambda: self._transport.post_multipart(
            url=f"{parser_base_url.rstrip('/')}/document-digitization", api_key=self._parser_api_key,
            fields={
                "model": selection.parser_model_id,
                "ocr": "force",
                "output_formats": '["text","html","markdown"]',
            },
            filename=request.filename, content=request.content,
            timeout_seconds=self._timeout_seconds,
        ))
        parser, parser_revision = _failure_call("document_parsing", selection.parser_connection_id,
            lambda: self._parser(parser_response), default_kind="non_availability")
        conflict = (
            "UNDERSTANDING_PARSER_CONFLICT"
            if _has_material_evidence_conflict(semantic.key_facts, parser.text)
            else None
        )
        return DocumentUnderstandingResult(
            request.source_id, request.source_version_id,
            "needs_review" if conflict else "ready", self._SUBSTATES, semantic, parser,
            {
                "provider_code": selection.provider_code,
                "semantic_connection_id": selection.semantic_connection_id or selection.semantic_deployment_id,
                "semantic_credential_version": str(selection.semantic_credential_version),
                "semantic_deployment_id": selection.semantic_deployment_id,
                "semantic_model_id": selection.semantic_model_id,
                "semantic_model_revision": semantic_revision,
                "parser_deployment_id": selection.parser_deployment_id,
                "parser_connection_id": selection.parser_connection_id or selection.parser_deployment_id,
                "parser_credential_version": str(selection.parser_credential_version),
                "parser_model_id": selection.parser_model_id,
                "parser_model_revision": parser_revision,
                "parser_role": "validation_only",
                "binding_version": str(selection.binding_version),
                "prompt_version": request.prompt_version,
                "policy_version": request.policy_version,
                "trace_id": request.trace_id,
            },
            conflict,
        )
