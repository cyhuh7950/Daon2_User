import assert from "node:assert/strict";
import { mkdtemp, readdir, rm } from "node:fs/promises";
import path from "node:path";
import test from "node:test";
import { pathToFileURL } from "node:url";

import { MinimalEvent, buttonByText, findElements, installMinimalDom } from "./product-studio-dom.mjs";

async function bundle(output) {
  const root = path.resolve(import.meta.dirname, "../..");
  const { build } = await import("vite");
  await build({ configFile: false, logLevel: "silent", root, build: { outDir: output, emptyOutDir: false,
    lib: { entry: path.join(root, "packages/ui/src/authoring-wizard.jsx"), formats: ["es"], fileName: "authoring-wizard-react" },
    rollupOptions: { external: ["react", "react-dom", "react-dom/client"] } } });
  const built = (await readdir(output)).find((name) => name.startsWith("authoring-wizard-react") && /\.m?js$/u.test(name));
  return import(`${pathToFileURL(path.join(output, built)).href}?v=${Date.now()}`);
}

const OID = `sv2-${"c".repeat(32)}`;
const base = { output_id: OID, template_id: "rfp_response_proposal", request_text: "", inputs: {}, assumptions: [], requirements: [], plan: null, output_formats: ["docx"],
  error_code: null, document: null, knowledge_count: 0, job_status: "completed", revision_no: 1 };
const REQUIRED = [{ key: "rfp_document", question: "제안요청서(RFP)로 사용할 소스를 선택해 주세요.", kind: "source_ref", required: true, choices: [] }];
const DOCUMENT = { notice: "AI 작성 초안, 전문가 검토 필요", sections: [{ key: "a", title: "1. 사업의 이해", paragraphs: [{ text: "근거 있는 문장. 가격은 [작성 필요]", refs: ["S1"], origin: "sourced" }, { text: "새 문장", refs: [], origin: "new" }, { text: "투입 인력은 6명이다", refs: [], origin: "new", support: "numbers" }, { text: "번호만 있는 문장", refs: ["S1"], origin: "sourced", support: "content" }], open_items: [] }],
  coverage: [{ requirement_id: "REQ-001", text: "다중 인증 지원", status: "covered", section_key: "a" }, { requirement_id: "REQ-002", text: "암호화", status: "missing" }],
  checks: [{ id: "rfp_requirement_coverage", title: "요구사항 대응표", status: "done", summary: { covered: 1, partial: 0, missing: 1 } },
    { id: "proposal_required_sections", title: "제안서 필수 섹션 점검", status: "done", results: [{ rule_id: "r1", status: "pass", message: "확인" }] }], open_items: ["price_schedule: [작성 필요]"] };

function fakeStudio(sessions) {
  const calls = [];
  const queue = [...sessions];
  return { calls, downloadExport: async (id, format) => { calls.push(["download", id, format]); return { bytes: new Uint8Array([1]), contentType: "application/zip", disposition: "" }; },
    authoring: {
      listTemplates: async () => [{ template_id: "rfp_response_proposal", title: "RFP 대응 제안서", description: "설명", version: 1 }],
      createSession: async (input) => { calls.push(["create", input]); return { created: true, ...queue[0] }; },
      getSession: async () => queue.length > 1 ? queue.shift() : queue[0],
      answer: async (id, input) => { calls.push(["answer", input]); queue.shift(); return { output_id: id, revision_no: 2, state: "analyzing", queued: true }; },
      review: async (id, input) => { calls.push(["review", input]); queue.shift(); return { output_id: id, revision_no: 4, state: "generating", queued: true }; },
      listConnectors: async () => [], listDocuments: async () => [],
    } };
}

async function mount(studio, props = {}) {
  const dom = installMinimalDom();
  const root = path.resolve(import.meta.dirname, "../..");
  const output = await mkdtemp(path.join(root, ".authoring-wizard-react-"));
  const { createElement, act } = await import("react");
  const { createRoot } = await import("react-dom/client");
  const { AuthoringWizard } = await bundle(output);
  const container = dom.document.createElement("div");
  dom.document.body.appendChild(container);
  const reactRoot = createRoot(container);
  await act(async () => { reactRoot.render(createElement(AuthoringWizard, { studio, sources: [{ sourceVersionId: "sv-rfp", filename: "rfp.txt", ready: true }], ...props })); });
  const flush = () => act(async () => { await new Promise((resolve) => setTimeout(resolve, 10)); });
  return { container, act, flush, click: async (node) => { await act(async () => { node.dispatchEvent(new MinimalEvent("click")); }); await flush(); },
    close: async () => { await act(async () => reactRoot.unmount()); dom.restore(); await rm(output, { recursive: true, force: true }); } };
}

const text = (v) => v.container.textContent;
const reactProps = (node) => node[Object.keys(node).find((key) => key.startsWith("__reactProps"))];

test("템플릿 선택 → 세션 생성 → 필수 질문(소스 선택)이 보인다", async () => {
  const studio = fakeStudio([{ ...base, state: "collecting", pending_questions: REQUIRED, requests: [{ request: "select_source", key: "rfp_document" }] }]);
  const view = await mount(studio);
  try {
    await view.flush();
    assert.ok(text(view).includes("RFP 대응 제안서"));
    await view.click(buttonByText(view.container, "시작"));
    assert.deepEqual(studio.calls[0], ["create", { templateId: "rfp_response_proposal" }]);
    assert.ok(text(view).includes("제안요청서(RFP)로 사용할 소스를 선택해 주세요."));
    assert.ok(text(view).includes("rfp.txt"));
    assert.ok(text(view).includes("1. 입력"));
  } finally { await view.close(); }
});

test("제안요청서를 여러 파일 고를 수 있고 고른 파일이 모두 전달된다", async () => {
  const session = { ...base, state: "collecting", pending_questions: REQUIRED, requests: [{ request: "select_source", key: "rfp_document" }] };
  const studio = fakeStudio([session, { ...session, state: "analyzing", pending_questions: [] }]);
  const sources = [{ sourceVersionId: "sv-a", filename: "공고서.pdf", ready: true }, { sourceVersionId: "sv-b", filename: "안내서.pdf", ready: true }, { sourceVersionId: "sv-c", filename: "처리중.pdf", ready: false }];
  const view = await mount(studio, { outputId: OID, sources });
  try {
    await view.flush();
    const reactProps = (node) => node[Object.keys(node).find((key) => key.startsWith("__reactProps"))];
    const inputs = () => findElements(view.container, (n) => n.tagName === "INPUT" && ["checkbox", "radio"].includes(reactProps(n)?.type));
    assert.deepEqual(inputs().map((n) => reactProps(n).type), ["checkbox", "checkbox"]);
    await view.act(async () => { reactProps(inputs()[0]).onChange(); });
    await view.act(async () => { reactProps(inputs()[1]).onChange(); });
    assert.deepEqual(inputs().map((n) => reactProps(n).checked), [true, true]);
    await view.act(async () => { reactProps(inputs()[0]).onChange(); });
    await view.act(async () => { reactProps(inputs()[0]).onChange(); });
    const form = findElements(view.container, (n) => n.tagName === "FORM")[0];
    await view.act(async () => { reactProps(form).onSubmit({ preventDefault() {} }); });
    await view.flush();
    const [, input] = studio.calls.find((c) => c[0] === "answer");
    assert.deepEqual(input.answers, [{ key: "rfp_document", source_version_ids: ["sv-b", "sv-a"] }]);
  } finally { await view.close(); }
});

for (const [name, key, inputs, maxSources] of [
  ["기존 제안서로 새 제안서", "reference_proposals", {}, undefined],
  ["RFP와 참고 제안서", "reference_proposals", { rfp_document: { source_version_ids: ["sv-first"] } }, undefined],
  ["기준 약관 한 건", "base_terms", {}, 1],
]) {
  test(`${name} 선택을 버전으로 보낸다`, async () => {
    const session = { ...base, state: "collecting", inputs, pending_questions: [{ key, kind: "source_ref",
      question: name, required: true, max_sources: maxSources }] };
    const studio = fakeStudio([session, session, { ...session, state: "review", pending_questions: [],
      inputs: { ...inputs, [key]: { source_version_ids: ["sv-second"] } } }]);
    const sources = [{ sourceVersionId: "sv-first", filename: "첫 문서.pdf", ready: true },
      { sourceVersionId: "sv-second", filename: "둘째 문서.docx", ready: true }];
    const view = await mount(studio, { outputId: OID, sources });
    try {
      await view.flush();
      const picks = findElements(view.container, (node) => node.tagName === "INPUT");
      const [first, second] = picks.map(reactProps);
      if (inputs.rfp_document) assert.equal(first.disabled, true);
      if (maxSources === 1) {
        assert.equal(first.type, "radio");
        await view.act(async () => first.onChange());
      }
      await view.act(async () => second.onChange());
      const form = findElements(view.container, (node) => node.tagName === "FORM")[0];
      await view.act(async () => reactProps(form).onSubmit({ preventDefault() {} }));
      await view.flush();
      assert.deepEqual(studio.calls.find(([action]) => action === "answer")[1].answers, [{ key, source_version_ids: ["sv-second"] }]);
      assert.match(text(view), /둘째 문서\.docx/u);
    } finally { await view.close(); }
  });
}

test("작성 결과의 근거를 현재 리비전으로 연다", async () => {
  const clicked = [];
  const document = { ...DOCUMENT, analysis: "base_document" };
  const studio = fakeStudio([{ ...base, state: "completed", revision_no: 9, document }]);
  const view = await mount(studio, { outputId: OID, onOpenEvidence: (...args) => clicked.push(args) });
  try {
    await view.flush();
    await view.click(buttonByText(view.container, "[S1]"));
    assert.deepEqual(clicked, [[OID, 9, "S1"]]);
  } finally { await view.close(); }
});

test("검토 단계: 요구사항의 출처 파일과 분석 경고가 보인다", async () => {
  const review = { ...base, state: "review", pending_questions: [], requests: [], revision_no: 3,
    analysis_warnings: ["REQUIREMENTS_MODEL_PARTIAL:2", "REQUIREMENTS_SOURCE_IS_PROPOSAL:구축 제안서.pdf", "KNOWLEDGE_TRUNCATED"],
    requirements: [{ id: "REQ-001", text: "다중 인증", mandatory: true, category: "", refs: [], source_name: "공고서.pdf" }],
    plan: { sections: [{ key: "a", title: "1. 사업의 이해", purpose: "", knowledge_refs: [], requirement_ids: ["REQ-001"] }], assumptions: [] } };
  const view = await mount(fakeStudio([review]), { outputId: OID });
  try {
    await view.flush();
    assert.ok(text(view).includes("출처 파일"));
    assert.ok(text(view).includes("공고서.pdf"));
    assert.ok(text(view).includes("구간 2개는 모델 분석에 실패"));
    assert.ok(text(view).includes("구축 제안서.pdf은(는) 제안요청서가 아니라 제안서로 보입니다"));
    assert.ok(!text(view).includes("KNOWLEDGE_TRUNCATED"));
  } finally { await view.close(); }
});

test("검토 단계: 요구사항 수정·삭제·섹션 순서 후 확정하면 review API가 확정으로 호출된다", async () => {
  const review = { ...base, state: "review", pending_questions: [], requests: [], revision_no: 3, requirements: [
    { id: "REQ-001", text: "다중 인증", mandatory: true, category: "", refs: [] }, { id: "REQ-002", text: "암호화", mandatory: true, category: "", refs: [] }],
    plan: { sections: [{ key: "a", title: "1. 사업의 이해", purpose: "", knowledge_refs: [], requirement_ids: ["REQ-001"] }, { key: "b", title: "2. 수행 방안", purpose: "", knowledge_refs: [], requirement_ids: ["REQ-002"] }] } };
  const studio = fakeStudio([review]);
  const view = await mount(studio, { outputId: OID });
  try {
    await view.flush();
    assert.ok(text(view).includes("요구사항 확인 (2건)"));
    await view.click(findElements(view.container, (n) => n.getAttribute?.("aria-label") === "REQ-002 삭제")[0]);
    await view.click(findElements(view.container, (n) => n.getAttribute?.("aria-label") === "2. 수행 방안 위로")[0]);
    await view.click(buttonByText(view.container, "확정하고 초안 만들기"));
    const [, input] = studio.calls.find((c) => c[0] === "review");
    assert.equal(input.confirm, true);
    assert.equal(input.expectedRevision, 3);
    assert.deepEqual(input.requirements.map((r) => r.id), ["REQ-001"]);
    assert.deepEqual(input.planSections.map((s) => s.key), ["b", "a"]);
    assert.deepEqual(input.outputFormats, ["docx"]);
  } finally { await view.close(); }
});

const reviewWith = (basis) => ({ ...base, state: "review", pending_questions: [], requests: [], revision_no: 3, requirements: [{ id: "REQ-001", text: "다중 인증", mandatory: true, category: "", refs: [] }],
  plan: { sections: [{ key: "a", title: "1. 사업의 이해", purpose: "", knowledge_refs: [], requirement_ids: ["REQ-001"] }], ...(basis ? { basis } : {}) } });
const basisText = async (basis) => {
  const studio = fakeStudio([reviewWith(basis)]);
  const view = await mount(studio, { outputId: OID });
  try {
    await view.flush();
    const rows = Object.fromEntries(findElements(view.container, (n) => n.tagName === "DT").map((dt) => [dt.textContent, findElements(dt.parentNode, (n) => n.tagName === "DD")[0].textContent]));
    await view.click(buttonByText(view.container, "확정하고 초안 만들기"));
    assert.equal(studio.calls.filter((c) => c[0] === "review").length, 1);
    return { 지식: rows["사용할 지식"], 규칙: rows["점검 규칙"], 가정: rows["가정"] };
  } finally { await view.close(); }
};

test("확정 전에 사용할 지식·점검 규칙·가정이 보이고, 없는 것과 읽지 못한 것을 구별한다", async () => {
  assert.deepEqual(await basisText({ knowledge: { status: "ready", items: [{ project_name: "보험", work_package_name: "약관" }] },
    rules: { status: "ready", truncated: false, items: [{ name: "청약철회", revision: 3 }] }, assumptions: [{ name: "가격과 일정 정보", default: "[작성 필요]" }] }),
  { 지식: "보험 / 약관", 규칙: "청약철회 (개정 3)", 가정: "가격과 일정 정보: [작성 필요]" });
  assert.deepEqual(await basisText({ knowledge: { status: "none", items: [] }, rules: { status: "none", items: [], truncated: false }, assumptions: [] }),
    { 지식: "없음", 규칙: "없음", 가정: "없음" });
  assert.deepEqual(await basisText({ knowledge: { status: "unavailable", items: [] }, rules: { status: "unavailable", items: [], truncated: false }, assumptions: [] }),
    { 지식: "확인하지 못함", 규칙: "확인하지 못함", 가정: "없음" });
  assert.deepEqual(await basisText(undefined), { 지식: "확인하지 못함", 규칙: "확인하지 못함", 가정: "확인하지 못함" });
});

test("점검 규칙이 많으면 개수로 접어 두고, 끝까지 읽지 못했으면 이상으로 적는다", async () => {
  const items = Array.from({ length: 50 }, (_, i) => ({ name: `규칙${i + 1}`, revision: 1 }));
  const shown = await basisText({ knowledge: { status: "none", items: [] }, rules: { status: "ready", truncated: true, items }, assumptions: [] });
  assert.ok(shown.규칙.startsWith("50개 이상규칙1 (개정 1)"), shown.규칙);
  const few = await basisText({ knowledge: { status: "none", items: [] }, rules: { status: "ready", truncated: true, items: items.slice(0, 3) }, assumptions: [] });
  assert.ok(few.규칙.startsWith("3개 이상규칙1 (개정 1)"), few.규칙);
});

