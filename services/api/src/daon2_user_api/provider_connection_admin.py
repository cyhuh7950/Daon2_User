"""System-scoped provider connection administration and durable mutation replay."""

from __future__ import annotations

from dataclasses import dataclass, field, replace
from datetime import datetime, timezone
import hashlib
import re
import os
import uuid
from typing import Any, Callable, Mapping, Sequence, TypeVar, cast

from psycopg import Connection
from psycopg.errors import ForeignKeyViolation
from psycopg.types.json import Jsonb

from .cloud_storage import CloudAccessContext, PostgresCloudStore
from .data_canon import canonical_json_bytes
from .provider_connection_adapters import AdapterError, AdapterRegistry, OmniRouteAdapter, verify_models_or_listed
from .provider_catalog import ProviderCatalog, ProviderCatalogError, _valid_model_id
from .provider_credentials import (
    EncryptedCredential,
    ProviderConnection,
    ProviderCredentialCipher,
    ProviderCredentialError,
)
from .provider_settings import ProviderSettingsError, provider_requires_credential, validate_provider_base_url


DEFAULT_PROVIDER_ENDPOINTS = {
    "CEREBRAS": "https://api.cerebras.ai/v1",
    "GROQ": "https://api.groq.com/openai/v1",
    "MISTRAL": "https://api.mistral.ai/v1",
    "OPENAI": "https://api.openai.com/v1",
    "UPSTAGE": "https://api.upstage.ai/v1",
    "GEMINI": "https://generativelanguage.googleapis.com/v1beta",
    "OPENROUTER": "https://openrouter.ai/api/v1",
    "ANTHROPIC": "https://api.anthropic.com/v1",
    "OLLAMA": "http://localhost:11434",
    "OMNIROUTE": "http://localhost:20128/v1",
    "EOUL_GATEWAY": "http://localhost:8660",
    "MEDIA_BRIDGE": "http://127.0.0.1:8642/v1",
    "SENTENCE_TRANSFORMERS": "http://localhost:8000",
}

FIXED_ROUTER_AUTO_IDS = {"OMNIROUTE": "auto", "OPENROUTER": "openrouter/auto"}


def _router_auto_id(provider_code: str, adapter_type: str, value: str | None) -> str | None:
    fixed = FIXED_ROUTER_AUTO_IDS.get(provider_code)
    if fixed is not None:
        if value is not None and value != fixed:
            raise ProviderConnectionAdminError("PROVIDER_AUTO_MODEL_ID_INVALID", 409)
        return fixed
    if value is None:
        return None
    if provider_code != "CUSTOM" or adapter_type != "openai_compatible":
        raise ProviderConnectionAdminError("PROVIDER_AUTO_MODEL_ID_INVALID", 409)
    try:
        return _valid_model_id(value)
    except ProviderCatalogError:
        raise ProviderConnectionAdminError("PROVIDER_AUTO_MODEL_ID_INVALID", 409) from None


def _omniroute_models(provider_code: str, allowed: Sequence[str], logical: Sequence[str]) -> tuple[str, ...]:
    model_ids = tuple(allowed or logical) if provider_code == "OMNIROUTE" else tuple(allowed)
    return model_ids  # 허용 모델 개수는 사용자가 정한다(고정 개수 제한 없음)


def _models_with_auto(
    connection_id: str, provider_code: str, auto_model_id: str | None, models: Sequence[object],
    *, auto_from_probe: bool = False,
) -> tuple[object, ...]:
    merged = list(models)
    if auto_from_probe and auto_model_id is not None:
        merged = [
            replace(model, catalog_origin="logical") if model.model_id == auto_model_id else model
            for model in merged
        ]
    if auto_model_id is not None and not any(model.model_id == auto_model_id for model in merged):
        merged.append(ProviderCatalog.logical_auto_model(connection_id, provider_code, auto_model_id))
    return tuple(merged)


class ProviderConnectionAdminError(RuntimeError):
    def __init__(
        self, code: str, status: int = 400, *, retryable: bool = False,
        references: Mapping[str, int] | None = None,
        details: Mapping[str, object] | None = None,
    ) -> None:
        self.code = code
        self.status = status
        self.retryable = retryable
        self.references = dict(references or {})
        self.details = dict(details or {})
        super().__init__(code)


def admin_error_from(error: Exception) -> ProviderConnectionAdminError:
    """어댑터·설정 오류를 관리 오류로 바꾼다. 어댑터의 진단 정보(실패 모델·상위 오류 code)는 그대로 넘긴다."""
    return ProviderConnectionAdminError(
        str(getattr(error, "code", str(error))), int(getattr(error, "status", 400)),
        retryable=bool(getattr(error, "retryable", False)),
        details=getattr(error, "details", None) if isinstance(getattr(error, "details", None), Mapping) else None,
    )


@dataclass(frozen=True, slots=True)
class ProviderConnectionAdminContext:
    tenant_id: str
    actor_id: str
    trace_id: str
    policy_version: str


@dataclass(frozen=True, slots=True)
class ProviderAdminAudit:
    action: str
    target_type: str
    target_id: str
    version: int | None = None


@dataclass(frozen=True, slots=True)
class ProviderConnectionCreateCommand:
    connection_id: str
    provider_code: str
    display_name: str
    base_url: str
    credential: str | None = field(repr=False)
    logical_model_ids: tuple[str, ...]
    enabled: bool
    expected_version: int
    access_mode: str = "public"
    credential_requirement: str = "required"
    short_code: str = ""
    adapter_type: str = ""
    allowed_model_ids: tuple[str, ...] = ()
    provider_name: str = ""
    test_credential: str | None = field(default=None, repr=False)
    auto_model_id: str | None = None


@dataclass(frozen=True, slots=True)
class ProviderConnectionUpdateCommand:
    display_name: str
    base_url: str
    credential: str | None = field(repr=False)
    logical_model_ids: tuple[str, ...]
    enabled: bool
    expected_version: int
    access_mode: str = "public"
    credential_requirement: str = "required"
    short_code: str = ""
    adapter_type: str = ""
    allowed_model_ids: tuple[str, ...] = ()
    provider_name: str = ""
    test_credential: str | None = field(default=None, repr=False)
    auto_model_id: str | None = None
    auto_model_id_specified: bool = False
    # 저장과 연결 시험을 분리한다: True면 Provider를 호출하지 않고 설정만 저장하고, 확인이 필요한 변경은 '미확인'으로 남긴다.
    skip_verification: bool = False


@dataclass(frozen=True, slots=True)
class ProviderCapabilityCommand:
    effective_capabilities: tuple[str, ...]
    expected_version: int


@dataclass(frozen=True, slots=True)
class ProviderCredentialReplaceCommand:
    credential: str = field(repr=False)
    expected_version: int


def normalized_connection_fingerprint_payload(
    *, connection_id: str, provider_code: str | None, display_name: str,
    base_url: str, enabled: bool, expected_version: int,
    logical_model_ids: Sequence[str], credential_fingerprint: str | None,
    access_mode: str | None = None, credential_requirement: str | None = None,
    short_code: str | None = None, adapter_type: str | None = None,
    allowed_model_ids: Sequence[str] = (),
    provider_name: str | None = None,
    test_credential_fingerprint: str | None = None,
    auto_model_id: str | None = None, auto_model_id_specified: bool = False,
) -> dict[str, object]:
    payload: dict[str, object] = {
        "connection_id": connection_id,
        "provider_code": provider_code,
        "display_name": display_name,
        "base_url": base_url,
        "enabled": enabled,
        "expected_version": expected_version,
        "logical_model_ids": list(logical_model_ids),
        "credential_action": "replace" if credential_fingerprint is not None else "preserve",
        "access_mode": access_mode, "credential_requirement": credential_requirement,
        "short_code": short_code, "adapter_type": adapter_type,
        "allowed_model_ids": list(allowed_model_ids),
        "provider_name": provider_name,
    }
    if auto_model_id_specified:
        payload["auto_model_id"] = auto_model_id
    if credential_fingerprint is not None:
        payload["credential_fingerprint"] = credential_fingerprint
    if test_credential_fingerprint is not None:
        payload["test_credential_fingerprint"] = test_credential_fingerprint
    return payload


_Result = TypeVar("_Result", bound=Mapping[str, object])


