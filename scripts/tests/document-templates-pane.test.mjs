import assert from "node:assert/strict";
import { mkdtemp, readdir, rm } from "node:fs/promises";
import path from "node:path";
import test from "node:test";
import { pathToFileURL } from "node:url";

import {
  DocumentTemplateError, downloadDocumentTemplate, listWorkspaceDocumentTemplates, renameDocumentTemplate, uploadOrgDocumentTemplate,
} from "../../apps/web/lib/document-templates-api.js";
import { createBffProxy } from "../../apps/web/lib/bff-api-proxy.js";
import { MinimalEvent, buttonByText, findElements, installMinimalDom } from "./product-studio-dom.mjs";

const root = path.resolve(import.meta.dirname, "../..");
const ID = (n) => `dt-${String(n).repeat(32).slice(0, 32)}`;
const tpl = (patch = {}) => ({ template_id: ID(1), scope: "org", format: "pptx", name: "회사 서식", origin: "upload", is_org_default: true, byte_size: 10, created_at: "2026-12-01T00:00:00Z", ...patch });

async function mount(api, props = {}) {
  const output = await mkdtemp(path.join(root, ".document-templates-ui-"));
  const dom = installMinimalDom();
  const { createElement, act } = await import("react");
  const { createRoot } = await import("react-dom/client");
  const { build } = await import("vite");
  await build({ configFile: false, logLevel: "silent", root, build: { outDir: output, emptyOutDir: false,
    lib: { entry: path.join(root, "packages/ui/src/document-templates-pane.jsx"), formats: ["es"], fileName: "dt-pane" },
    rollupOptions: { external: ["react", "react-dom", "react-dom/client"] } } });
  const entry = (await readdir(output)).find((name) => name.startsWith("dt-pane") && /\.m?js$/u.test(name));
  const { DocumentTemplatesPane } = await import(`${pathToFileURL(path.join(output, entry)).href}?v=${Date.now()}`);
  const container = dom.document.createElement("div");
  dom.document.body.appendChild(container);
  const reactRoot = createRoot(container);
  await act(async () => { reactRoot.render(createElement(DocumentTemplatesPane, { api, ...props })); await Promise.resolve(); });
  const flush = () => act(async () => { await new Promise((resolve) => setTimeout(resolve, 15)); });
  const reactProps = (node) => node[Object.keys(node).find((key) => key.startsWith("__reactProps$"))];
  return { container, flush, act, reactProps,
    click: async (node) => { await act(async () => { node.dispatchEvent(new MinimalEvent("click")); }); await flush(); },
    close: async () => { await act(async () => reactRoot.unmount()); dom.restore(); await rm(output, { recursive: true, force: true }); } };
}

const section = (view, name) => findElements(view.container, (node) => node.getAttribute?.("data-section") === name)[0];
const byLabel = (node, label) => findElements(node, (n) => n.getAttribute?.("aria-label") === label)[0];
const buttons = (node) => findElements(node, (n) => n.tagName === "BUTTON").map((n) => n.textContent.trim());

function workspaceApi(calls, { admin = true } = {}) {
  const org = [tpl(), tpl({ template_id: ID(2), name: "보조 서식", is_org_default: false })];
  const workspace = [tpl({ template_id: ID(3), scope: "workspace", origin: "generated", name: "보고서 기반 템플릿", is_org_default: false })];
  return {
    listOrg: async () => { if (!admin) throw new DocumentTemplateError("FORBIDDEN", 403); return org; },
    listWorkspace: async () => [...org, ...workspace],
    upload: async (file) => { calls.push(["upload", file.name, file.bytes.byteLength]); return tpl({ template_id: ID(4), name: file.name.replace(/\.[a-z]+$/u, "") }); },
    setDefault: async (id) => { calls.push(["default", id]); return tpl({ template_id: id }); },
    deleteOrg: async (id) => { calls.push(["deleteOrg", id]); },
    download: async (id) => { calls.push(["download", id]); return { bytes: new Uint8Array([1]), filename: "보고서 기반 템플릿.pptx", contentType: "application/octet-stream" }; },
    rename: async (id, name) => { calls.push(["rename", id, name]); return tpl({ template_id: id, name }); },
    deleteWorkspace: async (id) => { calls.push(["deleteWorkspace", id]); },
    promote: async (id) => { calls.push(["promote", id]); return tpl({ template_id: ID(5) }); },
  };
}

