"""사용자 그림 설정과 조직 최대값(스튜디오 삽화 3단계 작업 3)."""
from __future__ import annotations

import unittest
from dataclasses import replace

import httpx

from daon2_user_api.runtime import WEB_SESSION_COOKIE
from daon2_user_api.studio_image_settings import (
    DEFAULT_ORG_MAX,
    ImageSettings,
    ReferenceStudioImageSettingsStore,
    StudioImageSettingsError,
    effective,
)
import test_runtime_http as _runtime_http  # 모듈째 가져와 RuntimeHttpTests 전체가 다시 수집되지 않게 한다.

BASE_VIEW = {"expression": "basic", "image_model": None, "image_models": []}
CANDIDATES = [
    {"connection_id": "conn-a", "model_id": "gemini-3-pro-image", "label": "Gemini · gemini-3-pro-image"},
    {"connection_id": "conn-b", "model_id": "imagen-4.0", "label": "Imagen · imagen-4.0"},
]


def test_effective_defaults_without_rows():
    store = ReferenceStudioImageSettingsStore()
    assert effective(store, tenant_id="t1", actor_id="u1") == ImageSettings("skip", True, 10, 20)
    assert DEFAULT_ORG_MAX == 20


def test_user_max_clamped_to_org_max():
    store = ReferenceStudioImageSettingsStore()
    store.patch_policy("t1", max_images=5, updated_by="admin")
    store.put_user("t1", "u1", on_failure="stop", inspect=False, max_images=10)
    assert effective(store, tenant_id="t1", actor_id="u1") == ImageSettings("stop", False, 5, 5)
    # 다른 조직·다른 사용자는 영향받지 않는다.
    assert effective(store, tenant_id="t2", actor_id="u1").org_max == 20
    assert effective(store, tenant_id="t1", actor_id="u2").max_images == 5


def test_effective_carries_expression_and_model_with_basic_default():
    store = ReferenceStudioImageSettingsStore()
    assert effective(store, tenant_id="t1", actor_id="u1").expression == "basic"
    store.put_user("t1", "u1", on_failure="skip", inspect=True, max_images=3,
                   expression="editable", image_connection_id="c", image_model_id="m")
    got = effective(store, tenant_id="t1", actor_id="u1")
    assert (got.expression, got.image_connection_id, got.image_model_id) == ("editable", "c", "m")
    for kwargs in ({"expression": "x"}, {"image_connection_id": "c"}, {"image_model_id": "m"}):
        try:
            store.put_user("t1", "u2", on_failure="skip", inspect=True, max_images=3, **kwargs)
        except StudioImageSettingsError as error:
            assert error.code == "STUDIO_IMAGE_SETTINGS_INVALID"
        else:
            raise AssertionError(kwargs)


def test_policy_validation_rejects_out_of_range():
    store = ReferenceStudioImageSettingsStore()
    for bad in (0, 201, True, "5", None):
        try:
            store.patch_policy("t1", max_images=bad, updated_by="admin")
        except StudioImageSettingsError as error:
            assert error.code == "STUDIO_IMAGE_SETTINGS_INVALID"
        else:
            raise AssertionError(bad)