test("문장까지 확인된 장표 문단은 근거 확인으로, 아닌 문단은 근거에 없는 부분을 도움말로 보인다", async () => {
  const document = { ...DOCUMENT, sections: [{ key: "a", title: "1. 사업의 이해", paragraphs: [
    { text: "6명이 상주한다", refs: [], origin: "new", support: "verified" },
    { text: "6명이 특허 기술로 상주한다", refs: [], origin: "new", support: "numbers", gap: "특허 기술" }] }],
    checks: [{ id: "evidence_integrity", title: "근거 무결성", status: "done", summary: { verified: 1, unverified: 0, numbers_only: 1, content_unverified: 0, check_failed: 3 }, items: [] }] };
  const view = await mount(fakeStudio([{ ...base, state: "completed", pending_questions: [], requests: [], revision_no: 5, document }]), { outputId: OID });
  try {
    await view.flush();
    assert.ok(text(view).includes("6명이 상주한다 근거 확인"));
    assert.equal(text(view).includes("신규 문장"), false);
    const tips = findElements(view.container, (n) => n.getAttribute?.("role") === "tooltip" && n.textContent.includes("특허 기술"));
    assert.equal(tips.length, 1);
    await view.click(buttonByText(view.container, "점검"));
    assert.ok(text(view).includes("근거 확인 1 · 확인 필요 1(수치 일치·내용 미검증 1"));
    assert.ok(text(view).includes("확인 실패 3"));
  } finally { await view.close(); }
});

test("완료 화면은 고지 문구·탭·[작성 필요] 강조·다운로드를 제공한다", async () => {
  const done = { ...base, state: "completed", pending_questions: [], requests: [], revision_no: 5, document: DOCUMENT };
  const studio = fakeStudio([done]);
  const view = await mount(studio, { outputId: OID });
  try {
    await view.flush();
    assert.ok(text(view).includes("AI 작성 초안, 전문가 검토 필요"));
    assert.equal(text(view).split("신규 문장").length, 2);
    assert.ok(text(view).includes("투입 인력은 6명이다 수치 일치·내용 미검증"));
    assert.ok(/번호만 있는 문장\s*\[S1\]\s*내용 미검증/.test(text(view)));
    assert.ok(findElements(view.container, (n) => n.tagName === "MARK" && n.textContent === "[작성 필요]").length === 1);
    await view.click(buttonByText(view.container, "요구사항 대응표"));
    assert.ok(text(view).includes("누락"));
    assert.ok(text(view).includes("대응 섹션"));
    assert.ok(text(view).includes("1. 사업의 이해"));
    await view.click(buttonByText(view.container, "점검"));
    assert.ok(text(view).includes("통과 — 확인"));
    await view.click(buttonByText(view.container, "가정·미결"));
    assert.ok(text(view).includes("price_schedule"));
    await view.click(buttonByText(view.container, "DOCX 내려받기"));
    assert.deepEqual(studio.calls.at(-1), ["download", OID, "docx"]);
  } finally { await view.close(); }
});

test("내려받기 추가 인증이 켜져 있으면 비밀번호 확인 뒤 승인 토큰으로 다시 내려받는다(ST-T27)", async () => {
  const done = { ...base, state: "completed", pending_questions: [], requests: [], revision_no: 5, document: DOCUMENT };
  const studio = fakeStudio([done]);
  const downloads = [];
  const issued = [];
  studio.downloadExport = async (id, format, options) => {
    downloads.push([id, format, options?.stepUp ?? null]);
    if (!options?.stepUp) throw Object.assign(new Error("x"), { code: "STEP_UP_REQUIRED" });
    return { bytes: new Uint8Array([1]), contentType: "application/zip", disposition: "" };
  };
  studio.issueExportStepUp = async (id, password) => { issued.push([id, password]); return "grant-token"; };
  const priorCreate = globalThis.URL.createObjectURL; const priorRevoke = globalThis.URL.revokeObjectURL;
  globalThis.URL.createObjectURL = () => "blob:fake"; globalThis.URL.revokeObjectURL = () => {};
  const view = await mount(studio, { outputId: OID });
  try {
    await view.flush();
    await view.click(buttonByText(view.container, "DOCX 내려받기"));
    assert.ok(text(view).includes("내려받기 추가 인증"));
    const password = findElements(view.container, (n) => n.tagName === "INPUT" && n.getAttribute?.("id") === "studio-stepup-password")[0];
    password.value = "pw-for-test";
    await view.click(buttonByText(view.container, "인증 후 내려받기"));
    await view.flush();
    assert.deepEqual(issued, [[OID, "pw-for-test"]]);
    assert.deepEqual(downloads, [[OID, "docx", null], [OID, "docx", "grant-token"]]);
    assert.ok(!text(view).includes("내려받기 추가 인증"));
  } finally {
    globalThis.URL.createObjectURL = priorCreate; globalThis.URL.revokeObjectURL = priorRevoke;
    await view.close();
  }
});

test("추가 인증에 실패하면 창을 닫지 않고 다시 입력하게 한다(ST-T27)", async () => {
  const done = { ...base, state: "completed", pending_questions: [], requests: [], revision_no: 5, document: DOCUMENT };
  const studio = fakeStudio([done]);
  studio.downloadExport = async () => { throw Object.assign(new Error("x"), { code: "STEP_UP_REQUIRED" }); };
  studio.issueExportStepUp = async () => { throw Object.assign(new Error("x"), { code: "STEP_UP_FAILED" }); };
  const view = await mount(studio, { outputId: OID });
  try {
    await view.flush();
    await view.click(buttonByText(view.container, "DOCX 내려받기"));
    const password = findElements(view.container, (n) => n.tagName === "INPUT" && n.getAttribute?.("id") === "studio-stepup-password")[0];
    password.value = "wrong";
    await view.click(buttonByText(view.container, "인증 후 내려받기"));
    await view.flush();
    assert.ok(text(view).includes("내려받기 추가 인증"));
    assert.ok(text(view).includes("인증하지 못했습니다. 비밀번호를 확인해 주세요."));
  } finally { await view.close(); }
});

test("점검 탭: 근거 무결성과 용어 일관성 결과를 보인다(F6-13)", async () => {
  const checks = [...DOCUMENT.checks,
    { id: "evidence_integrity", title: "근거 무결성", status: "done", summary: { verified: 3, unverified: 1 }, items: [{ section_title: "1. 사업의 이해", text: "근거 없는 문장", reason: "no_ref" }] },
    { id: "term_consistency", title: "용어·일관성", status: "done", summary: { mixed: 1, synonym_only: 0 }, items: [{ kind: "mixed", found: "보상금", count: 2, preferred: "보험금" }] }];
  const done = { ...base, state: "completed", pending_questions: [], requests: [], revision_no: 5, document: { ...DOCUMENT, checks } };
  const view = await mount(fakeStudio([done]), { outputId: OID });
  try {
    await view.flush();
    await view.click(buttonByText(view.container, "점검"));
    assert.ok(text(view).includes("근거 확인 3 · 근거 미확인 1"));
    assert.ok(text(view).includes("근거 없는 문장"));
    assert.ok(text(view).includes("혼용 1"));
    assert.ok(text(view).includes('"보상금"(2회) → 기준 용어 "보험금"'));
  } finally { await view.close(); }
});

test("점검 탭에 문체 일치율과 다르게 쓴 문장", async () => {
  const style = { id: "style_match", title: "문체 일치", status: "done", summary: { match_rate: 75, dominant: "nida", document_dominant: "nida" }, items: [{ section_title: "1. 사업의 이해", text: "결과를 공유한다." }] };
  const skipped = { id: "style_match", title: "문체 일치", status: "skipped", reason: "학습 문서 없음" };
  for (const [check, expected] of [[style, ["학습 문서와 문장 끝 일치율 75% (학습 문서: ~니다, 작성 문서: ~니다)", "다르게 쓴 문장", "결과를 공유한다."]], [skipped, ["점검하지 못했습니다(학습 문서 없음)"]]]) {
    const done = { ...base, state: "completed", pending_questions: [], requests: [], revision_no: 5, document: { ...DOCUMENT, checks: [...DOCUMENT.checks, check] } };
    const view = await mount(fakeStudio([done]), { outputId: OID });
    try {
      await view.flush();
      await view.click(buttonByText(view.container, "점검"));
      for (const needle of expected) assert.ok(text(view).includes(needle), needle);
      assert.equal(findElements(view.container, (n) => n.tagName === "LI" && n.textContent.includes("결과를 공유한다.")).length, check === style ? 1 : 0);
    } finally { await view.close(); }
  }
});

test("slide_check·template_cleanup 점검 표시", async () => {
  const slide = { id: "slide_check", title: "슬라이드 점검", status: "done", summary: { slides: 8, issues: 2 },
    items: [{ slide: 3, code: "overflow", detail: "본문" }, { slide: 5, code: "placeholder_token", detail: "{{" }, { slide: 5, code: "low_contrast", detail: "" }, { slide: 6, code: "brand_new_code", detail: "" }] };
  const cleanup = { id: "template_cleanup", title: "틀에서 지운 문구", status: "done", summary: { removed_texts: 2, removed_pictures: 1, kept_small_pictures: 1 }, items: ["옛 회사명", "2024 제안서"] };
  const done = { ...base, output_formats: ["pptx"], state: "completed", pending_questions: [], requests: [], revision_no: 5, document: { ...DOCUMENT, checks: [...DOCUMENT.checks, slide, cleanup] } };
  const view = await mount(fakeStudio([done]), { outputId: OID });
  try {
    await view.flush();
    await view.click(buttonByText(view.container, "점검"));
    for (const needle of ["슬라이드 점검: 문제 2건", "글자 넘침", "남은 자리표시 문구", "글자 대비 부족", "슬라이드 6 · 기타 점검", "틀에서 지운 문구 2개 · 뺀 그림 1개 · 남긴 작은 그림 1개(고객 로고인지 확인하세요)", "옛 회사명", "2024 제안서"]) assert.ok(text(view).includes(needle), needle);
    assert.equal(findElements(view.container, (n) => n.tagName === "LI" && n.textContent.includes("글자 넘침")).length, 1);
    assert.ok(!text(view).includes("brand_new_code") && !text(view).includes("authoring.slide_code"));
  } finally { await view.close(); }
});

test("docx_check·kept_cover_pictures 표시", async () => {
  const docx = { id: "docx_check", title: "문서 점검", status: "done", summary: { blocks: 12, issues: 3 },
    items: [{ location: "표지", code: "cover_overflow", detail: "표지 제목이 자리를 넘칩니다(글자 크기는 그대로)" }, { location: "2장", code: "table_too_wide", detail: "" }, { location: "부록", code: "brand_new_code", detail: "" }] };
  const cleanup = { id: "template_cleanup", title: "틀에서 지운 문구", status: "done", summary: { removed_texts: 1, removed_pictures: 0, kept_small_pictures: 0, kept_cover_pictures: 1 }, items: ["옛 회사명"] };
  const done = { ...base, output_formats: ["docx"], state: "completed", pending_questions: [], requests: [], revision_no: 5, document: { ...DOCUMENT, checks: [...DOCUMENT.checks, docx, cleanup] } };
  const view = await mount(fakeStudio([done]), { outputId: OID });
  try {
    await view.flush();
    await view.click(buttonByText(view.container, "점검"));
    for (const needle of ["문서 점검: 문제 3건", "표지 · 표지 글 넘침 (표지 제목이 자리를 넘칩니다(글자 크기는 그대로))", "2장 · 표가 글 영역보다 넓음", "부록 · 기타 점검", "표지에 큰 그림을 남겼습니다. 옛 고객 사진인지 확인하세요"]) assert.ok(text(view).includes(needle), needle);
    assert.equal(findElements(view.container, (n) => n.tagName === "LI" && n.textContent.startsWith("2장 · ")).length, 1);
    assert.ok(!text(view).includes("brand_new_code") && !text(view).includes("authoring.docx_code"));
  } finally { await view.close(); }
  const plain = { ...done, document: { ...DOCUMENT, checks: [...DOCUMENT.checks, { ...cleanup, summary: { ...cleanup.summary, kept_cover_pictures: 0 } }] } };
  const second = await mount(fakeStudio([plain]), { outputId: OID });
  try {
    await second.flush();
    await second.click(buttonByText(second.container, "점검"));
    assert.ok(!text(second).includes("표지에 큰 그림을 남겼습니다"));
  } finally { await second.close(); }
});

test("분석 중에는 진행 안내를, 오류는 안전한 문구를 보인다", async () => {
  const analyzing = { ...base, state: "analyzing", pending_questions: [], requests: [], job_status: "generating" };
  const view = await mount(fakeStudio([analyzing]), { outputId: OID });
  try {
    await view.flush();
    assert.ok(text(view).includes("RFP를 분석하고"));
  } finally { await view.close(); }
  const studio = fakeStudio([analyzing]);
  studio.authoring.getSession = async () => { const error = new Error("x"); error.code = "RESOURCE_UNAVAILABLE"; throw error; };
  const failing = await mount(studio, { outputId: OID });
  try {
    await failing.flush();
    assert.ok(findElements(failing.container, (n) => n.getAttribute?.("role") === "alert")[0].textContent.includes("찾을 수 없는 항목"));
  } finally { await failing.close(); }
});

const generatingSession = { ...base, state: "generating", job_status: "generating", pending_questions: [], requests: [] };
const wait = (view, ms) => view.act(async () => { await new Promise((resolve) => setTimeout(resolve, ms)); });
const until = async (view, done) => { for (let i = 0; i < 200 && !done(); i += 1) await wait(view, 10); assert.ok(done(), "기다린 상태가 되지 않았다"); };
const alerts = (view) => findElements(view.container, (n) => n.getAttribute?.("role") === "alert");

/** 몇 번째 조회인지에 따라 답하는 studio. answers의 함수는 던지고, 값은 돌려준다. 마지막 값은 되풀이한다. */
function answering(answers) {
  const studio = fakeStudio([generatingSession]);
  studio.loads = 0;
  studio.asked = new Set();
  studio.authoring.getSession = async (id) => {
    studio.asked.add(id);
    const answer = answers[Math.min(studio.loads, answers.length - 1)];
    studio.loads += 1;
    if (typeof answer === "function") throw answer();
    return answer;
  };
  return studio;
}
const httpError = (code, status) => () => Object.assign(new Error(code), { code, status });

test("작성 중에 상태 조회가 한 번 실패해도 다시 물어 완료를 보여 준다", async () => {
  const done = { ...base, state: "completed", pending_questions: [], requests: [], document: DOCUMENT };
  for (const broken of [httpError("STUDIO_REQUEST_FAILED", 502), () => new TypeError("Failed to fetch")]) {
    const studio = answering([generatingSession, broken, done]);
    const view = await mount(studio, { outputId: OID, pollMs: 20 });
    try {
      await until(view, () => text(view).includes("근거 있는 문장."));
      assert.equal(alerts(view).length, 0);
      assert.deepEqual([...studio.asked], [OID]); // 같은 작업만 다시 묻는다
      assert.deepEqual(studio.calls, []); // 새 생성·작성 요청은 보내지 않는다
    } finally { await view.close(); }
  }
});