class PostgresProviderAdminMutationRepository:
    """Runs one system mutation, replay record, and audit outbox write atomically."""

    def __init__(self, store: PostgresCloudStore) -> None:
        self._store = store

    @staticmethod
    def _cloud(context: ProviderConnectionAdminContext) -> CloudAccessContext:
        return CloudAccessContext(
            context.tenant_id, f"system:{context.tenant_id}", context.actor_id,
            "provider_admin.write",
        )

    def run(
        self, context: ProviderConnectionAdminContext, *, operation: str,
        idempotency_key: str, fingerprint_payload: Mapping[str, object],
        mutation: Callable[[Connection[tuple[Any, ...]]], _Result],
        audit: ProviderAdminAudit,
    ) -> tuple[_Result, bool]:
        fingerprint = hashlib.sha256(canonical_json_bytes(fingerprint_payload)).hexdigest()
        with self._store._transaction(self._cloud(context)) as connection:
            connection.execute(
                "SELECT pg_advisory_xact_lock(hashtextextended(%s, 0))",
                (f"{context.tenant_id}|{context.actor_id}|{operation}|{idempotency_key}",),
            )
            replay = connection.execute(
                "SELECT request_fingerprint,result FROM system_provider_admin_idempotency "
                "WHERE tenant_id=%s AND actor_id=%s AND operation=%s AND idempotency_key=%s",
                (context.tenant_id, context.actor_id, operation, idempotency_key),
            ).fetchone()
            if replay is not None:
                if str(replay[0]) != fingerprint:
                    raise ProviderConnectionAdminError("IDEMPOTENCY_KEY_REUSED", 409)
                return cast(_Result, replay[1]), True

            result = mutation(connection)
            self._validate_safe_mapping(result)
            connection.execute(
                "INSERT INTO system_provider_admin_idempotency "
                "(tenant_id,actor_id,operation,idempotency_key,request_fingerprint,result) "
                "VALUES (%s,%s,%s,%s,%s,%s)",
                (context.tenant_id, context.actor_id, operation, idempotency_key,
                 fingerprint, Jsonb(dict(result))),
            )
            audit_payload = {
                **({} if audit.version is None else {"version": audit.version}),
                "reason_code": "SYSTEM_PROVIDER_CONFIGURATION_CHANGED",
            }
            event_id = "provider-outbox-" + hashlib.sha256(
                f"{context.tenant_id}|{context.actor_id}|{operation}|{idempotency_key}".encode("utf-8")
            ).hexdigest()[:32]
            connection.execute(
                "INSERT INTO system_provider_audit_outbox "
                "(event_id,tenant_id,actor_id,action,target_type,target_id,trace_id,policy_version,audit_payload) "
                "VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s)",
                (event_id, context.tenant_id, context.actor_id, audit.action,
                 audit.target_type, audit.target_id, context.trace_id,
                 context.policy_version, Jsonb(audit_payload)),
            )
            return result, False

    @classmethod
    def _validate_safe_mapping(cls, value: object) -> None:
        # The connection response intentionally exposes the normalized endpoint
        # so the admin form can reload it.  Only credentials and raw upstream
        # response material are forbidden from durable mutation results.
        forbidden = {"credential", "api_key", "secret", "response_body"}
        if isinstance(value, Mapping):
            for key, nested in value.items():
                if str(key).lower() in forbidden:
                    raise ProviderConnectionAdminError("PROVIDER_ADMIN_RESULT_UNSAFE", 500)
                cls._validate_safe_mapping(nested)
        elif isinstance(value, (list, tuple)):
            for item in value:
                cls._validate_safe_mapping(item)


_ADMIN_CAPABILITIES = frozenset({"text_generation", "image_understanding", "document_parsing", "image_generation"})
_SHORT_CODE = re.compile(r"^[A-Z]{2}$")


def validate_connection_policy(
    provider_code: str, access_mode: str, credential_requirement: str,
    short_code: str, adapter_type: str, base_url: str | None = None,
    *, allow_existing_legacy_custom: bool = False,
) -> str:
    if _SHORT_CODE.fullmatch(short_code) is None or (short_code == "OR" and provider_code != "OPENROUTER"):
        raise ProviderConnectionAdminError("PROVIDER_SHORT_CODE_INVALID", 409)
    if credential_requirement not in {"required", "none"} or access_mode not in {"public", "personal"}:
        raise ProviderConnectionAdminError("PROVIDER_ACCESS_MODE_INVALID", 409)
    if credential_requirement == "none" and access_mode != "public":
        raise ProviderConnectionAdminError("PROVIDER_ACCESS_MODE_INVALID", 409)
    if base_url is not None and provider_code != "CUSTOM" and credential_requirement != (
        "required" if provider_requires_credential(provider_code, base_url) else "none"
    ):
        raise ProviderConnectionAdminError("PROVIDER_ACCESS_MODE_INVALID", 409)
    if provider_code == "OLLAMA" and credential_requirement != "none":
        raise ProviderConnectionAdminError("PROVIDER_ACCESS_MODE_INVALID", 409)
    if provider_code == "CUSTOM" and adapter_type == "asr_base_native":
        if access_mode != "public" or credential_requirement != "none" or base_url != "http://asr-base:8080":
            raise ProviderConnectionAdminError("PROVIDER_ACCESS_MODE_INVALID", 409)
        return access_mode
    if (provider_code == "CUSTOM" and adapter_type not in (
        {"openai_compatible", "anthropic_compatible", "CUSTOM"}
        if allow_existing_legacy_custom else {"openai_compatible", "anthropic_compatible"}
    )) or (
        provider_code != "CUSTOM" and adapter_type != provider_code
    ):
        raise ProviderConnectionAdminError("PROVIDER_ADAPTER_UNSUPPORTED", 409)
    try:
        if provider_code == "CUSTOM":
            AdapterRegistry().adapter(provider_code, adapter_type)
        else:
            AdapterRegistry().adapter(provider_code)
    except AdapterError:
        raise ProviderConnectionAdminError("PROVIDER_ADAPTER_UNSUPPORTED", 409) from None
    return access_mode


