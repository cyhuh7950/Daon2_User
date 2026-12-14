"""스튜디오 그림(삽화) 사용자 설정과 조직 최대값.

사용자는 그림 실패 시 동작·그림 검사·한 번에 그릴 그림 상한과 표현 방식(기본형 / 기본형 + 그림)·그림 모델을 정하고,
조직 관리자는 상한의 최대값을 정한다. 글을 쓰는 모델은 작업 공간 기본값이며 여기서 고르지 않는다.
실제 상한은 min(사용자 값, 조직 최대)이며 행이 없으면 기본값을 쓴다. 비밀값은 다루지 않는다.
"""

from __future__ import annotations

from dataclasses import dataclass
from threading import RLock
from typing import TYPE_CHECKING, Any, Protocol

if TYPE_CHECKING:
    from .cloud_storage import PostgresCloudStore

ON_FAILURE_VALUES = ("skip", "stop")
EXPRESSION_VALUES = ("basic", "editable")  # basic=기본형, editable=기본형 + 그림
DEFAULT_EXPRESSION = "basic"
UNSET: Any = object()  # 저장 요청에 키가 없음(기존 값 유지)과 명시적 null(지움)을 구분한다.
DEFAULT_ON_FAILURE = "skip"
DEFAULT_INSPECT = True
DEFAULT_USER_MAX = 10
DEFAULT_ORG_MAX = 20
MIN_IMAGES = 1
MAX_IMAGES = 200
_ACCESS_WORKSPACE = "studio-image-settings"


class StudioImageSettingsError(RuntimeError):
    def __init__(self, code: str, status: int = 400) -> None:
        self.code, self.status = code, status
        super().__init__(code)


@dataclass(frozen=True, slots=True)
class ImageSettings:
    on_failure: str
    inspect: bool
    max_images: int
    org_max: int
    expression: str = DEFAULT_EXPRESSION
    image_connection_id: str | None = None
    image_model_id: str | None = None


@dataclass(frozen=True, slots=True)
class UserImagePreference:
    on_failure: str
    inspect: bool
    max_images: int
    expression: str = DEFAULT_EXPRESSION
    image_connection_id: str | None = None
    image_model_id: str | None = None


DEFAULT_USER_PREFERENCE = UserImagePreference(DEFAULT_ON_FAILURE, DEFAULT_INSPECT, DEFAULT_USER_MAX)


class StudioImageSettingsStore(Protocol):
    def get_user(self, tenant_id: str, actor_id: str) -> UserImagePreference | None: ...
    def put_user(self, tenant_id: str, actor_id: str, *, on_failure: str, inspect: bool, max_images: int,
                 expression: str = DEFAULT_EXPRESSION, image_connection_id: str | None = None,
                 image_model_id: str | None = None) -> None: ...
    def list_image_models(self, tenant_id: str, actor_id: str) -> list[dict[str, str]]: ...
    def get_policy(self, tenant_id: str) -> int | None: ...
    def patch_policy(self, tenant_id: str, *, max_images: int, updated_by: str) -> int: ...


def validate_count(value: object) -> int:
    # bool은 int의 하위 형이므로 따로 막는다.
    if isinstance(value, bool) or not isinstance(value, int) or not MIN_IMAGES <= value <= MAX_IMAGES:
        raise StudioImageSettingsError("STUDIO_IMAGE_SETTINGS_INVALID")
    return value


def validate_user_preference(on_failure: object, inspect: object, max_images: object,
                             expression: object = DEFAULT_EXPRESSION, image_connection_id: object = None,
                             image_model_id: object = None) -> UserImagePreference:
    if on_failure not in ON_FAILURE_VALUES or not isinstance(inspect, bool) or expression not in EXPRESSION_VALUES:
        raise StudioImageSettingsError("STUDIO_IMAGE_SETTINGS_INVALID")
    # 그림 모델은 연결과 모델이 함께 있거나 함께 없어야 한다(0096의 짝 제약과 같다).
    if (image_connection_id is None) != (image_model_id is None) or not all(
            value is None or (isinstance(value, str) and value) for value in (image_connection_id, image_model_id)):
        raise StudioImageSettingsError("STUDIO_IMAGE_SETTINGS_INVALID")
    return UserImagePreference(str(on_failure), inspect, validate_count(max_images), str(expression),
                               image_connection_id, image_model_id)  # type: ignore[arg-type]


def effective(store: StudioImageSettingsStore, *, tenant_id: str, actor_id: str) -> ImageSettings:
    """작업(워커)이 쓰는 실제 설정. 사용자 상한은 조직 최대를 넘지 않는다."""
    org_max = store.get_policy(tenant_id)
    org_max = DEFAULT_ORG_MAX if org_max is None else org_max
    user = store.get_user(tenant_id, actor_id) or DEFAULT_USER_PREFERENCE
    return ImageSettings(user.on_failure, user.inspect, min(user.max_images, org_max), org_max,
                         user.expression, user.image_connection_id, user.image_model_id)