test("재조회는 정한 횟수에서 멈추고, 다시 확인을 누르면 서버에서 끝난 문서를 보여 준다", async () => {
  const down = httpError("STUDIO_REQUEST_FAILED", 502);
  const done = { ...base, state: "completed", pending_questions: [], requests: [], document: DOCUMENT };
  const studio = answering([generatingSession, ...Array(10).fill(down), done]);
  const view = await mount(studio, { outputId: OID, pollMs: 2 });
  try {
    await until(view, () => text(view).includes("다시 확인하고") || studio.loads >= 11);
    await until(view, () => Boolean(buttonByText(view.container, "다시 확인")));
    for (let i = 0; i < 10; i += 1) await wait(view, 10);
    assert.equal(studio.loads, 11, "첫 조회 1번 + 재조회 10번");
    assert.equal(alerts(view).length, 1);
    await view.click(buttonByText(view.container, "다시 확인"));
    await until(view, () => text(view).includes("근거 있는 문장."));
    assert.equal(alerts(view).length, 0);
    assert.deepEqual([[...studio.asked], studio.calls], [[OID], []]);
  } finally { await view.close(); }
});

test("상태 조회가 계속 실패하면 알리고, 이어지면 알림을 지운다", async () => {
  const down = httpError("STUDIO_REQUEST_FAILED", 502);
  const studio = answering([generatingSession, down, down, down, down, down, down, generatingSession]);
  const view = await mount(studio, { outputId: OID, pollMs: 20 });
  try {
    await until(view, () => alerts(view).length === 1);
    assert.ok(studio.loads >= 4, "한두 번 실패로는 알리지 않는다");
    assert.ok(alerts(view)[0].textContent.includes("다시 확인"));
    await until(view, () => alerts(view).length === 0);
  } finally { await view.close(); }
});

test("없어졌거나 로그인이 끝난 문서는 되풀이해 묻지 않는다", async () => {
  for (const [code, status] of [["RESOURCE_UNAVAILABLE", 404], ["AUTHENTICATION_REQUIRED", 401]]) {
    const studio = answering([generatingSession, httpError(code, status)]);
    const view = await mount(studio, { outputId: OID, pollMs: 20 });
    try {
      await until(view, () => alerts(view).length === 1);
      for (let i = 0; i < 15; i += 1) await wait(view, 10); // 다시 물을 시간(20ms)을 넉넉히 준다
      assert.equal(studio.loads, 2);
      assert.equal(alerts(view).length, 1);
    } finally { await view.close(); }
  }
});

test("처음 여는 조회가 실패해도 다시 물어 연다", async () => {
  const studio = answering([httpError("STUDIO_REQUEST_FAILED", 502), { ...base, state: "completed", pending_questions: [], requests: [], document: DOCUMENT }]);
  const view = await mount(studio, { outputId: OID, pollMs: 20 });
  try {
    await until(view, () => text(view).includes("근거 있는 문장."));
    assert.equal(alerts(view).length, 0);
  } finally { await view.close(); }
});

// ---- 약관·계약서 템플릿(WO-A1 A2) ----
const TERMS_DOC = { notice: "AI 작성 초안, 전문가 검토 필요", style: "terms", coverage: [], requirements: [], assumptions: [], open_items: [],
  sections: [{ key: "premium", title: "제5장 보험료", delete_suggested: ["기준에만 있던 문장입니다."], paragraphs: [
    { text: "보험료를 납입한다. 연체 이자를 정한다.", refs: ["K1"], origin: "sourced", diff: { tag: "modified", sentences: [
      { text: "보험료를 납입한다.", tag: "unchanged", base: "보험료를 납입한다." }, { text: "연체 이자를 정한다.", tag: "modified", base: "연체 시 해지할 수 있다." }] } },
    { text: "자동이체 할인을 둔다.", refs: [], origin: "new", diff: { tag: "new", sentences: [{ text: "자동이체 할인을 둔다.", tag: "new", base: null }] } }], open_items: [] }],
  checks: [{ id: "terms_change_summary", title: "기준 약관 대비 변경 요약", status: "done", summary: { unchanged: 1, modified: 1, new: 1, delete_suggested: 1 } }] };
const CONTRACT_DOC = { notice: "AI 작성 초안, 전문가 검토 필요 · 법률 자문이 아닌 근거 대조입니다", style: "contract", coverage: [], requirements: [], assumptions: [], open_items: [],
  sections: [{ key: "price", title: "제3조(대금)", paragraphs: [{ text: "계약 대금은 [작성 필요]원으로 한다.", refs: ["L1"], origin: "sourced" }], open_items: [] }],
  checks: [{ id: "law_crosscheck", title: "법령 대조표", status: "done", notice: "법률 자문이 아닌 근거 대조입니다. 최종 판단은 전문가가 합니다.", summary: { related: 0, possible_conflict: 1 },
    rows: [{ section_key: "price", section_title: "제3조(대금)", law_ref: "L1", law: "가상 보험업법 제3조(조문 3)", article_excerpt: "…", relation: "possible_conflict", note: "한도가 다를 수 있다." }] }] };
const BASE_ONLY = { ...base, analysis: "base_document", style: "terms", output_choices: ["docx"], output_formats: ["docx"], requirements: [], knowledge_count: 6 };

test("약관 결과: 변경 표시 탭이 유지·수정·신규와 삭제 제안을 보이고, 요구사항 대응표 탭과 PPTX·PDF 내려받기는 없다", async () => {
  const studio = fakeStudio([{ ...BASE_ONLY, state: "completed", pending_questions: [], requests: [], revision_no: 5, document: TERMS_DOC }]);
  const view = await mount(studio, { outputId: OID });
  try {
    await view.flush();
    assert.equal(buttonByText(view.container, "요구사항 대응표"), undefined);
    assert.equal(buttonByText(view.container, "PPTX 내려받기"), undefined);
    assert.ok(buttonByText(view.container, "DOCX 내려받기"));
    assert.equal(buttonByText(view.container, "PDF 내려받기"), undefined);
    await view.click(buttonByText(view.container, "변경 표시"));
    for (const needle of ["유지", "수정", "신규", "삭제 제안", "기준에만 있던 문장입니다."]) assert.ok(text(view).includes(needle), needle);
    assert.equal(findElements(view.container, (n) => n.getAttribute?.("data-diff") === "modified")[0].getAttribute("title"), "기준: 연체 시 해지할 수 있다.");
    await view.click(buttonByText(view.container, "점검"));
    assert.ok(text(view).includes("유지 1 · 수정 1 · 신규 1 · 삭제 제안 1"));
  } finally { await view.close(); }
});

test("계약서 결과: 대조하지 못한 조문과 못 한 까닭을 말로 보인다", async () => {
  const check = CONTRACT_DOC.checks[0];
  for (const [law, shown] of [
    [{ ...check, summary: { related: 0, possible_conflict: 0, unchecked: 1 }, rows: [{ ...check.rows[0], relation: "unchecked", note: "" }] }, ["대조하지 못함", "대조하지 못함 1"]],
    [{ ...check, status: "skipped", reason: "no_law_connection", summary: undefined, rows: [] }, ["등록된 법령 연결이 없습니다", "등록된 법령 연결이 없습니다"]]]) {
    const view = await mount(fakeStudio([{ ...BASE_ONLY, style: "contract", state: "completed", pending_questions: [], requests: [], revision_no: 5, document: { ...CONTRACT_DOC, checks: [law] } }]), { outputId: OID });
    try {
      await view.flush();
      await view.click(buttonByText(view.container, "법령 대조"));
      assert.ok(text(view).includes(shown[0]), shown[0]);
      await view.click(buttonByText(view.container, "점검"));
      assert.ok(text(view).includes(shown[1]), shown[1]);
      assert.ok(!text(view).includes("no_law_connection"));
    } finally { await view.close(); }
  }
});

test("계약서 결과: 법령 대조 탭이 면책 문구와 충돌 가능 표시를 보인다", async () => {
  const studio = fakeStudio([{ ...BASE_ONLY, style: "contract", state: "completed", pending_questions: [], requests: [], revision_no: 5, document: CONTRACT_DOC }]);
  const view = await mount(studio, { outputId: OID });
  try {
    await view.flush();
    assert.ok(text(view).includes("법률 자문이 아닌"));
    await view.click(buttonByText(view.container, "법령 대조"));
    for (const needle of ["가상 보험업법 제3조(조문 3)", "충돌 가능(확인 필요)", "한도가 다를 수 있다.", "최종 판단은 전문가가 합니다."]) assert.ok(text(view).includes(needle), needle);
  } finally { await view.close(); }
});

test("일반 문서는 요구사항이 0건이어도 확정할 수 있고, 분석 중에 RFP 문구를 쓰지 않는다", async () => {
  const general = { ...base, template_id: "general_document", analysis: "free_outline", pending_questions: [], requests: [] };
  const waiting = await mount(fakeStudio([{ ...general, state: "analyzing" }]), { outputId: OID });
  try {
    await waiting.flush();
    assert.ok(text(waiting).includes("문서 목차를 만드는 중입니다…"), text(waiting));
    assert.ok(!text(waiting).includes("RFP를 분석"));
  } finally { await waiting.close(); }
  const studio = fakeStudio([{ ...general, state: "review", revision_no: 3, requirements: [],
    plan: { sections: [{ key: "a", title: "개요", purpose: "", knowledge_refs: [], requirement_ids: [] }] } }]);
  const view = await mount(studio, { outputId: OID });
  try {
    await view.flush();
    assert.equal(buttonByText(view.container, "확정하고 초안 만들기").disabled, false);
    await view.click(buttonByText(view.container, "확정하고 초안 만들기"));
    const [, input] = studio.calls.find((c) => c[0] === "review");
    assert.deepEqual([input.confirm, input.requirements], [true, []]);
  } finally { await view.close(); }
});

test("RFP 제안서는 요구사항이 0건이면 확정을 막고 이유를 보인다", async () => {
  const view = await mount(fakeStudio([{ ...base, analysis: "rfp_requirements", state: "review", pending_questions: [], requests: [], revision_no: 3, requirements: [],
    plan: { sections: [{ key: "a", title: "사업의 이해", purpose: "", knowledge_refs: [], requirement_ids: [] }] } }]), { outputId: OID });
  try {
    await view.flush();
    const reason = "요구사항이 없어 확정할 수 없습니다. 요구사항을 한 건 이상 추가하세요.";
    assert.equal(buttonByText(view.container, "확정하고 초안 만들기").disabled, true);
    assert.ok(text(view).includes(reason), text(view));
    await view.click(buttonByText(view.container, "요구사항 추가"));
    assert.equal(buttonByText(view.container, "확정하고 초안 만들기").disabled, false);
    assert.ok(!text(view).includes(reason));
  } finally { await view.close(); }
});

test("기준 문서 템플릿의 확인 단계는 요구사항 없이 계획만 보이고, 확정하면 DOCX로 review를 호출한다", async () => {
  const review = { ...BASE_ONLY, state: "review", pending_questions: [], requests: [], revision_no: 3,
    plan: { sections: [{ key: "a", title: "제1장 총칙", purpose: "", knowledge_refs: ["K1"], requirement_ids: [] }, { key: "b", title: "제2장 보장내용", purpose: "", knowledge_refs: [], requirement_ids: [] }] } };
  const studio = fakeStudio([review]);
  const view = await mount(studio, { outputId: OID });
  try {
    await view.flush();
    assert.ok(!text(view).includes("요구사항 확인"));
    assert.ok(text(view).includes("제1장 총칙"));
    assert.equal(buttonByText(view.container, "요구사항 추가"), undefined);
    assert.ok(!text(view).includes("PPTX"));
    await view.click(buttonByText(view.container, "확정하고 초안 만들기"));
    const [, input] = studio.calls.find((c) => c[0] === "review");
    assert.deepEqual([input.confirm, input.outputFormats, input.planSections.map((s) => s.key)], [true, ["docx"], ["a", "b"]]);
  } finally { await view.close(); }
});

test("기준 문서 입력은 문서 종류를 지정해 조회하고, 비어 있는 컬렉션은 건너뛰어 처음 문서가 있는 컬렉션을 보여 준다", async () => {
  const asked = [];
  const studio = fakeStudio([{ ...BASE_ONLY, state: "collecting", requests: [{ request: "select_knowledge", key: "base_terms" }],
    pending_questions: [{ key: "base_terms", question: "기준이 될 기존 약관을 선택해 주세요.", kind: "knowledge_ref", required: true, choices: [], document_type: "insurance_terms" }] }]);
  studio.authoring.listConnectors = async () => [{ connector_id: `kc-${"a".repeat(32)}`, kind: "daon2_rag", name: "가상 Daon2-RAG", virtual: true,
    allowed_scopes: [{ project_id: "p1", work_package_id: "wp-empty" }, { project_id: "p1", work_package_id: "wp-terms" }] }];
  studio.authoring.listDocuments = async (_id, query) => { asked.push(query); return query.workPackageId === "wp-terms" ? [{ document_id: "doc-1", title: "합성 자동차 약관" }] : []; };
  const view = await mount(studio, { outputId: OID });
  try {
    await view.flush(); await view.flush();
    assert.ok(asked.every((q) => q.documentType === "insurance_terms"));
    assert.deepEqual(asked.map((q) => q.workPackageId), ["wp-empty", "wp-terms"]);
    assert.ok(text(view).includes("합성 자동차 약관"));
    assert.ok(findElements(view.container, (n) => n.getAttribute?.("aria-label") === "기준 약관").length === 1);
  } finally { await view.close(); }
});

test("실제 연결은 작업공간의 업무 패키지에서 문서를 고르고, 고른 범위를 답에 담는다", async () => {
  const asked = [];
  const studio = fakeStudio([{ ...BASE_ONLY, state: "collecting", requests: [{ request: "select_knowledge", key: "base_terms" }], pending_questions: [{ key: "base_terms", question: "기준이 될 기존 약관을 선택해 주세요.", kind: "knowledge_ref", required: true, choices: [], document_type: "insurance_terms" }] }]);
  const kc = `kc-${"b".repeat(32)}`;
  studio.authoring.listConnectors = async () => [{ connector_id: kc, kind: "daon2_rag", name: "Daon2-RAG", virtual: false, allowed_scopes: [] }];
  studio.authoring.listKnowledgeScopes = async () => [{ project_id: "p1", work_package_id: "w0", label: "보험 / 빈 묶음" }, { project_id: "p1", work_package_id: "w1", label: "보험 / 약관" }];
  studio.authoring.listDocuments = async (id, query) => { asked.push([id, query.workPackageId]); return query.workPackageId === "w1" ? [{ document_id: "doc-9", title: "합성 건강 약관.pdf" }] : []; };
  const view = await mount(studio, { outputId: OID });
  try {
    await view.flush(); await view.flush(); await view.flush();
    assert.deepEqual(asked, [[kc, "w0"], [kc, "w1"]]);
    assert.ok(text(view).includes("합성 건강 약관.pdf"));
    assert.ok(text(view).includes("보험 / 약관"));
  } finally { await view.close(); }
  assert.deepEqual(studio.calls.filter(([name]) => name === "answer"), []);
});

const UNITS = [{ key: "s1__u1", title: "1.1 배경", status: "done", locked: false, paragraphs: [{ text: "쓴 본문", refs: [] }] }, { key: "s1__u2", title: "1.2 목적", status: "needs_review", locked: false, paragraphs: [{ text: "확인할 본문 [자료 없음]", refs: [] }] }, { key: "s2__u1", title: "2.1 평가", status: "pending", locked: false, paragraphs: [] }];
const agent = (state, extra = {}) => ({ ...base, mode: "agent", state, units: UNITS, pause_requested: false, pause_reason: null, ...extra });
const withControls = (studio) => { Object.assign(studio.authoring, { control: async (id, input) => { studio.calls.push(["control", input]); return { state: "generating" }; }, editUnit: async (id, key, input) => { studio.calls.push(["edit", key, input]); return {}; }, outline: async (id, input) => { studio.calls.push(["outline", input]); return { affected: ["s1__u1"], applied: input.confirm }; } }); return studio; };