class PostgresProviderConnectionService:
    def __init__(self, store: PostgresCloudStore, cipher: ProviderCredentialCipher, *, readiness_observer=None,
                 probe_memory=None) -> None:
        self._probe_memory = probe_memory  # 방금 통과한 모델 확인 결과(같은 Key·주소·모델이면 다시 호출하지 않는다)
        self._store = store
        self._cipher = cipher
        self._mutations = PostgresProviderAdminMutationRepository(store)
        self._readiness_observer = readiness_observer
        self.readiness_observation_status = "not_collected"

    def _health_probe(self, row, status):
        # 이 adapter의 verify는 논리 catalog만 읽는다. 성공/실패 모두 실제 런타임 검사 근거가 아니다.
        if str(row[1]) == "SENTENCE_TRANSFORMERS":
            return None
        return self._readiness_probe(str(row[0]), str(row[16]), int(row[12]), status)

    def _readiness_probe(self, connection_id, adapter_type, version, status, *, probe_kind="provider_connection_check", capability=None):
        if self._readiness_observer is None:
            return None
        try:
            return {"event_id": "rdy-" + uuid.uuid4().hex, "connection_id": connection_id,
                "adapter_type": adapter_type, "configuration_version": version,
                "observed_at": datetime.now(timezone.utc), "probe_kind": probe_kind,
                "capability": capability, "status": status}
        except Exception:
            self.readiness_observation_status = "unavailable"
            return None

    def _observe_health_probe(self, probe):
        if probe is None:
            return
        try:
            self._readiness_observer(probe)
        except Exception:
            # 검사/health Tx의 결과를 뒤집거나 여기서 재전송하지 않는다. 원응답/예외는 저장하지 않는다.
            self.readiness_observation_status = "unavailable"
        else:
            # callback 전달 완료이지 실제 원장 저장/모델 실행 성공 판정이 아니다.
            self.readiness_observation_status = "forwarded"

    @staticmethod
    def _cloud(context: ProviderConnectionAdminContext) -> CloudAccessContext:
        return CloudAccessContext(
            context.tenant_id, f"system:{context.tenant_id}", context.actor_id,
            "provider_admin.read",
        )

    @staticmethod
    def _model_view(row: Sequence[object]) -> dict[str, object]:
        return {
            "model_id": str(row[0]), "reported_capabilities": list(row[1] or ()),
            "effective_capabilities": list(row[2] or ()), "override_applied": bool(row[3]),
            "catalog_status": str(row[4]), "catalog_version": int(row[5]),
            "catalog_origin": str(row[6]),
        }

    @classmethod
    def _safe_connection(
        cls, connection: Connection[tuple[Any, ...]], row: Sequence[object],
    ) -> dict[str, object]:
        model_rows = connection.execute(
            "SELECT model_id,reported_capabilities,effective_capabilities,override_applied,"
            "catalog_status,catalog_version,catalog_origin FROM system_provider_models "
            "WHERE connection_id=%s ORDER BY model_id", (row[0],),
        ).fetchall()
        allowed_rows = connection.execute(
            "SELECT model_id FROM system_provider_allowed_models WHERE connection_id=%s ORDER BY model_id",
            (row[0],),
        ).fetchall()
        catalog_status = "stale" if row[10] is None else str(row[10])
        if str(row[1]) == "OMNIROUTE":
            allowed_ids = {str(item[0]) for item in allowed_rows}
            catalog_status = "ready" if any(
                str(model[0]) in allowed_ids and str(model[4]) == "ready"
                and "text_generation" in (model[2] or ()) for model in model_rows
            ) else "stale"
        return {
            "connection_id": str(row[0]), "provider_code": str(row[1]),
            "display_name": str(row[2]), "base_url": str(row[3]), "enabled": bool(row[4]),
            "configured": row[5] is not None, "credential_version": int(row[6]),
            "verification_status": str(row[7]),
            "verified_at": None if row[8] is None else cast(datetime, row[8]).isoformat(),
            "version": int(row[9]), "catalog_status": catalog_status,
            "catalog_version": 0 if row[11] is None else int(row[11]),
            "models": [cls._model_view(item) for item in model_rows],
            "access_mode": str(row[12]), "credential_requirement": str(row[13]),
            "short_code": str(row[14]), "adapter_type": str(row[15]),
            "provider_name": str(row[16]),
            "auto_model_id": None if row[17] is None else str(row[17]),
            "allowed_model_ids": [str(item[0]) for item in allowed_rows],
        }

    @staticmethod
    def _select_summary(
        connection: Connection[tuple[Any, ...]], connection_id: str | None = None,
    ) -> list[tuple[Any, ...]]:
        where = "" if connection_id is None else "WHERE c.connection_id=%s "
        params: tuple[object, ...] = () if connection_id is None else (connection_id,)
        return connection.execute(
            "SELECT c.connection_id,c.provider_code,c.display_name,c.base_url,c.enabled,c.encrypted_credential,"
            "c.credential_version,c.verification_status,c.verified_at,c.version,"
            "max(m.catalog_status),max(m.catalog_version),c.access_mode,c.credential_requirement,"
            "c.short_code,c.adapter_type,c.provider_name,c.auto_model_id FROM system_provider_connections c "
            "LEFT JOIN system_provider_models m ON m.connection_id=c.connection_id " + where +
            "GROUP BY c.connection_id ORDER BY c.display_name,c.connection_id", params,
        ).fetchall()

    def list_connections(self, context: ProviderConnectionAdminContext) -> list[dict[str, object]]:
        with self._store._transaction(self._cloud(context)) as connection:
            return [self._safe_connection(connection, row) for row in self._select_summary(connection)]

    def preview_models(
        self, context: ProviderConnectionAdminContext, *, connection_id: str,
        provider_code: str, adapter_type: str, base_url: str, credential: str | None,
    ) -> tuple[str, ...]:
        if provider_code != "CUSTOM" or adapter_type not in {"openai_compatible", "anthropic_compatible"}:
            raise ProviderConnectionAdminError("PROVIDER_ADAPTER_UNSUPPORTED", 409)
        if credential is None and connection_id:
            credential = self._saved_credential_for(context, connection_id, base_url)
        try:
            normalized_url = validate_provider_base_url(provider_code, base_url)
            profile = ProviderConnection(
                connection_id, provider_code, connection_id, normalized_url, None, True, 0,
            )
            models = AdapterRegistry().adapter(provider_code, adapter_type).discover_models(profile, credential)
            if credential and any(credential in model.model_id for model in models):
                raise ProviderConnectionAdminError("PROVIDER_CATALOG_RESPONSE_INVALID", 503)
            return tuple(model.model_id for model in models)
        except (AdapterError, ProviderSettingsError) as error:
            raise admin_error_from(error) from None  # 상위 오류 status·code(안전한 토큰만)를 화면에 넘긴다

    def _saved_credential_for(
        self, context: ProviderConnectionAdminContext, connection_id: str, base_url: str,
    ) -> str | None:
        """입력칸이 비었을 때 저장된 Key를 쓴다: 공용은 시스템 Key, 개인은 관리자 본인 Key. 주소가 바뀌었으면 쓰지 않는다."""
        with self._store._transaction(self._cloud(context)) as connection:
            try:
                row = self._load(connection, connection_id)
            except ProviderConnectionAdminError:
                return None
            if base_url.rstrip("/") != str(row[3]).rstrip("/"):
                return None
            if str(row[13]) == "personal":
                return self._actor_personal_credential(connection, context, connection_id, str(row[1]))
            sealed = self._sealed(row)
            if sealed is None:
                return None
            try:
                return self._cipher.decrypt(connection_id, str(row[1]), sealed.credential_version, sealed).decode("utf-8")
            except (ProviderCredentialError, UnicodeDecodeError):
                return None

    def test_connection(
        self, context: ProviderConnectionAdminContext, *, connection_id: str, provider_code: str | None,
        adapter_type: str, base_url: str | None, credential: str | None, model_ids: Sequence[str],
        persist: bool,
    ) -> dict[str, object]:
        """연결 시험만 한다. 저장은 하지 않는다(persist는 '저장된 설정 그대로' 시험할 때 결과 표시만 갱신)."""
        row = None
        allowed: tuple[str, ...] = ()
        own_credential: str | None = None
        with self._store._transaction(self._cloud(context)) as connection:
            try:
                row = self._load(connection, connection_id)
            except ProviderConnectionAdminError:
                row = None
            if row is not None and str(row[1]) in {"CUSTOM", "OMNIROUTE", "EOUL_GATEWAY"}:
                allowed = tuple(str(item[0]) for item in connection.execute(
                    "SELECT model_id FROM system_provider_allowed_models WHERE connection_id=%s ORDER BY model_id",
                    (connection_id,)).fetchall())
            if (credential is None and row is not None and str(row[13]) == "personal"
                    and (base_url is None or base_url.rstrip("/") == str(row[3]).rstrip("/"))):
                # 입력칸이 비었으면 관리자 본인이 저장해 둔 확인된 Key로 시험한다.
                own_credential = self._actor_personal_credential(connection, context, connection_id, str(row[1]))
        code = str(row[1]) if row is not None else (provider_code or "")
        if not code:
            raise ProviderConnectionAdminError("PROVIDER_CODE_INVALID", 409)
        kind = str(row[16]) if row is not None else adapter_type
        requirement = str(row[14]) if row is not None else "required"
        url = base_url or (str(row[3]) if row is not None else "")
        sealed = self._sealed(row) if row is not None else None
        tested_models = tuple(model_ids) or allowed
        overrides = credential is not None or (base_url is not None and row is not None and base_url != str(row[3]))
        checked_at = datetime.now().astimezone().isoformat()
        verified_ok = False
        try:
            secret = credential if credential is not None else own_credential
            if secret is None and sealed is not None and row is not None and str(row[13]) == "public":
                secret = self._cipher.decrypt(connection_id, code, sealed.credential_version, sealed)
            if secret is None and requirement == "required" and code != "CUSTOM":
                raise AdapterError("PROVIDER_CREDENTIAL_REQUIRED", 409)
            profile = ProviderConnection(connection_id, code, str(row[2]) if row is not None else connection_id,
                                         validate_provider_base_url(code, url), sealed, True, int(row[12]) if row is not None else 0)
            registry = AdapterRegistry(logical_models={connection_id: tested_models})
            adapter = registry.adapter(code, kind) if code == "CUSTOM" else registry.adapter(code)
            if code == "CUSTOM":
                models = self._verify_models_remembered(
                    adapter, profile, secret, tested_models,
                    {"tenant_id": context.tenant_id, "user_id": context.actor_id}, kind,
                ) if tested_models else adapter.discover_models(profile, secret)
            else:
                adapter.verify(profile, secret)
                models = ()
            verified_ok = True
            result: dict[str, object] = {"ok": True, "checked_at": checked_at, "model_count": len(models), "persisted": False}
        except (AdapterError, ProviderCatalogError, ProviderCredentialError, ProviderSettingsError) as error:
            failure = admin_error_from(error)
        else:
            failure = None
        saved_as_is = row is not None and (base_url is None or base_url == str(row[3]))
        public_saved = persist and saved_as_is and credential is None and str(row[13]) == "public"
        # 호환(CUSTOM) 연결은 저장된 허용 모델을 실제로 확인해 통과했을 때만 기록한다(목록 조회만으로는 기록하지 않는다).
        custom_models_ok = verified_ok and code == "CUSTOM" and bool(tested_models) and tuple(model_ids) == () and bool(models)
        if public_saved and code != "CUSTOM":
            with self._store._transaction(self._cloud(context)) as connection:
                connection.execute(
                    "UPDATE system_provider_connections SET verification_status=%s,verified_at=now(),updated_at=now() "
                    "WHERE connection_id=%s", ("verified" if verified_ok else "failed", connection_id))
            if verified_ok:
                result["persisted"] = True
        elif public_saved and custom_models_ok:
            # 실패해도 상태를 낮추지 않는다(일시 오류로 모든 사용자에게서 빠지지 않게). 통과했을 때만 기록한다.
            with self._store._transaction(self._cloud(context)) as connection:
                connection.execute(
                    "UPDATE system_provider_connections SET verification_status='verified',verified_at=now(),updated_at=now() "
                    "WHERE connection_id=%s", (connection_id,))
                self._replace_models(connection, context, connection_id, models, int(row[12]),
                                     mark_missing_stale=False, preserve_existing_upstream=True)
            result["persisted"] = True
        elif persist and saved_as_is and custom_models_ok and str(row[13]) == "personal":
            # 개인 연결: 저장된 허용 모델이 시험을 통과했으면 쓸 수 있는 모델로 올린다(연결 상태는 각자 Key로 정해진다).
            with self._store._transaction(self._cloud(context)) as connection:
                self._replace_models(connection, context, connection_id, models, int(row[12]),
                                     mark_missing_stale=False, preserve_existing_upstream=True)
            result["persisted"] = True
        if failure is not None:
            raise failure from None
        return result

    def list_active_connection_ids(self, context: ProviderConnectionAdminContext) -> tuple[str, ...]:
        with self._store._transaction(self._cloud(context)) as connection:
            rows = connection.execute(
                "SELECT connection_id FROM system_provider_connections "
                "WHERE enabled=true ORDER BY connection_id",
            ).fetchall()
            return tuple(str(row[0]) for row in rows)

    def check_active_connection(
        self, context: ProviderConnectionAdminContext, connection_id: str,
    ) -> dict[str, object]:
        checked_at = datetime.now().astimezone().isoformat()
        probe, row = None, None
        attempt_started = verification_completed = False
        try:
            with self._store._transaction(self._cloud(context)) as connection:
                row = self._load(connection, connection_id)
                if not bool(row[9]) or str(row[13]) == "personal" or str(row[1]) == "CUSTOM":
                    return {"connection_id": connection_id, "status": "skipped"}
                sealed = self._sealed(row)
                credential = None if sealed is None else self._cipher.decrypt(
                    connection_id, str(row[1]), sealed.credential_version, sealed,
                )
                profile = ProviderConnection(
                    connection_id, str(row[1]), str(row[2]), str(row[3]), sealed,
                    True, int(row[12]), str(row[10]), row[11],
                )
                if str(row[1]) == "OMNIROUTE":
                    allowed = tuple(str(item[0]) for item in connection.execute(
                        "SELECT model_id FROM system_provider_allowed_models "
                        "WHERE connection_id=%s ORDER BY model_id", (connection_id,),
                    ).fetchall())
                    adapter = AdapterRegistry(logical_models={connection_id: allowed}).adapter("OMNIROUTE")
                else:
                    adapter = AdapterRegistry().adapter(str(row[1]))
                attempt_started = True
                adapter.verify(profile, credential)
                verification_completed = True
                probe = self._health_probe(row, "healthy")
                status = "verified"
                connection.execute(
                    "UPDATE system_provider_connections SET verification_status='verified',"
                    "verified_at=now(),updated_at=now() WHERE connection_id=%s",
                    (connection_id,),
                )
                result = {"connection_id": connection_id, "status": status, "checked_at": checked_at}
        except (AdapterError, ProviderCredentialError, ProviderSettingsError, Exception) as error:
            probe = (self._health_probe(row, "unavailable")
                     if attempt_started and not verification_completed and isinstance(error, AdapterError) else None)
            with self._store._transaction(self._cloud(context)) as connection:
                connection.execute(
                    "UPDATE system_provider_connections SET verification_status='failed',"
                    "verified_at=now(),updated_at=now() WHERE connection_id=%s AND enabled=true",
                    (connection_id,),
                )
            result = {"connection_id": connection_id, "status": "failed", "checked_at": checked_at}
        self._observe_health_probe(probe)
        return result

    @staticmethod
    def _load(connection: Connection[tuple[Any, ...]], connection_id: str) -> tuple[Any, ...]:
        row = connection.execute(
            "SELECT connection_id,provider_code,display_name,base_url,encrypted_credential,"
            "credential_nonce,encryption_key_version,credential_schema_version,credential_version,"
            "enabled,verification_status,verified_at,version,access_mode,credential_requirement,"
            "short_code,adapter_type,provider_name,auto_model_id FROM system_provider_connections "
            "WHERE connection_id=%s", (connection_id,),
        ).fetchone()
        if row is None:
            raise ProviderConnectionAdminError("PROVIDER_CONNECTION_NOT_FOUND", 404)
        return tuple(row)

    @staticmethod
    def _sealed(row: Sequence[object]) -> EncryptedCredential | None:
        if row[4] is None:
            return None
        return EncryptedCredential(
            ciphertext=bytes(row[4]), nonce=bytes(row[5]), encryption_key_version=int(row[6]),
            credential_version=int(row[8]), schema_version=int(row[7]),
        )

    def _actor_personal_credential(
        self, connection: Connection[tuple[Any, ...]], context: ProviderConnectionAdminContext,
        connection_id: str, provider_code: str,
    ) -> str | None:
        """작업하는 관리자 본인의 확인된 개인 Key만 읽는다. 다른 사용자의 Key는 읽지 않는다."""
        row = connection.execute(
            "SELECT encrypted_credential,credential_nonce,encryption_key_version,"
            "credential_schema_version,credential_version FROM user_provider_credentials "
            "WHERE tenant_id=%s AND user_id=%s AND connection_id=%s AND verification_status='verified'",
            (context.tenant_id, context.actor_id, connection_id),
        ).fetchone()
        if row is None or row[0] is None:
            return None
        try:
            value = self._cipher.decrypt(
                connection_id, provider_code, int(row[4]), EncryptedCredential(
                    ciphertext=bytes(row[0]), nonce=bytes(row[1]), encryption_key_version=int(row[2]),
                    credential_version=int(row[4]), schema_version=int(row[3]),
                ), tenant_id=context.tenant_id, user_id=context.actor_id,
            )
        except ProviderCredentialError:
            # 본인 Key는 있는데 읽지 못함(암호화 키 교체·손상). 「Key 필요」와 구분해 알린다.
            raise ProviderConnectionAdminError("PROVIDER_OWN_CREDENTIAL_UNAVAILABLE", 409) from None
        try:
            return value.decode("utf-8")
        except UnicodeDecodeError:
            raise ProviderConnectionAdminError("PROVIDER_OWN_CREDENTIAL_UNAVAILABLE", 409) from None

    def _verify_models_remembered(
        self, adapter, profile: ProviderConnection, credential: str | None, model_ids: Sequence[str],
        memory_scope: dict[str, str] | None, adapter_type: str,
    ) -> tuple[object, ...]:
        """모델마다 방금 확인한 결과가 있으면 다시 호출하지 않고, 없는 모델만 확인한다."""
        memory = self._probe_memory if memory_scope is not None else None
        if memory is None:
            return verify_models_or_listed(adapter, profile, credential, model_ids)
        scope = dict(memory_scope, connection_id=profile.connection_id, base_url=profile.base_url,
                     adapter_type=adapter_type, credential=credential)
        found: dict[str, tuple[object, ...]] = {}
        missing: list[str] = []
        for model_id in model_ids:
            hit = memory.recall(model_ids=(model_id,), **scope)
            if hit is None:
                missing.append(model_id)
            else:
                found[model_id] = hit
        if missing:
            probed = verify_models_or_listed(adapter, profile, credential, tuple(missing))
            for model_id in missing:
                rows = tuple(item for item in probed if getattr(item, "model_id", None) == model_id)
                found[model_id] = rows
                memory.remember(models=rows, model_ids=(model_id,), **scope)
        models = tuple(item for model_id in model_ids for item in found[model_id])
        memory.remember(models=models, model_ids=tuple(model_ids), **scope)  # 내 계정 Key 저장이 같은 묶음을 찾는다
        return models

    @staticmethod
    def _assert_short_code_available(
        connection: Connection[tuple[Any, ...]], short_code: str, connection_id: str,
    ) -> None:
        taken = connection.execute(
            "SELECT connection_id FROM system_provider_connections "
            "WHERE short_code=%s AND connection_id<>%s",
            (short_code, connection_id),
        ).fetchone()
        if taken is not None:
            raise ProviderConnectionAdminError("PROVIDER_SHORT_CODE_CONFLICT", 409)

    def _prepare(
        self, *, connection_id: str, provider_code: str, display_name: str, base_url: str,
        credential: str | bytes | None, logical_model_ids: Sequence[str], enabled: bool,
        version: int, previous_sealed: EncryptedCredential | None = None,
        discover_models: bool = True, verify_required: bool = True,
        adapter_type: str = "", verified_model_ids: Sequence[str] | None = None,
        auto_probe_model_id: str | None = None,
        test_credential: str | None = None, rejected_model_ids: list[str] | None = None,
        readiness_probe_sink=None, memory_scope: dict[str, str] | None = None,
    ) -> tuple[ProviderConnection, EncryptedCredential | None, tuple[object, ...]]:
        try:
            if provider_code == "CUSTOM" and adapter_type == "asr_base_native":
                if base_url != "http://asr-base:8080":
                    raise AdapterError("PROVIDER_BASE_URL_INVALID", 409)
                normalized_url = base_url
            else:
                normalized_url = validate_provider_base_url(provider_code, base_url)
            raw = credential
            if raw is None and previous_sealed is not None and (verify_required or discover_models or verified_model_ids is not None):
                raw = self._cipher.decrypt(
                    connection_id, provider_code, previous_sealed.credential_version, previous_sealed,
                )
            profile = ProviderConnection(
                connection_id, provider_code, display_name, normalized_url, previous_sealed, True, version,
            )
            registry = AdapterRegistry(logical_models={connection_id: logical_model_ids})
            adapter = registry.adapter(provider_code, adapter_type) if provider_code == "CUSTOM" else registry.adapter(provider_code)
            if credential is not None and (not isinstance(credential, (str, bytes)) or not str(credential).strip()):
                raise AdapterError("PROVIDER_CREDENTIAL_REQUIRED", 409)
            if verified_model_ids is not None:
                probe_credential = test_credential if test_credential is not None else raw
                if probe_credential is None and provider_code != "CUSTOM":
                    raise AdapterError("PROVIDER_CREDENTIAL_REQUIRED", 409)
                models = self._verify_models_remembered(
                    adapter, profile, probe_credential, verified_model_ids, memory_scope, adapter_type,
                ) if verified_model_ids else ()
                if auto_probe_model_id is not None and auto_probe_model_id not in verified_model_ids:
                    models = (*models, *adapter.verify_models(profile, probe_credential, (auto_probe_model_id,)))
            elif discover_models and provider_code == "OMNIROUTE" and rejected_model_ids is not None:
                # Refresh must distinguish a missing manually probed ID from
                # an explicitly listed non-text ID before preserving allowed rows.
                models, rejected = cast(OmniRouteAdapter, adapter).discover_models_with_rejected_ids(profile, raw)
                rejected_model_ids.extend(rejected)
            elif discover_models and provider_code in {"CUSTOM", "OMNIROUTE"}:
                # A catalog lookup is preview data, never evidence of model generation.
                models = adapter.discover_models(profile, raw)
            elif discover_models:
                adapter.verify(profile, raw)
                models = adapter.discover_models(profile, raw)
            elif verify_required:
                if provider_code == "OPENROUTER":
                    # Its verification already reads /models; keep the upstream
                    # rows so a listed Auto is not mislabeled as synthetic.
                    models = adapter.discover_models(profile, raw)
                else:
                    adapter.verify(profile, raw)
                    models = (
                        ProviderCatalog.from_logical_models(connection_id, provider_code, logical_model_ids)
                        if provider_code in {"OMNIROUTE", "EOUL_GATEWAY"} and logical_model_ids else ()
                    )
            elif provider_code in {"OMNIROUTE", "EOUL_GATEWAY", "SENTENCE_TRANSFORMERS"} and logical_model_ids:
                # Explicit logical selections are cataloged without a remote lookup.
                models = (
                    ProviderCatalog.from_logical_models(connection_id, provider_code, logical_model_ids)
                    if provider_code in {"OMNIROUTE", "EOUL_GATEWAY"} else adapter.discover_models(profile, raw)
                )
            else:
                # Saving a connection must not delete a previously discovered
                # catalog. Catalog refresh is the operation that owns it.
                models = ()
            sealed = previous_sealed
            if credential is not None:
                next_version = 1 if previous_sealed is None else previous_sealed.credential_version + 1
                secret_buffer = bytearray(credential.encode("utf-8") if isinstance(credential, str) else credential)
                try:
                    sealed = self._cipher.encrypt(connection_id, provider_code, next_version, bytes(secret_buffer))
                finally:
                    secret_buffer[:] = b"\0" * len(secret_buffer)
            if (readiness_probe_sink is not None and provider_code == "CUSTOM" and adapter_type == "asr_base_native"
                    and tuple(getattr(model, "model_id", None) for model in models) == ("faster-whisper-base",)
                    and tuple(getattr(models[0], "reported_capabilities", ())) == ("speech_to_text",)):
                probe = self._readiness_probe(connection_id, adapter_type, version, "healthy",
                    probe_kind="native_asr_ready", capability="speech_to_text")
                if probe is not None:
                    readiness_probe_sink(probe)
            return profile, sealed, models
        except (AdapterError, ProviderCatalogError, ProviderCredentialError, ProviderSettingsError) as error:
            raise admin_error_from(error) from None

    @staticmethod
    def _replace_models(
        connection: Connection[tuple[Any, ...]], context: ProviderConnectionAdminContext,
        connection_id: str, models: Sequence[object], catalog_version: int,
        *, mark_missing_stale: bool = True, keep_model_ids: Sequence[str] = (),
        rejected_model_ids: Sequence[str] = (), preserve_existing_upstream: bool = False,
    ) -> None:
        model_ids = [model.model_id for model in models]
        for model in models:
            connection.execute(
                "INSERT INTO system_provider_models (connection_id,model_id,reported_capabilities,"
                "effective_capabilities,override_applied,catalog_status,catalog_version,catalog_origin,discovered_at,updated_by) "
                "VALUES (%s,%s,%s,%s,false,'ready',%s,%s,now(),%s) "
                "ON CONFLICT (connection_id,model_id) DO UPDATE SET "
                "reported_capabilities=excluded.reported_capabilities,"
                "effective_capabilities=CASE WHEN system_provider_models.override_applied "
                "THEN system_provider_models.effective_capabilities ELSE excluded.effective_capabilities END,"
                "catalog_status='ready',catalog_version=excluded.catalog_version,"
                "catalog_origin=CASE WHEN %s AND system_provider_models.catalog_origin='upstream' "
                "AND excluded.catalog_origin='logical' THEN 'upstream' "
                "ELSE excluded.catalog_origin END,discovered_at=now(),"
                "updated_at=now(),updated_by=excluded.updated_by",
                (connection_id, model.model_id, list(model.reported_capabilities),
                 list(model.reported_capabilities), catalog_version, model.catalog_origin,
                 context.actor_id, preserve_existing_upstream),
            )
        if mark_missing_stale:
            connection.execute(
                "UPDATE system_provider_models SET catalog_status='stale',updated_at=now() "
                "WHERE connection_id=%s AND NOT (model_id=ANY(%s))",
                (connection_id, list(dict.fromkeys((*model_ids, *keep_model_ids)))),
            )
        if rejected_model_ids:
            # A typed specialty row overrides an earlier successful manual
            # text probe. Stale status blocks resolver use even if overridden.
            connection.execute(
                "UPDATE system_provider_models SET reported_capabilities=%s,"
                "effective_capabilities=%s,override_applied=false,catalog_status='stale',"
                "catalog_version=%s,updated_at=now() "
                "WHERE connection_id=%s AND model_id=ANY(%s)",
                ([], [], catalog_version, connection_id, list(rejected_model_ids)),
            )

    @staticmethod
    def _set_allowed_models(
        connection: Connection[tuple[Any, ...]], context: ProviderConnectionAdminContext,
        connection_id: str, model_ids: Sequence[str],
    ) -> None:
        normalized = tuple(dict.fromkeys(model_ids))
        if len(normalized) != len(model_ids) or any(not item or len(item) > 256 for item in normalized):
            raise ProviderConnectionAdminError("PROVIDER_ALLOWED_MODEL_INVALID", 409)
        catalog = connection.execute(
            "SELECT model_id FROM system_provider_models WHERE connection_id=%s AND model_id=ANY(%s)",
            (connection_id, list(normalized)),
        ).fetchall()
        if {str(row[0]) for row in catalog} != set(normalized):
            raise ProviderConnectionAdminError("PROVIDER_ALLOWED_MODEL_UNKNOWN", 409)
        referenced = connection.execute(
            "SELECT count(*) FROM workspace_model_defaults WHERE connection_id=%s "
            "AND NOT (model_id=ANY(%s))",
            (connection_id, list(normalized)),
        ).fetchone()
        if referenced is not None and int(referenced[0]) > 0:
            raise ProviderConnectionAdminError("PROVIDER_MODEL_DEFAULT_REFERENCED", 409)
        connection.execute(
            "DELETE FROM system_provider_allowed_models WHERE connection_id=%s "
            "AND NOT (model_id=ANY(%s))",
            (connection_id, list(normalized)),
        )
        for model_id in normalized:
            connection.execute(
                "INSERT INTO system_provider_allowed_models (connection_id,model_id,updated_by) "
                "VALUES (%s,%s,%s) ON CONFLICT (connection_id,model_id) DO NOTHING",
                (connection_id, model_id, context.actor_id),
            )

    def _safe_by_id(
        self, connection: Connection[tuple[Any, ...]], connection_id: str,
    ) -> dict[str, object]:
        rows = self._select_summary(connection, connection_id)
        if not rows:
            raise ProviderConnectionAdminError("PROVIDER_CONNECTION_NOT_FOUND", 404)
        return self._safe_connection(connection, rows[0])

    def create_connection(
        self, context: ProviderConnectionAdminContext, command: ProviderConnectionCreateCommand,
        idempotency_key: str,
    ) -> tuple[dict[str, object], bool]:
        validate_connection_policy(
            command.provider_code, command.access_mode, command.credential_requirement,
            command.short_code, command.adapter_type, command.base_url,
        )
        if command.adapter_type == "asr_base_native":
            qa_workspace = os.environ.get("DAON_QA_STRUCTURED_OLLAMA_WORKSPACE_ID", "")
            if (not qa_workspace
                    or command.allowed_model_ids != ("faster-whisper-base",)
                    or command.logical_model_ids or command.credential is not None):
                raise ProviderConnectionAdminError("PROVIDER_CONNECTION_INVALID", 409)
        provider_name = command.provider_name.strip() or command.provider_code
        if (command.provider_name and not command.provider_name.strip()) or len(provider_name) > 256:
            raise ProviderConnectionAdminError("PROVIDER_NAME_INVALID", 409)
        if command.test_credential is not None and (command.provider_code != "CUSTOM" or command.access_mode != "personal"):
            raise ProviderConnectionAdminError("PROVIDER_TEST_CREDENTIAL_FORBIDDEN", 409)
        pending_custom = (
            command.provider_code == "CUSTOM" and command.access_mode == "personal"
            and command.credential is None and command.test_credential is None
            and not command.allowed_model_ids and not command.logical_model_ids
            and command.auto_model_id is None
        )
        if command.provider_code == "CUSTOM" and command.access_mode == "personal" and command.test_credential is None and not pending_custom:
            raise ProviderConnectionAdminError("PROVIDER_CREDENTIAL_REQUIRED", 409)
        # 저장은 저장이다: 모델 없이 등록하는 호환 연결은 Provider를 부르지 않고 '사용 대기'로 저장한다(연결 시험은 따로).
        save_only = (
            command.provider_code == "CUSTOM" and command.adapter_type != "asr_base_native"
            and not command.allowed_model_ids and not command.logical_model_ids and command.auto_model_id is None
        )
        verified_on_create = command.access_mode == "public" and not save_only
        auto_model_id = _router_auto_id(command.provider_code, command.adapter_type, command.auto_model_id)
        route_models = _omniroute_models(command.provider_code, command.allowed_model_ids, command.logical_model_ids)
        payload = normalized_connection_fingerprint_payload(
            connection_id=command.connection_id, provider_code=command.provider_code,
            display_name=command.display_name, base_url=command.base_url, enabled=command.enabled,
            expected_version=command.expected_version, logical_model_ids=command.logical_model_ids,
            access_mode=command.access_mode, credential_requirement=command.credential_requirement,
            short_code=command.short_code, adapter_type=command.adapter_type,
            allowed_model_ids=route_models,
            provider_name=provider_name,
            auto_model_id=auto_model_id, auto_model_id_specified=True,
            credential_fingerprint=(
                None if command.credential is None
                else self._cipher.idempotency_fingerprint(
                    command.connection_id, command.credential.encode("utf-8")
                )
            ),
            test_credential_fingerprint=(
                None if command.test_credential is None
                else self._cipher.idempotency_fingerprint(
                    command.connection_id, command.test_credential.encode("utf-8")
                )
            ),
        )

        readiness_probes = []
        def mutation(connection: Connection[tuple[Any, ...]]) -> dict[str, object]:
            if command.expected_version != 0 or connection.execute(
                "SELECT 1 FROM system_provider_connections WHERE connection_id=%s", (command.connection_id,),
            ).fetchone() is not None:
                raise ProviderConnectionAdminError("VERSION_CONFLICT", 409)
            self._assert_short_code_available(connection, command.short_code, command.connection_id)
            if command.access_mode == "personal" and command.credential is not None:
                raise ProviderConnectionAdminError("PROVIDER_PERSONAL_SYSTEM_KEY_FORBIDDEN", 409)
            if command.access_mode == "public" and command.credential_requirement == "required" and command.credential is None:
                raise ProviderConnectionAdminError("PROVIDER_CREDENTIAL_REQUIRED", 409)
            profile, sealed, models = self._prepare(
                connection_id=command.connection_id, provider_code=command.provider_code,
                display_name=command.display_name, base_url=command.base_url,
                credential=command.credential, logical_model_ids=route_models if command.provider_code == "OMNIROUTE" else command.logical_model_ids,
                enabled=command.enabled, version=1, discover_models=False,
                verify_required=verified_on_create,
                adapter_type=command.adapter_type,
                verified_model_ids=command.allowed_model_ids if command.provider_code == "CUSTOM" and not pending_custom and not save_only else None,
                auto_probe_model_id=auto_model_id if command.provider_code == "CUSTOM" and not pending_custom and not save_only else None,
                test_credential=command.test_credential,
                readiness_probe_sink=readiness_probes.append if verified_on_create and command.enabled else None,
                memory_scope={"tenant_id": context.tenant_id, "user_id": context.actor_id},
            )
            connection.execute(
                "INSERT INTO system_provider_connections (connection_id,provider_code,display_name,base_url,"
                "encrypted_credential,credential_nonce,encryption_key_version,credential_schema_version,"
                "credential_version,enabled,verification_status,verified_at,version,updated_by,trace_id,policy_version,"
                "access_mode,credential_requirement,short_code,adapter_type,provider_name,auto_model_id) "
                "VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,1,%s,%s,%s,%s,%s,%s,%s,%s,%s)",
                (profile.connection_id, profile.provider_code, profile.display_name, profile.base_url,
                 None if sealed is None else sealed.ciphertext, None if sealed is None else sealed.nonce,
                 None if sealed is None else sealed.encryption_key_version,
                 None if sealed is None else sealed.schema_version,
                 0 if sealed is None else sealed.credential_version, command.enabled,
                 "verified" if verified_on_create else "unverified",
                 datetime.now().astimezone() if verified_on_create else None,
                 context.actor_id, context.trace_id, context.policy_version,
                 command.access_mode, command.credential_requirement, command.short_code, command.adapter_type,
                 provider_name, auto_model_id),
            )
            models = _models_with_auto(command.connection_id, command.provider_code, auto_model_id, models,
                                       auto_from_probe=command.provider_code == "CUSTOM")
            if models:
                self._replace_models(connection, context, command.connection_id, models, 1)
            self._set_allowed_models(connection, context, command.connection_id, route_models)
            return self._safe_by_id(connection, command.connection_id)

        result = self._mutations.run(
            context, operation="provider_connection.create", idempotency_key=idempotency_key,
            fingerprint_payload=payload, mutation=mutation,
            audit=ProviderAdminAudit("provider_connection.created", "provider_connection", command.connection_id, 1),
        )
        if not result[1]:
            for probe in readiness_probes:
                self._observe_health_probe(probe)
        return result

    def update_connection(
        self, context: ProviderConnectionAdminContext, connection_id: str,
        command: ProviderConnectionUpdateCommand, idempotency_key: str,
    ) -> tuple[dict[str, object], bool]:
        if command.test_credential is not None and command.access_mode != "personal":
            raise ProviderConnectionAdminError("PROVIDER_TEST_CREDENTIAL_FORBIDDEN", 409)
        payload = normalized_connection_fingerprint_payload(
            connection_id=connection_id, provider_code=None, display_name=command.display_name,
            base_url=command.base_url, enabled=command.enabled, expected_version=command.expected_version,
            logical_model_ids=command.logical_model_ids,
            access_mode=command.access_mode, credential_requirement=command.credential_requirement,
            short_code=command.short_code, adapter_type=command.adapter_type,
            allowed_model_ids=command.allowed_model_ids,
            provider_name=command.provider_name,
            auto_model_id=command.auto_model_id,
            auto_model_id_specified=command.auto_model_id_specified,
            credential_fingerprint=(
                None if command.credential is None
                else self._cipher.idempotency_fingerprint(
                    connection_id, command.credential.encode("utf-8")
                )
            ),
            test_credential_fingerprint=(
                None if command.test_credential is None
                else self._cipher.idempotency_fingerprint(
                    connection_id, command.test_credential.encode("utf-8")
                )
            ),
        )

        def mutation(connection: Connection[tuple[Any, ...]]) -> dict[str, object]:
            current = self._load(connection, connection_id)
            if int(current[12]) != command.expected_version:
                raise ProviderConnectionAdminError("VERSION_CONFLICT", 409)
            if str(current[1]) == "CUSTOM" and str(current[16]) != command.adapter_type:
                raise ProviderConnectionAdminError("PROVIDER_ADAPTER_IMMUTABLE", 409)
            if command.adapter_type == "asr_base_native":
                qa_workspace = os.environ.get("DAON_QA_STRUCTURED_OLLAMA_WORKSPACE_ID", "")
                if (not qa_workspace
                        or command.allowed_model_ids != ("faster-whisper-base",)
                        or command.logical_model_ids or command.credential is not None):
                    raise ProviderConnectionAdminError("PROVIDER_CONNECTION_INVALID", 409)
            if str(current[1]) != "CUSTOM" and command.test_credential is not None:
                raise ProviderConnectionAdminError("PROVIDER_TEST_CREDENTIAL_FORBIDDEN", 409)
            validate_connection_policy(
                str(current[1]), command.access_mode, command.credential_requirement,
                command.short_code, command.adapter_type, command.base_url,
                allow_existing_legacy_custom=(str(current[1]) == "CUSTOM" and str(current[16]) == "CUSTOM"),
            )
            auto_model_id = _router_auto_id(
                str(current[1]), command.adapter_type,
                command.auto_model_id if command.auto_model_id_specified else current[18],
            )
            if (str(current[1]) in FIXED_ROUTER_AUTO_IDS and command.auto_model_id_specified
                    and command.auto_model_id is None):
                raise ProviderConnectionAdminError("PROVIDER_AUTO_MODEL_ID_INVALID", 409)
            if current[18] is not None and current[18] != auto_model_id:
                referenced = connection.execute(
                    "SELECT count(*) FROM workspace_model_defaults WHERE connection_id=%s AND model_id=%s",
                    (connection_id, str(current[18])),
                ).fetchone()
                if referenced is not None and int(referenced[0]) > 0:
                    raise ProviderConnectionAdminError("PROVIDER_AUTO_MODEL_REFERENCED", 409)
            provider_name = command.provider_name.strip() or str(current[17])
            if (command.provider_name and not command.provider_name.strip()) or not provider_name or len(provider_name) > 256:
                raise ProviderConnectionAdminError("PROVIDER_NAME_INVALID", 409)
            self._assert_short_code_available(connection, command.short_code, connection_id)
            if command.access_mode == "personal" and command.credential is not None:
                raise ProviderConnectionAdminError("PROVIDER_PERSONAL_SYSTEM_KEY_FORBIDDEN", 409)
            credential = command.credential
            if (credential is None and command.access_mode == "public" and str(current[13]) == "personal"
                    and command.credential_requirement == "required" and current[4] is None):
                # 공용 사용으로 바꾸며 Key를 다시 넣지 않았으면, 관리자 본인이 이 연결에 저장해 둔 확인된 Key를 공용 Key로 쓴다.
                credential = self._actor_personal_credential(connection, context, connection_id, str(current[1]))
            if (command.access_mode == "public" and command.credential_requirement == "required"
                    and credential is None and current[4] is None):
                raise ProviderConnectionAdminError("PROVIDER_CREDENTIAL_REQUIRED", 409)
            custom = str(current[1]) == "CUSTOM"
            route = str(current[1]) in {"OMNIROUTE", "OPENROUTER"}
            current_allowed = (
                tuple(str(row[0]) for row in connection.execute(
                    "SELECT model_id FROM system_provider_allowed_models WHERE connection_id=%s ORDER BY model_id",
                    (connection_id,),
                ).fetchall()) if custom or route else ()
            )
            route_models_unchanged = route and bool(current_allowed) and (
                len(command.allowed_model_ids) == len(current_allowed)
                and set(command.allowed_model_ids) == set(current_allowed)
                and (not command.logical_model_ids or (
                    len(command.logical_model_ids) == len(current_allowed)
                    and set(command.logical_model_ids) == set(current_allowed)
                ))
            )
            route_models = (
                current_allowed if route_models_unchanged
                else _omniroute_models(str(current[1]), command.allowed_model_ids, command.logical_model_ids)
            )
            route_models_changed = route and set(route_models) != set(current_allowed)
            custom_config_change = custom and (
                command.base_url != str(current[3]) or credential is not None
                or command.access_mode != str(current[13])
                or (command.enabled and not bool(current[9]))
                or auto_model_id != current[18]
            )
            added_models = tuple(item for item in command.allowed_model_ids if item not in current_allowed)
            if command.skip_verification and ((custom and added_models) or route_models_changed):
                # 직접 입력형·라우터의 새 모델은 확인해야 카탈로그에 올라간다(설정 변경만은 시험 없이 저장한다).
                raise ProviderConnectionAdminError("PROVIDER_VERIFICATION_REQUIRED", 409)
            # 설정을 바꿨으면 허용 모델 전체를, 모델만 추가했으면 추가한 모델만 확인한다. 모델 삭제는 확인하지 않는다.
            probe_model_ids: tuple[str, ...] | None = (
                None if command.skip_verification or not custom
                else tuple(command.allowed_model_ids) if custom_config_change
                else added_models if added_models else None
            )
            custom_probe = probe_model_ids is not None
            partial_probe = custom_probe and not custom_config_change
            probe_credential = command.test_credential
            used_own_key = False
            if custom_probe and command.access_mode == "personal" and probe_credential is None:
                # 입력칸이 비었으면 관리자 본인이 저장해 둔 확인된 Key로 확인한다(주소를 바꾸면 쓰지 않는다).
                if command.base_url.rstrip("/") == str(current[3]).rstrip("/"):
                    probe_credential = self._actor_personal_credential(connection, context, connection_id, str(current[1]))
                if probe_credential is None:
                    raise ProviderConnectionAdminError("PROVIDER_CREDENTIAL_REQUIRED", 409)
                used_own_key = True
            relevant_change = (
                command.base_url != str(current[3]) or credential is not None
                or str(current[13]) != command.access_mode or str(current[14]) != command.credential_requirement
            )
            verify_required = not command.skip_verification and not custom and command.access_mode == "public" and (
                command.base_url != str(current[3]) or credential is not None
                or str(current[13]) != "public" or str(current[14]) != command.credential_requirement
                or route_models_changed
            )
            profile, sealed, models = self._prepare(
                connection_id=connection_id, provider_code=str(current[1]),
                display_name=command.display_name, base_url=command.base_url,
                credential=credential,
                logical_model_ids=(route_models if verify_required or route_models_changed else ()) if route else command.logical_model_ids,
                enabled=command.enabled, version=command.expected_version + 1,
                previous_sealed=None if command.access_mode == "personal" else self._sealed(current), discover_models=False,
                verify_required=verify_required,
                adapter_type=command.adapter_type,
                verified_model_ids=probe_model_ids,
                auto_probe_model_id=auto_model_id if custom_probe and custom_config_change else None,
                test_credential=probe_credential,
                memory_scope={"tenant_id": context.tenant_id, "user_id": context.actor_id},
            )
            skipped_change = command.skip_verification and relevant_change
            verification_status = (
                "unverified" if command.access_mode == "personal" or skipped_change
                else "verified" if verify_required or custom_probe else str(current[10])
            )
            verified_at = (
                None if command.access_mode == "personal" or skipped_change
                else datetime.now().astimezone() if verify_required or custom_probe else current[11]
            )
            row = connection.execute(
                "UPDATE system_provider_connections SET display_name=%s,base_url=%s,encrypted_credential=%s,"
                "credential_nonce=%s,encryption_key_version=%s,credential_schema_version=%s,credential_version=%s,"
                "enabled=%s,verification_status=%s,verified_at=%s,access_mode=%s,credential_requirement=%s,"
                "short_code=%s,adapter_type=%s,provider_name=%s,auto_model_id=%s,version=version+1,updated_at=now(),"
                "updated_by=%s,trace_id=%s,policy_version=%s WHERE connection_id=%s AND version=%s RETURNING version",
                (profile.display_name, profile.base_url, None if sealed is None else sealed.ciphertext,
                 None if sealed is None else sealed.nonce, None if sealed is None else sealed.encryption_key_version,
                 None if sealed is None else sealed.schema_version, 0 if sealed is None else sealed.credential_version,
                 command.enabled, verification_status, verified_at, command.access_mode,
                 command.credential_requirement, command.short_code, command.adapter_type,
                 provider_name, auto_model_id,
                 context.actor_id, context.trace_id, context.policy_version,
                 connection_id, command.expected_version),
            ).fetchone()
            if row is None:
                raise ProviderConnectionAdminError("VERSION_CONFLICT", 409)
            if models:
                models = _models_with_auto(connection_id, str(current[1]), auto_model_id, models,
                                           auto_from_probe=custom)
                self._replace_models(
                    connection, context, connection_id, models, int(row[0]),
                    preserve_existing_upstream=profile.base_url == str(current[3]),
                    # 게이트웨이에서 일부 모델만 골라 저장해도 조회해 둔 나머지 목록은 그대로 둔다.
                    mark_missing_stale=not partial_probe and str(current[1]) != "EOUL_GATEWAY",
                )
            elif auto_model_id and not connection.execute(
                "SELECT model_id FROM system_provider_models WHERE connection_id=%s AND model_id=ANY(%s)",
                (connection_id, [auto_model_id]),
            ).fetchall():
                self._replace_models(
                    connection, context, connection_id,
                    _models_with_auto(connection_id, str(current[1]), auto_model_id, ()), int(row[0]),
                    mark_missing_stale=False,
                )
            if not route_models_unchanged:
                self._set_allowed_models(connection, context, connection_id, route_models)
            if command.access_mode == "personal" and (
                profile.base_url != str(current[3])
                or (route and route_models_changed)
                or (custom and (
                    bool(added_models)  # 모델을 빼기만 했으면 각자 확인한 Key는 그대로 쓸 수 있다
                    or auto_model_id != current[18]
                ))
            ):
                if used_own_key and profile.base_url == str(current[3]):
                    # 방금 확인에 쓴 관리자 본인 Key는 새 모델까지 확인되었으므로 그대로 둔다.
                    connection.execute(
                        "UPDATE user_provider_credentials SET verification_status='unverified',"
                        "verified_at=NULL,updated_at=now() "
                        "WHERE connection_id=%s AND verification_status='verified' AND NOT (tenant_id=%s AND user_id=%s)",
                        (connection_id, context.tenant_id, context.actor_id),
                    )
                else:
                    connection.execute(
                        "UPDATE user_provider_credentials SET verification_status='unverified',"
                        "verified_at=NULL,updated_at=now() "
                        "WHERE connection_id=%s AND verification_status='verified'",
                        (connection_id,),
                    )
            return self._safe_by_id(connection, connection_id)

        return self._mutations.run(
            context, operation="provider_connection.update", idempotency_key=idempotency_key,
            fingerprint_payload=payload, mutation=mutation,
            audit=ProviderAdminAudit("provider_connection.updated", "provider_connection", connection_id, command.expected_version + 1),
        )

    def delete_credential(
        self, context: ProviderConnectionAdminContext, connection_id: str,
        expected_version: int, idempotency_key: str,
    ) -> tuple[dict[str, object], bool]:
        def mutation(connection: Connection[tuple[Any, ...]]) -> dict[str, object]:
            row = connection.execute(
                "UPDATE system_provider_connections SET encrypted_credential=NULL,credential_nonce=NULL,"
                "encryption_key_version=NULL,credential_schema_version=NULL,"
                "credential_version=0,verification_status='unverified',verified_at=NULL,"
                "version=version+1,updated_at=now(),updated_by=%s,trace_id=%s,policy_version=%s "
                "WHERE connection_id=%s AND version=%s RETURNING connection_id,version",
                (context.actor_id, context.trace_id, context.policy_version, connection_id, expected_version),
            ).fetchone()
            if row is None:
                raise ProviderConnectionAdminError("VERSION_CONFLICT", 409)
            return self._safe_by_id(connection, connection_id)

        return self._mutations.run(
            context, operation="provider_connection.credential.delete", idempotency_key=idempotency_key,
            fingerprint_payload={"connection_id": connection_id, "expected_version": expected_version},
            mutation=mutation,
            audit=ProviderAdminAudit(
                "provider_connection.credential_deleted", "provider_connection", connection_id,
                expected_version + 1,
            ),
        )

    def delete_connection(
        self, context: ProviderConnectionAdminContext, connection_id: str,
        expected_version: int, idempotency_key: str,
    ) -> tuple[dict[str, object], bool]:
        def mutation(connection: Connection[tuple[Any, ...]]) -> dict[str, object]:
            row = connection.execute(
                "SELECT version FROM system_provider_connections WHERE connection_id=%s FOR UPDATE",
                (connection_id,),
            ).fetchone()
            if row is None:
                raise ProviderConnectionAdminError("PROVIDER_CONNECTION_NOT_FOUND", 404)
            if int(row[0]) != expected_version:
                raise ProviderConnectionAdminError("VERSION_CONFLICT", 409)
            user_keys = connection.execute(
                "SELECT count(*) FROM user_provider_credentials WHERE connection_id=%s",
                (connection_id,),
            ).fetchone()
            defaults = connection.execute(
                "SELECT count(*) FROM workspace_model_defaults WHERE connection_id=%s",
                (connection_id,),
            ).fetchone()
            references = {
                "user_credentials": int(user_keys[0]) if user_keys else 0,
                "workspace_defaults": int(defaults[0]) if defaults else 0,
            }
            if any(references.values()):
                raise ProviderConnectionAdminError(
                    "PROVIDER_CONNECTION_REFERENCED", 409, references=references,
                )
            try:
                connection.execute(
                    "DELETE FROM system_provider_connections WHERE connection_id=%s AND version=%s",
                    (connection_id, expected_version),
                )
            except ForeignKeyViolation:
                # 사용 비용 기록 같은 감사 근거가 이 연결을 참조한다. 관리자 DB 역할은 그 표를
                # 읽을 수 없어 개수 대신 외래키 거부로 판별하고, 기록은 지우지 않는다.
                raise ProviderConnectionAdminError(
                    "PROVIDER_CONNECTION_REFERENCED", 409,
                    references={**references, "usage_records": 1},
                ) from None
            return {"connection_id": connection_id, "deleted": True, "version": expected_version}

        return self._mutations.run(
            context, operation="provider_connection.delete", idempotency_key=idempotency_key,
            fingerprint_payload={"connection_id": connection_id, "expected_version": expected_version},
            mutation=mutation,
            audit=ProviderAdminAudit(
                "provider_connection.deleted", "provider_connection", connection_id, expected_version,
            ),
        )

    def replace_credential(
        self, context: ProviderConnectionAdminContext, connection_id: str,
        command: ProviderCredentialReplaceCommand, idempotency_key: str,
    ) -> tuple[dict[str, object], bool]:
        credential_fingerprint = self._cipher.idempotency_fingerprint(
            connection_id, command.credential.encode("utf-8")
        )

        def mutation(connection: Connection[tuple[Any, ...]]) -> dict[str, object]:
            current = self._load(connection, connection_id)
            if int(current[12]) != command.expected_version:
                raise ProviderConnectionAdminError("VERSION_CONFLICT", 409)
            if str(current[13]) != "public":
                raise ProviderConnectionAdminError("PROVIDER_PERSONAL_SYSTEM_KEY_FORBIDDEN", 409)
            model_rows = connection.execute(
                "SELECT model_id FROM " + (
                    "system_provider_allowed_models" if str(current[1]) in {"CUSTOM", "OMNIROUTE", "EOUL_GATEWAY"} else "system_provider_models"
                ) + " WHERE connection_id=%s ORDER BY model_id",
                (connection_id,),
            ).fetchall()
            profile, sealed, models = self._prepare(
                connection_id=connection_id, provider_code=str(current[1]),
                display_name=str(current[2]), base_url=str(current[3]),
                credential=command.credential,
                logical_model_ids=[str(row[0]) for row in model_rows], enabled=bool(current[9]),
                version=command.expected_version + 1, previous_sealed=self._sealed(current),
                discover_models=False,
                adapter_type=str(current[16]),
                verified_model_ids=[str(row[0]) for row in model_rows] if str(current[1]) == "CUSTOM" else None,
            )
            row = connection.execute(
                "UPDATE system_provider_connections SET encrypted_credential=%s,credential_nonce=%s,"
                "encryption_key_version=%s,credential_schema_version=%s,credential_version=%s,"
                "verification_status='verified',verified_at=now(),version=version+1,updated_at=now(),"
                "updated_by=%s,trace_id=%s,policy_version=%s WHERE connection_id=%s AND version=%s RETURNING version",
                (sealed.ciphertext if sealed else None, sealed.nonce if sealed else None,
                 sealed.encryption_key_version if sealed else None, sealed.schema_version if sealed else None,
                 sealed.credential_version if sealed else 0, context.actor_id, context.trace_id,
                 context.policy_version, connection_id, command.expected_version),
            ).fetchone()
            if row is None:
                raise ProviderConnectionAdminError("VERSION_CONFLICT", 409)
            return self._safe_by_id(connection, connection_id)

        return self._mutations.run(
            context, operation="provider_connection.credential.replace",
            idempotency_key=idempotency_key,
            fingerprint_payload={
                "connection_id": connection_id, "expected_version": command.expected_version,
                "credential_action": "replace", "credential_fingerprint": credential_fingerprint,
            },
            mutation=mutation,
            audit=ProviderAdminAudit(
                "provider_connection.credential_replaced", "provider_connection", connection_id,
                command.expected_version + 1,
            ),
        )

    def refresh_catalog(
        self, context: ProviderConnectionAdminContext, connection_id: str,
        expected_version: int, idempotency_key: str,
    ) -> tuple[dict[str, object], bool]:
        readiness_probes = []
        def mutation(connection: Connection[tuple[Any, ...]]) -> dict[str, object]:
            current = self._load(connection, connection_id)
            if int(current[12]) != expected_version:
                raise ProviderConnectionAdminError("VERSION_CONFLICT", 409)
            if str(current[13]) == "personal":
                raise ProviderConnectionAdminError("PROVIDER_CREDENTIAL_REQUIRED", 409)
            model_rows = connection.execute(
                "SELECT model_id FROM system_provider_models WHERE connection_id=%s ORDER BY model_id",
                (connection_id,),
            ).fetchall()
            rejected_model_ids: list[str] = []
            profile, _sealed_value, models = self._prepare(
                connection_id=connection_id, provider_code=str(current[1]), display_name=str(current[2]),
                base_url=str(current[3]), credential=None,
                # 게이트웨이 목록 조회는 앞서 등록된 모델과 상관없이 지금 목록을 읽는다.
                logical_model_ids=[] if str(current[1]) == "EOUL_GATEWAY" else [str(row[0]) for row in model_rows],
                enabled=bool(current[9]),
                version=expected_version + 1, previous_sealed=self._sealed(current),
                adapter_type=str(current[16]), rejected_model_ids=rejected_model_ids,
                readiness_probe_sink=readiness_probes.append if bool(current[9]) else None,
            )
            verification_sql = (
                "" if str(current[1]) in {"CUSTOM", "OMNIROUTE"}
                else "verification_status='verified',verified_at=now(),"
            )
            row = connection.execute(
                "UPDATE system_provider_connections SET " + verification_sql +
                "version=version+1,updated_at=now(),updated_by=%s,trace_id=%s,policy_version=%s "
                "WHERE connection_id=%s AND version=%s RETURNING version",
                (context.actor_id, context.trace_id, context.policy_version, connection_id, expected_version),
            ).fetchone()
            if row is None:
                raise ProviderConnectionAdminError("VERSION_CONFLICT", 409)
            allowed_model_ids = (
                tuple(str(item[0]) for item in connection.execute(
                    "SELECT model_id FROM system_provider_allowed_models WHERE connection_id=%s ORDER BY model_id",
                    (connection_id,),
                ).fetchall()) if str(current[1]) == "OMNIROUTE" else ()
            )
            models = _models_with_auto(connection_id, str(current[1]), current[18], models)
            self._replace_models(
                connection, context, profile.connection_id, models, int(row[0]),
                mark_missing_stale=str(current[1]) != "CUSTOM",
                keep_model_ids=tuple(model for model in allowed_model_ids if model not in rejected_model_ids),
                rejected_model_ids=rejected_model_ids,
            )
            return self._safe_by_id(connection, connection_id)

        result = self._mutations.run(
            context, operation="provider_catalog.refresh", idempotency_key=idempotency_key,
            fingerprint_payload={"connection_id": connection_id, "expected_version": expected_version},
            mutation=mutation,
            audit=ProviderAdminAudit("provider_catalog.refreshed", "provider_connection", connection_id, expected_version + 1),
        )
        if not result[1]:
            for probe in readiness_probes:
                self._observe_health_probe(probe)
        return result

    def correct_capabilities(
        self, context: ProviderConnectionAdminContext, connection_id: str, model_id: str,
        command: ProviderCapabilityCommand, idempotency_key: str,
    ) -> tuple[dict[str, object], bool]:
        capabilities = tuple(dict.fromkeys(command.effective_capabilities))
        if len(capabilities) != len(command.effective_capabilities) or not set(capabilities) <= _ADMIN_CAPABILITIES:
            raise ProviderConnectionAdminError("PROVIDER_CAPABILITY_UNSUPPORTED", 409)

        def mutation(connection: Connection[tuple[Any, ...]]) -> dict[str, object]:
            row = connection.execute(
                "UPDATE system_provider_models SET effective_capabilities=%s,override_applied=true,"
                "catalog_version=catalog_version+1,updated_at=now(),updated_by=%s "
                "WHERE connection_id=%s AND model_id=%s AND catalog_version=%s "
                "RETURNING model_id,reported_capabilities,effective_capabilities,override_applied,"
                "catalog_status,catalog_version,catalog_origin",
                (list(capabilities), context.actor_id, connection_id, model_id, command.expected_version),
            ).fetchone()
            if row is None:
                raise ProviderConnectionAdminError("VERSION_CONFLICT", 409)
            return {"connection_id": connection_id, **self._model_view(row)}

        target_id = f"provider-model:{connection_id}:{model_id}"
        return self._mutations.run(
            context, operation="provider_model.capabilities.update", idempotency_key=idempotency_key,
            fingerprint_payload={"connection_id": connection_id, "model_id": model_id,
                                 "effective_capabilities": list(capabilities),
                                 "expected_version": command.expected_version},
            mutation=mutation,
            audit=ProviderAdminAudit("provider_model.capabilities_updated", "provider_model", target_id, command.expected_version + 1),
        )
