// 슬라이드·동영상 디자인 1단계 작업 6: v2 슬라이드 뷰어(디자인 그림 + 글)와 v2 편집 화면.
import assert from "node:assert/strict";
import { mkdtemp, readdir, rm } from "node:fs/promises";
import path from "node:path";
import test from "node:test";
import { pathToFileURL } from "node:url";

import { MinimalEvent, buttonByText, findElements, installMinimalDom } from "./product-studio-dom.mjs";

async function bundle(output) {
  const root = path.resolve(import.meta.dirname, "../..");
  const { build } = await import("vite");
  await build({
    configFile: false, logLevel: "silent", root,
    build: {
      outDir: output, emptyOutDir: false,
      lib: { entry: path.join(root, "packages/ui/src/studio-panel.jsx"), formats: ["es"], fileName: "studio-slides-v2" },
      rollupOptions: { external: ["react", "react-dom", "react-dom/client"] },
    },
  });
  const built = (await readdir(output)).find((name) => name.startsWith("studio-slides-v2") && /\.m?js$/u.test(name));
  return import(`${pathToFileURL(path.join(output, built)).href}?v=${Date.now()}`);
}

const OID = `sv2-${"s".repeat(32)}`;
const ITEM = { output_id: OID, type_id: "slides", format_id: null, title: "슬라이드 1", status: "completed", error_code: null, source_count: 1,
  current_revision: 1, created_at: "2026-12-10T00:00:00Z", updated_at: "2026-12-10T00:00:00Z", stale: false };
const V2 = { schema: "studio.slides.v2", body: { title: "보험 안내", slides: [
  { visual: "cover", headline: "보험 안내", items: [], table: null, chart: null, notes: "", refs: [] },
  { visual: "cards", headline: "접수 3일 안에 지급합니다", items: [{ title: "기한", text: "접수일부터 3일", value: null }], table: null, chart: null, notes: "발표 노트", refs: ["S1"] },
  { visual: "kpi", headline: "한도는 100만 원입니다", items: [{ title: "한도", text: "1인당", value: "100만 원" }], table: null, chart: null, notes: "", refs: ["S1"] },
] }, warnings: [] };
const V1 = { schema: "studio.slides.v1", body: { title: "보험 안내", slides: [
  { layout: "title", title: "예전 표지", bullets: [], notes: "", refs: [] },
  { layout: "bullets", title: "예전 지급", bullets: ["3일 이내"], notes: "", refs: ["S1"] },
] }, warnings: [] };
const EVIDENCE = [{ ref_id: "S1", source_version_id: "sv-1", locator_kind: "page", locator_value: "1", origin: "notebook_source", has_snapshot: false }];

function fakeStudio(content, preview) {
  const calls = [];
  let stored = content;
  return {
    calls,
    listTypes: async () => [{ type_id: "slides", available: true, formats: [], presets: [], export_formats: ["pptx"], default_format: null, settings_schema: { type: "object", properties: {} } }],
    listOutputs: async () => ({ items: [ITEM], next_cursor: null }),
    getOutput: async (id) => ({ ...ITEM, output_id: id, settings: {}, assets: [], evidence: EVIDENCE, revision: { content: stored } }),
    getSlidesPreview: async (id) => { calls.push(["preview", id]); return preview(); },
    createRevision: async (id, args) => { calls.push(["revision", id, args]); stored = args.content; return { output_id: id, revision_no: 2 }; },
    getCustomization: async () => ({}),
  };
}

async function mount(studio) {
  const dom = installMinimalDom();
  const root = path.resolve(import.meta.dirname, "../..");
  const output = await mkdtemp(path.join(root, ".studio-slides-v2-react-"));
  const { createElement, act } = await import("react");
  const { createRoot } = await import("react-dom/client");
  const { StudioPanel } = await bundle(output);
  const container = dom.document.createElement("div");
  dom.document.body.appendChild(container);
  const reactRoot = createRoot(container);
  const props = { studio, sourceStats: { sourceCount: 1, checkedCount: 1, readySourceCount: 1, processingCount: 0 }, checkedSourceVersionIds: ["sv-1"] };
  await act(async () => { reactRoot.render(createElement(StudioPanel, props)); });
  const settle = () => act(async () => { await new Promise((resolve) => setTimeout(resolve, 20)); });
  await settle();
  return { container, act, settle, click: async (node) => act(async () => { node.dispatchEvent(new MinimalEvent("click")); }),
    close: async () => { await act(async () => reactRoot.unmount()); dom.restore(); await rm(output, { recursive: true, force: true }); } };
}

const reactProps = (node) => node[Object.keys(node).find((key) => key.startsWith("__reactProps$"))];
const byLabel = (container, label) => findElements(container, (n) => n.getAttribute?.("aria-label") === label)[0];
const text = (container) => container.textContent;

