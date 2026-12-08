// WO-N13 59절: 노트북을 열거나 질문을 보내면 대화 창이 가장 최근 질문으로 내려간다.
// 사용자가 위로 올려 읽는 중이면(맨 아래 근처가 아니면) 목록이 바뀌어도 끌어내리지 않는다. 내가 보낸 질문은 예외로 내려간다.
// 대화 창 안에서만 scrollTop을 바꾼다(scrollIntoView는 바깥 칸까지 움직이므로 쓰지 않는다).
import assert from "node:assert/strict";
import { mkdtemp, readdir, rm } from "node:fs/promises";
import path from "node:path";
import test from "node:test";
import { pathToFileURL } from "node:url";

import { MinimalEvent, buttonByText, findElements, installMinimalDom } from "./product-studio-dom.mjs";

const root = path.resolve(import.meta.dirname, "../..");

{
  const dom = installMinimalDom();
  await import("react");
  await import("react-dom/client");
  dom.restore();
}

let built = null;
async function shellModule() {
  if (built) return built.module;
  const output = await mkdtemp(path.join(root, ".conversation-scroll-"));
  try {
    const { build } = await import("vite");
    await build({ configFile: false, logLevel: "silent", root, build: { outDir: output, emptyOutDir: false,
      lib: { entry: path.join(root, "packages/ui/src/product-workspace-shell.jsx"), formats: ["es"], fileName: "conversation-scroll" },
      rollupOptions: { external: ["react", "react-dom", "react-dom/client"] } } });
    const file = (await readdir(output)).find((name) => name.startsWith("conversation-scroll") && /\.m?js$/u.test(name));
    built = { output, module: await import(`${pathToFileURL(path.join(output, file)).href}?v=${Date.now()}`) };
    return built.module;
  } catch (error) { await rm(output, { recursive: true, force: true }); throw error; }
}
test.after(async () => { if (built) await rm(built.output, { recursive: true, force: true }); });

// 가짜 배치: 대화 창은 화면 위 100px에 있고 보이는 높이 800px. 창 안 맨 위 200px은 안내·개요, 그 아래 차례마다 1000px.
const PANE_TOP = 100, HEAD = 200, TURN = 1000, VISIBLE = 800;
const hasClass = (node, name) => (node.getAttribute?.("class") ?? "").split(/\s+/u).includes(name);
const paneOf = (node) => { let current = node; while (current && !hasClass(current, "conversation-transcript")) current = current.parentNode; return current; };
const turnsIn = (pane) => findElements(pane, (node) => hasClass(node, "conversation-turn"));
function installLayout(Element) {
  const proto = Element.prototype;
  Object.defineProperty(proto, "scrollTop", { configurable: true, get() { return this.__scrollTop ?? 0; }, set(value) { this.__scrollTop = value; } });
  Object.defineProperty(proto, "clientHeight", { configurable: true, get() { return hasClass(this, "conversation-transcript") ? VISIBLE : 0; } });
  Object.defineProperty(proto, "scrollHeight", { configurable: true, get() { return hasClass(this, "conversation-transcript") ? HEAD + turnsIn(this).length * TURN : 0; } });
  proto.getBoundingClientRect = function getBoundingClientRect() {
    if (hasClass(this, "conversation-transcript")) return { top: PANE_TOP, height: VISIBLE };
    const pane = paneOf(this);
    if (pane && hasClass(this, "conversation-turn")) return { top: PANE_TOP + HEAD + turnsIn(pane).indexOf(this) * TURN - pane.scrollTop, height: TURN };
    return { top: 0, height: 0 };
  };
  return () => { for (const key of ["scrollTop", "clientHeight", "scrollHeight", "getBoundingClientRect"]) delete proto[key]; };
}
// 마지막 차례의 질문 시작(위 여백 8px)을 창 맨 위에 둔다. 창 끝보다 더 내려가지는 않는다.
const latestStart = (count) => Math.min(HEAD + (count - 1) * TURN - 8, HEAD + count * TURN - VISIBLE);

const reactProps = (node) => node[Object.keys(node).find((key) => key.startsWith("__reactProps$"))];
const storedTurn = (n) => ({ run_id: `run-${n}`, question: `질문 ${n}`, state: "completed",
  answer: { run_id: `run-${n}`, run_result_id: `result-${n}`, answer: `답변 ${n}`, insufficient: false, citations: [] } });
const answerOf = (n) => ({ run_id: `run-${n}`, run_result_id: `result-${n}`, answer: `답변 ${n}`, insufficient: false, citations: [] });
const adapterWith = (over = {}) => ({ listSources: async () => [], uploadPdf() {}, getProcessingStatus() {}, askQuestion: async () => answerOf(9),
  citationUrl: () => null, createReport() {}, listStudioOutputs: async () => [], listConnectors: async () => [], listKnowledgePackages: async () => [],
  notebookContext: { notebook_id: "notebook-1", sources: [] }, loadChatTurns: async () => [1, 2, 3].map(storedTurn), ...over });

