import assert from "node:assert/strict";
import { mkdtemp, readFile, readdir, rm } from "node:fs/promises";
import path from "node:path";
import test from "node:test";
import { pathToFileURL } from "node:url";
import { findElements, installMinimalDom } from "./product-studio-dom.mjs";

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
  const model = { connection_id: "conn-1", model_id: "models/img-1" };
  const data = { on_failure: "stop", inspect: false, max_images: 7, org_max: 12, expression: "editable", image_model: model,
    image_models: [{ ...model, label: "GEMINI · models/img-1" }] };
  globalThis.fetch = async (path, options) => {
    requests.push({ path, method: options.method, body: options.body });
    return Response.json({ data, meta: {} });
  };
  try {
    assert.deepEqual(await api.getStudioImagePreference(), data);
    assert.deepEqual(await api.saveStudioImagePreference({ on_failure: "stop", inspect: false, max_images: 7, org_max: 12 }), data);
    await api.saveStudioImagePreference({ on_failure: "stop", inspect: false, max_images: 7, expression: "basic", image_model: null });
    await api.saveStudioImagePreference({ on_failure: "stop", inspect: false, max_images: 7, image_model: { ...model, label: "GEMINI" } });
    globalThis.fetch = async () => Response.json({ error: { code: "STUDIO_IMAGE_LIMIT_EXCEEDED" } }, { status: 400 });
    await assert.rejects(api.saveStudioImagePreference(data), { code: "STUDIO_IMAGE_LIMIT_EXCEEDED" });
    globalThis.fetch = async () => Response.json({ error: { code: "STUDIO_IMAGE_MODEL_INVALID" } }, { status: 400 });
    await assert.rejects(api.saveStudioImagePreference(data), { code: "STUDIO_IMAGE_MODEL_INVALID" });
    globalThis.fetch = async () => Response.json({ data: { ...data, image_model: null, image_models: [] } });
    assert.equal((await api.getStudioImagePreference()).image_model, null);
    for (const wrong of [{ extra: 1 }, { expression: "designer" }, { image_model: { connection_id: "conn-1" } }, { image_model: undefined }, { image_models: null }, { image_models: [model] }]) {
      globalThis.fetch = async () => Response.json({ data: { ...data, ...wrong } });
      await assert.rejects(api.getStudioImagePreference(), { code: "STUDIO_IMAGE_PREFERENCE_RESPONSE_INVALID" }, JSON.stringify(wrong));
    }
  } finally { globalThis.fetch = originalFetch; }
  assert.deepEqual(requests.map((r) => [r.path, r.method]), [["/bff/api/preferences/studio-image", "GET"], ...Array(3).fill(["/bff/api/preferences/studio-image", "PUT"])]);
  // 새 키는 바꾼 것만 보낸다(빠진 키는 서버가 이전 값을 지킨다).
  assert.deepEqual(JSON.parse(requests[1].body), { on_failure: "stop", inspect: false, max_images: 7 });
  assert.deepEqual(JSON.parse(requests[2].body), { on_failure: "stop", inspect: false, max_images: 7, expression: "basic", image_model: null });
  assert.deepEqual(JSON.parse(requests[3].body), { on_failure: "stop", inspect: false, max_images: 7, image_model: model });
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

// ---- 「그림」 묶음: 표현·그림 모델 (화면을 실제로 그려 확인) ----
const reactProps = (node) => node[Object.keys(node).find((key) => key.startsWith("__reactProps$"))];
const MODELS = [{ connection_id: "conn-1", model_id: "models/img-1", label: "GEMINI · models/img-1" }, { connection_id: "conn-2", model_id: "img-2", label: "OPENAI · img-2" }];
async function mountImagePreferences(initial) {
  const root = path.resolve(import.meta.dirname, "../..");
  const output = await mkdtemp(path.join(root, ".tmp-image-preferences-"));
  const dom = installMinimalDom();
  const priorFetch = globalThis.fetch;
  const server = { data: { on_failure: "skip", inspect: true, max_images: 10, org_max: 20, expression: "basic", image_model: null, image_models: MODELS, ...initial }, puts: [], error: null };
  globalThis.fetch = async (_path, options) => {
    if (options.method === "PUT") {
      const body = JSON.parse(options.body); server.puts.push(body);
      if (server.error) return Response.json({ error: { code: server.error } }, { status: 400 });
      server.data = { ...server.data, ...body };
    }
    return Response.json({ data: server.data, meta: {} });
  };
  const { build } = await import("vite");
  const { createElement, act } = await import("react");
  const { createRoot } = await import("react-dom/client");
  await build({ configFile: false, logLevel: "silent", root, build: { outDir: output, emptyOutDir: false,
    lib: { entry: path.join(root, "apps/web/components/studio-image-preferences.jsx"), formats: ["es"], fileName: "preferences" }, rollupOptions: { external: ["react", "react-dom", "react-dom/client"] } } });
  const built = (await readdir(output)).find((name) => /\.m?js$/u.test(name));
  const { StudioImagePreferences } = await import(`${pathToFileURL(path.join(output, built)).href}?v=${Date.now()}`);
  const container = dom.document.createElement("div"); dom.document.body.appendChild(container);
  const reactRoot = createRoot(container);
  const settle = () => act(async () => { await new Promise((resolve) => setTimeout(resolve, 10)); });
  await act(async () => { reactRoot.render(createElement(StudioImagePreferences)); });
  await settle();
  const select = (label) => findElements(container, (n) => n.tagName === "SELECT" && n.getAttribute("aria-label") === label)[0];
  const options = (label) => findElements(select(label), (n) => n.tagName === "OPTION");
  return { container, server, select, options,
    choose: async (label, text) => {
      const option = options(label).find((n) => n.textContent === text); assert.ok(option, text);
      await act(async () => { reactProps(select(label)).onChange({ target: { value: reactProps(option).value } }); }); await settle();
    },
    selected: (label) => options(label).find((n) => reactProps(n).value === reactProps(select(label)).value)?.textContent,
    status: () => findElements(container, (n) => n.getAttribute?.("id") === "studio-image-status")[0].textContent,
    tip: (label) => findElements(container, (n) => n.getAttribute?.("aria-label") === `${label} 도움말`)[0]?.parentNode.textContent,
    close: async () => { await act(async () => reactRoot.unmount()); dom.restore(); globalThis.fetch = priorFetch; await rm(output, { recursive: true, force: true }); } };
}

