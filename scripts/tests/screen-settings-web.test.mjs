import assert from "node:assert/strict";
import { readFile } from "node:fs/promises";
import test from "node:test";

const read = (path) => readFile(new URL(`../../${path}`, import.meta.url), "utf8");

test("screen preference client keeps exact theme values, applies system changes, and uses only same-origin BFF", async () => {
  const theme = await import("../../apps/web/lib/screen-theme.js");
  const api = await import("../../apps/web/lib/screen-preference-api.js");
  assert.deepEqual(theme.SCREEN_THEMES, ["system", "light", "dark"]);
  assert.equal(theme.resolveScreenTheme("system", true), "dark");
  assert.equal(theme.resolveScreenTheme("system", false), "light");
  assert.equal(theme.resolveScreenTheme("light", true), "light");
  assert.equal(theme.resolveScreenTheme("dark", false), "dark");
  const originalFetch = globalThis.fetch;
  const requests = [];
  globalThis.fetch = async (path, options) => {
    requests.push({ path, options });
    return Response.json({ data: { theme: "dark" }, meta: { trace_id: "trace-screen-preference" } });
  };
  try {
    assert.deepEqual(await api.getScreenPreferences(), { theme: "dark" });
    assert.deepEqual(await api.saveScreenPreferences("dark"), { theme: "dark" });
    assert.deepEqual(await api.resetScreenPreferences(), { theme: "dark" });
  } finally {
    globalThis.fetch = originalFetch;
  }
  assert.deepEqual(requests.map(({ path, options }) => ({ path, method: options.method, credentials: options.credentials })), [
    { path: "/bff/api/preferences/screen", method: "GET", credentials: "same-origin" },
    { path: "/bff/api/preferences/screen", method: "PUT", credentials: "same-origin" },
    { path: "/bff/api/preferences/screen", method: "PUT", credentials: "same-origin" },
  ]);
  assert.equal(requests[2].options.body, JSON.stringify({ theme: "system" }));
});

test("screen settings page has early paint, accessible three-way controls and screen-only reset", async () => {
  const [layout, pane, page, css, runtime] = await Promise.all([
    read("apps/web/app/layout.jsx"),
    read("apps/web/components/screen-preferences-pane.jsx"),
    read("apps/web/app/settings/screen/page.jsx"),
    read("apps/web/app/globals.css"),
    read("apps/web/components/screen-theme-runtime.jsx"),
  ]);
  assert.match(layout, /data-theme/);
  assert.match(layout, /prefers-color-scheme/);
  assert.match(pane, /화면 설정/);
  assert.match(pane, /system/);
  assert.match(pane, /light/);
  assert.match(pane, /dark/);
  assert.match(pane, /화면 설정 초기화/);
  assert.match(pane, /Notebook으로/);
  assert.match(pane, /aria-live/);
  assert.match(page, /ScreenPreferencesPane/);
  assert.match(layout, /ScreenThemeRuntime/);
  assert.match(runtime, /getScreenPreferences/);
  assert.match(runtime, /watchSystemScreenTheme/);
  assert.match(css, /\[data-theme="dark"\]/);
  assert.match(css, /:focus-visible/);
  assert.match(css, /prefers-reduced-motion/);
});

