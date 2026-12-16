// 설정 「MCP 연결」과 노트북 「MCP 선택」(WO-N14): 등록은 설정 한 곳에서 끝나고, 노트북에서는 쓸 것만 고른다.
import assert from "node:assert/strict";
import { mkdtemp, readFile, readdir, rm } from "node:fs/promises";
import path from "node:path";
import test from "node:test";
import { pathToFileURL } from "node:url";

import { approvedKnowledgeCitationDetail, citationKeys, citationOriginLabel, usesApprovedKnowledge, usesMcp } from "../../packages/ui/src/answer-presentation.js";
import { createBffProxy } from "../../apps/web/lib/bff-api-proxy.js";
import { checkMcpConnection, connectMcp, disconnectMcp, listMcpConnections, replaceMcpKey, setMcpTools } from "../../apps/web/lib/mcp-connections-api.js";
import { MinimalEvent, buttonByText, findElements, installMinimalDom } from "./product-studio-dom.mjs";

const root = path.resolve(import.meta.dirname, "../..");
const ID = `mcp-${"a".repeat(32)}`;
const connection = (patch = {}) => ({ connection_id: ID, name: "사내 위키", endpoint_url: "https://wiki.example/mcp", auth_kind: "bearer", preset: null, shared: false, mine: true,
  status: "connected", error_code: null, has_credential: true, last_checked_at: null,
  tools: [{ name: "search_docs", description: "문서 찾기", read: true, enabled: true }, { name: "delete_doc", description: "문서 지우기", read: false, enabled: false }], ...patch });

{
  const dom = installMinimalDom();
  await import("react");
  await import("react-dom/client");
  dom.restore();
}
let output;
let modules;
test.before(async () => {
  output = await mkdtemp(path.join(root, ".mcp-connections-ui-"));
  const { build } = await import("vite");
  await build({ configFile: false, logLevel: "silent", root, build: { outDir: output, emptyOutDir: false,
    lib: { entry: { pane: path.join(root, "packages/ui/src/mcp-connections-pane.jsx"), picker: path.join(root, "packages/ui/src/mcp-picker.jsx") }, formats: ["es"], fileName: (_format, name) => `${name}.mjs` },
    rollupOptions: { external: ["react", "react-dom", "react-dom/client"] } } });
  const files = await readdir(output);
  const load = (name) => import(pathToFileURL(path.join(output, files.find((file) => file === `${name}.mjs`))).href);
  modules = { ...(await load("pane")), ...(await load("picker")) };
});
test.after(async () => { if (output) await rm(output, { recursive: true, force: true }); });

async function mount(Component, props) {
  const dom = installMinimalDom();
  const { createElement, act } = await import("react");
  const { createRoot } = await import("react-dom/client");
  const container = dom.document.createElement("div");
  dom.document.body.appendChild(container);
  const reactRoot = createRoot(container);
  const flush = () => act(async () => { await new Promise((resolve) => setTimeout(resolve, 10)); });
  await act(async () => { reactRoot.render(createElement(Component, props)); await Promise.resolve(); });
  await flush();
  const reactProps = (node) => node[Object.keys(node).find((key) => key.startsWith("__reactProps$"))];
  const byLabel = (label) => findElements(container, (node) => node.getAttribute?.("aria-label") === label && node.getAttribute?.("role") !== "dialog"
    && ["INPUT", "SELECT"].includes(node.tagName))[0] ?? findElements(container, (node) => node.tagName === "BUTTON" && node.getAttribute?.("aria-label") === label)[0];
  return { container, flush, byLabel, text: () => container.textContent,
    click: async (node) => { assert.ok(node, "누를 것이 없다"); await act(async () => { node.dispatchEvent(new MinimalEvent("click")); }); await flush(); },
    fill: async (label, value) => { const node = byLabel(label); assert.ok(node, label); node.value = value; await act(async () => reactProps(node).onChange({ target: node, currentTarget: node })); },
    toggle: async (label) => { const node = byLabel(label); assert.ok(node, label); node.checked = !node.checked; await act(async () => reactProps(node).onChange({ target: node, currentTarget: node })); await flush(); },
    close: async () => { await act(async () => reactRoot.unmount()); dom.restore(); } };
}