async function withBlobUrls(run) {
  const priorCreate = globalThis.URL.createObjectURL; const priorRevoke = globalThis.URL.revokeObjectURL;
  const types = [];
  globalThis.URL.createObjectURL = (blob) => { types.push(blob.type); return "blob:fake-slides"; };
  globalThis.URL.revokeObjectURL = () => {};
  try { await run(types); } finally { globalThis.URL.createObjectURL = priorCreate; globalThis.URL.revokeObjectURL = priorRevoke; }
}

async function openSlides(view) {
  await view.click(byLabel(view.container, "열기: 슬라이드 1"));
  await view.settle();
}

test("v2 슬라이드는 그림의 현재 장을 보여 주고 다음 장으로 넘긴다", async () => {
  await withBlobUrls(async (types) => {
    const studio = fakeStudio(V2, () => ({ bytes: new Uint8Array([137, 80, 78, 71]), contentType: "image/png" }));
    const view = await mount(studio);
    try {
      await openSlides(view);
      assert.deepEqual(studio.calls.filter((c) => c[0] === "preview"), [["preview", OID]]);
      assert.deepEqual(types, ["image/png"]);
      const picture = () => byLabel(view.container, "슬라이드 그림");
      assert.ok(picture(), "디자인 그림을 보인다");
      assert.ok(String(picture().style.backgroundImage).includes("blob:fake-slides"));
      assert.equal(picture().style.backgroundSize, "100% 300%");
      assert.equal(picture().style.backgroundPosition, "0% 0%");
      assert.ok(text(view.container).includes("보험 안내"));
      await view.click(buttonByText(view.container, "다음"));
      assert.equal(picture().style.backgroundPosition, "0% 50%");
      assert.ok(text(view.container).includes("접수 3일 안에 지급합니다") && text(view.container).includes("접수일부터 3일"));
      assert.ok(findElements(view.container, (n) => n.tagName === "BUTTON" && n.textContent === "[1]").length >= 1, "근거 번호를 보인다");
      await view.click(buttonByText(view.container, "다음"));
      assert.equal(picture().style.backgroundPosition, "0% 100%");
      assert.ok(text(view.container).includes("100만 원"));
    } finally { await view.close(); }
  });
});

test("그림을 불러오지 못하면 글 카드로 보여 준다", async () => {
  const studio = fakeStudio(V2, () => { const error = new Error("x"); error.code = "RESOURCE_UNAVAILABLE"; throw error; });
  const view = await mount(studio);
  try {
    await openSlides(view);
    assert.equal(byLabel(view.container, "슬라이드 그림"), undefined);
    assert.ok(text(view.container).includes("보험 안내"));
    await view.click(buttonByText(view.container, "다음"));
    assert.ok(text(view.container).includes("접수 3일 안에 지급합니다") && text(view.container).includes("기한"));
  } finally { await view.close(); }
});

test("v1 슬라이드는 예전 뷰어 그대로다", async () => {
  const studio = fakeStudio(V1, () => { throw new Error("불리면 안 됨"); });
  const view = await mount(studio);
  try {
    await openSlides(view);
    assert.deepEqual(studio.calls.filter((c) => c[0] === "preview"), []);
    assert.ok(text(view.container).includes("예전 표지"));
    await view.click(buttonByText(view.container, "다음"));
    assert.ok(text(view.container).includes("3일 이내"));
  } finally { await view.close(); }
});

test("v2 편집 화면은 헤드라인과 항목 글을 고쳐 저장한다", async () => {
  const studio = fakeStudio(V2, () => { throw new Error("그림 없음"); });
  const view = await mount(studio);
  try {
    await openSlides(view);
    await view.click(buttonByText(view.container, "편집"));
    const headline = byLabel(view.container, "슬라이드 2 헤드라인");
    headline.value = "고친 헤드라인";
    await view.act(async () => reactProps(headline).onChange({ target: headline, currentTarget: headline }));
    const itemText = byLabel(view.container, "슬라이드 2 항목 1 설명");
    itemText.value = "고친 설명";
    await view.act(async () => reactProps(itemText).onChange({ target: itemText, currentTarget: itemText }));
    const visual = byLabel(view.container, "슬라이드 2 구성");
    assert.equal(visual.tagName, "SELECT");
    assert.ok(findElements(visual, (n) => n.tagName === "OPTION").every((o) => o.getAttribute("value") !== "requirements"));
    await view.click(buttonByText(view.container, "저장"));
    await view.settle();
    const [, , args] = studio.calls.find((c) => c[0] === "revision");
    assert.equal(args.content.schema, "studio.slides.v2");
    assert.equal(args.content.body.slides[1].headline, "고친 헤드라인");
    assert.deepEqual(args.content.body.slides[1].items[0], { title: "기한", text: "고친 설명", value: null });
    assert.deepEqual(args.content.body.slides[1].refs, ["S1"]);
  } finally { await view.close(); }
});