class StudioImageSettingsHttpTests(unittest.IsolatedAsyncioTestCase):
    # 실행 환경(SQLite 신원·권한, 참조 저장소)은 기존 런타임 시험의 준비 절차를 그대로 쓴다.
    asyncTearDown = _runtime_http.RuntimeHttpTests.asyncTearDown

    async def asyncSetUp(self):
        from daon2_user_api.runtime import create_app

        await _runtime_http.RuntimeHttpTests.asyncSetUp(self)
        await self.client.aclose()
        self.store = ReferenceStudioImageSettingsStore()
        self.dependencies.studio_image_settings_store = self.store
        self.client = httpx.AsyncClient(transport=httpx.ASGITransport(app=create_app(self.dependencies)),
                                        base_url="http://127.0.0.1")

    def _headers(self):
        return {"cookie": f"{WEB_SESSION_COOKIE}={self.web.access_token}", "Content-Type": "application/json"}

    async def test_get_returns_defaults_and_put_round_trips(self):
        got = await self.client.get("/api/v1/preferences/studio-image", headers=self._headers())
        self.assertEqual(got.status_code, 200)
        self.assertEqual(got.json()["data"], {**BASE_VIEW, "on_failure": "skip", "inspect": True, "max_images": 10, "org_max": 20})
        put = await self.client.put("/api/v1/preferences/studio-image", headers=self._headers(),
                                    json={"on_failure": "stop", "inspect": False, "max_images": 15})
        self.assertEqual(put.status_code, 200)
        self.assertEqual(put.json()["data"], {**BASE_VIEW, "on_failure": "stop", "inspect": False, "max_images": 15, "org_max": 20})
        again = await self.client.get("/api/v1/preferences/studio-image", headers=self._headers())
        self.assertEqual(again.json()["data"]["max_images"], 15)

    async def _put(self, **body):
        payload = {"on_failure": "skip", "inspect": True, "max_images": 10, **body}
        return await self.client.put("/api/v1/preferences/studio-image", headers=self._headers(), json=payload)

    async def test_user_without_row_is_basic(self):
        got = await self.client.get("/api/v1/preferences/studio-image", headers=self._headers())
        data = got.json()["data"]
        self.assertEqual((data["expression"], data["image_model"], data["image_models"]), ("basic", None, []))
        self.store.image_models = CANDIDATES
        got = await self.client.get("/api/v1/preferences/studio-image", headers=self._headers())
        self.assertEqual(got.json()["data"]["image_models"], CANDIDATES)
        self.assertEqual(got.json()["data"]["expression"], "basic")

    async def test_put_and_get_expression_and_model(self):
        self.store.image_models = CANDIDATES
        put = await self._put(expression="editable", image_model={"connection_id": "conn-b", "model_id": "imagen-4.0"})
        self.assertEqual(put.status_code, 200)
        expected = {"connection_id": "conn-b", "model_id": "imagen-4.0"}
        self.assertEqual((put.json()["data"]["expression"], put.json()["data"]["image_model"]), ("editable", expected))
        got = await self.client.get("/api/v1/preferences/studio-image", headers=self._headers())
        self.assertEqual((got.json()["data"]["expression"], got.json()["data"]["image_model"]), ("editable", expected))
        # 기본형으로 되돌리고 모델을 비운다(명시적 null).
        back = await self._put(expression="basic", image_model=None)
        self.assertEqual((back.json()["data"]["expression"], back.json()["data"]["image_model"]), ("basic", None))
        bad = await self._put(expression="fancy")
        self.assertEqual(bad.status_code, 400)

    async def test_put_rejects_model_not_in_candidates(self):
        self.store.image_models = CANDIDATES
        denied = await self._put(expression="editable", image_model={"connection_id": "conn-x", "model_id": "nope"})
        self.assertEqual((denied.status_code, denied.json()["error"]["code"]), (400, "STUDIO_IMAGE_MODEL_INVALID"))
        # 연결과 모델이 따로 후보에 있어도 짝이 다르면 거절한다.
        mixed = await self._put(expression="editable", image_model={"connection_id": "conn-a", "model_id": "imagen-4.0"})
        self.assertEqual(mixed.json()["error"]["code"], "STUDIO_IMAGE_MODEL_INVALID")
        got = await self.client.get("/api/v1/preferences/studio-image", headers=self._headers())
        self.assertEqual((got.json()["data"]["expression"], got.json()["data"]["image_model"]), ("basic", None))

    async def test_put_without_new_keys_keeps_previous_expression(self):
        self.store.image_models = CANDIDATES
        await self._put(expression="editable", image_model={"connection_id": "conn-a", "model_id": "gemini-3-pro-image"})
        legacy = await self._put(on_failure="stop", max_images=7)
        self.assertEqual(legacy.status_code, 200)
        data = legacy.json()["data"]
        self.assertEqual((data["on_failure"], data["max_images"], data["expression"]), ("stop", 7, "editable"))
        self.assertEqual(data["image_model"], {"connection_id": "conn-a", "model_id": "gemini-3-pro-image"})

    async def test_saved_model_missing_from_candidates_is_kept_not_cleared(self):
        self.store.image_models = CANDIDATES
        await self._put(expression="editable", image_model={"connection_id": "conn-b", "model_id": "imagen-4.0"})
        self.store.image_models = CANDIDATES[:1]
        got = await self.client.get("/api/v1/preferences/studio-image", headers=self._headers())
        data = got.json()["data"]
        self.assertEqual(data["image_model"], {"connection_id": "conn-b", "model_id": "imagen-4.0"})
        self.assertEqual(data["image_models"], CANDIDATES[:1])
        # 새 키 없는 저장도 모델을 지우지 않는다.
        again = await self._put(max_images=3)
        self.assertEqual(again.json()["data"]["image_model"], {"connection_id": "conn-b", "model_id": "imagen-4.0"})

    async def test_put_rejects_unknown_key_and_over_org_max(self):
        unknown = await self.client.put("/api/v1/preferences/studio-image", headers=self._headers(),
                                        json={"on_failure": "skip", "inspect": True, "max_images": 5, "extra": 1})
        self.assertEqual((unknown.status_code, unknown.json()["error"]["code"]), (400, "INVALID_REQUEST"))
        over = await self.client.put("/api/v1/preferences/studio-image", headers=self._headers(),
                                     json={"on_failure": "skip", "inspect": True, "max_images": 21})
        self.assertEqual((over.status_code, over.json()["error"]["code"]), (400, "STUDIO_IMAGE_LIMIT_EXCEEDED"))
        bad_value = await self.client.put("/api/v1/preferences/studio-image", headers=self._headers(),
                                          json={"on_failure": "retry", "inspect": True, "max_images": 5})
        self.assertEqual(bad_value.status_code, 400)
        unauthenticated = await self.client.get("/api/v1/preferences/studio-image")
        self.assertEqual(unauthenticated.status_code, 401)

    async def test_admin_patch_requires_admin(self):
        denied = await self.client.patch("/api/v1/admin/studio-image-policy", headers=self._headers(), json={"max_images": 5})
        self.assertEqual(denied.status_code, 403)
        denied_get = await self.client.get("/api/v1/admin/studio-image-policy", headers=self._headers())
        self.assertEqual(denied_get.status_code, 403)
        self.dependencies.settings = replace(self.settings, system_admin_user_ids=frozenset({self.web.user_id}))
        ok = await self.client.patch("/api/v1/admin/studio-image-policy", headers=self._headers(), json={"max_images": 5})
        self.assertEqual((ok.status_code, ok.json()["data"]), (200, {"max_images": 5}))
        read = await self.client.get("/api/v1/admin/studio-image-policy", headers=self._headers())
        self.assertEqual(read.json()["data"], {"max_images": 5})
        bad = await self.client.patch("/api/v1/admin/studio-image-policy", headers=self._headers(), json={"max_images": 0})
        self.assertEqual(bad.status_code, 400)
        extra = await self.client.patch("/api/v1/admin/studio-image-policy", headers=self._headers(),
                                        json={"max_images": 5, "x": 1})
        self.assertEqual(extra.status_code, 400)

    async def test_org_max_lowered_clamps_user_view_and_blocks_put(self):
        await self.client.put("/api/v1/preferences/studio-image", headers=self._headers(),
                              json={"on_failure": "skip", "inspect": True, "max_images": 12})
        self.dependencies.settings = replace(self.settings, system_admin_user_ids=frozenset({self.web.user_id}))
        await self.client.patch("/api/v1/admin/studio-image-policy", headers=self._headers(), json={"max_images": 4})
        got = await self.client.get("/api/v1/preferences/studio-image", headers=self._headers())
        self.assertEqual((got.json()["data"]["max_images"], got.json()["data"]["org_max"]), (4, 4))
        over = await self.client.put("/api/v1/preferences/studio-image", headers=self._headers(),
                                     json={"on_failure": "skip", "inspect": True, "max_images": 5})
        self.assertEqual(over.json()["error"]["code"], "STUDIO_IMAGE_LIMIT_EXCEEDED")