test("주소와 인증키만 넣으면 연결되고, 실패하면 이유를 보이고 입력은 남는다", async () => {
  const sent = [];
  let connections = [];
  const view = await mount(modules.McpConnectionsPane, { api: { list: async () => ({ connections, can_share: false }),
    connect: async (input) => { sent.push(input); if (sent.length === 1) throw Object.assign(new Error("x"), { code: "MCP_KEY_REJECTED" }); connections = [connection()]; return connections[0]; } } });
  try {
    assert.ok(view.text().includes("연결한 MCP 없음"));
    await view.click(buttonByText(view.container, "새 MCP 연결"));
    assert.equal(buttonByText(view.container, "연결").disabled, true);
    assert.equal(view.byLabel("모두 함께 쓰기"), undefined, "관리자가 아니면 보이지 않는다");
    await view.fill("이름", "사내 위키");
    await view.fill("주소", "https://wiki.example/mcp");
    await view.fill("인증", "bearer");
    assert.equal(buttonByText(view.container, "연결").disabled, true, "인증키가 있어야 한다");
    await view.fill("인증키", "synthetic-key");
    await view.click(buttonByText(view.container, "연결"));
    assert.ok(view.text().includes("서버가 인증키를 받지 않았습니다."));
    await view.click(buttonByText(view.container, "연결"));
    assert.deepEqual(sent[1], { name: "사내 위키", endpoint_url: "https://wiki.example/mcp", auth_kind: "bearer", credential: "synthetic-key", shared: false });
    assert.ok(view.text().includes("사내 위키: 연결됨"));
    assert.ok(!view.text().includes("synthetic-key"));
    assert.ok(view.text().includes("1/2"));
  } finally { await view.close(); }
});

test("국가법령정보센터는 인증키만 묻고, 관리자는 모두 함께 쓰게 열 수 있다", async () => {
  const sent = [];
  const view = await mount(modules.McpConnectionsPane, { api: { list: async () => ({ connections: [], can_share: true }), connect: async (input) => { sent.push(input); return connection({ name: "국가법령정보센터", preset: "open_law" }); } } });
  try {
    await view.click(buttonByText(view.container, "새 MCP 연결"));
    await view.fill("종류", "open_law");
    assert.equal(view.byLabel("주소"), undefined);
    await view.fill("인증키", "synthetic-law-key");
    await view.toggle("모두 함께 쓰기");
    await view.click(buttonByText(view.container, "연결"));
    assert.deepEqual(sent, [{ preset: "open_law", credential: "synthetic-law-key", shared: true }]);
  } finally { await view.close(); }
});

test("조회 도구를 알 수 없어 모두 꺼진 채 연결되면 바로 도구를 고르게 한다. 인증이 없는 연결에는 인증키 버튼이 없다", async () => {
  const made = connection({ name: "날씨", auth_kind: "none", tools: [{ name: "weather", description: "", read: false, enabled: false }] });
  const saved = [];
  let connections = [];
  const view = await mount(modules.McpConnectionsPane, { api: { list: async () => ({ connections, can_share: false }), connect: async () => { connections = [made]; return made; },
    setTools: async (id, names) => { saved.push([id, names]); return made; } } });
  try {
    await view.click(buttonByText(view.container, "새 MCP 연결"));
    await view.fill("이름", "날씨");
    await view.fill("주소", "https://weather.example/mcp");
    await view.click(buttonByText(view.container, "연결"));
    await view.toggle("weather");
    await view.click(buttonByText(view.container, "저장"));
    assert.deepEqual(saved, [[ID, ["weather"]]]);
    assert.equal(view.byLabel("날씨 인증키 바꾸기"), undefined);
  } finally { await view.close(); }
});

