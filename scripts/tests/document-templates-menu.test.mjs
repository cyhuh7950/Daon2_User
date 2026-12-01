// 설정 메뉴의 "문서 템플릿"(WO-N11 ③-0): 웹 화면에만 보인다. 데스크톱은 이 웹 설정 화면을 열지 못하므로 그리지 않는다.
import assert from "node:assert/strict";
import { mkdtemp, readFile, readdir, rm } from "node:fs/promises";
import path from "node:path";
import test from "node:test";
import { pathToFileURL } from "node:url";

import { createProductWorkspaceState } from "../../packages/ui/src/product-workspace-model.js";
import { MinimalEvent, buttonByText, findElements, installMinimalDom } from "./product-studio-dom.mjs";

const root = path.resolve(import.meta.dirname, "../..");

async function menuItems(props) {
  const output = await mkdtemp(path.join(root, ".document-templates-menu-"));
  const dom = installMinimalDom();
  let reactRoot;
  try {
    const { createElement, act } = await import("react");
    const { createRoot } = await import("react-dom/client");
    const { build } = await import("vite");
    await build({ configFile: false, logLevel: "silent", root, build: { outDir: output, emptyOutDir: false,
      lib: { entry: path.join(root, "packages/ui/src/product-workspace-shell.jsx"), formats: ["es"], fileName: "dt-menu-shell" },
      rollupOptions: { external: ["react", "react-dom", "react-dom/client", "react-dom/server"] } } });
    const entry = (await readdir(output)).find((name) => name.startsWith("dt-menu-shell") && /\.m?js$/u.test(name));
    const { ProductWorkspaceShell } = await import(`${pathToFileURL(path.join(output, entry)).href}?v=${Date.now()}`);
    const container = dom.document.createElement("div");
    dom.document.body.appendChild(container);
    reactRoot = createRoot(container);
    await act(async () => { reactRoot.render(createElement(ProductWorkspaceShell, { workspaceId: "workspace-1", state: createProductWorkspaceState({ status: "ready" }), ...props })); });
    await act(async () => { buttonByText(container, "설정").dispatchEvent(new MinimalEvent("click")); });
    return findElements(container, (node) => node.getAttribute?.("role") === "menuitem").map((node) => node.getAttribute("data-href") ?? node.textContent);
  } finally {
    if (reactRoot) { const { act } = await import("react"); await act(async () => reactRoot.unmount()); }
    dom.restore();
    await rm(output, { recursive: true, force: true });
  }
}

test("웹 설정 메뉴에는 문서 템플릿이 있고, 데스크톱 설정(documentTemplatesSettings=false)에는 없다", async () => {
  assert.ok((await menuItems({})).includes("/settings/document-templates"));
  assert.equal((await menuItems({ documentTemplatesSettings: false, onSettingsNavigate: () => {} })).includes("/settings/document-templates"), false);
});

test("데스크톱 셸은 문서 템플릿 메뉴를 끈다", async () => {
  const source = await readFile(path.join(root, "apps/desktop/src/desktop-shell.jsx"), "utf8");
  assert.match(source, /<ProductWorkspaceShell[^>]*documentTemplatesSettings=\{false\}/u);
});
