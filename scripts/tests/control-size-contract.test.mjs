// 종류별 수치 기준(WO-D T-D-03, 2026-12-22 신산님 승인): 입력칸·고르기 칸·아이콘 단추 40px, 주요 단추 44px, 창 모서리 16px.
// 노트북 화면과 홈에서 이 기준을 벗어났던 곳을 고정한다.
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import test from "node:test";

const css = (name) => readFileSync(new URL(`../../packages/ui/src/${name}`, import.meta.url), "utf8").replace(/\/\*[\s\S]*?\*\//gu, "");
/** 고르개가 정확히 selector인 규칙들의 본문을 이어 준다(쉼표로 묶인 규칙 포함). */
function rule(source, selector) {
  return [...source.matchAll(/([^{}]+)\{([^{}]*)\}/gu)]
    .filter(([, head]) => head.split(",").some((part) => part.trim() === selector)).map(([, , body]) => body).join(";");
}

const cases = [
  ["소스 찾기 입력칸", "source-discovery.css", ".source-discovery__input", /min-height:\s*40px/u],
  ["소스 묶음 이름 입력칸", "source-groups.css", ".source-bundle__editor input", /min-height:\s*40px/u],
  ["설명서 찾기 입력칸", "manual-hub.css", ".manual-hub-toolbar input", /min-height:\s*40px/u],
  ["모델·추론 수준 고르기", "workspace-polish.css", ".model-selection-bar select", /min-height:\s*40px/u],
  ["작업 화면 고르기 칸", "workspace-polish.css", ".adaptive-workspace select", /min-height:\s*40px/u],
  ["소스 작업 창 고르기 칸", "workspace.css", ".source-action-dialog:not(.source-add-dialog) select", /min-height:\s*40px/u],
  ["질문 전송 아이콘 단추", "workspace-polish.css", ".adaptive-workspace .composer-submit", /width:\s*40px;\s*height:\s*40px/u],
  ["홈 정렬 고르기", "notebook-home.css", ".notebook-home-tools select", /height:\s*40px/u],
  ["만들기·삭제 창 입력칸", "notebook-home.css", ".notebook-dialog input", /min-height:\s*40px/u],
  ["만들기·삭제 창 모서리", "notebook-home.css", ".notebook-dialog", /border-radius:\s*16px/u],
  ["만들기·삭제 창 주요 단추", "notebook-home.css", ".notebook-dialog-actions button", /min-height:\s*44px/u],
];
for (const [name, file, selector, expected] of cases) {
  test(`${name}: 승인된 크기를 쓴다`, () => assert.match(rule(css(file), selector), expected));
}

test("작업 화면의 일반 단추는 36px를 유지한다", () => {
  assert.match(rule(css("workspace-polish.css"), ".adaptive-workspace button"), /min-height:\s*36px/u);
});