class ReferenceStudioImageSettingsStore:
    """DB가 없는 시험·참조 실행용 저장소."""

    def __init__(self) -> None:
        self._lock = RLock()
        self._users: dict[tuple[str, str], UserImagePreference] = {}
        self._policy: dict[str, int] = {}
        # 시험·참조 실행에서 그림 모델 후보를 직접 채운다(DB의 후보 조회를 대신한다).
        self.image_models: list[dict[str, str]] = []

    def get_user(self, tenant_id: str, actor_id: str) -> UserImagePreference | None:
        with self._lock:
            return self._users.get((tenant_id, actor_id))

    def put_user(self, tenant_id: str, actor_id: str, *, on_failure: str, inspect: bool, max_images: int,
                 expression: str = DEFAULT_EXPRESSION, image_connection_id: str | None = None,
                 image_model_id: str | None = None) -> None:
        value = validate_user_preference(on_failure, inspect, max_images, expression, image_connection_id, image_model_id)
        with self._lock:
            self._users[(tenant_id, actor_id)] = value

    def list_image_models(self, tenant_id: str, actor_id: str) -> list[dict[str, str]]:
        with self._lock:
            return [dict(item) for item in self.image_models]

    def get_policy(self, tenant_id: str) -> int | None:
        with self._lock:
            return self._policy.get(tenant_id)

    def patch_policy(self, tenant_id: str, *, max_images: int, updated_by: str) -> int:
        value = validate_count(max_images)
        with self._lock:
            self._policy[tenant_id] = value
        return value


class PostgresStudioImageSettingsStore:
    """cloud_store의 트랜잭션(행 수준 보안 범위 설정)을 통해 두 표를 읽고 쓴다."""

    def __init__(self, cloud_store: "PostgresCloudStore") -> None:
        self._store = cloud_store

    def _tx(self, tenant_id: str, actor_id: str, capability: str):  # type: ignore[no-untyped-def]
        from .cloud_storage import CloudAccessContext, CloudDatabaseError

        try:
            return self._store._transaction(CloudAccessContext(tenant_id, _ACCESS_WORKSPACE, actor_id, capability))
        except (CloudDatabaseError, ValueError) as error:
            raise StudioImageSettingsError("STUDIO_IMAGE_SETTINGS_UNAVAILABLE", 503) from error

    def _run(self, tenant_id: str, actor_id: str, capability: str, work):  # type: ignore[no-untyped-def]
        from .cloud_storage import CloudDatabaseError

        try:
            with self._tx(tenant_id, actor_id, capability) as connection:
                return work(connection)
        except CloudDatabaseError as error:
            raise StudioImageSettingsError("STUDIO_IMAGE_SETTINGS_UNAVAILABLE", 503) from error

    def get_user(self, tenant_id: str, actor_id: str) -> UserImagePreference | None:
        row = self._run(tenant_id, actor_id, "studio_image_settings.read", lambda c: c.execute(
            "SELECT on_failure, inspect, max_images, expression, image_connection_id, image_model_id "
            "FROM user_studio_image_preferences WHERE tenant_id=%s AND actor_id=%s",
            (tenant_id, actor_id)).fetchone())
        return None if row is None else UserImagePreference(
            str(row[0]), bool(row[1]), int(row[2]), str(row[3]),
            None if row[4] is None else str(row[4]), None if row[5] is None else str(row[5]))

    def put_user(self, tenant_id: str, actor_id: str, *, on_failure: str, inspect: bool, max_images: int,
                 expression: str = DEFAULT_EXPRESSION, image_connection_id: str | None = None,
                 image_model_id: str | None = None) -> None:
        value = validate_user_preference(on_failure, inspect, max_images, expression, image_connection_id, image_model_id)
        self._run(tenant_id, actor_id, "studio_image_settings.write", lambda c: c.execute(
            "INSERT INTO user_studio_image_preferences (tenant_id,actor_id,on_failure,inspect,max_images,updated_at,"
            "expression,image_connection_id,image_model_id) "
            "VALUES (%s,%s,%s,%s,%s,now(),%s,%s,%s) ON CONFLICT (tenant_id,actor_id) DO UPDATE SET "
            "on_failure=EXCLUDED.on_failure, inspect=EXCLUDED.inspect, max_images=EXCLUDED.max_images, "
            "updated_at=EXCLUDED.updated_at, expression=EXCLUDED.expression, "
            "image_connection_id=EXCLUDED.image_connection_id, image_model_id=EXCLUDED.image_model_id",
            (tenant_id, actor_id, value.on_failure, value.inspect, value.max_images,
             value.expression, value.image_connection_id, value.image_model_id)))

    def list_image_models(self, tenant_id: str, actor_id: str) -> list[dict[str, str]]:
        """그림을 그릴 수 있는 모델 후보. 작업 공간 기본 모델 후보와 같은 조건에 그림 생성 능력과 그리기 코드가
        지원하는 주소인지를 더한다(골라도 그릴 수 없는 모델은 보이지 않는다)."""
        from .studio_image_generation import drawable_endpoint
        from .workspace_model_defaults import fetch_available_model_rows

        rows = self._run(tenant_id, actor_id, "studio_image_settings.read", lambda c: fetch_available_model_rows(
            c, tenant_id, actor_id, extra_condition="AND 'image_generation' = ANY(m.effective_capabilities) "))
        return [{"connection_id": str(row[0]), "model_id": str(row[7]), "label": f"{row[2]} · {row[7]}"}
                for row in rows if drawable_endpoint(row[12])]

    def get_policy(self, tenant_id: str) -> int | None:
        row = self._run(tenant_id, "system", "studio_image_settings.read", lambda c: c.execute(
            "SELECT max_images FROM studio_image_policy WHERE tenant_id=%s", (tenant_id,)).fetchone())
        return None if row is None else int(row[0])

    def patch_policy(self, tenant_id: str, *, max_images: int, updated_by: str) -> int:
        value = validate_count(max_images)
        self._run(tenant_id, updated_by, "studio_image_settings.write", lambda c: c.execute(
            "INSERT INTO studio_image_policy (tenant_id,max_images,updated_at,updated_by) VALUES (%s,%s,now(),%s) "
            "ON CONFLICT (tenant_id) DO UPDATE SET max_images=EXCLUDED.max_images, "
            "updated_at=EXCLUDED.updated_at, updated_by=EXCLUDED.updated_by",
            (tenant_id, value, updated_by)))
        return value