async function mount(adapter) {
  const dom = installMinimalDom();
  const removeLayout = installLayout(globalThis.HTMLElement);
  const module = await shellModule();
  const { createElement, act } = await import("react");
  const { createRoot } = await import("react-dom/client");
  const container = dom.document.createElement("div");
  dom.document.body.appendChild(container);
  const reactRoot = createRoot(container);
  await act(async () => { reactRoot.render(createElement(module.ProductWorkspaceShell, { workspaceId: "workspace-1", adapter })); await Promise.resolve(); await Promise.resolve(); });
  await act(async () => { await new Promise((resolve) => setTimeout(resolve, 20)); });
  const pane = () => findElements(container, (node) => hasClass(node, "conversation-transcript"))[0];
  return { container, act, pane,
    scrollBy: async (top) => { pane().scrollTop = top; await act(async () => reactProps(pane()).onScroll?.({ currentTarget: pane(), target: pane() })); },
    ask: async (text) => {
      const textarea = findElements(container, (node) => node.tagName === "TEXTAREA")[0];
      textarea.value = text;
      await act(async () => reactProps(textarea).onChange({ currentTarget: textarea, target: textarea }));
      const form = findElements(container, (node) => node.tagName === "FORM" && node.getAttribute("class") === "conversation-composer")[0];
      await act(async () => { void reactProps(form).onSubmit({ preventDefault() {} }); await Promise.resolve(); });
    },
    settle: async () => act(async () => { await new Promise((resolve) => setTimeout(resolve, 20)); }),
    close: async () => { await act(async () => reactRoot.unmount()); removeLayout(); dom.restore(); } };
}

test("노트북을 열면 대화 창이 가장 최근 질문의 시작으로 내려간다", async () => {
  const view = await mount(adapterWith());
  try {
    assert.equal(turnsIn(view.pane()).length, 3);
    assert.equal(view.pane().scrollTop, latestStart(3), "맨 위(가장 오래된 차례)에 멈추지 않는다");
  } finally { await view.close(); }
});

test("위로 올려 읽는 중에도 내가 질문을 보내면 새 질문으로 내려간다", async () => {
  const view = await mount(adapterWith());
  try {
    await view.scrollBy(0);
    await view.ask("새 질문");
    await view.settle();
    assert.equal(turnsIn(view.pane()).length, 4);
    assert.equal(view.pane().scrollTop, latestStart(4));
  } finally { await view.close(); }
});

test("답을 기다리는 동안 위로 올려 읽으면 답이 와도 끌어내리지 않는다", async () => {
  let resolveAnswer;
  const view = await mount(adapterWith({ askQuestion: () => new Promise((resolve) => { resolveAnswer = resolve; }) }));
  try {
    await view.ask("오래 걸리는 질문");
    assert.equal(view.pane().scrollTop, latestStart(4), "보낸 질문으로 내려간다");
    await view.scrollBy(300);
    await view.act(async () => { resolveAnswer(answerOf(4)); await Promise.resolve(); });
    await view.settle();
    assert.match(view.container.textContent, /답변 4/u);
    assert.equal(view.pane().scrollTop, 300, "읽던 자리를 지킨다");
  } finally { await view.close(); }
});

test("빈 노트북은 대화 창을 움직이지 않는다", async () => {
  const view = await mount(adapterWith({ loadChatTurns: async () => [] }));
  try {
    assert.equal(view.pane().scrollTop, 0);
  } finally { await view.close(); }
});

test("답을 받은 뒤 맨 아래에서 읽는 중에 목록을 다시 읽어도 마지막 질문 시작으로 끌어올리지 않는다", async () => {
  // 같은 adapter로 다시 읽게 한다: Source 목록이 처음에 실패하면 「다시 시도」가 목록 전체를 다시 읽는다.
  let sourceCalls = 0;
  const adapter = adapterWith({ askQuestion: async () => answerOf(9),
    listSources: async () => { sourceCalls += 1; if (sourceCalls === 1) throw new Error("SOURCE_LIST_FAILED"); return []; } });
  const view = await mount(adapter);
  try {
    await view.ask("새 질문");
    await view.settle();
    const bottom = HEAD + 4 * TURN - VISIBLE;
    await view.scrollBy(bottom);
    // 서버 기록으로 다시 읽으면 내가 보낸 차례의 id가 화면 임시 id에서 run id로 바뀐다.
    adapter.loadChatTurns = async () => [1, 2, 3, 9].map(storedTurn);
    const retry = buttonByText(view.container, "다시 시도");
    assert.ok(retry, "Source 목록 다시 시도 버튼");
    await view.act(async () => { retry.dispatchEvent(new MinimalEvent("click")); });
    await view.settle();
    assert.equal(sourceCalls, 2, "목록을 다시 읽었다");
    assert.equal(turnsIn(view.pane()).length, 4);
    assert.equal(view.pane().scrollTop, bottom, "읽던 맨 아래 자리를 지킨다");
  } finally { await view.close(); }
});