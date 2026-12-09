import assert from "node:assert/strict";
import { readFile } from "node:fs/promises";
import test from "node:test";

// S0-12: 화면에 보이는 제품 이름은 Daon2-User로 통일한다.
// 설치 이름(productName)·Windows 자격 증명 이름은 업그레이드·호환 때문에 이 시험 대상이 아니다.
const root = new URL("../../", import.meta.url);
const read = (path) => readFile(new URL(path, root), "utf8");

test("웹 브라우저 탭 제목이 Daon2-User다", async () => {
  const layout = await read("apps/web/app/layout.jsx");
  assert.match(layout, /title:\s*"Daon2-User"/u);
  assert.doesNotMatch(layout, /Daon 사용자 Workspace/u);
});

test("데스크톱 창 제목과 머리글이 Daon2-User다", async () => {
  const html = await read("apps/desktop/index.html");
  assert.match(html, /<title>Daon2-User<\/title>/u);
  const shell = await read("apps/desktop/src/desktop-shell.jsx");
  assert.match(shell, /<h1>Daon2-User<\/h1>/u);
  const conf = JSON.parse(await read("apps/desktop/src-tauri/tauri.conf.json"));
  assert.equal(conf.app.windows[0].title, "Daon2-User");
});
