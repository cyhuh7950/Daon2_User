// 종류별 수치 기준(WO-D T-D-03, 2026-12-22 신산님 승인)을 홈과 설명서에도 적용한다.
// 일반 단추 36px, 아이콘 단추 40px, 주요 단추·메뉴 항목 44px.
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import test from "node:test";

const body = (file, selector) => [...readFileSync(new URL(`../../packages/ui/src/${file}`, import.meta.url), "utf8").replace(/\/\*[\s\S]*?\*\//gu, "").matchAll(/([^{}]+)\{([^{}]*)\}/gu)]
  .filter(([, head]) => head.split(",").some((part) => part.trim() === selector)).map(([, , rule]) => rule).join(";");
const home = (selector) => body("notebook-home.css", selector);
const manual = (selector) => body("manual-hub.css", selector);

test("홈의 「새 Notebook」 단추와 메뉴 항목은 44px이다", () => {
  for (const selector of [".notebook-create-button", ".notebook-card-menu button", ".notebook-settings-menu button"]) assert.match(home(selector), /min-height:\s*44px/u, selector);
});

test("홈의 아이콘 단추는 40px이고, 카드 메뉴는 단추 아래에 열린다", () => {
  for (const selector of [".notebook-card-menu-button", ".notebook-dialog-heading button"]) {
    assert.match(home(selector), /(?:^|;)width:\s*40px/u, selector);
    assert.match(home(selector), /(?:^|;)height:\s*40px/u, selector);
  }
  assert.ok(Number(home(".notebook-card-menu").match(/top:\s*(\d+)px/u)[1]) > 40);
});

test("홈의 일반 단추와 설명서의 목차·내려받기 단추는 36px이다", () => {
  assert.match(home(".notebook-state button"), /min-height:\s*36px/u);
  for (const selector of [".manual-toc button", ".manual-document-list article > div button"]) assert.match(manual(selector), /min-height:\s*36px/u, selector);
});

test("홈의 설정 메뉴는 화면보다 길어지면 메뉴 안에서 스크롤한다", () => {
  assert.match(home(".notebook-settings-menu"), /max-height:\s*calc\(100dvh - \d+px\)/u);
  assert.match(home(".notebook-settings-menu"), /overflow-y:\s*auto/u);
});

test("설정 단추가 아랫줄로 내려가도 오른쪽에 붙어 메뉴가 화면 밖으로 나가지 않는다", () => {
  assert.match(home(".notebook-settings-wrap"), /margin-left:\s*auto/u);
});
