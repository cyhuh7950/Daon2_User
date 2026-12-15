// ⓘ 풍선 도움말의 여닫기. 손으로 누르면 초점(focusin)이 먼저 오고 click이 뒤따르므로, 그 click이 방금 연 풍선을 닫으면 안 된다.
import assert from "node:assert/strict";
import { mkdtemp, readdir, rm } from "node:fs/promises";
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

let output = null;
async function loadInfoTip() {
  output = await mkdtemp(path.join(root, ".info-tip-"));
  const { build } = await import("vite");
  await build({ configFile: false, logLevel: "silent", root, build: { outDir: output, emptyOutDir: false,
    lib: { entry: path.join(root, "packages/ui/src/info-tip.jsx"), formats: ["es"], fileName: "info-tip" },
    rollupOptions: { external: ["react", "react-dom", "react-dom/client"] } } });
  const file = (await readdir(output)).find((item) => /\.m?js$/u.test(item));
  return (await import(pathToFileURL(path.join(output, file)).href)).InfoTip;
}
test.after(async () => { if (output) await rm(output, { recursive: true, force: true }); });

test("풍선 도움말은 손 누름으로 열리고 다시 누르면 닫히며, 마우스로 연 것은 누르면 닫힌다", async () => {
  const InfoTip = await loadInfoTip();
  const { act, createElement } = await import("react");
  const { createRoot } = await import("react-dom/client");
  const dom = installMinimalDom();
  const container = dom.document.createElement("div");
  dom.document.body.appendChild(container);
  const reactRoot = createRoot(container);
  try {
    await act(async () => reactRoot.render(createElement(InfoTip, { label: "시험" }, "설명")));
    const tip = findElements(container, (node) => node.getAttribute("class") === "info-tip")[0];
    const button = findElements(container, (node) => node.getAttribute("role") === "button")[0];
    const fire = (type, extra = {}) => act(async () => { button.dispatchEvent(Object.assign(new MinimalEvent(type), extra)); });
    const open = () => tip.getAttribute("data-open");

    await fire("pointerdown", { pointerType: "touch" });
    await fire("focusin");
    await fire("click");
    assert.equal(open(), "true", "처음 누르면 열린다");
    await fire("pointerdown", { pointerType: "touch" });
    await fire("click");
    assert.equal(open(), "false", "다시 누르면 닫힌다");
    await fire("focusout");

    await fire("focusin");
    assert.equal(open(), "true", "키보드 초점으로 열린다");
    await fire("keydown", { key: "Enter" });
    assert.equal(open(), "false", "Enter로 닫힌다");
    await fire("keydown", { key: "Enter" });
    assert.equal(open(), "true", "Enter로 다시 열린다");
    await fire("pointerdown", { pointerType: "mouse" });
    await fire("click");
    assert.equal(open(), "false", "마우스로 열린 풍선을 누르면 닫힌다");
  } finally {
    await act(async () => reactRoot.unmount());
    dom.restore();
  }
});
