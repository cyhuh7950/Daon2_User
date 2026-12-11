"""사용자 「자료 작성」 설정.

근거(자료)가 없는 부분을 만났을 때 표시하고 끝까지 쓸지(continue, 기본) 그 자리에서 멈출지(stop)를 사용자가 정한다.
모든 문서 작성(제안서·약관·계약서·일반 문서 등)에 같은 기준으로 적용한다. 행이 없으면 기본값을 쓴다.
"""

from __future__ import annotations

from threading import RLock
from typing import TYPE_CHECKING, Protocol

if TYPE_CHECKING:
    from .cloud_storage import PostgresCloudStore

ON_MISSING_EVIDENCE_VALUES = ("continue", "stop")
DEFAULT_ON_MISSING_EVIDENCE = "continue"
_ACCESS_WORKSPACE = "authoring-preferences"


class AuthoringPreferenceError(RuntimeError):
    def __init__(self, code: str, status: int = 400) -> None:
        self.code, self.status = code, status
        super().__init__(code)


class AuthoringPreferenceStore(Protocol):
    def get_user(self, tenant_id: str, actor_id: str) -> str | None: ...
    def put_user(self, tenant_id: str, actor_id: str, *, on_missing_evidence: str) -> None: ...


def validate_on_missing(value: object) -> str:
    if value not in ON_MISSING_EVIDENCE_VALUES:
        raise AuthoringPreferenceError("AUTHORING_PREFERENCE_INVALID")
    return str(value)


def on_missing_evidence(store: AuthoringPreferenceStore | None, *, tenant_id: str, actor_id: str) -> str:
    """작성 시작 때 세션에 담을 값. 저장소가 없거나 읽지 못하면 기본값(계속)으로 쓴다."""
    if store is None:
        return DEFAULT_ON_MISSING_EVIDENCE
    try:
        stored = store.get_user(tenant_id, actor_id)
    except AuthoringPreferenceError:
        return DEFAULT_ON_MISSING_EVIDENCE
    return stored if stored in ON_MISSING_EVIDENCE_VALUES else DEFAULT_ON_MISSING_EVIDENCE


class ReferenceAuthoringPreferenceStore:
    """시험·저장소 없는 실행용."""

    def __init__(self) -> None:
        self._lock = RLock()
        self._users: dict[tuple[str, str], str] = {}

    def get_user(self, tenant_id: str, actor_id: str) -> str | None:
        with self._lock:
            return self._users.get((tenant_id, actor_id))

    def put_user(self, tenant_id: str, actor_id: str, *, on_missing_evidence: str) -> None:
        value = validate_on_missing(on_missing_evidence)
        with self._lock:
            self._users[(tenant_id, actor_id)] = value


class PostgresAuthoringPreferenceStore:
    """cloud_store의 트랜잭션(행 수준 보안 범위 설정)으로 사용자 본인 행만 읽고 쓴다."""

    def __init__(self, cloud_store: "PostgresCloudStore") -> None:
        self._store = cloud_store

    def _run(self, tenant_id: str, actor_id: str, capability: str, work):  # type: ignore[no-untyped-def]
        from .cloud_storage import CloudAccessContext, CloudDatabaseError

        try:
            with self._store._transaction(CloudAccessContext(tenant_id, _ACCESS_WORKSPACE, actor_id, capability)) as connection:
                return work(connection)
        except (CloudDatabaseError, ValueError) as error:
            raise AuthoringPreferenceError("AUTHORING_PREFERENCE_UNAVAILABLE", 503) from error

    def get_user(self, tenant_id: str, actor_id: str) -> str | None:
        row = self._run(tenant_id, actor_id, "authoring_preferences.read", lambda c: c.execute(
            "SELECT on_missing_evidence FROM user_authoring_preferences WHERE tenant_id=%s AND actor_id=%s",
            (tenant_id, actor_id)).fetchone())
        return None if row is None else str(row[0])

    def put_user(self, tenant_id: str, actor_id: str, *, on_missing_evidence: str) -> None:
        value = validate_on_missing(on_missing_evidence)
        self._run(tenant_id, actor_id, "authoring_preferences.write", lambda c: c.execute(
            "INSERT INTO user_authoring_preferences (tenant_id,actor_id,on_missing_evidence,updated_at) VALUES (%s,%s,%s,now()) "
            "ON CONFLICT (tenant_id,actor_id) DO UPDATE SET on_missing_evidence=EXCLUDED.on_missing_evidence, updated_at=EXCLUDED.updated_at",
            (tenant_id, actor_id, value)))


def user_view(store: AuthoringPreferenceStore, *, tenant_id: str, actor_id: str) -> dict[str, object]:
    stored = store.get_user(tenant_id, actor_id)
    return {"on_missing_evidence": stored if stored in ON_MISSING_EVIDENCE_VALUES else DEFAULT_ON_MISSING_EVIDENCE}


def save_user(store: AuthoringPreferenceStore, *, tenant_id: str, actor_id: str, on_missing_evidence: object) -> dict[str, object]:
    store.put_user(tenant_id, actor_id, on_missing_evidence=validate_on_missing(on_missing_evidence))
    return user_view(store, tenant_id=tenant_id, actor_id=actor_id)