def test_postgres_store_scopes_each_call_and_returns_rows():
    from contextlib import contextmanager

    from daon2_user_api.studio_image_settings import PostgresStudioImageSettingsStore

    calls, rows = [], {"user": ("stop", False, 7, "editable", "c1", "m1"), "policy": (9,)}

    class Cursor:
        def __init__(self, row): self.row = row
        def fetchone(self): return self.row

    class Connection:
        def execute(self, sql, params=()):
            calls.append((sql, params))
            if sql.startswith("SELECT on_failure"): return Cursor(rows["user"])
            if sql.startswith("SELECT max_images"): return Cursor(rows["policy"])
            return Cursor(None)

    class Store:
        @contextmanager
        def _transaction(self, context):
            calls.append(("scope", context.tenant_id, context.actor_id))
            yield Connection()

    store = PostgresStudioImageSettingsStore(Store())
    assert effective(store, tenant_id="t1", actor_id="u1") == ImageSettings("stop", False, 7, 9, "editable", "c1", "m1")
    store.put_user("t1", "u1", on_failure="skip", inspect=True, max_images=3,
                   expression="editable", image_connection_id="c2", image_model_id="m2")
    upsert = [c for c in calls if c[0] != "scope" and c[0].startswith("INSERT INTO user_studio_image_preferences")][0]
    assert "expression" in upsert[0] and "image_connection_id" in upsert[0] and "image_model_id" in upsert[0]
    assert upsert[1][-3:] == ("editable", "c2", "m2")
    assert store.patch_policy("t1", max_images=4, updated_by="admin") == 4
    scopes = [c for c in calls if c[0] == "scope"]
    assert ("scope", "t1", "u1") in scopes and scopes[-1] == ("scope", "t1", "admin")
    assert any("ON CONFLICT (tenant_id,actor_id)" in c[0] for c in calls if c[0] != "scope")