test("작성 중에는 소목차 진행이 보이고 일시 정지할 수 있다", async () => {
  const studio = withControls(fakeStudio([agent("generating", { job_status: "generating" })]));
  const view = await mount(studio, { outputId: OID });
  try {
    await view.flush();
    assert.match(text(view), /2\/3 소목차 완료/u);
    await view.click(buttonByText(view.container, "일시 정지"));
    assert.deepEqual(studio.calls.at(-1), ["control", { action: "pause" }]);
  } finally { await view.close(); }
});

test("멈춘 뒤 사유가 보이고 이어서 작성을 요청한다", async () => {
  const studio = withControls(fakeStudio([agent("paused", { pause_reason: "needs_review", revision_no: 9 })]));
  const view = await mount(studio, { outputId: OID });
  try {
    await view.flush();
    assert.match(text(view), /확인하고 고친 뒤/u);
    assert.match(text(view), /확인할 본문/u);
    await view.click(buttonByText(view.container, "이어서 작성"));
    assert.deepEqual(studio.calls.at(-1), ["control", { action: "resume", expectedRevision: 9 }]);
  } finally { await view.close(); }
});

test("근거가 불일치한 문단을 표시하고 수정 전에는 이어서 작성을 막는다", async () => {
  const session = agent("paused", { pause_reason: "needs_review", revision_no: 9 });
  const unit = session.units.find((item) => item.status === "needs_review");
  unit.warnings = [{ code: "UNSUPPORTED_SOURCE_CLAIM", path: `units.${unit.key}.p0` }];
  const studio = withControls(fakeStudio([session]));
  const view = await mount(studio, { outputId: OID });
  try {
    await view.flush();
    assert.match(text(view), /근거와 일치하지 않는 문단/u);
    assert.ok(findElements(view.container, (node) => node.tagName === "P" && reactProps(node)?.className === "studio-warning")
      .some((node) => node.textContent === unit.paragraphs[0].text));
    const resume = buttonByText(view.container, "이어서 작성");
    assert.equal(resume.disabled, true);
    await view.click(resume);
    assert.equal(studio.calls.some(([action]) => action === "control"), false);
  } finally { await view.close(); }
});

test("약관 본문 충돌 문장과 이유를 표시하고 수정 전에는 이어서 작성을 막는다", async () => {
  const studio = withControls(fakeStudio([agent("paused", { style: "terms", pause_reason: "terms_review", revision_no: 9,
    terms_review: [{ unit_key: "s1__u1", quote: "증서는 인편으로 배달한다.", reason: "삭제 요청한 조항을 유지했습니다." }] })]));
  const view = await mount(studio, { outputId: OID });
  try {
    await view.flush();
    assert.match(text(view), /증서는 인편으로 배달한다/u);
    assert.match(text(view), /삭제 요청한 조항/u);
    const resume = buttonByText(view.container, "이어서 작성");
    assert.equal(resume.disabled, true);
    await view.click(resume);
    assert.equal(studio.calls.some(([action]) => action === "control"), false);
    await view.click(findElements(view.container, (node) => node.tagName === "BUTTON" && node.textContent === "본문 수정")[0]);
    assert.ok(buttonByText(view.container, "저장"));
  } finally { await view.close(); }
});

test("멈춘 동안 소목차 하나만 다시 쓰게 요청한다", async () => {
  const studio = withControls(fakeStudio([agent("paused", { pause_reason: "user", revision_no: 9 })]));
  const view = await mount(studio, { outputId: OID });
  try {
    await view.flush();
    await view.click(findElements(view.container, (node) => node.tagName === "BUTTON" && node.textContent === "이 소목차 다시 쓰기")[0]);
    assert.deepEqual(studio.calls.at(-1), ["control", { action: "redo", expectedRevision: 9, unitKey: "s1__u1" }]);
  } finally { await view.close(); }
});

test("확정 화면에 소목차와 목표 글자 수가 보인다", async () => {
  const units = [{ key: "s1__u1", section_key: "s1", title: "1.1 배경", target_chars: 400, status: "pending", locked: false, paragraphs: [] }];
  const studio = withControls(fakeStudio([agent("review", { units, plan: { sections: [{ key: "s1", title: "1. 개요", purpose: "", requirement_ids: [], knowledge_refs: [] }] } })]));
  const view = await mount(studio, { outputId: OID });
  try {
    await view.flush();
    assert.match(text(view), /1\.1 배경/u);
    assert.match(text(view), /약 400자/u);
  } finally { await view.close(); }
});

test("완성된 문서를 다시 열어 고칠 수 있다", async () => {
  const studio = withControls(fakeStudio([agent("completed", { document: DOCUMENT, revision_no: 9 })]));
  const view = await mount(studio, { outputId: OID });
  try {
    await view.flush();
    await view.click(buttonByText(view.container, "다시 열어 고치기"));
    assert.deepEqual(studio.calls.at(-1), ["control", { action: "reopen", expectedRevision: 9 }]);
  } finally { await view.close(); }
});

test("멈춘 동안 본문을 고치면 그 소목차로 저장한다", async () => {
  const studio = withControls(fakeStudio([agent("paused", { pause_reason: "user", revision_no: 9 })]));
  const view = await mount(studio, { outputId: OID });
  try {
    await view.flush();
    await view.click(findElements(view.container, (node) => node.tagName === "BUTTON" && node.textContent === "본문 수정")[0]);
    await view.click(buttonByText(view.container, "저장"));
    assert.deepEqual(studio.calls.at(-1), ["edit", "s1__u1", { expectedRevision: 9, paragraphs: ["쓴 본문"] }]);
  } finally { await view.close(); }
});

test("wizard shows chat when completed and reloads after apply", async () => {
  const done = { ...base, mode: "agent", state: "completed", pending_questions: [], requests: [], units: [], revision_no: 9, document: DOCUMENT };
  const studio = fakeStudio([done]);
  let loads = 0;
  const original = studio.authoring.getSession;
  studio.authoring.getSession = async () => { loads += 1; return original(); };
  const ready = { turn_id: `svt-${"b".repeat(32)}`, output_id: OID, base_revision: 9, instruction: "고쳐", state: "ready", reply: "됨", changes: [], error_code: null, applied_revision: null, created_at: "2026-11-10T00:00:00+00:00" };
  studio.listEditTurns = async () => [ready];
  studio.applyEditTurn = async (id, turnId) => { studio.calls.push(["apply", id, turnId]); return { output_id: id, turn_id: turnId, revision_no: 10 }; };
  const view = await mount(studio, { outputId: OID });
  try {
    await view.flush();
    const before = loads;
    await view.click(buttonByText(view.container, "반영"));
    await view.flush();
    assert.deepEqual(studio.calls.find((call) => call[0] === "apply"), ["apply", OID, ready.turn_id]);
    assert.ok(loads > before);
  } finally { await view.close(); }
});

test("wizard hides chat until the document is completed", async () => {
  const studio = fakeStudio([{ ...base, mode: "agent", state: "paused", pause_reason: "user", pending_questions: [], requests: [], units: [], revision_no: 9 }]);
  studio.listEditTurns = async () => [];
  const view = await mount(studio, { outputId: OID });
  try {
    await view.flush();
    assert.equal(findElements(view.container, (n) => n.getAttribute?.("aria-label") === "대화로 수정 입력")[0], undefined);
  } finally { await view.close(); }
});

test("고를 소스가 없을 때 처리 상태에 맞는 안내를 보인다", async () => {
  const session = { ...base, state: "collecting", pending_questions: REQUIRED, requests: [{ request: "select_source", key: "rfp_document" }] };
  const cases = [
    [[], "먼저 제안요청서를 소스로 추가하세요"],
    [[{ sourceVersionId: "a", filename: "a.pdf", ready: false, sourceState: "failed" }], "처리에 실패했습니다"],
    [[{ sourceVersionId: "a", filename: "a.pdf", ready: false, sourceState: "processing" }], "처리하는 중입니다"],
  ];
  for (const [sources, expected] of cases) {
    const view = await mount(fakeStudio([session]), { outputId: OID, sources });
    try {
      await view.flush();
      assert.ok(text(view).includes(expected), expected);
    } finally { await view.close(); }
  }
});

test("고를 소스가 없을 때 문서 종류에 맞는 자료를 추가하라고 한다(S4-03)", async () => {
  for (const [key, expected] of [["rfp_document", "먼저 제안요청서를"], ["base_terms", "먼저 기준 약관을"], ["reference_proposals", "먼저 기존 제안서를"], ["style_references", "먼저 필요한 문서를"]]) {
    const pending = [{ key, question: "소스를 선택해 주세요.", kind: "source_ref", required: true, choices: [] }];
    const view = await mount(fakeStudio([{ ...base, state: "collecting", pending_questions: pending, requests: [] }]), { outputId: OID, sources: [] });
    try {
      await view.flush();
      assert.ok(text(view).includes(expected), `${key}: ${expected}`);
      if (key !== "rfp_document") assert.ok(!text(view).includes("제안요청서"), key);
    } finally { await view.close(); }
  }
});

const RULE_CHECK = { id: "terms_rule_consistency", title: "승인 규칙 사례 대조", status: "done",
  notice: "참고 점검입니다. 규칙 판정은 Daon2 승인 규칙의 시뮬레이션이고, 초안 해석은 모델이 읽은 결과입니다. 최종 판단은 담당자가 합니다.",
  summary: { match: 1, mismatch: 1, no_clause: 1, undetermined: 1 }, packages: [],
  rules: [
    { ruleset_id: "rs-match", revision: 1, name: "동일 규칙", work_package_name: "wp", verdict: "match", section_key: "a", section_title: "제1조", scenarios: [], evidence: [], unanswered: 2, quote_mismatch: false },
    { ruleset_id: "rs-quote", revision: 1, name: "인용 어긋난 규칙", work_package_name: "wp", verdict: "no_clause", section_key: "a", section_title: "제1조", unanswered: 2, quote_mismatch: true,
      scenarios: [{ facts: [{ label: "인용확인조건", value_text: "예" }], daon2: "applies", draft: "not_stated", quote: "", quote_mismatch: true }], evidence: [] },
    { ruleset_id: "rs-none", revision: 1, name: "조항 없는 규칙", work_package_name: "wp", verdict: "no_clause", section_key: null, section_title: null,
      scenarios: [{ facts: [{ label: "숨김조건", value_text: "예" }], daon2: "applies", draft: "not_stated", quote: "", quote_mismatch: false }], evidence: [] },
    { ruleset_id: "rs-undet", revision: 1, name: "판정불가 규칙", work_package_name: "wp", verdict: "undetermined", reason: "미지원 조건", section_key: "a", section_title: "제1조", scenarios: [], evidence: [] },
    { ruleset_id: "rs-mis", revision: 2, name: "엇갈림 규칙", work_package_name: "wp", verdict: "mismatch", section_key: "b", section_title: "제2조",
      scenarios: [{ facts: [{ label: "가입 연령", value_text: "65세 이상" }], daon2: "applies", draft: "not_applies", quote: "65세 이상은 가입할 수 없다", quote_mismatch: false },
        { facts: [{ label: "갱신 횟수", value_text: "3회" }], daon2: "needs_review", draft: "not_stated", quote: "", quote_mismatch: true }],
      evidence: [{ evidence_id: "ev-1", resolved: false },
        { evidence_id: "ev-2", resolved: true, document_id: "doc-1", document_version: "ver-1", block_id: "blk-9", page_no: 3, block_no: 2, html: "<script>x</script>" },
        { evidence_id: "ev-3", resolved: true, document_id: "doc-1", document_version: "ver-1", block_id: "blk-8", page_no: null, block_no: null }] }] };

test("승인 규칙 사례 대조: 불일치를 먼저 보이고 행을 펼치면 사례와 인용·근거가 보이며, 대응 조항 없음은 이름만 보인다", async () => {
  const done = { ...BASE_ONLY, state: "completed", pending_questions: [], requests: [], revision_no: 5, document: { ...TERMS_DOC, checks: [RULE_CHECK] } };
  const view = await mount(fakeStudio([done]), { outputId: OID });
  try {
    await view.flush();
    await view.click(buttonByText(view.container, "점검"));
    const t = text(view);
    for (const needle of ["승인 규칙 사례 대조", "일치 1 · 불일치 1 · 대응 조항 없음 1 · 판정 불가 1", "최종 판단은 담당자가 합니다.",
      "엇갈림 규칙", "가입 연령", "65세 이상", "결론 적용", "결론 미적용", "확인 필요", "초안에 없음", "65세 이상은 가입할 수 없다", "ev-1 (위치 미확인)", "3쪽 2번 블록", "ev-3", "미지원 조건", "제2조",
      "동일 규칙 — 답하지 않은 사례 2개", "인용 어긋난 규칙 — 인용 불일치", "인용확인조건"]) assert.ok(t.includes(needle), needle);
    assert.ok(!t.includes("숨김조건") && !t.includes("<script>") && !t.includes("blk-9") && !t.includes("doc-1"));
    const order = ["엇갈림 규칙", "판정불가 규칙", "동일 규칙", "인용 어긋난 규칙", "조항 없는 규칙"].map((name) => t.indexOf(name));
    assert.ok(order.every((v) => v >= 0) && order.every((v, i) => i === 0 || v > order[i - 1]), order.join());
    const list = findElements(view.container, (n) => n.getAttribute?.("data-rule-list") !== null && n.getAttribute?.("data-rule-list") !== undefined)[0];
    assert.equal(list.style.overflow, "auto");
  } finally { await view.close(); }
});

test("승인 규칙 사례 대조: 건너뛴 점검은 기존 건너뜀 문구로 보인다", async () => {
  const skipped = { id: "terms_rule_consistency", title: "승인 규칙 사례 대조", status: "skipped", reason: "승인 규칙 없음" };
  const done = { ...BASE_ONLY, state: "completed", pending_questions: [], requests: [], revision_no: 5, document: { ...TERMS_DOC, checks: [skipped] } };
  const view = await mount(fakeStudio([done]), { outputId: OID });
  try {
    await view.flush();
    await view.click(buttonByText(view.container, "점검"));
    assert.ok(text(view).includes("점검하지 못했습니다(승인 규칙 없음)"));
  } finally { await view.close(); }
});

// ---- 출력 형식 하나 고르기(WO-N11 ①) ----
const FMT_REVIEW = { ...base, state: "review", pending_questions: [], requests: [], revision_no: 3, output_choices: ["docx", "pptx"],
  requirements: [{ id: "REQ-001", text: "다중 인증", mandatory: true, category: "", refs: [] }],
  plan: { sections: [{ key: "a", title: "1. 사업의 이해", purpose: "", knowledge_refs: [], requirement_ids: ["REQ-001"] }] },
  format_decision: { reason: "template", needs_choice: false, chosen: false }, format_question: null, reference_files: [],
  style_source_version_id: null, template_source_version_id: null };
const FMT_SOURCES = [{ sourceVersionId: "sv-p1", filename: "제안A.pptx", ready: true }, { sourceVersionId: "sv-p2", filename: "제안B.pptx", ready: true },
  { sourceVersionId: "sv-d1", filename: "기준.docx", ready: true }, { sourceVersionId: "sv-tpl", filename: "회사양식.pptx", ready: true }];
const radios = (view) => findElements(view.container, (n) => n.tagName === "INPUT" && reactProps(n).type === "radio");
const radio = (view, label) => radios(view).find((n) => n.parentNode.textContent.trim() === label);
const confirmButton = (view) => buttonByText(view.container, "확정하고 초안 만들기");
const downloadLabels = (view) => findElements(view.container, (n) => n.tagName === "BUTTON" && n.textContent.includes("내려받기")).map((n) => n.textContent.trim());

