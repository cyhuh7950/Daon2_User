// 펼침 대화상자의 키보드·낭독기 동작(S6-01): 열리면 포커스가 들어가고, Esc로 닫히고, 열었던 단추로 돌아간다.
import assert from "node:assert/strict";
import { mkdtemp, readFile, readdir, rm } from "node:fs/promises";
import path from "node:path";
import test from "node:test";
import { pathToFileURL } from "node:url";

import { MinimalEvent, findElements, installMinimalDom } from "./product-studio-dom.mjs";

const root = path.resolve(import.meta.dirname, "../..");
{
  const dom = installMinimalDom();
  await import("react");
  await import("react-dom/client");
  dom.restore();
}
let output;
let DialogSection;
test.before(async () => {
  output = await mkdtemp(path.join(root, ".dialog-focus-ui-"));
  const { build } = await import("vite");
  await build({ configFile: false, logLevel: "silent", root, build: { outDir: output, emptyOutDir: false,
    lib: { entry: path.join(root, "packages/ui/src/dialog-section.jsx"), formats: ["es"], fileName: () => "dialog.mjs" },
    rollupOptions: { external: ["react", "react-dom", "react-dom/client"] } } });
  ({ DialogSection } = await import(pathToFileURL(path.join(output, "dialog.mjs")).href));
});
test.after(async () => { if (output) await rm(output, { recursive: true, force: true }); });

async function open(props) {
  const dom = installMinimalDom();
  const { createElement, act } = await import("react");
  const { createRoot } = await import("react-dom/client");
  const opener = dom.document.createElement("button");
  const container = dom.document.createElement("div");
  dom.document.body.appendChild(opener);
  dom.document.body.appendChild(container);
  const elsewhere = dom.document.createElement("textarea");
  dom.document.body.appendChild(elsewhere);
  opener.isConnected = true;
  elsewhere.isConnected = true;
  opener.focus();
  const reactRoot = createRoot(container);
  const render = (next = {}) => act(async () => { reactRoot.render(createElement(DialogSection, { label: "새 연결", className: "connector-dialog", ...props, ...next }, createElement("button", { type: "button" }, "취소"))); });
  await render();
  const box = findElements(container, (node) => node.getAttribute?.("role") === "dialog")[0];
  const press = async (key, more = {}) => {
    const event = new MinimalEvent("keydown");
    Object.assign(event, { key }, more);
    await act(async () => { box.dispatchEvent(event); });
  };
  // 시험용 DOM의 focus()는 사건을 내지 않으므로 문서에 직접 알린다.
  const noteOnDocument = (kind, target) => act(async () => {
    const event = new MinimalEvent(kind);
    event.target = target;
    dom.document.dispatchEvent(event);
  });
  return { box, opener, elsewhere, render, press, noteOnDocument, document: dom.document, active: () => dom.document.activeElement,
    unmount: async () => { await act(async () => reactRoot.unmount()); }, restore: () => dom.restore() };
}

test("열리면 상자로 포커스가 가고, 닫히면 열었던 단추로 돌아간다", async () => {
  const view = await open({ onClose: () => {} });
  try {
    assert.equal(view.box.getAttribute("aria-label"), "새 연결");
    assert.equal(view.box.getAttribute("aria-modal"), "true");
    assert.equal(view.active(), view.box);
    await view.unmount();
    assert.equal(view.active(), view.opener);
  } finally { view.restore(); }
});

test("Esc로 닫고, 저장하는 중에는 닫지 않는다", async () => {
  for (const [busy, expected] of [[false, 1], [true, 0]]) {
    let closed = 0;
    const view = await open({ busy, onClose: () => { closed += 1; } });
    try {
      await view.press("Escape");
      assert.equal(closed, expected);
      await view.unmount();
    } finally { view.restore(); }
  }
});

test("다른 칸에 입력하는 중에 창이 저절로 닫히면 포커스를 빼앗지 않는다", async () => {
  const view = await open({ onClose: () => {} });
  try {
    view.elsewhere.focus();
    await view.render();
    assert.equal(view.active(), view.elsewhere);
    await view.unmount();
    assert.equal(view.active(), view.elsewhere);
  } finally { view.restore(); }
});

test("누른 단추가 사라져 포커스가 떨어지면 창으로 되돌려 Esc가 듣게 한다", async () => {
  const view = await open({ onClose: () => {} });
  try {
    view.document.activeElement = view.document.body;
    await view.render({ busy: true });
    assert.equal(view.active(), view.box);
  } finally { view.restore(); }
});

test("다른 곳에서 잃은 포커스는 가져오지 않는다", async () => {
  const view = await open({ onClose: () => {} });
  try {
    for (const kind of ["focusin", "pointerdown"]) {
      view.elsewhere.focus();
      await view.noteOnDocument(kind, view.elsewhere);
      view.document.activeElement = view.document.body;
      await view.render({ busy: true });
      assert.equal(view.active(), view.document.body, kind);
      await view.noteOnDocument(kind, view.box);
      await view.render({ busy: false });
      assert.equal(view.active(), view.box, kind);
    }
  } finally { view.restore(); }
});

test("상자에서 뒤로 가면 마지막 칸으로 간다", async () => {
  const view = await open({ onClose: () => {} });
  try {
    const buttons = findElements(view.box, (node) => node.tagName === "BUTTON");
    Object.assign(view.box, { querySelector: () => buttons[0], querySelectorAll: () => buttons }); // 시험용 DOM에는 선택자 찾기가 없다
    await view.press("Tab", { shiftKey: true });
    assert.equal(view.active()?.textContent, "취소");
  } finally { view.restore(); }
});

test("한글 조합을 그만두는 Esc로는 창이 닫히지 않는다", async () => {
  let closed = 0;
  const view = await open({ onClose: () => { closed += 1; } });
  try {
    await view.press("Escape", { isComposing: true });
    assert.equal(closed, 0);
    await view.press("Escape");
    assert.equal(closed, 1);
  } finally { view.restore(); }
});

test("aria-modal 대화상자는 모두 포커스를 다루는 틀을 쓴다", async () => {
  const source = path.join(root, "packages/ui/src");
  for (const name of (await readdir(source)).filter((file) => file.endsWith(".jsx"))) {
    const text = await readFile(path.join(source, name), "utf8");
    for (const match of text.matchAll(/<(?:section|aside|form|div)\b[^\n]*aria-modal="true"[^\n]*/gu)) {
      assert.match(match[0], /\bref=\{/u, `${name}: ${match[0].slice(0, 120)}`);
    }
  }
});

test("보기 방식 단추는 그림 글자가 아니라 이름으로 읽힌다", async () => {
  const text = await readFile(path.join(root, "packages/ui/src/notebook-home.jsx"), "utf8");
  for (const [icon, label] of [["▦", "바둑판 보기"], ["☷", "목록 보기"]]) {
    const button = text.split("<button").find((part) => part.includes(`>${icon}</button>`));
    assert.ok(button?.includes(`aria-label="${label}"`), label);
  }
});
