// 질문창 폭이 840~885px이고 모델 이름이 길면 전송 단추만 혼자 아랫줄 왼쪽으로 내려갔다(2026-12-22 ysna).
// 모델·추론 수준 고르기와 전송 단추를 한 묶음으로 두어 함께 줄을 바꾸고, 좁으면 모델 이름이 줄어든다.
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import test from "node:test";

const read = (name) => readFileSync(new URL(`../../packages/ui/src/${name}`, import.meta.url), "utf8");
const css = read("workspace-polish.css");
const rule = (selector) => [...css.replace(/\/\*[\s\S]*?\*\//gu, "").matchAll(/([^{}]+)\{([^{}]*)\}/gu)]
  .filter(([, head]) => head.split(",").some((part) => part.trim() === selector)).map(([, , body]) => body).join(";");

test("모델 고르기와 전송 단추는 질문 입력 뒤 한 묶음 안에 있다", () => {
  const form = read("product-workspace-shell.jsx").match(/<form className="conversation-composer"[\s\S]*?<\/form>/u)?.[0] ?? "";
  assert.match(form, /<\/label>\s*<div className="composer-actions">\s*<ModelSelectionBar [^>]*\/>\s*<button className="composer-submit"[^\n]*<\/button>\s*<\/div>/u);
});

test("묶음은 안에서 줄을 바꾸지 않고 오른쪽에 붙으며, 좁으면 줄어들 수 있다", () => {
  const actions = rule(".conversation-composer .composer-actions");
  assert.match(actions, /display:\s*flex/u);
  assert.match(actions, /margin-left:\s*auto/u);
  assert.match(actions, /min-width:\s*0/u);
  assert.match(actions, /max-width:\s*100%/u);
  assert.doesNotMatch(actions, /flex-wrap:\s*wrap/u);
  assert.match(rule(".adaptive-workspace .conversation-composer .model-selection-bar"), /min-width:\s*0/u);
  assert.match(rule(".adaptive-workspace .composer-submit"), /flex:\s*none/u);
});