test("확인 단계 형식은 하나만 고른다", async () => {
  const studio = fakeStudio([FMT_REVIEW]);
  const view = await mount(studio, { outputId: OID, sources: FMT_SOURCES });
  try {
    await view.flush();
    assert.deepEqual(radios(view).map((n) => n.parentNode.textContent.trim()), ["DOCX", "PPTX"]);
    assert.equal(reactProps(radio(view, "DOCX")).checked, true);
    await view.act(async () => reactProps(radio(view, "PPTX")).onChange());
    assert.equal(reactProps(radio(view, "PPTX")).checked, true);
    assert.equal(reactProps(radio(view, "DOCX")).checked, false);
    await view.click(confirmButton(view));
    const [, input] = studio.calls.find((c) => c[0] === "review");
    assert.deepEqual(input.outputFormats, ["pptx"]);
  } finally { await view.close(); }
});

test("학습 문서로 정한 형식이 미리 선택된다", async () => {
  const session = { ...FMT_REVIEW, output_formats: ["pptx"], format_decision: { reason: "pptx", needs_choice: false, chosen: false },
    reference_files: [{ source_version_id: "sv-p1", format: "pptx" }], style_source_version_id: "sv-p1" };
  const view = await mount(fakeStudio([session]), { outputId: OID, sources: FMT_SOURCES });
  try {
    await view.flush();
    assert.equal(reactProps(radio(view, "PPTX")).checked, true);
    assert.equal(reactProps(radio(view, "DOCX")).checked, false);
    assert.ok(text(view).includes("학습 문서 제안A.pptx으로 템플릿을 만듭니다."));
  } finally { await view.close(); }
});

test("섞이면 질문을 보이고 고르기 전에는 확정할 수 없다", async () => {
  const session = { ...FMT_REVIEW, format_decision: { reason: "mixed", needs_choice: true, chosen: false },
    format_question: "학습 문서에 PPTX와 DOCX가 함께 있습니다. 어떤 형식으로 만들까요?",
    reference_files: [{ source_version_id: "sv-p1", format: "pptx" }, { source_version_id: "sv-d1", format: "docx" }] };
  const studio = fakeStudio([session]);
  const view = await mount(studio, { outputId: OID, sources: FMT_SOURCES });
  try {
    await view.flush();
    assert.ok(text(view).includes("학습 문서에 PPTX와 DOCX가 함께 있습니다. 어떤 형식으로 만들까요?"));
    assert.ok(radios(view).every((n) => reactProps(n).checked === false));
    assert.equal(reactProps(confirmButton(view)).disabled, true);
    await view.act(async () => reactProps(radio(view, "DOCX")).onChange());
    assert.equal(reactProps(confirmButton(view)).disabled, false);
    assert.ok(text(view).includes("학습 문서 기준.docx으로 템플릿을 만듭니다."));
    await view.click(confirmButton(view));
    const [, input] = studio.calls.find((c) => c[0] === "review");
    assert.deepEqual(input.outputFormats, ["docx"]);
  } finally { await view.close(); }
});

test("PDF뿐이면 PDF 질문을 보이고 고르기 전에는 확정할 수 없다", async () => {
  const session = { ...FMT_REVIEW, format_decision: { reason: "pdf_only", needs_choice: true, chosen: false },
    format_question: "학습 문서가 PDF뿐입니다. 어떤 형식으로 만들까요?", reference_files: [{ source_version_id: "sv-x", format: "pdf" }] };
  const view = await mount(fakeStudio([session]), { outputId: OID, sources: FMT_SOURCES });
  try {
    await view.flush();
    assert.ok(text(view).includes("학습 문서가 PDF뿐입니다. 어떤 형식으로 만들까요?"));
    assert.equal(reactProps(confirmButton(view)).disabled, true);
  } finally { await view.close(); }
});

test("사용할 모양 표시: 노트북 문서 템플릿, 다른 형식을 고르면 학습 문서", async () => {
  const session = { ...FMT_REVIEW, output_formats: ["pptx"], inputs: { document_template: { source_version_ids: ["sv-tpl"] } },
    format_decision: { reason: "document_template", needs_choice: false, chosen: false }, template_source_version_id: "sv-tpl",
    reference_files: [{ source_version_id: "sv-d1", format: "docx" }] };
  const view = await mount(fakeStudio([session]), { outputId: OID, sources: FMT_SOURCES });
  try {
    await view.flush();
    assert.ok(text(view).includes("문서 템플릿: 회사양식.pptx"));
    await view.act(async () => reactProps(radio(view, "DOCX")).onChange());
    assert.ok(!text(view).includes("문서 템플릿: 회사양식.pptx"));
    assert.ok(text(view).includes("학습 문서 기준.docx으로 템플릿을 만듭니다."));
  } finally { await view.close(); }
});

test("사용할 모양 표시: 같은 형식 학습 문서가 둘이면 고를 수 있고 바꾼 값이 확정에 간다", async () => {
  const session = { ...FMT_REVIEW, output_formats: ["pptx"], format_decision: { reason: "pptx", needs_choice: false, chosen: false },
    reference_files: [{ source_version_id: "sv-p1", format: "pptx" }, { source_version_id: "sv-p2", format: "pptx" }], style_source_version_id: "sv-p1" };
  const studio = fakeStudio([session]);
  const view = await mount(studio, { outputId: OID, sources: FMT_SOURCES });
  try {
    await view.flush();
    const select = findElements(view.container, (n) => n.tagName === "SELECT")[0];
    assert.ok(select);
    assert.deepEqual(findElements(select, (n) => n.tagName === "OPTION").map((n) => n.textContent), ["제안A.pptx", "제안B.pptx"]);
    assert.equal(reactProps(select).value, "sv-p1");
    await view.act(async () => reactProps(select).onChange({ target: { value: "sv-p2" } }));
    await view.click(confirmButton(view));
    const [, input] = studio.calls.find((c) => c[0] === "review");
    assert.deepEqual([input.outputFormats, input.styleSourceVersionId], [["pptx"], "sv-p2"]);
  } finally { await view.close(); }
});

test("사용할 모양 표시: 같은 형식 학습 문서가 없으면 기본 서식", async () => {
  const view = await mount(fakeStudio([FMT_REVIEW]), { outputId: OID, sources: FMT_SOURCES });
  try {
    await view.flush();
    assert.ok(text(view).includes("이 형식의 템플릿·학습 문서가 없어 기본 서식으로 만듭니다."));
    assert.equal(findElements(view.container, (n) => n.tagName === "SELECT").length, 0);
  } finally { await view.close(); }
});

test("예전 세션(형식 결정 없음)은 저장된 첫 형식을 고른 채 막지 않는다", async () => {
  const { format_decision: _d, format_question: _q, reference_files: _r, ...legacy } = FMT_REVIEW;
  const studio = fakeStudio([{ ...legacy, output_formats: ["pptx", "docx"] }]);
  const view = await mount(studio, { outputId: OID, sources: FMT_SOURCES });
  try {
    await view.flush();
    assert.equal(reactProps(radio(view, "PPTX")).checked, true);
    assert.equal(reactProps(confirmButton(view)).disabled, false);
    await view.click(confirmButton(view));
    const [, input] = studio.calls.find((c) => c[0] === "review");
    assert.deepEqual(input.outputFormats, ["pptx"]);
  } finally { await view.close(); }
});

test("완료 화면은 고른 형식 버튼 하나만", async () => {
  const done = { ...base, state: "completed", pending_questions: [], requests: [], revision_no: 5, document: DOCUMENT, output_formats: ["pptx"], output_choices: ["docx", "pptx"] };
  const studio = fakeStudio([done]);
  const view = await mount(studio, { outputId: OID });
  try {
    await view.flush();
    assert.deepEqual(downloadLabels(view), ["PPTX 내려받기"]);
    await view.click(buttonByText(view.container, "PPTX 내려받기"));
    assert.deepEqual(studio.calls.at(-1), ["download", OID, "pptx"]);
  } finally { await view.close(); }
});

test("예전 문서는 저장된 형식 모두", async () => {
  const done = { ...base, state: "completed", pending_questions: [], requests: [], revision_no: 5, document: DOCUMENT, output_formats: ["docx", "pptx"], output_choices: ["docx", "pptx"] };
  const view = await mount(fakeStudio([done]), { outputId: OID });
  try {
    await view.flush();
    assert.deepEqual(downloadLabels(view), ["DOCX 내려받기", "PPTX 내려받기"]);
  } finally { await view.close(); }
});

// ---- 노트북 문서 템플릿 질문(WO-N11 ① 최종 검토) ----
const TEMPLATE_Q = { key: "document_template", kind: "source_ref", question: "문서 템플릿 파일이 있으면 노트북에서 선택해 주세요.", required: false, max_sources: 1, choices: [] };
const TEMPLATE_SOURCES = [{ sourceVersionId: "sv-pdf", filename: "공고.pdf", ready: true }, { sourceVersionId: "sv-txt", filename: "메모.txt", ready: true },
  { sourceVersionId: "sv-ppt", filename: "회사양식.PPTX", ready: true }, { sourceVersionId: "sv-doc", filename: "양식.docx", ready: true }];
const templateSession = { ...base, state: "collecting", pending_questions: [TEMPLATE_Q], requests: [] };

test("문서 템플릿 질문에는 PPTX·DOCX 소스만 보인다", async () => {
  const view = await mount(fakeStudio([templateSession]), { outputId: OID, sources: TEMPLATE_SOURCES });
  try {
    await view.flush();
    const labels = findElements(view.container, (n) => n.tagName === "INPUT" && reactProps(n).name === "document_template").map((n) => n.parentNode.textContent.trim());
    assert.deepEqual(labels, ["회사양식.PPTX", "양식.docx"]);
    assert.ok(!text(view).includes("공고.pdf"));
    assert.ok(!text(view).includes("메모.txt"));
  } finally { await view.close(); }
});

test("PPTX·DOCX 소스가 없으면 안내하고 건너뛸 수 있다", async () => {
  const studio = fakeStudio([templateSession, { ...templateSession, state: "analyzing", pending_questions: [] }]);
  const view = await mount(studio, { outputId: OID, sources: TEMPLATE_SOURCES.slice(0, 2) });
  try {
    await view.flush();
    assert.ok(text(view).includes("노트북에 PPTX·DOCX 문서 템플릿이 없습니다."));
    assert.equal(findElements(view.container, (n) => n.tagName === "INPUT" && reactProps(n).name === "document_template").length, 0);
    await view.click(buttonByText(view.container, "나머지 건너뛰기"));
    const [, input] = studio.calls.find(([action]) => action === "answer");
    assert.deepEqual([input.answers, input.skipRemaining], [[{ key: "document_template", skip: true }], true]);
  } finally { await view.close(); }
});

test("문서 템플릿을 고른 뒤 건너뛰면 고른 값을 보내지 않고 건너뜀만 보낸다", async () => {
  const studio = fakeStudio([templateSession, { ...templateSession, state: "analyzing", pending_questions: [] }]);
  const view = await mount(studio, { outputId: OID, sources: TEMPLATE_SOURCES });
  try {
    await view.flush();
    const pick = findElements(view.container, (n) => n.tagName === "INPUT" && reactProps(n).name === "document_template")[0];
    await view.act(async () => reactProps(pick).onChange());
    await view.click(buttonByText(view.container, "나머지 건너뛰기"));
    const [, input] = studio.calls.find(([action]) => action === "answer");
    assert.deepEqual(input.answers, [{ key: "document_template", skip: true }]);
  } finally { await view.close(); }
});

// ---- 템플릿 파일(.potx·.dotx) 소스(WO-N11 ③-0 작업 2) ----
const TEMPLATE_FILE_SOURCES = [...TEMPLATE_SOURCES, { sourceVersionId: "sv-potx", filename: "회사양식.POTX", ready: true },
  { sourceVersionId: "sv-dotx", filename: "보고 양식.dotx", ready: true }];

test("문서 템플릿 질문에는 .potx·.dotx 소스도 나온다", async () => {
  const view = await mount(fakeStudio([templateSession]), { outputId: OID, sources: TEMPLATE_FILE_SOURCES });
  try {
    await view.flush();
    const labels = findElements(view.container, (n) => n.tagName === "INPUT" && reactProps(n).name === "document_template").map((n) => n.parentNode.textContent.trim());
    assert.deepEqual(labels, ["회사양식.PPTX", "양식.docx", "회사양식.POTX", "보고 양식.dotx"]);
  } finally { await view.close(); }
});

test("템플릿 파일(.potx·.dotx)은 학습 문서 질문에 나오지 않는다", async () => {
  const STYLE_Q = { key: "style_references", kind: "source_ref", question: "학습 문서를 고르세요.", required: false, choices: [] };
  const view = await mount(fakeStudio([{ ...base, state: "collecting", pending_questions: [STYLE_Q], requests: [] }]),
    { outputId: OID, sources: TEMPLATE_FILE_SOURCES });
  try {
    await view.flush();
    const labels = findElements(view.container, (n) => n.tagName === "INPUT" && reactProps(n).name === "style_references").map((n) => n.parentNode.textContent.trim());
    assert.deepEqual(labels, ["공고.pdf", "메모.txt", "회사양식.PPTX", "양식.docx"]);
  } finally { await view.close(); }
});

test("준비된 소스가 템플릿 파일뿐이면 다른 소스 질문에 빈 목록 안내가 보인다", async () => {
  const STYLE_Q = { key: "style_references", kind: "source_ref", question: "학습 문서를 고르세요.", required: false, choices: [] };
  const only = [{ sourceVersionId: "sv-potx", filename: "회사양식.potx", ready: true }, { sourceVersionId: "sv-dotx", filename: "양식.DOTX", ready: true }];
  const view = await mount(fakeStudio([{ ...base, state: "collecting", pending_questions: [STYLE_Q], requests: [] }]), { outputId: OID, sources: only });
  try {
    await view.flush();
    assert.equal(findElements(view.container, (n) => n.tagName === "INPUT" && reactProps(n).name === "style_references").length, 0);
    assert.ok(text(view).includes("노트북에 템플릿 파일(.potx·.dotx)만 있습니다."));
  } finally { await view.close(); }
});

// 쓸 템플릿(WO-N11 ③-0): 서버가 정한 template_choice와 같은 형식의 선택 목록(template_options)
const CHOICE_REVIEW = { ...FMT_REVIEW, output_formats: ["pptx"], format_decision: { reason: "pptx", needs_choice: false, chosen: false },
  reference_files: [{ source_version_id: "sv-p1", format: "pptx" }], style_source_version_id: "sv-p1",
  template_choice: { origin: "saved", format: "pptx", template_id: `dt-${"a".repeat(32)}`, source_version_id: "sv-p1", name: "보고서 기반 템플릿" },
  template_options: [
    { template_id: `dt-${"b".repeat(32)}`, name: "회사 서식", origin: "org" },
    { template_id: `dt-${"a".repeat(32)}`, name: "보고서 기반 템플릿", origin: "saved" },
    { template_id: "none", name: "고정 서식", origin: "none" },
  ] };

