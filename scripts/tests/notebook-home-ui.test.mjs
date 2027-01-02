import assert from "node:assert/strict";
import { readFile } from "node:fs/promises";
import test from "node:test";

const read = (path) => readFile(new URL(`../../${path}`, import.meta.url), "utf8");

test("Notebook Home은 목록 상태·검색·정렬·보기·생성·설정 접근 계약을 제공한다", async () => {
  const [component, css, exports] = await Promise.all([
    read("packages/ui/src/notebook-home.jsx"),
    read("packages/ui/src/notebook-home.css"),
    read("packages/ui/src/index.js"),
  ]);
  for (const token of ["notebook-home-loading", "notebook-home-empty", "notebook-home-error", "notebook-search", "sortMode", "viewMode", "새 Notebook", "화면 설정", "라이선스", "사용자 설명서", "onOpenNotebook"]) assert.match(component, new RegExp(token, "u"));
  assert.match(component, /mode:\s*"empty"/u);
  assert.match(component, /mode:\s*"existing"/u);
  assert.doesNotMatch(component, /localhost|127\.0\.0\.1|NEXT_PUBLIC_|dangerouslySetInnerHTML/u);
  assert.match(css, /(?:font-size:\s*12px|font:\s*12px)/u);
  assert.match(css, /@media\s*\(prefers-reduced-motion:\s*reduce\)/u);
  assert.match(css, /:focus-visible/u);
  assert.match(exports, /NotebookHome/u);
});

test("Notebook Home 공통 설정 메뉴는 화면·라이선스·사용자 설명서 실제 화면으로 연결된다", async () => {
  const [workspace, licensePane, manualPane, licensePage, manualPage] = await Promise.all([
    read("apps/web/components/notebook-home-workspace.jsx"),
    read("apps/web/components/license-settings-pane.jsx"),
    read("packages/ui/src/manual-settings-pane.jsx"),
    read("apps/web/app/settings/license/page.jsx"),
    read("apps/web/app/settings/manual/page.jsx"),
  ]);
  assert.match(workspace, /onOpenSetting=\{handleOpenSetting\}/u);
  assert.match(workspace, /screen:\s*"\/settings\/screen"/u);
  assert.match(workspace, /license:\s*"\/settings\/license"/u);
  assert.match(workspace, /manual:\s*"\/settings\/manual"/u);
  assert.match(workspace, /"knowledge-connectors":\s*"\/settings\/knowledge-connectors"/u);
  assert.match(workspace, /"answer-comparison":\s*"\/settings\/answer-comparison"/u);
  assert.match(licensePane, /getWorkspaceLicense/u);
  assert.match(licensePane, /applyCurrentOrganizationLicenseWithStepUp/u);
  assert.match(licensePane, /file\.size > 0/u);
  assert.match(licensePane, /endsWith\("\.json"\)/u);
  assert.match(licensePane, /file\.type === "application\/json"/u);
  assert.match(manualPane, /getManualManifest/u);
  assert.match(manualPane, /readManualDocument/u);
  assert.match(manualPane, /downloadManualAsset/u);
  assert.match(licensePage, /LicenseSettingsPane/u);
  assert.match(manualPage, /ManualSettingsPane/u);
  for (const source of [workspace, licensePane, manualPane]) {
    assert.doesNotMatch(source, /https?:\/\/|localhost|127\.0\.0\.1|NEXT_PUBLIC_/u);
  }
});

test("Notebook 삭제 dialog는 카드 레이아웃 바깥의 Home 레벨에서 렌더링된다", async () => {
  const component = await read("packages/ui/src/notebook-home.jsx");
  const card = component.slice(component.indexOf("function NotebookCard"), component.indexOf("export function NotebookHome"));
  assert.doesNotMatch(card, /DeleteDialog/u);
  assert.match(component, /deletingNotebook/u);
  assert.match(component, /<DeleteDialog notebook=\{deletingNotebook\}/u);
});

test("Notebook 카드와 삭제 메뉴는 브라우저 기본 단추 모양을 쓰지 않는다", async () => {
  const [component, css, globals] = await Promise.all([
    read("packages/ui/src/notebook-home.jsx"),
    read("packages/ui/src/notebook-home.css"),
    read("apps/web/app/globals.css"),
  ]);
  const rule = (selector) => css.match(new RegExp(`(?:^|[}\\n])${selector.replaceAll(".", "\\.")}\\{([^}]*)\\}`, "u"))?.[1] ?? "";
  for (const selector of [".notebook-card-main", ".notebook-card-menu-button", ".notebook-card-menu button"]) {
    assert.match(rule(selector), /border:0/u, selector);
    assert.match(rule(selector), /background:transparent/u, selector);
    assert.match(rule(selector), /font:inherit/u, selector);
    assert.match(rule(selector), /color:/u, selector);
  }
  assert.match(rule(".notebook-card-main"), /text-align:left/u);
  assert.match(rule(".notebook-card-menu"), /position:absolute/u, "메뉴가 카드 줄을 밀어내지 않는다");
  assert.match(rule(".notebook-card"), /border-radius/u);
  assert.doesNotMatch(rule(".notebook-card"), /overflow:hidden/u, "메뉴가 카드에 잘리지 않는다");
  assert.doesNotMatch(globals, /\.notebook-card-(?:main|art|body|menu-button)/u, "카드 모양은 notebook-home.css 한 곳에서만 정한다");
  const card = component.slice(component.indexOf("function NotebookCard"), component.indexOf("export function NotebookHome"));
  assert.match(card, /"Escape"/u);
  assert.match(card, /pointerdown/u);
});

test("긴 제목의 Notebook 카드가 좁은 화면에서 칸을 넓히지 않는다", async () => {
  const css = await readFile(new URL("../../packages/ui/src/notebook-home.css", import.meta.url), "utf8");
  assert.match(css, /\.notebook-card\{[^}]*min-width:0/u);
  assert.match(css, /@media\(max-width:1100px\)\{\.notebook-collection\.grid\{grid-template-columns:repeat\(2,minmax\(0,1fr\)\)/u);
});

test("노트북 삭제 창은 함께 지워지는 자료를 ⓘ 도움말로 알린다", async () => {
  const component = await read("packages/ui/src/notebook-home.jsx");
  const dialog = component.slice(component.indexOf("function DeleteDialog"), component.indexOf("function NotebookCard"));
  assert.match(component, /import \{ InfoTip \} from "\.\/info-tip\.jsx"/u);
  const tip = dialog.match(/<InfoTip label="노트북 삭제">([^<]+)<\/InfoTip>/u)?.[1] ?? "";
  assert.match(tip, /동기화한 자료/u);
  assert.match(tip, /다른 노트북/u);
  assert.match(tip, /PC/u);
});