def user_view(store: StudioImageSettingsStore, *, tenant_id: str, actor_id: str) -> dict[str, object]:
    settings = effective(store, tenant_id=tenant_id, actor_id=actor_id)
    # 저장된 그림 모델이 후보에서 사라져도 image_model은 그대로 돌려준다(화면이 「그림 모델 없음」으로 알린다).
    image_model = (None if settings.image_model_id is None or settings.image_connection_id is None else
                   {"connection_id": settings.image_connection_id, "model_id": settings.image_model_id})
    return {"on_failure": settings.on_failure, "inspect": settings.inspect,
            "max_images": settings.max_images, "org_max": settings.org_max,
            "expression": settings.expression, "image_model": image_model,
            "image_models": store.list_image_models(tenant_id, actor_id)}


def save_user(store: StudioImageSettingsStore, *, tenant_id: str, actor_id: str,
              on_failure: object, inspect: object, max_images: object,
              expression: object = UNSET, image_model: object = UNSET) -> dict[str, object]:
    """새 키(expression·image_model)가 없으면 이전에 저장된 값을 그대로 둔다. image_model=None은 모델을 지운다."""
    previous = store.get_user(tenant_id, actor_id) or DEFAULT_USER_PREFERENCE
    connection_id, model_id = previous.image_connection_id, previous.image_model_id
    if image_model is not UNSET:
        if image_model is None:
            connection_id = model_id = None
        else:
            connection_id, model_id = _model_pair(image_model)
            # 후보에 없는 모델은 저장하지 않는다. 작업 공간 기본 모델로 대신하지 않는다.
            if not any(item["connection_id"] == connection_id and item["model_id"] == model_id
                       for item in store.list_image_models(tenant_id, actor_id)):
                raise StudioImageSettingsError("STUDIO_IMAGE_MODEL_INVALID")
    value = validate_user_preference(
        on_failure, inspect, max_images, previous.expression if expression is UNSET or expression is None else expression,
        connection_id, model_id)
    org_max = store.get_policy(tenant_id)
    if value.max_images > (DEFAULT_ORG_MAX if org_max is None else org_max):
        raise StudioImageSettingsError("STUDIO_IMAGE_LIMIT_EXCEEDED")
    store.put_user(tenant_id, actor_id, on_failure=value.on_failure, inspect=value.inspect,
                   max_images=value.max_images, expression=value.expression,
                   image_connection_id=value.image_connection_id, image_model_id=value.image_model_id)
    return user_view(store, tenant_id=tenant_id, actor_id=actor_id)


def _model_pair(image_model: object) -> tuple[str, str]:
    if isinstance(image_model, dict):
        connection_id, model_id = image_model.get("connection_id"), image_model.get("model_id")
    else:
        connection_id, model_id = getattr(image_model, "connection_id", None), getattr(image_model, "model_id", None)
    if not (isinstance(connection_id, str) and connection_id and isinstance(model_id, str) and model_id):
        raise StudioImageSettingsError("STUDIO_IMAGE_SETTINGS_INVALID")
    return connection_id, model_id


def policy_view(store: StudioImageSettingsStore, *, tenant_id: str) -> dict[str, object]:
    org_max = store.get_policy(tenant_id)
    return {"max_images": DEFAULT_ORG_MAX if org_max is None else org_max}