test("문서 템플릿 화면: 조직·작업공간 절과 기본 표시, 관리자는 조직 쓰기 버튼을 쓴다", async () => {
  const calls = [];
  const saved = [];
  const view = await mount(workspaceApi(calls), { save: (file) => saved.push(file.filename) });
  try {
    await view.flush();
    assert.ok(view.container.textContent.includes("문서 템플릿"));
    const org = section(view, "org");
    const workspace = section(view, "workspace");
    assert.ok(org.textContent.includes("조직 템플릿"));
    assert.ok(workspace.textContent.includes("작업공간 템플릿"));
    assert.ok(org.textContent.includes("회사 서식") && org.textContent.includes("기본"));
    assert.ok(byLabel(org, "올리기"), "올리기");
    assert.deepEqual(buttons(org), ["내려받기", "지우기", "내려받기", "기본으로", "지우기"]);
    assert.deepEqual(buttons(workspace), ["내려받기", "이름 바꾸기", "지우기", "조직 기본으로 올리기"]);
    await view.click(byLabel(org, "보조 서식 기본으로"));
    assert.deepEqual(calls.at(-1), ["default", ID(2)]);
    await view.click(byLabel(workspace, "보고서 기반 템플릿 조직 기본으로 올리기"));
    assert.deepEqual(calls.at(-1), ["promote", ID(3)]);
    await view.click(byLabel(workspace, "보고서 기반 템플릿 내려받기"));
    assert.deepEqual(saved, ["보고서 기반 템플릿.pptx"]);
    // 이름 바꾸기
    await view.click(byLabel(workspace, "보고서 기반 템플릿 이름 바꾸기"));
    const input = byLabel(section(view, "workspace"), "새 이름");
    input.value = "제안 템플릿";
    await view.act(async () => view.reactProps(input).onChange({ target: input }));
    await view.click(buttonByText(section(view, "workspace"), "저장"));
    assert.deepEqual(calls.at(-1), ["rename", ID(3), "제안 템플릿"]);
    // 지우기는 한 번 더 확인한다
    await view.click(byLabel(section(view, "workspace"), "보고서 기반 템플릿 지우기"));
    assert.ok(section(view, "workspace").textContent.includes("지울까요"));
    await view.click(byLabel(section(view, "workspace"), "보고서 기반 템플릿 지우기"));
    assert.deepEqual(calls.at(-1), ["deleteWorkspace", ID(3)]);
    // 올리기
    const file = byLabel(section(view, "org"), "올리기");
    await view.act(async () => view.reactProps(file).onChange({ target: { files: [{ name: "새 서식.potx", arrayBuffer: async () => new ArrayBuffer(3) }] } }));
    await view.flush();
    assert.deepEqual(calls.find((c) => c[0] === "upload"), ["upload", "새 서식.potx", 3]);
  } finally { await view.close(); }
});

test("문서 템플릿 화면: 관리자가 아니면 조직 쓰기 버튼이 없다", async () => {
  const calls = [];
  const view = await mount(workspaceApi(calls, { admin: false }));
  try {
    await view.flush();
    const org = section(view, "org");
    assert.ok(org.textContent.includes("회사 서식") && org.textContent.includes("기본"));
    assert.equal(byLabel(org, "올리기"), undefined);
    assert.deepEqual(buttons(org), ["내려받기", "내려받기"]);
    assert.ok(org.textContent.includes("시스템 관리자만"));
    const workspace = section(view, "workspace");
    assert.deepEqual(buttons(workspace), ["내려받기", "이름 바꾸기", "지우기"]);
    assert.equal(view.container.textContent.includes("조직 기본으로 올리기"), false);
  } finally { await view.close(); }
});

test("문서 템플릿 BFF 클라이언트: 파일 바이트·파일 이름 헤더로 올리고 내려받기 이름을 푼다", async () => {
  const calls = [];
  const fetchImpl = async (url, init) => {
    calls.push([url, init]);
    if (url.endsWith("/content")) {
      return new Response(new Uint8Array([7, 8]), { status: 200, headers: { "content-type": "application/vnd.openxmlformats-officedocument.presentationml.presentation",
        "content-disposition": "attachment; filename=\"___ __ ___.pptx\"; filename*=UTF-8''%EB%B3%B4%EA%B3%A0%EC%84%9C.pptx" } });
    }
    if (init.method === "PATCH") return Response.json({ data: tpl({ scope: "workspace", origin: "generated", name: "새 이름" }), meta: {} });
    if (url.includes("/workspaces/")) return Response.json({ data: { templates: [tpl()] }, meta: {} });
    return Response.json({ data: tpl(), meta: {} }, { status: 201 });
  };
  await uploadOrgDocumentTemplate({ name: "회사 서식.dotx", bytes: new Uint8Array([1, 2, 3]) }, { fetchImpl });
  assert.equal(calls[0][0], "/bff/api/admin/document-templates");
  assert.equal(calls[0][1].headers["Content-Type"], "application/vnd.openxmlformats-officedocument.wordprocessingml.template");
  assert.equal(calls[0][1].headers["X-Template-Filename"], `UTF-8''${encodeURIComponent("회사 서식.dotx")}`);
  assert.equal(calls[0][1].body.byteLength, 3);
  await assert.rejects(uploadOrgDocumentTemplate({ name: "서식.pdf", bytes: new Uint8Array([1]) }, { fetchImpl }), (e) => e.code === "UNSUPPORTED_FORMAT");
  assert.equal((await listWorkspaceDocumentTemplates("ws-1", { fetchImpl }))[0].name, "회사 서식");
  const file = await downloadDocumentTemplate("ws-1", ID(1), { fetchImpl });
  assert.equal(file.filename, "보고서.pptx");
  assert.deepEqual([...file.bytes], [7, 8]);
  await renameDocumentTemplate("ws-1", ID(1), " 새 이름 ", { fetchImpl });
  assert.deepEqual(JSON.parse(calls.at(-1)[1].body), { name: "새 이름" });
  await assert.rejects(renameDocumentTemplate("ws-1", ID(1), "가".repeat(81), { fetchImpl }), (e) => e.code === "DOCUMENT_TEMPLATE_INVALID");
});