test("도구를 고르고, 인증키를 바꾸고, 확인하고, 끊는다. 관리자가 연 연결은 고칠 수 없다", async () => {
  const calls = [];
  const others = connection({ connection_id: `mcp-${"b".repeat(32)}`, name: "공용 검색", mine: false, shared: true });
  const view = await mount(modules.McpConnectionsPane, { api: { list: async () => ({ connections: [connection(), others], can_share: false }),
    setTools: async (id, names) => { calls.push(["tools", id, names]); return connection(); }, replaceKey: async (id, key) => { calls.push(["key", id, key]); return connection(); },
    check: async (id) => { calls.push(["check", id]); return connection({ status: "failed", error_code: "MCP_UNREACHABLE" }); }, disconnect: async (id) => { calls.push(["off", id]); return null; } } });
  try {
    assert.equal(view.byLabel("공용 검색 끊기"), undefined);
    assert.ok(view.text().includes("관리자 연결"));
    await view.click(view.byLabel("사내 위키 도구"));
    assert.ok(view.text().includes("변경 가능"));
    await view.toggle("delete_doc");
    await view.click(buttonByText(view.container, "저장"));
    await view.click(view.byLabel("사내 위키 인증키 바꾸기"));
    await view.fill("새 인증키", "synthetic-new");
    await view.click(buttonByText(view.container, "저장"));
    await view.click(view.byLabel("사내 위키 확인"));
    assert.ok(view.text().includes("서버에 연결하지 못했습니다."));
    await view.click(view.byLabel("사내 위키 끊기"));
    await view.click(buttonByText(view.container, "연결 끊기"));
    assert.deepEqual(calls, [["tools", ID, ["search_docs", "delete_doc"]], ["key", ID, "synthetic-new"], ["check", ID], ["off", ID]]);
  } finally { await view.close(); }
});

const tool = (patch = {}) => ({ id: `mcp:${ID}`, kind: "mcp", label: "사내 위키", available: true, enabled: false, ...patch });
const knowledge = { id: "approved_knowledge", kind: "approved_knowledge", label: "Daon 승인 지식", available: true, enabled: true };

test("「MCP 선택」은 연결된 MCP만 보이고 체크하면 바로 저장한다", async () => {
  const saved = [];
  let changed = 0;
  let opened = 0;
  let tools = [knowledge, tool(), tool({ id: `mcp:mcp-${"c".repeat(32)}`, label: "끊긴 검색", available: false, reason: "CONNECTOR_NOT_READY" }),
    tool({ id: `mcp:mcp-${"d".repeat(32)}`, label: "날씨", available: false, reason: "CONNECTOR_DISABLED" })];
  const studio = { getQuestionTools: async () => ({ tools }), saveQuestionTools: async (value) => { saved.push(value); tools = [knowledge, tool({ enabled: true }), tools[2]]; return { tools }; } };
  const view = await mount(modules.McpPicker, { studio, onChanged: () => { changed += 1; }, onOpenSettings: () => { opened += 1; }, renderLaw: () => "법령 양식" });
  try {
    assert.ok(!view.text().includes("Daon 승인 지식"));
    assert.ok(!view.text().includes("법령 양식"), "법령 MCP가 없으면 법령 양식도 없다");
    assert.equal(view.byLabel("끊긴 검색").disabled, true);
    assert.ok(view.text().includes("켠 도구 없음"));
    await view.toggle("사내 위키");
    assert.deepEqual(saved, [{ [`mcp:${ID}`]: true }]);
    assert.equal(changed, 1);
    await view.click(buttonByText(view.container, "새 MCP 연결"));
    assert.equal(opened, 1);
  } finally { await view.close(); }
});