test("확인 단계 사용할 템플릿: 이름과 출처를 보이고, 같은 형식 목록에서 바꾸면 확정에 templateId가 간다", async () => {
  const studio = fakeStudio([CHOICE_REVIEW]);
  const view = await mount(studio, { outputId: OID, sources: FMT_SOURCES });
  try {
    await view.flush();
    assert.ok(text(view).includes("사용할 템플릿: 보고서 기반 템플릿 (학습 문서로 만든 템플릿)"), text(view));
    const select = findElements(view.container, (n) => n.tagName === "SELECT").at(-1);
    assert.deepEqual(findElements(select, (n) => n.tagName === "OPTION").map((n) => n.textContent),
      ["회사 서식 (조직 템플릿)", "보고서 기반 템플릿 (학습 문서로 만든 템플릿)", "고정 서식 (고정 서식)"]);
    assert.equal(reactProps(select).value, `dt-${"a".repeat(32)}`);
    await view.act(async () => reactProps(select).onChange({ target: { value: `dt-${"b".repeat(32)}` } }));
    assert.ok(text(view).includes("사용할 템플릿: 회사 서식 (조직 템플릿)"));
    await view.click(confirmButton(view));
    const [, input] = studio.calls.find((c) => c[0] === "review");
    assert.equal(input.templateId, `dt-${"b".repeat(32)}`);
    assert.deepEqual(input.outputFormats, ["pptx"]);
  } finally { await view.close(); }
});

test("확인 단계 사용할 템플릿: 바꾸지 않으면 templateId를 보내지 않고, 다른 형식을 고르면 표시하지 않는다", async () => {
  const studio = fakeStudio([CHOICE_REVIEW]);
  const view = await mount(studio, { outputId: OID, sources: FMT_SOURCES });
  try {
    await view.flush();
    await view.act(async () => reactProps(radio(view, "DOCX")).onChange());
    assert.equal(text(view).includes("사용할 템플릿:"), false);
    await view.act(async () => reactProps(radio(view, "PPTX")).onChange());
    await view.click(confirmButton(view));
    const [, input] = studio.calls.find((c) => c[0] === "review");
    assert.equal("templateId" in input, false);
  } finally { await view.close(); }
});

test("템플릿을 쓰지 못한 경고는 실제로 쓴 템플릿 이름으로 보인다", async () => {
  const done = { ...base, state: "completed", document: DOCUMENT, analysis_warnings: ["TEMPLATE_UNAVAILABLE"],
    template_choice: { origin: "none", format: "docx", template_id: null, source_version_id: null, name: "고정 서식" } };
  const view = await mount(fakeStudio([done]), { outputId: OID });
  try {
    await view.flush();
    assert.ok(text(view).includes("문서 템플릿을 쓰지 못해 고정 서식(으)로 만들었습니다."), text(view));
  } finally { await view.close(); }
});

// ---- 확인 단계 목차 편집 칸·목표 분량·예상(WO-N12 작업 11) ----
const NO_EXCLUDES = { cover: false, toc: false, divider: false };
const OUTLINE = [{ key: "o1", level: 1, title: "Ⅰ. 사업 이해", pages: null, source: "rfp" }, { key: "o2", level: 2, title: "1. 배경", pages: null, source: "rfp" },
  { key: "o3", level: 2, title: "2. 목표", pages: 4, source: "file" }, { key: "o4", level: 1, title: "Ⅱ. 수행 방안", pages: null, source: "default" }];
const OUTLINE_META = { origin: "rfp", page_limit: 20, excludes: NO_EXCLUDES, rfp_outline: [], warnings: [], next_key: 5, requirements_for: null };
// PPT 목표 20: 고정 4(표지 1 + 목차 1 + 장 구분 2), 정한 4, 남은 12를 o2·o4에 6·6.
const OUTLINE_REVIEW = { ...base, mode: "agent", state: "review", pending_questions: [], requests: [], revision_no: 3, output_choices: ["docx", "pptx"], output_formats: ["pptx"],
  requirements: [{ id: "REQ-001", text: "다중 인증", mandatory: true, category: "", refs: [] }],
  plan: { sections: [{ key: "o1", title: "Ⅰ. 사업 이해", purpose: "", knowledge_refs: [], requirement_ids: [] }, { key: "o4", title: "Ⅱ. 수행 방안", purpose: "", knowledge_refs: [], requirement_ids: [] }] },
  units: [], target_pages: null, outline: OUTLINE, outline_meta: OUTLINE_META, outline_alloc: null,
  outline_estimate: { pages: 20, units: 3, calls: 15, minutes: 5, format: "pptx", unit_label: "장", target_pages: 20, requested_pages: 20, raised: false, alloc: { o2: 6, o3: 4, o4: 6 } } };
const byLabel = (view, label) => findElements(view.container, (n) => n.getAttribute?.("aria-label") === label)[0];
const targetInput = (view) => findElements(view.container, (n) => n.tagName === "INPUT" && String(n.getAttribute?.("aria-label") ?? "").startsWith("목표 분량"))[0];
const typeInto = (view, node, value) => view.act(async () => reactProps(node).onChange({ target: { value } }));
const outlineRows = (view) => findElements(view.container, (n) => n.tagName === "TR" && n.getAttribute?.("data-outline-row") !== null);
const rowAttr = (view, name) => outlineRows(view).map((row) => row.getAttribute(name));

test("목차 편집 칸: 출처·합계/목표·버튼", async () => {
  const session = { ...OUTLINE_REVIEW, outline_meta: { ...OUTLINE_META, warnings: ["RFP_OUTLINE_NOT_FOUND"] } };
  const view = await mount(fakeStudio([session]), { outputId: OID });
  try {
    await view.flush();
    assert.ok(text(view).includes("합계 8장 / 목표 20장"), text(view));
    assert.ok(!text(view).includes("작성 계획"), "목차 세션은 예전 계획 목록 대신 목차 편집 칸");
    assert.deepEqual(rowAttr(view, "data-source-label"), ["RFP", "RFP", "목차 파일", "기본"]);
    assert.ok(text(view).includes("제안요청서에서 목차를 찾지 못해"));
    assert.deepEqual(rowAttr(view, "data-level"), ["1", "2", "2", "1"]);
    // 쪽수를 비운 칸은 나누기 미리보기를 흐리게(placeholder) 보인다.
    assert.equal(reactProps(byLabel(view, "1. 배경 쪽수")).placeholder, "6");
    assert.equal(reactProps(byLabel(view, "1. 배경 쪽수")).value, "");
    assert.equal(reactProps(byLabel(view, "2. 목표 쪽수")).value, "4");
    for (const label of ["1. 배경 위로", "1. 배경 아래로", "1. 배경 들여쓰기", "1. 배경 내어쓰기", "1. 배경 아래에 추가", "1. 배경 삭제"]) assert.ok(byLabel(view, label), label);
    assert.equal(byLabel(view, "1. 배경 위로").disabled, true, "첫 하위는 위로 못 감");
    assert.equal(byLabel(view, "Ⅰ. 사업 이해 들여쓰기").disabled, true);
    await view.click(byLabel(view, "2. 목표 위로"));
    assert.deepEqual(rowAttr(view, "data-title"), ["Ⅰ. 사업 이해", "2. 목표", "1. 배경", "Ⅱ. 수행 방안"]);
    await view.click(byLabel(view, "Ⅰ. 사업 이해 아래에 추가"));
    assert.deepEqual(rowAttr(view, "data-title"), ["Ⅰ. 사업 이해", "2. 목표", "1. 배경", "새 항목", "Ⅱ. 수행 방안"]);
    assert.equal(outlineRows(view)[3].getAttribute("data-source-label"), "작성자");
    await view.click(byLabel(view, "새 항목 들여쓰기"));
    assert.equal(outlineRows(view)[3].getAttribute("data-level"), "2");
    await view.click(byLabel(view, "Ⅰ. 사업 이해 삭제"));
    assert.deepEqual(rowAttr(view, "data-title"), ["Ⅱ. 수행 방안"]);
    assert.equal(byLabel(view, "Ⅱ. 수행 방안 삭제").disabled, true, "마지막 항목은 지울 수 없다");
    // 창 안 스크롤: 목차 표는 높이 제한 + overflow:auto 칸 안에 있다.
    assert.equal(findElements(view.container, (n) => n.getAttribute?.("class") === "studio-outline-editor__scroll").length, 1);
    const { readFile } = await import("node:fs/promises");
    const css = await readFile(path.resolve(import.meta.dirname, "../../packages/ui/src/studio-panel.css"), "utf8");
    assert.match(css, /\.studio-outline-editor__scroll\s*\{[^}]*max-height:[^}]*overflow:\s*auto/u);
    assert.match(css, /\.studio-outline-editor__title\s*\{[^}]*min-width:\s*180px/u, "항목 이름이 보일 폭");
  } finally { await view.close(); }
});

test("확정 때 outline·targetPages 보냄", async () => {
  const studio = fakeStudio([OUTLINE_REVIEW]);
  const view = await mount(studio, { outputId: OID });
  try {
    await view.flush();
    await typeInto(view, byLabel(view, "2번 항목 이름, 2단계"), "1. 추진 배경");
    assert.ok(byLabel(view, "2번 항목 이름, 2단계"), "이름 칸 라벨은 입력 중 바뀌지 않는다");
    await typeInto(view, byLabel(view, "Ⅱ. 수행 방안 쪽수"), "5");
    await typeInto(view, targetInput(view), "24");
    await view.click(byLabel(view, "2. 목표 아래에 추가"));
    await view.click(buttonByText(view.container, "확정하고 초안 만들기"));
    const [, input] = studio.calls.find((c) => c[0] === "review");
    assert.equal(input.confirm, true);
    assert.equal(input.targetPages, 24);
    assert.equal("planSections" in input, false, "목차 세션은 plan_sections 대신 outline");
    assert.deepEqual(input.outputFormats, ["pptx"]);
    assert.deepEqual(input.outline, [OUTLINE[0], { ...OUTLINE[1], title: "1. 추진 배경" }, OUTLINE[2], { level: 2, title: "새 항목", pages: null, source: "user" }, { ...OUTLINE[3], pages: 5 }]);
  } finally { await view.close(); }
});

test("RFP 쪽수 제한이 목표 기본값", async () => {
  let view = await mount(fakeStudio([OUTLINE_REVIEW]), { outputId: OID });
  try {
    await view.flush();
    assert.equal(reactProps(targetInput(view)).value, "20");
    assert.equal(String(reactProps(targetInput(view)).max), "300");
    // 칸을 비우면 자리 글자는 실제로 쓰일 목표(RFP 쪽수 제한)와 같다.
    await typeInto(view, targetInput(view), "");
    assert.equal(reactProps(targetInput(view)).placeholder, "20");
  } finally { await view.close(); }
  // Ruling 10: 저장된 목표가 있으면 RFP 값이 덮지 않는다(작성자 지정 우선, 서버와 같음).
  const kept = fakeStudio([{ ...OUTLINE_REVIEW, target_pages: 30, outline_estimate: { ...OUTLINE_REVIEW.outline_estimate, requested_pages: 30 } }]);
  view = await mount(kept, { outputId: OID });
  try {
    await view.flush();
    assert.equal(reactProps(targetInput(view)).value, "30");
    await view.click(buttonByText(view.container, "확정하고 초안 만들기"));
    assert.equal(kept.calls.find((c) => c[0] === "review")[1].targetPages, 30);
  } finally { await view.close(); }
  view = await mount(fakeStudio([{ ...OUTLINE_REVIEW, target_pages: 30, outline_meta: { ...OUTLINE_META, page_limit: null }, outline_estimate: null }]), { outputId: OID });
  try {
    await view.flush();
    assert.equal(reactProps(targetInput(view)).value, "30");
  } finally { await view.close(); }
  // 둘 다 없으면 칸은 비우고 합계(기본 나누기, PPT 잎마다 3장)를 보이며 targetPages를 보내지 않는다.
  const studio = fakeStudio([{ ...OUTLINE_REVIEW, outline_meta: { ...OUTLINE_META, page_limit: null }, outline_estimate: null }]);
  view = await mount(studio, { outputId: OID });
  try {
    await view.flush();
    assert.equal(reactProps(targetInput(view)).value, "");
    assert.equal(reactProps(targetInput(view)).placeholder, String(4 + 3 + 4 + 3));
    await typeInto(view, targetInput(view), "301");
    assert.ok(text(view).includes("목표 분량은 1부터 300 사이의 숫자로 입력해 주세요."));
    assert.equal(buttonByText(view.container, "확정하고 초안 만들기").disabled, true);
    await typeInto(view, targetInput(view), "");
    await view.click(buttonByText(view.container, "확정하고 초안 만들기"));
    const [, input] = studio.calls.find((c) => c[0] === "review");
    assert.equal("targetPages" in input, false);
  } finally { await view.close(); }
});

test("예상 문구(PPT 장·워드 쪽)", async () => {
  const view = await mount(fakeStudio([OUTLINE_REVIEW]), { outputId: OID });
  try {
    await view.flush();
    assert.ok(text(view).includes("장표 20장, 예상 모델 호출 약 15회, 예상 시간 약 5분"), text(view));
    await view.act(async () => reactProps(radio(view, "DOCX")).onChange());
    // 워드 목표 20: 고정 2(표지 1 + 목차 1), 정한 4, 남은 14를 7·7. 1쪽 = 1,000자라 부분 3 + 2 + 3 = 8, 호출 16, 단위 40초 × 8 = 320초.
    assert.ok(text(view).includes("합계 6쪽 / 목표 20쪽"), text(view));
    assert.ok(text(view).includes("20쪽, 예상 모델 호출 약 16회, 예상 시간 약 6분"), text(view));
    assert.ok(!text(view).includes("장표 20장"));
  } finally { await view.close(); }
});

test("정한 쪽수 합이 목표보다 크면 올린 목표를 안내한다", async () => {
  const view = await mount(fakeStudio([OUTLINE_REVIEW]), { outputId: OID });
  try {
    await view.flush();
    assert.ok(!text(view).includes("목표를"));
    await typeInto(view, targetInput(view), "5");
    // 고정 4 + 정한 4 + 남은 잎 2개 최소 1장씩 = 10
    assert.ok(text(view).includes("정한 쪽수 합이 목표보다 커서 목표를 10장으로 맞췄습니다."), text(view));
  } finally { await view.close(); }
  const bigger = OUTLINE.map((row) => (row.title === "Ⅱ. 수행 방안" ? { ...row, pages: 40 } : row));
  const raised = { ...OUTLINE_REVIEW, target_pages: 30, outline: bigger,
    outline_estimate: { ...OUTLINE_REVIEW.outline_estimate, target_pages: 49, requested_pages: 30, raised: true, alloc: { o2: 1, o3: 4, o4: 40 } } };
  const again = await mount(fakeStudio([raised]), { outputId: OID });
  try {
    await again.flush();
    assert.ok(text(again).includes("정한 쪽수 합이 목표보다 커서 목표를 49장으로 맞췄습니다."), text(again));
  } finally { await again.close(); }
});

test("목차 편집 칸 접근성: 단계 알림·옮긴 뒤 포커스 유지", async () => {
  const view = await mount(fakeStudio([OUTLINE_REVIEW]), { outputId: OID });
  try {
    await view.flush();
    assert.ok(byLabel(view, "1번 항목 이름, 1단계"));
    assert.ok(byLabel(view, "3번 항목 이름, 2단계"));
    await view.click(byLabel(view, "2. 목표 위로"));
    // 맨 위가 되어 위로 버튼이 잠기면 같은 행의 다른 버튼으로 포커스가 간다.
    assert.equal(globalThis.document.activeElement.getAttribute("aria-label"), "2. 목표 아래로");
    await view.click(byLabel(view, "2. 목표 아래로"));
    assert.equal(globalThis.document.activeElement.getAttribute("aria-label"), "2. 목표 위로");
    // 지우면 그 자리에 온 다음 행의 같은 버튼으로.
    await view.click(byLabel(view, "1. 배경 삭제"));
    assert.equal(globalThis.document.activeElement.getAttribute("aria-label"), "2. 목표 삭제");
    await view.click(byLabel(view, "Ⅱ. 수행 방안 삭제"));
    assert.equal(globalThis.document.activeElement.getAttribute("aria-label"), "2. 목표 삭제", "마지막 행을 지우면 앞 행으로");
  } finally { await view.close(); }
});