def test_candidates_only_image_generation_models():
    from contextlib import contextmanager

    from daon2_user_api.studio_image_settings import PostgresStudioImageSettingsStore

    calls = []

    class Cursor:
        def fetchall(self):
            # 열 순서는 workspace_model_defaults 후보 조회와 같다(연결 id, 공급자, 표시 이름, 설정됨, ..., 모델 id, 능력).
            # 그리기 코드가 지원하는 주소(Gemini)만 후보다. 다른 주소·빈 주소는 골라도 그릴 수 없으므로 뺀다.
            return [(connection, "CUSTOM", name, True, 1, "verified", 1, model, ["image_generation"], "ready", 1,
                     "openai_compatible", url, "required")
                    for connection, name, model, url in (
                        ("conn-a", "Gemini", "gemini-3-pro-image", "https://generativelanguage.googleapis.com/v1beta/openai"),
                        ("conn-b", "OpenAI", "gpt-image-1", "https://api.openai.com/v1"),
                        ("conn-c", "Fake", "x", "https://generativelanguage.googleapis.com.evil.test/v1"),
                        ("conn-d", "None", "y", None))]

    class Connection:
        def execute(self, sql, params=()):
            calls.append((sql, params))
            return Cursor()

    class Store:
        @contextmanager
        def _transaction(self, context):
            calls.append(("scope", context.tenant_id, context.actor_id))
            yield Connection()

    models = PostgresStudioImageSettingsStore(Store()).list_image_models("t1", "u1")
    assert models == [{"connection_id": "conn-a", "model_id": "gemini-3-pro-image",
                       "label": "Gemini · gemini-3-pro-image"}]
    sql, params = [c for c in calls if c[0] != "scope"][0]
    assert "'image_generation' = ANY(m.effective_capabilities)" in sql
    # 작업 공간 기본 모델 후보와 같은 조건(활성·검증·허용·개인 자격증명)을 쓰고 요청자 범위로 좁힌다.
    for part in ("c.enabled=true", "m.catalog_status='ready'", "system_provider_allowed_models",
                 "c.verification_status='verified'", "user_provider_credentials"):
        assert part in sql
    assert params == ("t1", "u1")
    assert ("scope", "t1", "u1") in calls
