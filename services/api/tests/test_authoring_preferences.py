"""사용자 「자료 작성」 설정: 근거 없을 때 계속(기본)/멈춤."""
from __future__ import annotations

import unittest

from daon2_user_api.authoring_preferences import (
    AuthoringPreferenceError,
    ReferenceAuthoringPreferenceStore,
    on_missing_evidence,
    save_user,
    user_view,
)
from daon2_user_api.runtime import WEB_SESSION_COOKIE
import test_runtime_http as _runtime_http  # 모듈째 가져와 RuntimeHttpTests 전체가 다시 수집되지 않게 한다.


def test_default_is_continue_and_scoped_per_user():
    store = ReferenceAuthoringPreferenceStore()
    assert user_view(store, tenant_id="t1", actor_id="u1") == {"on_missing_evidence": "continue"}
    assert save_user(store, tenant_id="t1", actor_id="u1", on_missing_evidence="stop") == {"on_missing_evidence": "stop"}
    assert on_missing_evidence(store, tenant_id="t1", actor_id="u1") == "stop"
    assert on_missing_evidence(store, tenant_id="t1", actor_id="u2") == "continue"
    assert on_missing_evidence(store, tenant_id="t2", actor_id="u1") == "continue"
    assert on_missing_evidence(None, tenant_id="t1", actor_id="u1") == "continue"


def test_rejects_unknown_value():
    store = ReferenceAuthoringPreferenceStore()
    for bad in ("pause", "", None, True):
        try:
            save_user(store, tenant_id="t1", actor_id="u1", on_missing_evidence=bad)
        except AuthoringPreferenceError as error:
            assert error.code == "AUTHORING_PREFERENCE_INVALID"
        else:
            raise AssertionError(bad)


def test_unreadable_store_falls_back_to_continue():
    class Broken:
        def get_user(self, tenant_id, actor_id):
            raise AuthoringPreferenceError("AUTHORING_PREFERENCE_UNAVAILABLE", 503)

    assert on_missing_evidence(Broken(), tenant_id="t1", actor_id="u1") == "continue"


class AuthoringPreferenceHttpTests(unittest.IsolatedAsyncioTestCase):
    asyncSetUp = _runtime_http.RuntimeHttpTests.asyncSetUp
    asyncTearDown = _runtime_http.RuntimeHttpTests.asyncTearDown

    def _headers(self):
        return {"cookie": f"{WEB_SESSION_COOKIE}={self.web.access_token}", "Content-Type": "application/json"}

    async def test_get_default_and_put_round_trip(self):
        got = await self.client.get("/api/v1/preferences/authoring", headers=self._headers())
        self.assertEqual((got.status_code, got.json()["data"]), (200, {"on_missing_evidence": "continue"}))
        put = await self.client.put("/api/v1/preferences/authoring", headers=self._headers(), json={"on_missing_evidence": "stop"})
        self.assertEqual((put.status_code, put.json()["data"]), (200, {"on_missing_evidence": "stop"}))
        again = await self.client.get("/api/v1/preferences/authoring", headers=self._headers())
        self.assertEqual(again.json()["data"], {"on_missing_evidence": "stop"})

    async def test_put_rejects_bad_body_and_requires_login(self):
        bad = await self.client.put("/api/v1/preferences/authoring", headers=self._headers(), json={"on_missing_evidence": "pause"})
        self.assertEqual(bad.status_code, 400)
        extra = await self.client.put("/api/v1/preferences/authoring", headers=self._headers(), json={"on_missing_evidence": "stop", "x": 1})
        self.assertEqual((extra.status_code, extra.json()["error"]["code"]), (400, "INVALID_REQUEST"))
        self.assertEqual((await self.client.get("/api/v1/preferences/authoring")).status_code, 401)