test("범위 밖 쪽수는 버리지 않고 안내하며 확정을 막는다", async () => {
  const studio = fakeStudio([OUTLINE_REVIEW]);
  const view = await mount(studio, { outputId: OID });
  try {
    await view.flush();
    await typeInto(view, byLabel(view, "1. 배경 쪽수"), "301");
    assert.equal(reactProps(byLabel(view, "1. 배경 쪽수")).value, "301");
    assert.equal(byLabel(view, "1. 배경 쪽수").getAttribute("aria-invalid"), "true");
    assert.ok(text(view).includes("쪽수는 1부터 300 사이의 숫자로 넣어 주세요."));
    assert.equal(buttonByText(view.container, "확정하고 초안 만들기").disabled, true);
    await typeInto(view, byLabel(view, "1. 배경 쪽수"), "3");
    assert.ok(!text(view).includes("쪽수는 1부터 300 사이의 숫자로 넣어 주세요."));
    await view.click(buttonByText(view.container, "확정하고 초안 만들기"));
    assert.equal(studio.calls.find((c) => c[0] === "review")[1].outline[1].pages, 3);
  } finally { await view.close(); }
});

test("항목이 400개면 더 추가할 수 없다", async () => {
  const many = Array.from({ length: 400 }, (_, i) => ({ key: `o${i + 1}`, level: 1, title: `장 ${i + 1}`, pages: 1, source: "rfp" }));
  const view = await mount(fakeStudio([{ ...OUTLINE_REVIEW, outline: many, outline_meta: { ...OUTLINE_META, next_key: 401 }, outline_estimate: null }]), { outputId: OID });
  try {
    await view.flush();
    assert.equal(byLabel(view, "장 1 아래에 추가").disabled, true);
    assert.ok(text(view).includes("목차 항목은 400개까지 넣을 수 있습니다."));
    await view.click(byLabel(view, "장 400 삭제"));
    assert.equal(byLabel(view, "장 1 아래에 추가").disabled, false);
    assert.ok(!text(view).includes("목차 항목은 400개까지 넣을 수 있습니다."));
  } finally { await view.close(); }
});

test("다시 열면 쪽수 미리보기는 서버 나누기(outline_estimate.alloc)를 쓴다", async () => {
  const session = { ...OUTLINE_REVIEW, outline_alloc: { o2: 1, o3: 1, o4: 1 }, outline_estimate: { ...OUTLINE_REVIEW.outline_estimate, alloc: { o2: 7, o3: 4, o4: 5 } } };
  const view = await mount(fakeStudio([session]), { outputId: OID });
  try {
    await view.flush();
    assert.equal(reactProps(byLabel(view, "1. 배경 쪽수")).placeholder, "7");
    await typeInto(view, byLabel(view, "2. 목표 쪽수"), "2");
    // 고치면 화면에서 다시 나눈다: 본문 16 - 정한 2 = 14 → 7·7
    assert.equal(reactProps(byLabel(view, "1. 배경 쪽수")).placeholder, "7");
    assert.equal(reactProps(byLabel(view, "Ⅱ. 수행 방안 쪽수")).placeholder, "7");
  } finally { await view.close(); }
});

test("근거 원문이 짧아 서버가 분량을 줄였으면 확인 단계에 알린다(F8-06)", async () => {
  const thin = { ...OUTLINE_REVIEW, output_formats: ["docx"], outline_meta: { ...OUTLINE_META, page_limit: null, source_chars: 1150 },
    outline_estimate: { ...OUTLINE_REVIEW.outline_estimate, format: "docx", unit_label: "쪽", pages: 5, target_pages: 18, requested_pages: null,
      alloc: { o2: 6, o3: 4, o4: 6 }, source_limited: true, source_chars: 1150 } };
  const view = await mount(fakeStudio([thin]), { outputId: OID });
  try {
    await view.flush();
    const text = view.container.textContent;
    assert.match(text, /근거 자료가 짧아\(약 1,150자\) 기본 분량을 약 5쪽으로 줄여 씁니다/u);
  } finally { await view.close(); }
  const full = await mount(fakeStudio([OUTLINE_REVIEW]), { outputId: OID });
  try {
    await full.flush();
    assert.doesNotMatch(full.container.textContent, /근거 자료가 짧아/u);
  } finally { await full.close(); }
});

test("예전 세션은 예전 계획 목록", async () => {
  const legacy = { ...OUTLINE_REVIEW, outline: null, outline_meta: null, outline_estimate: null };
  const studio = fakeStudio([legacy]);
  const view = await mount(studio, { outputId: OID });
  try {
    await view.flush();
    assert.ok(text(view).includes("작성 계획"));
    assert.ok(!text(view).includes("합계"));
    assert.equal(outlineRows(view).length, 0);
    await view.click(buttonByText(view.container, "확정하고 초안 만들기"));
    const [, input] = studio.calls.find((c) => c[0] === "review");
    assert.deepEqual(input.planSections.map((s) => s.key), ["o1", "o4"]);
    assert.equal("outline" in input, false);
  } finally { await view.close(); }
});

test("시작 화면에 목표 분량 선택 없음", async () => {
  const studio = fakeStudio([{ ...base, state: "collecting", pending_questions: REQUIRED }]);
  const view = await mount(studio);
  try {
    await view.flush();
    assert.equal(findElements(view.container, (node) => node.tagName === "SELECT").length, 0);
    assert.equal(findElements(view.container, (node) => node.tagName === "INPUT" && reactProps(node).type === "number").length, 0);
    assert.ok(!text(view).includes("목표 분량"));
    assert.ok(!text(view).includes("최대 70쪽"));
    await view.click(buttonByText(view.container, "시작"));
    assert.deepEqual(studio.calls[0], ["create", { templateId: "rfp_response_proposal" }]);
  } finally { await view.close(); }
});

test("목차 세션이 아니면 목표 1~70", async () => {
  const legacy = { ...FMT_REVIEW, target_pages: null };
  const studio = fakeStudio([legacy]);
  const view = await mount(studio, { outputId: OID });
  try {
    await view.flush();
    assert.ok(targetInput(view));
    assert.equal(String(reactProps(targetInput(view)).min), "1");
    assert.equal(String(reactProps(targetInput(view)).max), "70");
    assert.equal(reactProps(targetInput(view)).value, "");
    for (const bad of ["0", "71", "12.5", "abc"]) {
      await typeInto(view, targetInput(view), bad);
      assert.ok(text(view).includes("1부터 70 사이의 숫자를 입력해 주세요."), bad);
      assert.equal(confirmButton(view).disabled, true, bad);
    }
    await typeInto(view, targetInput(view), "40");
    assert.ok(!text(view).includes("1부터 70 사이의 숫자를 입력해 주세요."));
    await view.click(confirmButton(view));
    const [, input] = studio.calls.find((c) => c[0] === "review");
    assert.equal(input.targetPages, 40);
  } finally { await view.close(); }
  const kept = await mount(fakeStudio([{ ...FMT_REVIEW, target_pages: 30 }]), { outputId: OID });
  try {
    await kept.flush();
    assert.equal(reactProps(targetInput(kept)).value, "30");
  } finally { await kept.close(); }
});

// WO-N12 작업 12: 작성 중 목차 트리·다시 쓰기·점검 탭
const TREE_OUTLINE = [...OUTLINE, { key: "o5", level: 1, title: "Ⅲ. 사업 관리", pages: null, source: "rfp" }];
const slideRow = (slide_no, headline, status, flags = []) => ({ slide_no, headline, type: "text", purpose: "", needs: "", status, slide: status === "pending" ? null : {}, flags });
const TREE_UNITS = [
  { key: "o1__u200", outline_key: "o2", section_key: "o1", title: "1. 배경", status: "done", locked: false, target_slides: 2, paragraphs: [],
    slides: [slideRow(1, "배경은 이렇게 바뀌었다", "done"), slideRow(2, "현장 요구가 커졌다", "done")] },
  { key: "o1__u300", outline_key: "o3", section_key: "o1", title: "2. 목표", status: "flagged", locked: false, target_slides: 2, paragraphs: [],
    slides: [slideRow(1, "목표는 세 가지다", "done"), slideRow(2, "성과를 30% 높인다", "flagged", ["ANCHOR_MISMATCH"])] },
  { key: "o4__u400", outline_key: "o4", section_key: "o4", title: "Ⅱ. 수행 방안", status: "pending", locked: false, target_slides: 2, paragraphs: [],
    slides: [slideRow(1, "단계별로 수행한다", "done"), slideRow(2, "수행 체계를 갖춘다", "pending")] },
  { key: "o5__u500", outline_key: "o5", section_key: "o5", title: "Ⅲ. 사업 관리", status: "pending", locked: false, target_slides: 2, paragraphs: [], slides: [] },
];
const PROGRESS_TEXT = "Ⅱ 수행 방안 · 장표 1/2 · 전체 5/8 · 남은 약 2분";
const treeSession = (state, extra = {}) => ({ ...base, mode: "agent", state, output_formats: ["pptx"], units: TREE_UNITS, outline: TREE_OUTLINE,
  outline_meta: OUTLINE_META, outline_alloc: { o2: 2, o3: 2, o4: 2, o5: 2 }, target_pages: 14, pause_requested: false, pause_reason: null,
  progress: { text: PROGRESS_TEXT, done: 5, total: 8, eta_minutes: 2, recent_seconds: [30] }, ...extra });
const leafStates = (view) => Object.fromEntries(findElements(view.container, (n) => typeof n.getAttribute?.("data-outline-leaf") === "string")
  .map((n) => [n.getAttribute("data-outline-leaf"), n.getAttribute("data-leaf-state")]));

test("목차 트리 진행 문구와 잎 상태", async () => {
  const view = await mount(withControls(fakeStudio([treeSession("generating", { job_status: "generating" })])), { outputId: OID });
  try {
    await view.flush();
    assert.ok(text(view).includes(PROGRESS_TEXT), "서버 진행 문구를 그대로 보인다");
    assert.deepEqual(leafStates(view), { o2: "done", o3: "flagged", o4: "writing", o5: "pending" });
    for (const label of ["완료", "확인 필요", "작성 중", "대기"]) assert.ok(text(view).includes(label), label);
    assert.ok(!text(view).includes("소목차 완료"), "목차 세션은 예전 소목차 진행 대신 트리");
    // 1단계 항목 아래에 2단계 잎을 묶는다.
    const group = findElements(view.container, (n) => n.getAttribute?.("data-outline-group") === "o1")[0];
    assert.ok(group && group.textContent.includes("1. 배경") && group.textContent.includes("2. 목표") && !group.textContent.includes("Ⅱ. 수행 방안"));
    // PPT 잎은 장표 목록(번호·헤드라인·상태).
    assert.ok(text(view).includes("성과를 30% 높인다"));
    // 화면 읽기 프로그램: 진행 문구는 알림 영역에 넣지 않고, 잎이 끝날 때만 바뀌는 짧은 알림을 둔다.
    const live = findElements(view.container, (n) => n.getAttribute?.("role") === "status" || typeof n.getAttribute?.("aria-live") === "string");
    assert.ok(!live.some((n) => n.textContent.includes(PROGRESS_TEXT)), "진행 문구는 자주 바뀌므로 알림 영역 밖");
    assert.ok(live.some((n) => n.textContent.includes("4개 항목 중 2개 끝남")));
    // 작성 중에는 다시 쓰기·다시 기획·목차 바꾸기가 없다.
    assert.equal(findElements(view.container, (n) => n.tagName === "BUTTON" && /다시 쓰기|다시 기획|목차 바꾸기/u.test(n.textContent)).length, 0);
  } finally { await view.close(); }
});

test("PPT 잎 장표 목록과 다시 쓰기(slideNo)", async () => {
  const studio = withControls(fakeStudio([treeSession("paused", { pause_reason: "user", revision_no: 9 })]));
  const view = await mount(studio, { outputId: OID });
  try {
    await view.flush();
    assert.ok(byLabel(view, "2번 장표 다시 쓰기: 성과를 30% 높인다"));
    assert.equal(byLabel(view, "2번 장표 다시 쓰기: 수행 체계를 갖춘다"), undefined, "아직 쓰지 않은 장표는 다시 쓰기 없음");
    await view.click(byLabel(view, "2번 장표 다시 쓰기: 성과를 30% 높인다"));
    assert.deepEqual(studio.calls.at(-1), ["control", { action: "redo", expectedRevision: 9, unitKey: "o1__u300", slideNo: 2 }]);
  } finally { await view.close(); }
});

test("잎 다시 기획", async () => {
  const studio = withControls(fakeStudio([treeSession("paused", { pause_reason: "cancelled", revision_no: 9 })]));
  const view = await mount(studio, { outputId: OID });
  try {
    await view.flush();
    assert.ok(text(view).includes("작성을 취소해 멈췄습니다"), "취소로 멈춘 세션은 이어 쓰기 안내");
    await view.click(byLabel(view, "2. 목표 다시 기획"));
    assert.deepEqual(studio.calls.at(-1), ["control", { action: "replan", expectedRevision: 9, unitKey: "o1__u300" }]);
  } finally { await view.close(); }
});

test("크기 상한·최종 실패로 멈춘 목차 세션은 이어 쓰기 안내", async () => {
  for (const [reason, phrase] of [["size_limit", "문서가 너무 커져"], ["unit_failed", "일부 소목차를 쓰지 못했습니다"], ["quota", "모델 사용 한도를 넘어"], ["egress_blocked", "외부 전송 정책이 막아"]]) {
    const view = await mount(withControls(fakeStudio([treeSession("paused", { pause_reason: reason, revision_no: 9 })])), { outputId: OID });
    try {
      await view.flush();
      assert.ok(text(view).includes(phrase), reason);
      assert.ok(byLabel(view, "이어서 작성") || text(view).includes("이어서 작성"), "이어 쓰기 버튼");
    } finally { await view.close(); }
  }
});

test("목차 PPT 완성 문서는 대화 수정 대신 장표 다시 쓰기 안내", async () => {
  const studio = withControls(fakeStudio([treeSession("completed", { revision_no: 9, document: DOCUMENT })]));
  studio.listEditTurns = async () => [];
  const view = await mount(studio, { outputId: OID });
  try {
    await view.flush();
    assert.equal(findElements(view.container, (n) => n.getAttribute?.("aria-label") === "대화로 수정 입력")[0], undefined);
    assert.ok(text(view).includes("장표는 다시 열어"), "다시 쓰기 안내");
  } finally { await view.close(); }
});

