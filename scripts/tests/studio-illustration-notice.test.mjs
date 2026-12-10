import assert from "node:assert/strict";
import { mkdtemp, readdir, rm } from "node:fs/promises";
import path from "node:path";
import test from "node:test";
import { pathToFileURL } from "node:url";
import { createElement } from "react";
import { renderToStaticMarkup } from "react-dom/server";

const root = path.resolve(import.meta.dirname, "../..");

async function bundle(file, name) {
  const output = await mkdtemp(path.join(root, ".tmp-illnotice-"));
  try {
    const { build } = await import("vite");
    await build({ configFile: false, logLevel: "silent", root, build: { outDir: output, emptyOutDir: false,
      lib: { entry: path.join(root, "packages/ui/src", file), formats: ["es"], fileName: name }, rollupOptions: { external: ["react", "react-dom", "react-dom/client", "react/jsx-runtime"] } } });
    const built = (await readdir(output)).find((n) => n.startsWith(name) && /\.m?js$/u.test(n));
    return await import(`${pathToFileURL(path.join(output, built)).href}?v=${Date.now()}`);
  } finally { await rm(output, { recursive: true, force: true }); }
}

const missing = (count, reason) => ({ code: "ILLUSTRATIONS_MISSING", path: "", count, reason });

test("경고 count 3이면 「그림 없음 3장」과 ⓘ 문구를 보인다", async () => {
  const { IllustrationNotice } = await bundle("studio-viewers.jsx", "viewers");
  const html = renderToStaticMarkup(createElement(IllustrationNotice, { warnings: [{ code: "SOURCE_TRUNCATED", path: "" }, missing(3, "")] }));
  assert.match(html, /그림 없음 3장/u);
  assert.match(html, /ⓘ/u);
  assert.match(html, /3장은 그림 없이 만들었습니다/u);
  assert.doesNotMatch(html, /\(/u);
});

test("원인 코드는 짧은 이유로 바뀐다", async () => {
  const { IllustrationNotice } = await bundle("studio-viewers.jsx", "viewers");
  const cases = [["EGRESS_DESTINATION_DENIED", "외부 전송 정책"], ["EGRESS_POLICY_UNAVAILABLE", "외부 전송 정책"], ["IMAGE_PROVIDER_ERROR", "연결 오류"],
    ["IMAGE_RESPONSE_TOO_LARGE", "연결 오류"], ["ILLUSTRATION_INSPECTION_FAILED", "검사 실패"]];
  for (const [reason, label] of cases) {
    const html = renderToStaticMarkup(createElement(IllustrationNotice, { warnings: [missing(2, reason)] }));
    assert.ok(html.includes(`2장은 그림 없이 만들었습니다 (${label})`), reason);
    assert.ok(!html.includes(reason), "원인 코드 원문은 보이지 않는다");
  }
});

test("경고가 없거나 count가 올바르지 않으면 표시가 없다", async () => {
  const { IllustrationNotice } = await bundle("studio-viewers.jsx", "viewers");
  for (const warnings of [undefined, [], [{ code: "UNVERIFIED_CLAIM", path: "a" }], [missing(0, "")], [missing("x", "")]]) {
    assert.equal(renderToStaticMarkup(createElement(IllustrationNotice, { warnings })), "", JSON.stringify(warnings));
  }
});

test("프롬프트 및 소스: 그림 공급자·모델·화풍을 보이고 그림 설명은 보이지 않는다", async () => {
  const { IllustrationProvenance } = await bundle("studio-dialogs.jsx", "dialogs");
  const html = renderToStaticMarkup(createElement(IllustrationProvenance, { illustration: { provider: "openai", model: "img-1", connection: "c1", style: "수채화", prompts: ["비밀 설명"] } }));
  assert.match(html, /그림 공급자·모델·화풍/u);
  assert.match(html, /openai · img-1 · 수채화/u);
  assert.doesNotMatch(html, /비밀 설명/u);
  assert.equal(renderToStaticMarkup(createElement(IllustrationProvenance, { illustration: undefined })), "");
});