test("BFF는 문서 템플릿 경로만 정해진 메서드로 넘기고 파일 바이트·파일 이름 헤더를 전달한다", async () => {
  const seen = [];
  const proxy = createBffProxy({ baseUrl: new URL("https://api.example.com"), publicOrigin: new URL("https://app.example.com"), fetchImpl: async (url, init) => {
    seen.push([String(url), init.method, init.headers.get("x-template-filename"), init.body?.byteLength ?? 0]);
    return Response.json({ data: tpl(), meta: {} }, { status: 201 });
  } });
  const cookie = "__Host-daon_session=opaque-session";
  const headers = { Cookie: cookie, Origin: "https://app.example.com", Referer: "https://app.example.com/settings/document-templates",
    "Content-Type": "application/vnd.openxmlformats-officedocument.presentationml.presentation", "X-Template-Filename": "UTF-8''a.pptx" };
  const upload = await proxy(new Request("https://app.example.com/bff/api/admin/document-templates", { method: "POST", headers, body: new Uint8Array(100_000) }), ["admin", "document-templates"]);
  assert.equal(upload.status, 201);
  assert.deepEqual(seen.at(-1), ["https://api.example.com/api/v1/admin/document-templates", "POST", "UTF-8''a.pptx", 100_000]);
  const rejected = await proxy(new Request(`https://app.example.com/bff/api/workspaces/ws-1/document-templates/${ID(1)}`, { method: "PUT", headers, body: "{}" }),
    ["workspaces", "ws-1", "document-templates", ID(1)]);
  assert.equal(rejected.status, 405);
  const download = await proxy(new Request(`https://app.example.com/bff/api/workspaces/ws-1/document-templates/${ID(1)}/content`, { headers: { Cookie: cookie } }),
    ["workspaces", "ws-1", "document-templates", ID(1), "content"]);
  assert.equal(download.status, 201);
  assert.equal(seen.at(-1)[0], `https://api.example.com/api/v1/workspaces/ws-1/document-templates/${ID(1)}/content`);
  const rename = await proxy(new Request(`https://app.example.com/bff/api/workspaces/ws-1/document-templates/${ID(1)}`, { method: "PATCH", headers: { ...headers, "Content-Type": "application/json" }, body: "{\"name\":\"a\"}" }),
    ["workspaces", "ws-1", "document-templates", ID(1)]);
  assert.equal(rename.status, 201);
  assert.equal(seen.at(-1)[1], "PATCH");
});

test("문서 템플릿 표에는 열 머리글이 있고, 편집할 수 없으면(canEdit=false) 이름 바꾸기·지우기가 없다", async () => {
  const view = await mount(workspaceApi([], { admin: false }), { canEdit: false });
  try {
    await view.flush();
    const headers = findElements(section(view, "workspace"), (n) => n.tagName === "TH").map((n) => n.textContent.trim());
    assert.deepEqual(headers, ["이름", "형식", "출처", "작업"]);
    assert.deepEqual(findElements(section(view, "org"), (n) => n.tagName === "TH").map((n) => n.textContent.trim()), ["이름", "형식", "출처", "작업"]);
    assert.deepEqual(buttons(section(view, "workspace")), ["내려받기"]);
  } finally { await view.close(); }
});

test("계약의 문서 템플릿 오류 코드에 권한 서비스 코드가 있다", async () => {
  const { readFile } = await import("node:fs/promises");
  const contract = JSON.parse(await readFile(path.join(root, "packages/contracts/openapi/v1/studio-v2.openapi.json"), "utf8"));
  const codes = contract.components.schemas.DocumentTemplateError.properties.error.properties.code.enum;
  for (const code of ["RESOURCE_UNAVAILABLE", "CURRENT_ACCESS_DENIED", "TEMPLATE_UNKNOWN", "TEMPLATE_UNAVAILABLE"]) assert.ok(codes.includes(code), code);
});