test("멈춤 상태 목차 바꾸기 보냄", async () => {
  const studio = withControls(fakeStudio([treeSession("paused", { pause_reason: "user", revision_no: 9 })]));
  studio.authoring.outline = async (id, input) => { studio.calls.push(["outline", input]); return { affected: ["o1__u200"], removed_locked: ["o1__u300"], applied: input.confirm }; };
  const view = await mount(studio, { outputId: OID });
  try {
    await view.flush();
    await view.click(buttonByText(view.container, "목차 바꾸기"));
    assert.equal(outlineRows(view).length, 5, "확인 단계 목차 편집 칸을 다시 쓴다");
    assert.equal(targetInput(view), undefined, "멈춘 상태에서는 목표 분량을 바꾸지 않는다");
    await typeInto(view, byLabel(view, "2번 항목 이름, 2단계"), "1. 추진 배경");
    await view.click(buttonByText(view.container, "영향 확인"));
    const [, preview] = studio.calls.find((c) => c[0] === "outline");
    assert.equal(preview.confirm, false);
    assert.equal(preview.expectedRevision, 9);
    assert.equal("units" in preview, false, "목차 세션은 목차 경로");
    assert.deepEqual(preview.outline[1], { ...TREE_OUTLINE[1], title: "1. 추진 배경" });
    assert.ok(text(view).includes("다시 쓸 항목: 1. 배경"));
    const alert = findElements(view.container, (n) => n.getAttribute?.("role") === "alert" && n.textContent.includes("손으로 고친 내용이 지워집니다"))[0];
    assert.ok(alert && alert.textContent.includes("2. 목표"));
    const apply = buttonByText(view.container, "바꾼 목차 적용");
    assert.equal(apply.disabled, true, "지워지는 것을 확인하기 전에는 적용할 수 없다");
    const agree = findElements(view.container, (n) => n.tagName === "INPUT" && reactProps(n)?.type === "checkbox")[0];
    await view.act(async () => reactProps(agree).onChange({ target: { checked: true } }));
    await view.click(buttonByText(view.container, "바꾼 목차 적용"));
    const last = studio.calls.at(-1);
    assert.equal(last[0], "outline");
    assert.equal(last[1].confirm, true);
    assert.deepEqual(last[1].outline, preview.outline);
  } finally { await view.close(); }
});

test("점검 탭 flagged_review·outline_rfp_missing·outline_requirements·docx_length", async () => {
  const checks = [
    { id: "rfp_requirement_coverage", title: "요구사항 대응표", status: "done", summary: { covered: 1, partial: 0, missing: 1 } },
    { id: "proposal_required_sections", title: "제안서 필수 섹션 점검", status: "done", basis: "outline", results: [{ rule_id: "r1", status: "fail", message: "가격 장 없음" }] },
    { id: "flagged_review", title: "확인 필요 장표", status: "done", summary: { items: 2 },
      items: [{ location: "Ⅰ-2 · 2/2", unit_key: "o1__u300", slide_no: 2, title: "성과를 30% 높인다", codes: ["ANCHOR_MISMATCH"] },
        { location: "Ⅱ 수행 방안", unit_key: "o4__u400", slide_no: null, title: "Ⅱ. 수행 방안", codes: ["NO_MATERIAL", "BRAND_NEW"] }] },
    { id: "outline_rfp_missing", title: "RFP 목차 대비 빠진 항목", status: "done", summary: { missing: 1 }, items: [{ label: "Ⅳ", title: "Ⅳ. 지원 계획" }] },
    { id: "outline_requirements", title: "목차에 연결하지 못한 요구사항", status: "done", summary: { unmapped: 1 }, items: [{ id: "REQ-007", text: "교육 지원" }] },
    { id: "docx_length", title: "쪽수 점검", status: "done", summary: { target_pages: 20, actual_pages: 15.2, issues: 2 },
      items: [{ location: "Ⅰ-1 1. 배경", target_pages: 6, actual_pages: 3.1 }, { location: "전체", target_pages: 20, actual_pages: 15.2 }] },
  ];
  const done = { ...base, mode: "agent", output_formats: ["docx"], state: "completed", pending_questions: [], requests: [], revision_no: 5, outline: TREE_OUTLINE, outline_meta: OUTLINE_META,
    document: { ...DOCUMENT, checks } };
  const view = await mount(fakeStudio([done]), { outputId: OID });
  try {
    await view.flush();
    await view.click(buttonByText(view.container, "점검"));
    for (const needle of ["확인 필요 2곳", "다시 열어 고치기", "Ⅰ-2 · 2/2 · 성과를 30% 높인다 — 근거와 다른 숫자·날짜·이름", "Ⅱ 수행 방안 · Ⅱ. 수행 방안 — 쓸 자료 없음, 기타 확인 항목",
      "RFP 목차 중 내 목차에 없는 항목 1개", "Ⅳ. 지원 계획", "목차에 연결하지 못한 요구사항 1개", "REQ-007 교육 지원",
      "목표 20쪽 · 실제 약 15.2쪽", "Ⅰ-1 1. 배경 · 목표 6쪽 / 실제 약 3.1쪽", "목차 기준 참고"]) assert.ok(text(view).includes(needle), needle);
    assert.ok(!text(view).includes("대응 0 · 부분 0 · 누락 0"), "새 점검을 요구사항 대응 요약으로 잘못 보이지 않는다");
    assert.ok(!text(view).includes("BRAND_NEW") && !text(view).includes("authoring.flag_code"));
  } finally { await view.close(); }
});

test("예전에 완성된 덱의 줄임 표시는 넘침이 아니라 줄임으로", async () => {
  const slide = { id: "slide_check", title: "슬라이드 점검", status: "done", summary: { slides: 15, issues: 2 },
    items: [{ slide: 7, code: "slide_overflow", detail: "글자 예산을 넘어 줄였습니다", location: "Ⅲ-1 · 5/15" },
      { slide: 8, code: "slide_cut", detail: "", location: "Ⅲ-1 · 6/15" }] };
  const done = { ...base, output_formats: ["pptx"], state: "completed", pending_questions: [], requests: [], revision_no: 5,
    document: { ...DOCUMENT, checks: [...DOCUMENT.checks, slide] } };
  const view = await mount(fakeStudio([done]), { outputId: OID });
  try {
    await view.flush();
    await view.click(buttonByText(view.container, "점검"));
    assert.ok(text(view).includes("슬라이드 점검: 문제 1건"), text(view));
    assert.ok(text(view).includes("줄인 장표 1건"), text(view));
    assert.ok(text(view).includes("Ⅲ-1 · 5/15 · 작성 때 글자를 줄임(참고)"), text(view));
    assert.ok(text(view).includes("Ⅲ-1 · 6/15 · 글이 문장 중간에서 잘림"), text(view));
    assert.ok(!text(view).includes("글자 넘침 남음"));
  } finally { await view.close(); }
});

test("slide_overflow 위치 표시", async () => {
  const slide = { id: "slide_check", title: "슬라이드 점검", status: "done", summary: { slides: 15, issues: 2, shortened: 1 },
    items: [{ slide: 7, code: "slide_overflow", detail: "글 상자 'TextBox 4'의 글이 상자보다 20% 깁니다", location: "Ⅲ-1 · 5/15" },
      { slide: 9, code: "slide_shortened", detail: "작성 때 글자 예산을 넘어 줄였습니다", location: "Ⅲ-1 · 7/15" },
      { slide: 2, code: "low_contrast", detail: "", location: "" }] };
  const done = { ...base, output_formats: ["pptx"], state: "completed", pending_questions: [], requests: [], revision_no: 5, analysis_warnings: ["SLIDE_COUNT_MISMATCH"],
    document: { ...DOCUMENT, checks: [...DOCUMENT.checks, slide] } };
  const view = await mount(fakeStudio([done]), { outputId: OID });
  try {
    await view.flush();
    assert.ok(text(view).includes("만든 장표 수가 목표와 다릅니다"));
    await view.click(buttonByText(view.container, "점검"));
    assert.ok(text(view).includes("슬라이드 점검: 문제 2건"), text(view));
    assert.ok(text(view).includes("작성 때 글자 예산을 넘어 줄인 장표 1건(참고, 문제 수에 넣지 않음)"), text(view));
    assert.ok(text(view).includes("Ⅲ-1 · 5/15 · 글자 넘침 남음(장수 유지) (글 상자 'TextBox 4'의 글이 상자보다 20% 깁니다)"), text(view));
    assert.ok(text(view).includes("Ⅲ-1 · 7/15 · 작성 때 글자를 줄임(참고) (작성 때 글자 예산을 넘어 줄였습니다)"), text(view));
    assert.ok(!text(view).includes("슬라이드 7"), "위치가 있으면 번호 대신 위치");
    assert.ok(text(view).includes("슬라이드 2 · 글자 대비 부족"), "위치가 없으면 번호");
  } finally { await view.close(); }
});

test("예전 세션 진행 목록 그대로", async () => {
  const view = await mount(withControls(fakeStudio([agent("paused", { pause_reason: "user", revision_no: 9, progress: null, units: UNITS.map((unit) => ({ ...unit, warnings: [] })) })])), { outputId: OID });
  try {
    await view.flush();
    assert.match(text(view), /2\/3 소목차 완료/u);
    assert.deepEqual(leafStates(view), {});
    assert.ok(byLabel(view, "1.1 배경 제목"), "예전 세션은 소목차 제목 칸");
    assert.ok(!text(view).includes("목차 바꾸기"));
    assert.ok(findElements(view.container, (node) => node.tagName === "BUTTON" && node.textContent === "이 소목차 다시 쓰기").length > 0);
  } finally { await view.close(); }
});

test("워드 잎은 멈춘 동안 단위 고치기·다시 쓰기, 나무는 칸 안 스크롤", async () => {
  const units = [
    { key: "o1__u201", outline_key: "o2", title: "1. 배경", part: 1, parts: 2, status: "done", locked: false, paragraphs: [{ text: "배경 앞부분", refs: [] }] },
    { key: "o1__u202", outline_key: "o2", title: "1. 배경", part: 2, parts: 2, status: "flagged", locked: false, paragraphs: [{ text: "배경 뒷부분", refs: [] }] },
    { key: "o1__u300", outline_key: "o3", title: "2. 목표", part: 1, parts: 1, status: "pending", locked: false, paragraphs: [] },
    { key: "o4__u400", outline_key: "o4", title: "Ⅱ. 수행 방안", part: 1, parts: 1, status: "pending", locked: false, paragraphs: [] },
    { key: "o5__u500", outline_key: "o5", title: "Ⅲ. 사업 관리", part: 1, parts: 1, status: "pending", locked: false, paragraphs: [] },
  ];
  const studio = withControls(fakeStudio([treeSession("paused", { output_formats: ["docx"], units, pause_reason: "user", revision_no: 9 })]));
  const view = await mount(studio, { outputId: OID });
  try {
    await view.flush();
    assert.equal(leafStates(view).o2, "flagged");
    assert.ok(text(view).includes("부분 2/2"));
    assert.equal(byLabel(view, "2. 목표 다시 기획"), undefined, "워드 잎은 다시 기획 대신 단위 다시 쓰기");
    await view.click(findElements(view.container, (n) => n.tagName === "BUTTON" && n.getAttribute?.("aria-label") === "1. 배경 다시 쓰기")[1]);
    assert.deepEqual(studio.calls.at(-1), ["control", { action: "redo", expectedRevision: 9, unitKey: "o1__u202" }]);
    await view.click(findElements(view.container, (n) => n.tagName === "BUTTON" && n.getAttribute?.("aria-label") === "1. 배경 본문 수정")[0]);
    await view.click(buttonByText(view.container, "저장"));
    assert.deepEqual(studio.calls.at(-1), ["edit", "o1__u201", { expectedRevision: 9, paragraphs: ["배경 앞부분"] }]);
    assert.equal(findElements(view.container, (n) => n.getAttribute?.("class") === "studio-outline-progress__scroll").length, 1);
    const { readFile } = await import("node:fs/promises");
    const css = await readFile(path.resolve(import.meta.dirname, "../../packages/ui/src/studio-panel.css"), "utf8");
    assert.match(css, /\.studio-outline-progress__scroll\s*\{[^}]*max-height:[^}]*overflow:\s*auto/u);
  } finally { await view.close(); }
});

// ---- 제안서 템플릿 장표(설계 2026-12-14 §4.7) ----
const SHEET_REVIEW = { ...OUTLINE_REVIEW, outline_estimate: null, target_pages: null,
  outline: [{ key: "o9", level: 1, title: "요구사항 대응표", pages: 1, source: "default", fill: "matrix" }, { ...OUTLINE[0], content_kind: "business" },
    { ...OUTLINE[1], content_kind: "business" }, { ...OUTLINE[2], content_kind: "common" }, { ...OUTLINE[3], content_kind: "business" }],
  outline_meta: { ...OUTLINE_META, template_sheets: { "dt-a": 8 } },
  template_choice: { origin: "org", format: "pptx", template_id: "dt-a", source_version_id: null, name: "우리 제안서" },
  template_options: [{ template_id: "dt-a", name: "우리 제안서", origin: "org" }, { template_id: "none", name: "고정 서식", origin: "none" }] };

test("제안서 템플릿: 장표 수와 항목별 공통·업무를 보이고 고친 값을 보낸다", async () => {
  const studio = fakeStudio([SHEET_REVIEW]);
  const view = await mount(studio, { outputId: OID });
  try {
    await view.flush();
    assert.ok(text(view).includes("우리 제안서 (조직 템플릿) · 장표 8장"), text(view));
    assert.equal(reactProps(byLabel(view, "2. 목표 내용 구분")).value, "common");
    assert.equal(byLabel(view, "요구사항 대응표 내용 구분"), undefined, "서버가 채우는 항목은 고르지 않는다");
    assert.equal(byLabel(view, "Ⅰ. 사업 이해 내용 구분"), undefined, "본문을 쓰지 않는 윗 항목은 고르지 않는다");
    await typeInto(view, byLabel(view, "2. 목표 내용 구분"), "business");
    await view.click(buttonByText(view.container, "확정하고 초안 만들기"));
    const [, input] = studio.calls.find((c) => c[0] === "review");
    assert.equal(input.outline[0].fill, "matrix");
    assert.equal(input.outline[3].content_kind, "business");
  } finally { await view.close(); }
});

test("장표로 쓰지 않는 템플릿·워드에는 공통·업무 칸과 대응표가 없다", async () => {
  let view = await mount(fakeStudio([{ ...SHEET_REVIEW, outline_meta: OUTLINE_META }]), { outputId: OID });
  try {
    await view.flush();
    assert.equal(byLabel(view, "2. 목표 내용 구분"), undefined);
    assert.ok(!text(view).includes("장표 8장"));
  } finally { await view.close(); }
  const studio = fakeStudio([{ ...SHEET_REVIEW, output_formats: ["docx"] }]);
  view = await mount(studio, { outputId: OID });
  try {
    await view.flush();
    assert.deepEqual(rowAttr(view, "data-title"), OUTLINE.map((item) => item.title));
    await view.click(buttonByText(view.container, "확정하고 초안 만들기"));
    assert.equal(studio.calls.find((c) => c[0] === "review")[1].outline.length, 4);
  } finally { await view.close(); }
});

test("기본 디자인으로 대신했으면 알리고 장표 점검 표시를 한국어로 보인다", async () => {
  const checks = [{ id: "slide_check", summary: { issues: 1 }, items: [{ slide: 3, code: "sheet_matrix_left", detail: "SFR-009", location: "0 · 1/1" },
    { slide: 3, code: "sheet_unanswered", detail: "SFR-010", location: "0 · 1/1" }] },
    { id: "flagged_review", items: [{ location: "Ⅰ-1 · 1/2", title: "배경", codes: ["NO_PAST_PROPOSAL", "OLD_CUSTOMER_FACT", "SHEET_WORDING"] }] }];
  const done = { ...base, state: "completed", document: { ...DOCUMENT, checks }, analysis_warnings: ["SHEET_DECK_FALLBACK"] };
  const view = await mount(fakeStudio([done]), { outputId: OID });
  try {
    await view.flush();
    assert.ok(text(view).includes("기본 디자인 사용"), text(view));
    await view.click(buttonByText(view.container, "점검"));
    assert.ok(text(view).includes("대응표에 넣지 못한 요구 (SFR-009)"), text(view));
    assert.ok(text(view).includes("본문에 번호가 없는 요구 (SFR-010)"), text(view));
    assert.ok(text(view).includes("기존 제안서 근거 없음, 옛 고객 정보 의심, 임시 이름이나 지시문이 남음"), text(view));
  } finally { await view.close(); }
});