test("「그림」 묶음 맨 위에서 표현과 그림 모델을 고르면 바꾼 값만 바로 저장한다", async () => {
  const view = await mountImagePreferences();
  try {
    assert.deepEqual(findElements(view.container, (n) => n.tagName === "SELECT").map((n) => n.getAttribute("aria-label")), ["표현", "그림 모델", "그림 실패 시"]);
    assert.deepEqual(view.options("표현").map((n) => n.textContent), ["기본형", "기본형 + 그림"]);
    assert.equal(view.selected("표현"), "기본형");
    assert.ok(view.tip("표현").includes("기본형 + 그림은 그림 모델 호출 비용이 듭니다"));
    assert.equal(reactProps(view.select("그림 모델")).disabled, true, "기본형이면 그림 모델은 회색");
    assert.deepEqual(view.options("그림 모델").map((n) => n.textContent), ["Workspace 기본 모델", "GEMINI · models/img-1", "OPENAI · img-2"]);
    assert.equal(view.selected("그림 모델"), "Workspace 기본 모델");
    assert.equal(view.container.textContent.includes("그림 모델 없음"), false);

    await view.choose("표현", "기본형 + 그림");
    const base = { on_failure: "skip", inspect: true, max_images: 10 };
    assert.deepEqual(view.server.puts.at(-1), { ...base, expression: "editable" });
    assert.equal(view.selected("표현"), "기본형 + 그림");
    assert.equal(view.status(), "저장됨");
    assert.equal(reactProps(view.select("그림 모델")).disabled, false);

    await view.choose("그림 모델", "OPENAI · img-2");
    assert.deepEqual(view.server.puts.at(-1), { ...base, image_model: { connection_id: "conn-2", model_id: "img-2" } });
    assert.equal(view.selected("그림 모델"), "OPENAI · img-2");
    await view.choose("그림 모델", "Workspace 기본 모델");
    assert.deepEqual(view.server.puts.at(-1), { ...base, image_model: null });

    view.server.error = "STUDIO_IMAGE_MODEL_INVALID";
    await view.choose("그림 모델", "GEMINI · models/img-1");
    assert.equal(view.status(), "그림 모델 없음");
    assert.equal(view.selected("그림 모델"), "Workspace 기본 모델", "저장하지 못하면 이전 값 그대로");
  } finally { await view.close(); }
});

test("고를 그림 모델이 없으면 「기본형 + 그림」은 회색이고 「그림 모델 없음」과 ⓘ를 보인다", async () => {
  const view = await mountImagePreferences({ image_models: [] });
  try {
    const [basic, editable] = view.options("표현");
    assert.equal(Boolean(reactProps(basic).disabled), false);
    assert.equal(reactProps(editable).disabled, true);
    assert.ok(view.container.textContent.includes("그림 모델 없음"));
    assert.ok(view.tip("그림 모델").includes("LLM 설정에서 이미지 생성 모델을 연결해야 합니다"));
  } finally { await view.close(); }
});

test("저장한 그림 모델의 연결이 끊기면 「그림 모델 없음」으로 보이고, 다른 항목을 저장해도 그 모델을 다시 보내거나 지우지 않는다", async () => {
  const gone = { connection_id: "conn-9", model_id: "gone" };
  const view = await mountImagePreferences({ expression: "editable", image_model: gone });
  try {
    assert.equal(view.selected("그림 모델"), "그림 모델 없음");
    await view.choose("그림 실패 시", "실패로 멈춤");
    assert.deepEqual(view.server.puts.at(-1), { on_failure: "stop", inspect: true, max_images: 10 });
    assert.equal(view.selected("그림 모델"), "그림 모델 없음");
    await view.choose("그림 모델", "GEMINI · models/img-1");
    assert.equal(view.selected("그림 모델"), "GEMINI · models/img-1");
    assert.equal(view.container.textContent.includes("그림 모델 없음"), false);
  } finally { await view.close(); }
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

test("「그림」·「자료 작성」 설정 줄에 쓰는 클래스에는 간격 규칙이 있다", async () => {
  const css = await read("apps/web/app/globals.css");
  assert.match(css, /\.studio-image-preferences\s*\{[^}]*gap:/u);
  assert.match(css, /\.studio-image-preference-row label\s*\{[^}]*gap:/u);
  assert.match(css, /\.studio-image-preference-status\s*\{/u);
});