test("studio image preference client, BFF routes and settings group follow the design standard", async () => {
  const api = await import("../../apps/web/lib/studio-image-preference-api.js");
  const originalFetch = globalThis.fetch;
  const requests = [];
  const data = { on_failure: "stop", inspect: false, max_images: 7, org_max: 12 };
  globalThis.fetch = async (path, options) => {
    requests.push({ path, method: options.method, body: options.body });
    return Response.json({ data, meta: {} });
  };
  try {
    assert.deepEqual(await api.getStudioImagePreference(), data);
    assert.deepEqual(await api.saveStudioImagePreference({ on_failure: "stop", inspect: false, max_images: 7, org_max: 12 }), data);
    globalThis.fetch = async () => Response.json({ error: { code: "STUDIO_IMAGE_LIMIT_EXCEEDED" } }, { status: 400 });
    await assert.rejects(api.saveStudioImagePreference(data), { code: "STUDIO_IMAGE_LIMIT_EXCEEDED" });
    globalThis.fetch = async () => Response.json({ data: { ...data, extra: 1 } });
    await assert.rejects(api.getStudioImagePreference(), { code: "STUDIO_IMAGE_PREFERENCE_RESPONSE_INVALID" });
  } finally { globalThis.fetch = originalFetch; }
  assert.deepEqual(requests.map((r) => [r.path, r.method]), [["/bff/api/preferences/studio-image", "GET"], ["/bff/api/preferences/studio-image", "PUT"]]);
  assert.equal(requests[1].body, JSON.stringify({ on_failure: "stop", inspect: false, max_images: 7 }));
  const [pane, group, control, proxy, workspace] = await Promise.all([
    read("apps/web/components/screen-preferences-pane.jsx"), read("apps/web/components/studio-image-preferences.jsx"),
    read("packages/ui/src/studio-image-policy-control.jsx"), read("apps/web/lib/bff-api-proxy.js"),
    read("packages/ui/src/provider-settings-workspace.jsx"),
  ]);
  assert.match(pane, /StudioImagePreferences/);
  for (const text of ["그림 실패 시", "그림 없이 완성", "실패로 멈춤", "그림 검사", "검사할 때마다 호출 비용이 듭니다", "한 번에 그릴 그림 상한", "조직 최대"]) assert.ok(group.includes(text), text);
  assert.match(group, /<InfoTip/);
  assert.match(control, /그림 상한\(조직 최대\)/);
  assert.match(control, /<InfoTip/);
  assert.match(workspace, /<StudioImagePolicyControl \/>/);
  assert.match(proxy, /"studio-image"[\s\S]{0,200}\/api\/v1\/preferences\/studio-image/);
  assert.match(proxy, /"studio-image-policy"[\s\S]{0,200}\/api\/v1\/admin\/studio-image-policy/);
});

test("authoring preference (missing evidence: continue by default / stop) client, BFF route and settings group", async () => {
  const api = await import("../../apps/web/lib/authoring-preference-api.js");
  assert.deepEqual(api.AUTHORING_ON_MISSING_EVIDENCE, ["continue", "stop"]);
  const originalFetch = globalThis.fetch;
  const requests = [];
  globalThis.fetch = async (path, options) => {
    requests.push({ path, method: options.method, body: options.body, credentials: options.credentials });
    return Response.json({ data: { on_missing_evidence: "stop" }, meta: {} });
  };
  try {
    assert.deepEqual(await api.getAuthoringPreference(), { on_missing_evidence: "stop" });
    assert.deepEqual(await api.saveAuthoringPreference({ on_missing_evidence: "stop" }), { on_missing_evidence: "stop" });
    globalThis.fetch = async () => Response.json({ data: { on_missing_evidence: "pause" } });
    await assert.rejects(api.getAuthoringPreference(), { code: "AUTHORING_PREFERENCE_RESPONSE_INVALID" });
    globalThis.fetch = async () => Response.json({ error: { code: "AUTHORING_PREFERENCE_UNAVAILABLE" } }, { status: 503 });
    await assert.rejects(api.saveAuthoringPreference({ on_missing_evidence: "continue" }), { code: "AUTHORING_PREFERENCE_UNAVAILABLE" });
  } finally { globalThis.fetch = originalFetch; }
  assert.deepEqual(requests.map((r) => [r.path, r.method, r.credentials]), [
    ["/bff/api/preferences/authoring", "GET", "same-origin"], ["/bff/api/preferences/authoring", "PUT", "same-origin"]]);
  assert.equal(requests[1].body, JSON.stringify({ on_missing_evidence: "stop" }));
  const [pane, group, proxy] = await Promise.all([
    read("apps/web/components/screen-preferences-pane.jsx"), read("apps/web/components/authoring-preferences.jsx"), read("apps/web/lib/bff-api-proxy.js"),
  ]);
  assert.match(pane, /AuthoringPreferences/);
  for (const text of ["자료 작성", "근거 없을 때", "표시하고 계속", "그 자리에서 멈춤"]) assert.ok(group.includes(text), text);
  assert.match(group, /<InfoTip/);
  assert.match(group, /"continue"/);
  assert.match(proxy, /"authoring"[\s\S]{0,200}\/api\/v1\/preferences\/authoring/);
});