const DIAGRAMS = { cycle: "순환", funnel: "깔때기", pyramid: "피라미드", hierarchy: "계층", hub: "중심과 주변", matrix: "두 기준 네 칸", before_after: "전후 비교" };

test("v2 편집 화면의 구성 목록에 도식 7종이 있고 저장된 도식을 그대로 보인다", async () => {
  const items = ["가", "나", "다", "라"].map((title) => ({ title, text: "", value: null }));
  const content = { ...V2, body: { ...V2.body, slides: [V2.body.slides[0],
    { visual: "matrix", headline: "네 칸", items, axes: ["효과", "부담"], table: null, chart: null, notes: "", refs: [] },
    { visual: "cards", headline: "카드", items, table: null, chart: null, notes: "", refs: [] }] } };
  const studio = fakeStudio(content, () => { throw new Error("그림 없음"); });
  const view = await mount(studio);
  const change = async (label, value) => { const node = byLabel(view.container, label); node.value = value;
    await view.act(async () => reactProps(node).onChange({ target: node, currentTarget: node })); };
  try {
    await openSlides(view);
    await view.click(buttonByText(view.container, "편집"));
    const select = (n) => byLabel(view.container, `슬라이드 ${n} 구성`);
    assert.equal(reactProps(select(2)).value, "matrix");
    const options = findElements(select(3), (n) => n.tagName === "OPTION");
    const option = (value) => options.find((o) => reactProps(o).value === value);
    for (const [value, label] of Object.entries(DIAGRAMS)) assert.ok(option(value)?.textContent.startsWith(label), value);
    assert.equal(reactProps(option("before_after")).disabled, true, "항목 4개로는 전후 비교를 그릴 수 없다");
    assert.match(option("before_after").textContent, /항목 2개/u);
    assert.ok(!reactProps(option("funnel")).disabled);

    await change("슬라이드 2 가로 기준", "주민 호응");
    assert.equal(text(view.container).includes("비우면 네 칸으로 저장"), false);
    await change("슬라이드 2 세로 기준", "");
    assert.ok(text(view.container).includes("비우면 네 칸으로 저장"));
    await change("슬라이드 2 세로 기준", "부담");
    await change("슬라이드 3 구성", "hub");
    assert.ok(text(view.container).includes("비우면 카드로 저장"));
    await change("슬라이드 3 가운데 글", "부엌");
    assert.equal(text(view.container).includes("비우면 카드로 저장"), false);
    await view.click(buttonByText(view.container, "저장"));
    await view.settle();
    const { slides } = studio.calls.find((c) => c[0] === "revision")[2].content.body;
    assert.deepEqual(slides[1].axes, ["주민 호응", "부담"]);
    assert.equal(slides[2].visual, "hub");
    assert.equal(slides[2].center, "부엌");
  } finally { await view.close(); }
});

test("편집 저장 뒤 그림이 아직 없으면 「그림 만드는 중」을 보이고 준비되면 바꾼다", async () => {
  await withBlobUrls(async () => {
    let failures = 2;
    const studio = fakeStudio(V2, () => {
      if (failures-- > 0) { const error = new Error("x"); error.code = "RESOURCE_UNAVAILABLE"; throw error; }
      return { bytes: new Uint8Array([137, 80, 78, 71]), contentType: "image/png" };
    });
    const read = studio.getOutput;
    studio.getOutput = async (id) => { const o = await read(id); return { ...o, current_revision: 2, revision: { ...o.revision, revision_type: "user_edit" } }; };
    const timers = []; const prior = globalThis.setTimeout;
    const view = await mount(studio);
    globalThis.setTimeout = (run, ms, ...rest) => (ms >= 1000 ? (timers.push(run), 0) : prior(run, ms, ...rest));
    try {
      await openSlides(view);
      assert.ok(text(view.container).includes("그림 만드는 중"));
      for (let i = 0; i < 2; i += 1) { const next = timers.pop(); assert.ok(next, "다시 불러오기를 예약한다"); await view.act(async () => next()); await view.settle(); }
      assert.ok(byLabel(view.container, "슬라이드 그림"));
      assert.equal(text(view.container).includes("그림 만드는 중"), false);
    } finally { globalThis.setTimeout = prior; await view.close(); }
  });
});

test("다시 만든 판은 그림이 없어도 기다리지 않는다", async () => {
  await withBlobUrls(async () => {
    let loads = 0;
    const studio = fakeStudio(V2, () => { loads += 1; const error = new Error("x"); error.code = "RESOURCE_UNAVAILABLE"; throw error; });
    const read = studio.getOutput;
    studio.getOutput = async (id) => { const o = await read(id); return { ...o, current_revision: 3, revision: { ...o.revision, revision_type: "regenerated" } }; };
    const view = await mount(studio);
    try {
      await openSlides(view);
      assert.equal(loads, 1);
      assert.equal(text(view.container).includes("그림 만드는 중"), false);
    } finally { await view.close(); }
  });
});
