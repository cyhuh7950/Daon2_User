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
    asyncSetUp = _runtime_http.RuntimeHttpTests.asyncSetUp
    asyncTearDown = _runtime_http.RuntimeHttpTests.asyncTearDown

    def _headers(self):
        return {"cookie": f"{WEB_SESSION_COOKIE}={self.web.access_token}", "Content-Type": "application/json"}

    async def test_get_returns_defaults_and_put_round_trips(self):
        got = await self.client.get("/api/v1/preferences/studio-image", headers=self._headers())
        self.assertEqual(got.status_code, 200)
        self.assertEqual(got.json()["data"], {"on_failure": "skip", "inspect": True, "max_images": 10, "org_max": 20})
        put = await self.client.put("/api/v1/preferences/studio-image", headers=self._headers(),
                                    json={"on_failure": "stop", "inspect": False, "max_images": 15})
        self.assertEqual(put.status_code, 200)
        self.assertEqual(put.json()["data"], {"on_failure": "stop", "inspect": False, "max_images": 15, "org_max": 20})
        again = await self.client.get("/api/v1/preferences/studio-image", headers=self._headers())
        self.assertEqual(again.json()["data"]["max_images"], 15)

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

    calls, rows = [], {"user": ("stop", False, 7), "policy": (9,)}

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
    assert effective(store, tenant_id="t1", actor_id="u1") == ImageSettings("stop", False, 7, 9)
    store.put_user("t1", "u1", on_failure="skip", inspect=True, max_images=3)
    assert store.patch_policy("t1", max_images=4, updated_by="admin") == 4
    scopes = [c for c in calls if c[0] == "scope"]
    assert ("scope", "t1", "u1") in scopes and scopes[-1] == ("scope", "t1", "admin")
    assert any("ON CONFLICT (tenant_id,actor_id)" in c[0] for c in calls if c[0] != "scope")
