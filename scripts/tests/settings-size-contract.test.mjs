// 종류별 수치 기준(WO-D T-D-03, 2026-12-22 신산님 승인)을 설정·관리자 화면에도 적용한다.
// 입력칸·고르기 칸 40px, 일반 단추 36px, 창의 단추 44px, 창 모서리 16px. 새 규칙이 기준을 벗어나도 여기서 걸린다.
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import test from "node:test";

const FILES = ["apps/web/app/globals.css", "packages/ui/src/provider-settings.css", "packages/ui/src/egress-policy.css", "packages/ui/src/workspace.css"];
const SETTINGS = /admin-user|password-change|egress-policy|provider-|role-grid|workspace-default|license-apply|settings-card|common-settings|org-console|connector|studio-image-preference|sync-step-up|screen-preference|operations-|organization-join/u;
const DIALOG = /^\.(?:admin-user-modal|provider-step-up-dialog|connector-dialog|source-add-dialog|source-action-dialog:not\(\.source-add-dialog\)|workspace-modal)$/u;
const rules = FILES.flatMap((file) => [...readFileSync(new URL(`../../${file}`, import.meta.url), "utf8").replace(/\/\*[\s\S]*?\*\//gu, "").matchAll(/([^{}]+)\{([^{}]*)\}/gu)]
  .flatMap(([, head, body]) => head.split(/,(?![^(]*\))/u).map((part) => ({ file, selector: part.trim().replace(/\s+/gu, " "), body }))));
const height = (body) => body.match(/(?:^|[;\s])min-height:\s*([^;!]+)/u)?.[1].trim();
const touch = (value) => value === "var(--daon-target-touch-control)";
const find = (selector) => rules.filter((rule) => rule.selector === selector).map((rule) => rule.body).join(";");

test("설정·관리자 화면의 입력칸과 고르기 칸 높이는 40px이다", () => {
  const wrong = rules.filter(({ selector, body }) => SETTINGS.test(selector) && /(?:input|select)(?:\[type="(?:text|url|password|number)"\]|:not\([^)]*\))*$|:is\([^)]*(?:select|input)/u.test(selector)
    && !/role-fields|styled-check/u.test(selector) && height(body) && !touch(height(body)) && height(body) !== "40px").map(({ file, selector, body }) => `${file} ${selector} ${height(body)}`);
  assert.deepEqual(wrong, []);
});

test("설정·관리자 화면의 일반 단추는 36px이고 32·34px 규칙이 없다", () => {
  const wrong = rules.filter(({ selector, body }) => SETTINGS.test(selector) && /button(?::not\([^)]*\))*$|-button$|tabs a$/u.test(selector) && !/\.info-button$|-info > button|-dialog-actions|-modal /u.test(selector)
    && /^(?:32px|34px|var\(--daon-target-desktop-control\))$/u.test(height(body) ?? "")).map(({ file, selector, body }) => `${file} ${selector} ${height(body)}`);
  assert.deepEqual(wrong, []);
});

test("창 모서리는 16px이고 창의 단추는 44px이다", () => {
  const wrong = rules.filter(({ selector, body }) => DIALOG.test(selector) && /border-radius/u.test(body) && !/border-radius:\s*(?:16px|var\(--daon-radius-4\))/u.test(body)).map(({ file, selector }) => `${file} ${selector}`);
  assert.deepEqual(wrong, []);
  for (const selector of [".connector-dialog-actions button", ".admin-user-modal button"]) assert.match(find(selector), /min-height:\s*44px/u, selector);
});

test("크기를 따로 정하지 않아 21px로 줄던 칸도 40px이다", () => {
  assert.match(find(".settings-card input:not([type=\"checkbox\"], [type=\"radio\"])"), /min-height:\s*40px/u);
  assert.match(find(".connector-dialog input[type=\"number\"]"), /min-height:\s*40px/u);
  assert.match(find(".studio-image-policy-control input"), /min-height:\s*40px/u);
});

test("휴대폰 폭의 사용자 검색칸은 세로로 늘어나지 않는다", () => {
  const css = readFileSync(new URL("../../apps/web/app/globals.css", import.meta.url), "utf8");
  // 세로 배치에서는 flex-basis 240px이 높이가 되어 입력칸이 129px까지 늘었다.
  assert.match(css, /@media \(max-width: 720px\) \{ \.admin-user-toolbar, \.admin-user-tools \{[^}]*flex-direction: column; \}\.admin-user-tools label \{[^}]*flex: none;/u);
});