test("법령 MCP가 연결돼 있으면 법령 가져오기가 보이고, 저장에 실패하면 이전 선택으로 돌아간다", async () => {
  const law = tool({ label: "국가법령정보센터", preset: "open_law" });
  const view = await mount(modules.McpPicker, { studio: { getQuestionTools: async () => ({ tools: [law] }), saveQuestionTools: async () => { throw new Error("x"); } }, renderLaw: () => "법령 양식" });
  try {
    assert.ok(view.text().includes("법령 양식"));
    await view.toggle("국가법령정보센터");
    assert.ok(view.text().includes("저장하지 못했습니다"));
  } finally { await view.close(); }
});

test("BFF는 MCP 연결 경로만 넘기고 쓰기는 출처를 확인한다. 응답에서 인증키를 다시 받지 않는다", async () => {
  const seen = [];
  const proxy = createBffProxy({ baseUrl: new URL("https://api.example.com"), publicOrigin: new URL("https://app.example.com"),
    fetchImpl: async (url, init) => { seen.push([init.method, new URL(String(url)).pathname]); return init.method === "DELETE" ? new Response(null, { status: 204 })
      : Response.json({ data: init.method === "GET" ? { connections: [connection()], can_share: true } : connection(), meta: { trace_id: "trace-mcp" } }); } });
  const fetchImpl = (url, init) => {
    const address = new URL(url, "https://app.example.com");
    const write = init.method !== "GET" ? { origin: "https://app.example.com", referer: "https://app.example.com/settings/mcp-connections" } : {};
    return proxy(new Request(address, { method: init.method, body: init.body, headers: { ...init.headers, ...write, cookie: "__Host-daon_session=opaque-session" } }),
      address.pathname.replace("/bff/api/", "").split("/"));
  };
  assert.equal((await listMcpConnections({ fetchImpl })).connections[0].name, "사내 위키");
  await connectMcp({ preset: "open_law", credential: "synthetic" }, { fetchImpl });
  await checkMcpConnection(ID, { fetchImpl });
  await replaceMcpKey(ID, "synthetic", { fetchImpl });
  await setMcpTools(ID, ["search_docs"], { fetchImpl });
  await disconnectMcp(ID, { fetchImpl });
  const base = "/api/v1/mcp-connections";
  assert.deepEqual(seen, [["GET", base], ["POST", base], ["POST", `${base}/${ID}/check`], ["PUT", `${base}/${ID}/credential`], ["PUT", `${base}/${ID}/tools`], ["DELETE", `${base}/${ID}`]]);
  const foreign = await proxy(new Request("https://app.example.com/bff/api/mcp-connections", { method: "POST", body: "{}", headers: { "content-type": "application/json", origin: "https://evil.example", cookie: "__Host-daon_session=opaque-session" } }), ["mcp-connections"]);
  assert.equal(foreign.status, 403);
  await assert.rejects(checkMcpConnection("../admin", { fetchImpl }), /MCP_CONNECTION_NOT_FOUND/u);
  assert.equal(seen.length, 6);
});

test("답변의 MCP 근거는 MCP 이름과 도구로 보이고 쪽을 꾸미지 않는다", () => {
  const citation = { origin: "mcp_external", page: 1, document_name: "사내 위키 · search_docs" };
  assert.equal(citationOriginLabel(citation), "MCP");
  assert.equal(approvedKnowledgeCitationDetail(citation), "사내 위키 · search_docs");
  assert.ok(citationKeys(citation).includes("document_name"));
  assert.equal(usesMcp({ citations: [citation] }), true);
  assert.equal(usesApprovedKnowledge({ citations: [citation] }), false);
});

test("설정 메뉴에 「MCP 연결」이 있고 노트북에는 인증키 입력이 없다", async () => {
  const shell = await readFile(path.join(root, "packages/ui/src/product-workspace-shell.jsx"), "utf8");
  assert.match(shell, /data-href="\/settings\/mcp-connections"/u);
  assert.match(shell, /\['mcp', 'MCP 선택'\]/u);
  assert.doesNotMatch(shell, /전송 확인|MCP 연결 등록/u);
});
