import assert from "node:assert/strict";
import { mkdtemp, readFile, readdir, rm } from "node:fs/promises";
import path from "node:path";
import test from "node:test";
import { pathToFileURL } from "node:url";
import { MinimalEvent, findElements, installMinimalDom } from "./product-studio-dom.mjs";
// 답변 아래 Citation 칩(NB2-U1부터 앞머리가 "Citation" 대신 출처 라벨·소스 이름이라 글자 대신 자리로 찾는다).
const isCitationChip = (node) => node.parentNode?.getAttribute?.("class") === "citation-row";

import {
  assertProductWorkspaceAdapter,
  createProductWorkspaceState,
  canCreateGroundedReport,
  projectQuestionFailureState,
} from "../../packages/ui/src/product-workspace-model.js";
import { classifyConversationIntent, buildSourceScopeMismatch } from "../../packages/ui/src/conversation-intent.js";
import { uploadSource } from "../../apps/web/lib/source-upload-api.js";
import * as sourceRetryApi from "../../apps/web/lib/source-upload-api.js";
import { citationContentUrl } from "../../packages/ui/src/question-answering-api.js";
import { unbindWorkspaceSource } from "../../packages/ui/src/product-workspace-api.js";

test("actual Web adapter는 UI Source를 exact 두 ID로 투영해 Notebook 제거를 요청한다", async () => {
  const root = path.resolve(import.meta.dirname, "../..");
  const output = await mkdtemp(path.join(root, ".workspace-source-unbind-adapter-"));
  const originalFetch = globalThis.fetch;
  try {
    await import("react");
    await import("react-dom/client");
    const { build } = await import("vite");
    await build({ configFile: false, logLevel: "silent", root, build: {
      outDir: output, emptyOutDir: false,
      lib: { entry: path.join(root, "apps/web/components/actual-workspace.jsx"), formats: ["es"], fileName: "source-unbind-adapter" },
      rollupOptions: { external: ["react", "react-dom", "react-dom/client"] },
    } });
    const entry = (await readdir(output)).find((name) => name.startsWith("source-unbind-adapter") && /\.m?js$/u.test(name));
    assert.ok(entry);
    const { createWebProductWorkspaceAdapter } = await import(pathToFileURL(path.join(output, entry)).href);
    const actual = createWebProductWorkspaceAdapter("workspace-1", "notebook-current");
    const source = Object.freeze({
      sourceId: "source-1", sourceVersionId: "version-1", filename: "ready.pdf",
      sourceState: "ready", processingState: "completed", jobState: "completed",
      websiteSnapshot: null, lawSnapshot: null, lawCandidate: false, ready: true,
    });
    const calls = [];
    globalThis.fetch = async (url, init) => {
      calls.push({ url, init });
      return Response.json({
        data: { notebook_id: "notebook-current", source_id: "source-1", source_version_id: "version-1", status: "unbound" },
        meta: { trace_id: "trace-1", workspace_id: "workspace-1", replayed: false },
      }, { headers: { ETag: '"notebook-binding:2"' } });
    };
    const controller = new AbortController();
    const result = await actual.unbindSource(source, {
      notebookId: "notebook-other", bindingEtag: '"notebook-binding:1"',
      idempotencyKey: "idempotency-unbind-0001", signal: controller.signal,
    });
    assert.deepEqual(result, {
      notebook_id: "notebook-current", source_id: "source-1", source_version_id: "version-1",
      status: "unbound", etag: '"notebook-binding:2"',
    });
    assert.equal(calls.length, 1);
    assert.equal(calls[0].url, "/bff/api/workspaces/workspace-1/notebooks/notebook-current/source-unbindings");
    assert.equal(calls[0].init.method, "POST");
    assert.equal(calls[0].init.credentials, "same-origin");
    assert.equal(calls[0].init.cache, "no-store");
    assert.equal(calls[0].init.signal, controller.signal);
    assert.deepEqual(calls[0].init.headers, {
      "Content-Type": "application/json", "Idempotency-Key": "idempotency-unbind-0001", "If-Match": '"notebook-binding:1"',
    });
    assert.deepEqual(JSON.parse(calls[0].init.body), { source_id: "source-1", source_version_id: "version-1" });
    await actual.unbindSource(source, {
      etag: '"notebook-binding:3"', bindingEtag: '"notebook-binding:1"',
      idempotencyKey: "idempotency-unbind-0002", signal: controller.signal,
    });
    assert.equal(calls[1].init.headers["If-Match"], '"notebook-binding:3"');
    assert.equal(calls[1].init.signal, controller.signal);
    assert.equal(source.filename, "ready.pdf");
    assert.equal(source.ready, true);
    for (const invalid of [
      { ...source, sourceId: "../source" }, { ...source, sourceVersionId: "../version" },
      { ...source, sourceId: undefined }, { ...source, sourceVersionId: null },
    ]) {
      await assert.rejects(actual.unbindSource(invalid, {
        bindingEtag: '"notebook-binding:1"', idempotencyKey: "idempotency-unbind-invalid", signal: controller.signal,
      }), /SOURCE_UNBIND_INPUT_INVALID/u);
    }
    // UI projection must not loosen the existing lower-level exact-input contract.
    await assert.rejects(unbindWorkspaceSource("workspace-1", source, {
      notebookId: "notebook-current", etag: '"notebook-binding:1"', idempotencyKey: "idempotency-unbind-invalid",
    }), /SOURCE_UNBIND_INPUT_INVALID/u);
    await assert.rejects(actual.unbindSource(source, {
      bindingEtag: "*", idempotencyKey: "idempotency-unbind-invalid",
    }), /SOURCE_UNBIND_INPUT_INVALID/u);
    assert.equal(calls.length, 2, "invalid ID/ETag and unprojected direct input must never reach fetch");
  } finally {
    globalThis.fetch = originalFetch;
    await rm(output, { recursive: true, force: true });
  }
});

const confirmSourceRetry = (workspace) => workspace.act(async () => {
  // 재처리는 Mode 선택 대화상자를 거쳐 확정한다(기본 선택: 기존 방식 유지).
  findElements(workspace.container, (node) => node.tagName === "BUTTON" && node.textContent === "설정 확인·재처리")[0].dispatchEvent(new MinimalEvent("click"));
  await Promise.resolve(); await Promise.resolve();
});

test("실패 Source 실제 React 재처리 클릭은 새 Run POST 후 상태를 조회한다", async () => {
  for (const failsAgain of [false, true]) {
    let workspace;
    let state = "waiting_model";
    const calls = [];
    try {
      workspace = await mountSourceRetryWorkspace({
        ...adapter,
        async listSources() { return [{ source_id: "source-1", source_version_id: "version-1", filename: "notes.txt", source_state: state,
          processing_state: state === "ready" ? "completed" : "failed", job_state: state === "ready" ? "completed" : "dead_letter" }]; },
        async listStudioOutputs() { return []; },
        async reprocessSource(source, options) {
          return sourceRetryApi.reprocessSource("workspace-1", source, { ...options, notebookId: "notebook-1", fetchImpl: async (url, init) => {
            calls.push({ url, init });
            return Response.json({ data: { id: "run-retry-1", kind: "processing_run", version: "2", attributes: {
              processing_run_id: "run-retry-1", source_id: "source-1", source_version_id: "version-1", retry_of_processing_run_id: "run-old-1",
              processing_state: "vision_llm_understanding", source_state: "processing", job_state: "pending", replayed: false,
            } }, trace_id: "trace-1" }, { status: 201 });
          } });
        },
        async getProcessingStatus(runId) {
          calls.push({ runId });
          state = failsAgain ? "waiting_model" : "ready";
          return { processing_run_id: runId, source_id: "source-1", source_version_id: "version-1", source_state: state,
            processing_state: failsAgain ? "failed" : "completed", job_state: failsAgain ? "dead_letter" : "completed", safe_error_code: failsAgain ? "UNDERSTANDING_PROVIDER_UNAVAILABLE" : null };
        },
      }, `source-manual-retry-${failsAgain}`);
      const retry = findElements(workspace.container, (node) => node.tagName === "BUTTON" && node.textContent === "재처리")[0];
      assert.ok(retry, "failed Source must expose manual reprocessing");
      await workspace.act(async () => { retry.dispatchEvent(new MinimalEvent("click")); await Promise.resolve(); await Promise.resolve(); });
      await confirmSourceRetry(workspace);
      assert.equal(calls[0].url, "/bff/api/sources/source-1/processing-runs");
      assert.match(calls[0].init.headers["Idempotency-Key"], /^source-retry-/u);
      assert.equal(calls[1].runId, "run-retry-1");
      assert.match(workspace.container.textContent, /notes.txt/u);
      if (failsAgain) assert.match(workspace.container.textContent, /모델 대기/u);
      else assert.match(workspace.container.textContent, /사용 가능/u);
    } finally { if (workspace) await workspace.cleanup(); }
  }
});

test("실패 Source는 실패할 때만 사유를 따로 조회해 목록 아래에 보인다", async () => {
  for (const [code, expected] of [["PDF_TEXT_NOT_FOUND", /PDF에서 글자를 찾지 못했습니다/u], ["OFFICE_TEXT_NOT_FOUND", /PPTX·DOCX에서 글자를 찾지 못했습니다/u], [null, /재처리를 눌러 다시 시도해 주세요/u]]) {
    let workspace;
    const reasonCalls = [];
    try {
      workspace = await mountSourceRetryWorkspace({
        ...adapter,
        async listSources() { return [{ source_id: "source-1", source_version_id: "version-1", filename: "scan.pdf", source_state: "failed", processing_state: "failed", job_state: "dead_letter" },
          { source_id: "source-2", source_version_id: "version-2", filename: "ok.pdf", source_state: "ready", processing_state: "completed", job_state: "completed" }]; },
        async listSourceFailureReasons(options) { reasonCalls.push(options); return [{ source_id: "source-1", source_version_id: "version-1", filename: "scan.pdf",
          source_state: "failed", processing_state: "failed", job_state: "dead_letter", ...(code ? { safe_error_code: code } : {}) }]; },
        async listStudioOutputs() { return []; },
      }, `source-failure-reason-${code}`);
      assert.match(workspace.container.textContent, expected);
      assert.equal(reasonCalls.length, 1);
      assert.equal(findElements(workspace.container, (node) => node.tagName === "P" && node.getAttribute?.("role") === "status" && expected.test(node.textContent)).length, 1);
    } finally { if (workspace) await workspace.cleanup(); }
  }
});

test("DOCX 검토 필요 completed 자료만 실제 재처리 클릭으로 새 Run을 요청한다",async(t)=>{
  for(const scenario of ['docx','pptx','xlsx','pdf','text','image','active-job','active-run','ready'])await t.test(scenario,async()=>{
    let workspace;const calls=[];let finished=false;
    const filenames={docx:'qa.docx',pptx:'qa.pptx',xlsx:'qa.xlsx',pdf:'qa.pdf',text:'qa.txt',image:'qa.png'};
    try{
      workspace=await mountSourceRetryWorkspace({...adapter,
        listSources:async()=>[{source_id:'source-review',source_version_id:'version-review',filename:filenames[scenario]??'qa.docx',
          source_state:finished||scenario==='ready'?'ready':'needs_review',
          processing_state:scenario==='active-run'?'vision_llm_understanding':'completed',job_state:scenario==='active-job'?'leased':'completed'}],
        listStudioOutputs:async()=>[],
        reprocessSource:async(source,options)=>sourceRetryApi.reprocessSource('workspace-1',source,{...options,notebookId:'notebook-1',fetchImpl:async(url,init)=>{
          calls.push({url,body:JSON.parse(init.body)});return Response.json({data:{id:'run-review-new',kind:'processing_run',version:'2',attributes:{
            processing_run_id:'run-review-new',source_id:'source-review',source_version_id:'version-review',retry_of_processing_run_id:'run-review-old',
            processing_state:'vision_llm_understanding',source_state:'processing',job_state:'pending',replayed:false}},trace_id:'trace-1'},{status:201});
        }}),
        getProcessingStatus:async id=>{finished=true;calls.push({runId:id});return {processing_run_id:id,source_id:'source-review',source_version_id:'version-review',source_state:'ready',processing_state:'completed',job_state:'completed',safe_error_code:null};}
      },`docx-review-retry-${scenario}`);
      const retry=findElements(workspace.container,node=>node.tagName==='BUTTON'&&node.textContent==='재처리')[0];
      if(scenario==='docx'||scenario==='pptx'){
        assert.ok(retry);await workspace.act(async()=>retry.dispatchEvent(new MinimalEvent('click')));await confirmSourceRetry(workspace);
        assert.equal(calls[0].url,'/bff/api/sources/source-review/processing-runs');
        assert.equal(calls[0].body.attributes.source_version_id,'version-review');
        assert.equal(calls[1].runId,'run-review-new');assert.match(workspace.container.textContent,/사용 가능/);
      }else{assert.equal(retry,undefined);assert.equal(calls.length,0);}
    }finally{if(workspace)await workspace.cleanup();}
  });
});

test("재처리 응답 유실 뒤 다시 클릭하면 같은 멱등 키를 보존한다", async () => {
  let workspace;
  const keys = [];
  try {
    workspace = await mountSourceRetryWorkspace({ ...adapter,
      async listSources() { return [{ source_id: "source-1", source_version_id: "version-1", filename: "notes.txt", source_state: "waiting_model", processing_state: "failed", job_state: "dead_letter" }]; },
      async listStudioOutputs() { return []; },
      async reprocessSource(_source, options) { keys.push(options.idempotencyKey); throw new Error("SOURCE_REPROCESS_FAILED"); },
    }, "source-retry-lost-response");
    for (let index = 0; index < 2; index += 1) {
      const retry = findElements(workspace.container, (node) => node.tagName === "BUTTON" && node.textContent === "재처리")[0];
      await workspace.act(async () => { retry.dispatchEvent(new MinimalEvent("click")); await Promise.resolve(); await Promise.resolve(); });
      await confirmSourceRetry(workspace);
      assert.match(workspace.container.textContent, /재처리를 요청하지 못했습니다/u);
    }
    assert.equal(keys.length, 2);
    assert.equal(keys[0], keys[1]);
    assert.doesNotMatch(workspace.container.textContent, /처리 완료/u);
  } finally { if (workspace) await workspace.cleanup(); }
});

const adapter = Object.freeze({
  listSources() {}, uploadPdf() {}, getProcessingStatus() {}, askQuestion() {},
  citationUrl() {}, createReport() {}, listStudioOutputs() {},
});
const deferred = () => {
  let resolve;
  let reject;
  const promise = new Promise((ok, fail) => { resolve = ok; reject = fail; });
  return { promise, resolve, reject };
};

const s17Connector = Object.freeze({ connector_id: "daon-approved", kind: "daon_approved_knowledge",
  name: "Daon 승인 지식", status: "unavailable", source_count: 0, endpoint_label: "Daon",
  last_checked_at: null, error_code: "CONNECTOR_UNAVAILABLE" });
function s17Adapter(overrides = {}) {
  return { ...adapter, notebookContext: { notebook_id: "notebook-s17", sources: [] },
    listSources: async () => [], listKnowledgePackages: async () => [], listStudioOutputs: async () => [],
    listConnectors: async () => [{ ...s17Connector }], ...overrides };
}
async function mountS17ReconnectWorkspace(initialAdapter) {
  const root = path.resolve(import.meta.dirname, "../..");
  const output = await mkdtemp(path.join(root, ".workspace-s17-reconnect-"));
  const dom = installMinimalDom();
  let reactRoot;
  try {
    const { build } = await import("vite");
    const { createElement, act } = await import("react");
    const { createRoot } = await import("react-dom/client");
    await build({ configFile: false, logLevel: "silent", root, build: {
      outDir: output, emptyOutDir: false,
      lib: { entry: path.join(root, "packages/ui/src/product-workspace-shell.jsx"), formats: ["es"], fileName: "s17-reconnect" },
      rollupOptions: { external: ["react", "react-dom", "react-dom/client"] },
    } });
    const entry = (await readdir(output)).find(name => name.startsWith("s17-reconnect") && /\.m?js$/u.test(name));
    const { ProductWorkspaceShell } = await import(pathToFileURL(path.join(output, entry)).href);
    const container = dom.document.createElement("div"); dom.document.body.appendChild(container);
    reactRoot = createRoot(container);
    const render = async nextAdapter => act(async () => {
      reactRoot.render(createElement(ProductWorkspaceShell, { workspaceId: "workspace-1", adapter: nextAdapter }));
      await Promise.resolve(); await Promise.resolve();
    });
    await render(initialAdapter);
    return { container, act, render,
      button: () => findElements(container, node => node.tagName === "BUTTON"
        && node.getAttribute("aria-label") === "Daon 승인 지식 재연결")[0],
      cleanup: async () => { await act(async () => reactRoot.unmount()); dom.restore(); await rm(output, { recursive: true, force: true }); },
    };
  } catch (error) {
    if (reactRoot) await import("react").then(({ act }) => act(async () => reactRoot.unmount()));
    dom.restore(); await rm(output, { recursive: true, force: true }); throw error;
  }
}

test("준비된 MD·PDF 원문을 소스 목록에서 질문 실행 없이 연다", async () => {
  const previewRequests = [];
  let questions = 0;
  const files = ["sync.md", "sync.pdf", "pending.md"];
  const workspace = await mountS17ReconnectWorkspace(s17Adapter({
    listSources: async () => files.map((filename, index) => ({
      source_id: `source-${index}`, source_version_id: `version-${index}`, filename,
      source_state: "ready", processing_state: index < 2 ? "completed" : "accepted",
      job_state: index < 2 ? "completed" : "pending",
    })),
    askQuestion: async () => { questions += 1; },
    studioV2: {
      listTypes: async () => [],
      listOutputs: async () => ({ items: [], nextCursor: null }),
      getSourcePreview: async (source) => {
        previewRequests.push([source.sourceId, source.sourceVersionId]);
        const pdf = source.filename.endsWith(".pdf");
        return new Response(pdf ? "%PDF-1.7" : "Markdown 원문", {
          headers: { "content-type": pdf ? "application/pdf" : "text/plain; charset=utf-8" },
        });
      },
    },
  }));
  const action = (label) => findElements(workspace.container, (node) =>
    node.tagName === "BUTTON" && node.getAttribute("aria-label") === label)[0];
  const click = (button) => workspace.act(async () => { button.dispatchEvent(new MinimalEvent("click")); });
  try {
    assert.equal(action("pending.md 원문 보기"), undefined);
    await click(action("sync.md 원문 보기"));
    assert.match(workspace.container.textContent, /Markdown 원문/u);
    await click(action("sync.pdf 원문 보기"));
    const frame = findElements(workspace.container, (node) => node.tagName === "IFRAME"
      && node.getAttribute("title") === "PDF 원문")[0];
    assert.match(frame.getAttribute("src"), /^blob:.*#page=1$/u);
    assert.deepEqual(previewRequests, [["source-0", "version-0"], ["source-1", "version-1"]]);
    assert.equal(questions, 0);
  } finally { await workspace.cleanup(); }
});

test("S17 재연결 동기 중복 클릭은 한 요청만 보내고 성공 후 현재 목록을 갱신한다", async () => {
  const pending = deferred(); let calls = 0, lists = 0, connected = false;
  const workspace = await mountS17ReconnectWorkspace(s17Adapter({
    listConnectors: async () => { lists += 1; return [{ ...s17Connector, status: connected ? "connected" : "unavailable" }]; },
    reconnectConnector: async id => { assert.equal(id, "daon-approved"); calls += 1; await pending.promise; connected = true; },
  }));
  try {
    await workspace.act(async () => {
      workspace.button().dispatchEvent(new MinimalEvent("click"));
      workspace.button().dispatchEvent(new MinimalEvent("click"));
    });
    assert.equal(calls, 1, "React 재렌더 전에도 중복 요청이 없어야 한다");
    assert.equal(workspace.button().disabled, true);
    assert.equal(lists, 1);
    await workspace.act(async () => { pending.resolve(); await Promise.resolve(); });
    assert.equal(lists, 2);
    assert.equal(workspace.button(), undefined);
    assert.doesNotMatch(workspace.container.textContent, /연결형 Source를 불러오지 못했습니다/u);
  } finally {
    await workspace.act(async () => { pending.resolve(); await new Promise(resolve => setImmediate(resolve)); });
    await workspace.cleanup();
  }
});

test("S17 재연결 실패는 안전 경고로 처리하고 pending을 풀어 명시 재시도를 허용한다", async () => {
  const pending = deferred(); let calls = 0, lists = 0;
  const workspace = await mountS17ReconnectWorkspace(s17Adapter({
    listConnectors: async () => { lists += 1; return [{ ...s17Connector }]; },
    reconnectConnector: async () => { calls += 1; if (calls === 1) await pending.promise; },
  }));
  try {
    await workspace.act(async () => workspace.button().dispatchEvent(new MinimalEvent("click")));
    let escapedError;
    try {
      await workspace.act(async () => {
        pending.reject(new Error("PRIVATE_ERROR http://internal.invalid secret-content"));
        await new Promise(resolve => setImmediate(resolve));
      });
    } catch (error) { escapedError = error; }
    assert.equal(escapedError, undefined, "재연결 rejection은 event handler 밖으로 유출하지 않는다");
    assert.match(workspace.container.textContent, /연결형 Source를 불러오지 못했습니다/u);
    assert.doesNotMatch(workspace.container.textContent, /PRIVATE_ERROR|internal\.invalid|secret-content/u);
    assert.equal(workspace.button().disabled, false);
    assert.equal(lists, 1, "실패 시 목록 갱신이나 자동 재전송을 하지 않는다");
    await workspace.act(async () => workspace.button().dispatchEvent(new MinimalEvent("click")));
    assert.equal(calls, 2); assert.equal(lists, 2);
    assert.doesNotMatch(workspace.container.textContent, /연결형 Source를 불러오지 못했습니다/u);
  } finally { await workspace.cleanup(); }
});

for (const outcome of ["resolve", "reject"]) test(`S17 재연결 Notebook 전환 후 늦은 ${outcome}는 새 요청과 화면을 변경하지 않는다`, async () => {
  const oldRequest = deferred(), newRequest = deferred(); let oldSignal, newSignal, newLists = 0;
  const workspace = await mountS17ReconnectWorkspace(s17Adapter({ reconnectConnector: async (_id, options) => {
    oldSignal = options?.signal; await oldRequest.promise;
  } }));
  try {
    await workspace.act(async () => workspace.button().dispatchEvent(new MinimalEvent("click")));
    await workspace.render(s17Adapter({ notebookContext: { notebook_id: "notebook-new", sources: [] },
      listConnectors: async () => { newLists += 1; return [{ ...s17Connector }]; },
      reconnectConnector: async (_id, options) => { newSignal = options?.signal; await newRequest.promise; },
    }));
    await workspace.act(async () => workspace.button().dispatchEvent(new MinimalEvent("click")));
    let escapedError;
    try {
      await workspace.act(async () => {
        if (outcome === "resolve") oldRequest.resolve(); else oldRequest.reject(new Error("PRIVATE_OLD_ERROR"));
        await new Promise(resolve => setImmediate(resolve));
      });
    } catch (error) { escapedError = error; }
    assert.equal(escapedError, undefined, "이전 Notebook의 rejection도 밖으로 유출하지 않는다");
    assert.equal(oldSignal?.aborted, true, "이전 Notebook 재연결 요청은 취소돼야 한다");
    assert.equal(newSignal?.aborted, false);
    assert.equal(workspace.button().disabled, true, "이전 finally는 새 요청의 pending을 풀지 않는다");
    assert.equal(newLists, 1, "이전 응답으로 새 Notebook 목록을 갱신하지 않는다");
    assert.doesNotMatch(workspace.container.textContent, /연결형 Source를 불러오지 못했습니다|PRIVATE_OLD_ERROR/u);
    await workspace.act(async () => { newRequest.resolve(); await Promise.resolve(); });
    assert.equal(workspace.button().disabled, false); assert.equal(newLists, 2);
  } finally {
    await workspace.act(async () => { oldRequest.resolve(); newRequest.resolve(); await new Promise(resolve => setImmediate(resolve)); });
    await workspace.cleanup();
  }
});

const s18Answer = (answer = "새 답변") => ({ run_id: "run-s18", run_result_id: "result-s18", answer, insufficient: false, citations: [] });
const s18Sources = [
  { source_id: "source-1", source_version_id: "version-1", filename: "first.pdf", source_state: "ready", processing_state: "completed", job_state: "completed" },
  { source_id: "source-2", source_version_id: "version-2", filename: "other.pdf", source_state: "ready", processing_state: "completed", job_state: "completed" },
];
function s18Adapter(overrides = {}) {
  return { ...adapter, notebookContext: { notebook_id: "notebook-s18", sources: [] },
    listSources: async () => s18Sources, listConnectors: async () => [], listStudioOutputs: async () => [],
    listKnowledgePackages: async () => [{ package_id: "package-s18", producer: "daon3", producer_version: "3.0", authority: "approved", registration_state: "registered" }],
    ...overrides };
}
const s18Composer = workspace => findElements(workspace.container, node => node.tagName === "FORM" && node.getAttribute("class") === "conversation-composer")[0];
const s18Props = node => node[Object.keys(node).find(key => key.startsWith("__reactProps$"))];
const s18Submit = workspace => s18Props(s18Composer(workspace)).onSubmit({ preventDefault() {} });
async function s18Type(workspace, text = "선택 자료를 설명해 주세요") {
  const textarea = findElements(workspace.container, node => node.tagName === "TEXTAREA")[0];
  textarea.value = text;
  await workspace.act(async () => s18Props(textarea).onChange({ currentTarget: textarea, target: textarea }));
  return textarea;
}

test("S18 질문 즉시 중복 제출은 한 요청이고 대기 중 이전 답변을 숨기며 입력을 잠근다", async () => {
  const pending = deferred(), calls = []; let first, second;
  const workspace = await mountS17ReconnectWorkspace(s18Adapter({ loadNotebookConversation: async () => s18Answer("이전 답변"),
    askQuestion: async (input, options) => { calls.push({ input, options }); return pending.promise; },
  }));
  try {
    assert.match(workspace.container.textContent, /이전 답변/u);
    const textarea = await s18Type(workspace);
    await workspace.act(async () => { first = s18Submit(workspace); second = s18Submit(workspace); });
    assert.equal(calls.length, 1);
    assert.equal(textarea.disabled, true);
    assert.equal(findElements(workspace.container, node => node.getAttribute?.("aria-label") === "질문 실행")[0].disabled, true);
    assert.ok(findElements(workspace.container, node => node.getAttribute?.("role") === "status" && /답변.*기다/u.test(node.textContent)).length);
    assert.doesNotMatch(workspace.container.textContent, /이전 답변/u);
    await workspace.act(async () => { pending.resolve(s18Answer()); await Promise.all([first, second]); });
    assert.match(workspace.container.textContent, /새 답변/u); assert.equal(textarea.disabled, false);
    assert.doesNotMatch(workspace.container.textContent, /답변을 기다/u);
  } finally {
    await workspace.act(async () => { pending.resolve(s18Answer()); await Promise.all([first, second]); });
    await workspace.cleanup();
  }
});

test("S18 질문 실패는 안전 경고와 입력을 유지하고 명시 재제출만 새 key로 실행한다", async () => {
  const pending = deferred(), calls = []; let submission;
  const workspace = await mountS17ReconnectWorkspace(s18Adapter({ askQuestion: async (input, options) => {
    calls.push({ input, options }); return calls.length === 1 ? pending.promise : s18Answer();
  } }));
  try {
    const textarea = await s18Type(workspace, "재제출 질문");
    await workspace.act(async () => { submission = s18Submit(workspace); });
    await workspace.act(async () => { pending.reject(new Error("PRIVATE_ERROR http://internal.invalid credential")); await submission; });
    assert.match(workspace.container.textContent, /질문.*실패/u);
    assert.doesNotMatch(workspace.container.textContent, /PRIVATE_ERROR|internal\.invalid|credential/u);
    assert.equal(textarea.value, "재제출 질문"); assert.equal(textarea.disabled, false); assert.equal(calls.length, 1);
    await workspace.act(async () => s18Submit(workspace));
    assert.equal(calls.length, 2); assert.notEqual(calls[0].options.idempotencyKey, calls[1].options.idempotencyKey);
    assert.match(workspace.container.textContent, /새 답변/u);
  } finally { pending.resolve(s18Answer()); if (submission) await submission; await workspace.cleanup(); }
});

test("대화창은 질문·답변·실패를 시간순으로 쌓고 새 질문이 앞선 대화를 지우지 않는다", async () => {
  const calls = [];
  const workspace = await mountS17ReconnectWorkspace(s18Adapter({ askQuestion: async (input) => {
    calls.push(input.question);
    if (calls.length === 2) throw new Error("PROVIDER_UNAVAILABLE");
    return { ...s18Answer(`답변 ${calls.length}`), run_id: `run-${calls.length}`, run_result_id: `result-${calls.length}` };
  } }));
  try {
    for (const text of ["첫 질문", "둘째 질문", "셋째 질문"]) {
      await s18Type(workspace, text);
      await workspace.act(async () => { await s18Submit(workspace); });
    }
    const text = workspace.container.textContent;
    const order = ["첫 질문", "답변 1", "둘째 질문", "PROVIDER_UNAVAILABLE", "셋째 질문", "답변 3"].map((token) => text.indexOf(token));
    assert.ok(order.every((index) => index >= 0), `모든 항목이 보여야 한다: ${order}`);
    assert.deepEqual([...order].sort((a, b) => a - b), order, "시간순으로 쌓인다");
    assert.equal(findElements(workspace.container, (node) => node.getAttribute?.("class") === "user-message").length, 3);
  } finally { await workspace.cleanup(); }
});

test("답변이 제한 시간을 넘기면 코드 대신 이유와 할 일을 알리고 같은 질문을 다시 보낼 수 있다", async () => {
  const calls = [];
  const workspace = await mountS17ReconnectWorkspace(s18Adapter({ askQuestion: async (input) => {
    calls.push(input.question);
    if (calls.length === 1) throw new Error("TEXT_GENERATION_TIMEOUT");
    return s18Answer();
  } }));
  try {
    const textarea = await s18Type(workspace, "긴 비교 질문");
    await workspace.act(async () => { await s18Submit(workspace); });
    assert.match(workspace.container.textContent, /답변이 제한 시간 안에 끝나지 않았습니다/u);
    assert.doesNotMatch(workspace.container.textContent, /TEXT_GENERATION_TIMEOUT|입력을 확인/u);
    assert.equal(textarea.value, "긴 비교 질문");
    await workspace.act(async () => { await s18Submit(workspace); });
    assert.deepEqual(calls, ["긴 비교 질문", "긴 비교 질문"]);
  } finally { await workspace.cleanup(); }
});

test("저장된 대화는 새로 고침·재로그인 뒤 질문과 답변으로 복원된다", async () => {
  const workspace = await mountS17ReconnectWorkspace(s18Adapter({
    loadChatTurns: async () => [
      { run_id: "run-a", created_at: "2026-10-27T00:00:00Z", state: "completed", question: "저장된 질문", context_mode: "raw_only", unavailable: false,
        answer: { ...s18Answer("저장된 답변"), run_id: "run-a", run_result_id: "result-a", mode: "explicit_source_lookup", grounding: "ungrounded", source_scope_summary: null, mismatch: null, next_actions: [] } },
      { run_id: "run-b", created_at: "2026-10-27T00:01:00Z", state: "failed", question: "실패한 질문", context_mode: "raw_only", unavailable: false, answer: null },
    ],
  }));
  try {
    const text = workspace.container.textContent;
    assert.ok(text.indexOf("저장된 질문") >= 0 && text.indexOf("저장된 답변") > text.indexOf("저장된 질문"));
    assert.ok(text.indexOf("실패한 질문") > text.indexOf("저장된 답변"));
    assert.match(text, /질문 실행에 실패했습니다/u);
  } finally { await workspace.cleanup(); }
});

test("S18 질문 대기 중 늦은 저장 답변 조회는 현재 질문을 이전 답변으로 덮지 않는다", async () => {
  const history = deferred(), pending = deferred(); let submission;
  const workspace = await mountS17ReconnectWorkspace(s18Adapter({ loadNotebookConversation: async () => history.promise,
    askQuestion: async () => pending.promise,
  }));
  try {
    await s18Type(workspace); await workspace.act(async () => { submission = s18Submit(workspace); });
    await workspace.act(async () => { history.resolve(s18Answer("늦게 조회된 이전 답변")); await Promise.resolve(); });
    assert.doesNotMatch(workspace.container.textContent, /늦게 조회된 이전 답변/u);
    assert.ok(findElements(workspace.container, node => node.getAttribute?.("role") === "status" && /답변.*기다/u.test(node.textContent)).length);
    await workspace.act(async () => { pending.resolve(s18Answer()); await submission; });
    assert.match(workspace.container.textContent, /새 답변/u);
  } finally {
    await workspace.act(async () => { history.resolve(s18Answer()); pending.resolve(s18Answer()); if (submission) await submission; });
    await workspace.cleanup();
  }
});

test("S18 질문 부족 답변은 서버 원문과 기존 다음 행동을 그대로 표시한다", async () => {
  const workspace = await mountS17ReconnectWorkspace(s18Adapter({ askQuestion: async () => ({
    ...s18Answer("서버가 반환한 부족 안내 <원문>"), insufficient: true,
    mode: "explicit_source_lookup", grounding: "source_evidence_unavailable", source_scope_summary: "선택한 자료 범위",
    mismatch: { code: "SOURCE_SCOPE_MISMATCH", detail: "질문에 필요한 근거가 없습니다." }, next_actions: ["다른 Source 선택", "Source 추가"],
  }) }));
  try {
    await s18Type(workspace); await workspace.act(async () => s18Submit(workspace));
    assert.match(workspace.container.textContent, /서버가 반환한 부족 안내 <원문>/u);
    assert.match(workspace.container.textContent, /근거 부족/u);
    assert.match(workspace.container.textContent, /다른 Source 선택/u);
    assert.equal(findElements(workspace.container, node => node.tagName === "A" && node.parentNode?.getAttribute?.("class") === "citation-row").length, 0);
  } finally { await workspace.cleanup(); }
});

for (const scope of ["Source", "Knowledge", "Notebook"]) for (const outcome of ["resolve", "reject"]) {
  test(`S18 질문 ${scope} 전환은 이전 요청을 취소하고 늦은 ${outcome}와 finally가 새 대기를 변경하지 않는다`, async () => {
    const oldRequest = deferred(), newRequest = deferred(), calls = []; let oldSubmission, newSubmission;
    const askQuestion = async (input, options) => { calls.push({ input, options }); return calls.length === 1 ? oldRequest.promise : newRequest.promise; };
    const workspace = await mountS17ReconnectWorkspace(s18Adapter({ askQuestion }));
    try {
      await s18Type(workspace); await workspace.act(async () => { oldSubmission = s18Submit(workspace); });
      if (scope === "Notebook") {
        await workspace.render(s18Adapter({ notebookContext: { notebook_id: "notebook-new", sources: [] }, askQuestion }));
        await s18Type(workspace);
      } else {
        const button = findElements(workspace.container, node => node.tagName === "BUTTON" && node.textContent.includes(scope === "Source" ? "other.pdf" : "Daon 3 · 3.0"))[0];
        assert.ok(button); await workspace.act(async () => button.dispatchEvent(new MinimalEvent("click")));
      }
      await workspace.act(async () => { newSubmission = s18Submit(workspace); });
      assert.equal(calls.length, 2); assert.equal(calls[0].options.signal.aborted, true);
      assert.equal(calls[1].options.signal.aborted, false);
      await workspace.act(async () => {
        if (outcome === "resolve") oldRequest.resolve(s18Answer("OLD_ANSWER")); else oldRequest.reject(new Error("PRIVATE_OLD_ERROR"));
        await oldSubmission;
      });
      assert.equal(findElements(workspace.container, node => node.tagName === "TEXTAREA")[0].disabled, true);
      assert.doesNotMatch(workspace.container.textContent, /OLD_ANSWER|PRIVATE_OLD_ERROR|질문.*실패/u);
      await workspace.act(async () => { newRequest.resolve(s18Answer("NEW_ANSWER")); await newSubmission; });
      assert.match(workspace.container.textContent, /NEW_ANSWER/u);
      assert.equal(findElements(workspace.container, node => node.tagName === "TEXTAREA")[0].disabled, false);
    } finally {
      await workspace.act(async () => { oldRequest.resolve(s18Answer()); newRequest.resolve(s18Answer()); await Promise.all([oldSubmission, newSubmission]); });
      await workspace.cleanup();
    }
  });
}

test("S18 질문 unmount는 요청을 취소하고 늦은 실패를 처리한다", async () => {
  const pending = deferred(); let signal, submission;
  const workspace = await mountS17ReconnectWorkspace(s18Adapter({ askQuestion: async (_input, options) => { signal = options.signal; return pending.promise; } }));
  try { await s18Type(workspace); await workspace.act(async () => { submission = s18Submit(workspace); }); }
  finally { await workspace.cleanup(); }
  pending.reject(new Error("PRIVATE_UNMOUNT_ERROR")); await submission;
  assert.equal(signal.aborted, true);
});

const s18AuthPassword = workspace => findElements(workspace.container, node => node.tagName === "INPUT" && node.getAttribute("aria-label") === "외부 질문 추가 인증 비밀번호")[0];
const s18AuthConfirm = workspace => findElements(workspace.container, node => node.tagName === "BUTTON" && node.textContent === "인증 후 질문 제출")[0];
const s18AuthCancel = workspace => findElements(workspace.container, node => node.tagName === "BUTTON" && node.textContent === "질문 인증 취소")[0];

test("S18 질문 STEP_UP_REQUIRED에서만 재인증하고 같은 입력/key로 한 번 제출하며 비밀번호를 즉시 비운다", async () => {
  const calls = [], grants = [], pending = deferred(); let submission, confirmation;
  const workspace = await mountS17ReconnectWorkspace(s18Adapter({
    askQuestion: async (input, options) => { calls.push({ input, options }); if (calls.length === 1) throw new Error("STEP_UP_REQUIRED"); return s18Answer("인증된 답변"); },
    authorizeQuestion: async (input, options) => { grants.push({ input, options }); return pending.promise; },
  }));
  try {
    await s18Type(workspace);
    await workspace.act(async () => { submission = s18Submit(workspace); await new Promise(resolve => setImmediate(resolve)); });
    assert.equal(calls.length, 1); assert.equal(grants.length, 0);
    const password = s18AuthPassword(workspace);
    assert.ok(password, "추가 인증을 위한 실제 password 입력을 표시한다");
    password.value = "synthetic-password";
    await workspace.act(async () => {
      const onClick = s18Props(s18AuthConfirm(workspace)).onClick;
      confirmation = onClick(); onClick();
      await Promise.resolve();
    });
    assert.equal(grants.length, 1); assert.equal(password.value, "");
    assert.deepEqual(grants[0].input, { ...calls[0].input, password: "synthetic-password" });
    assert.equal(grants[0].options.idempotencyKey, calls[0].options.idempotencyKey);
    assert.equal(grants[0].options.signal, calls[0].options.signal);
    await workspace.act(async () => { pending.resolve({ step_up_authorization_id: "grant-s18" }); await confirmation; await submission; });
    assert.equal(calls.length, 2);
    assert.deepEqual(calls[1].input, calls[0].input);
    assert.equal(calls[1].options.idempotencyKey, calls[0].options.idempotencyKey);
    assert.equal(calls[1].options.stepUpAuthorizationId, "grant-s18");
    assert.match(workspace.container.textContent, /인증된 답변/u);
    assert.equal(s18AuthPassword(workspace), undefined);
  } finally {
    pending.resolve({ step_up_authorization_id: "grant-s18" });
    await workspace.cleanup(); await submission; await confirmation;
  }
});

test("S18 질문 재인증 실패는 안전 안내와 질문을 유지하고 취소는 추가 제출 없이 닫는다", async () => {
  let calls = 0, submission;
  const workspace = await mountS17ReconnectWorkspace(s18Adapter({
    askQuestion: async () => { calls++; throw new Error("STEP_UP_REQUIRED"); },
    authorizeQuestion: async () => { throw new Error("PRIVATE_AUTH_CREDENTIAL_FAILURE"); },
  }));
  try {
    await s18Type(workspace, "보존할 질문");
    await workspace.act(async () => { submission = s18Submit(workspace); await new Promise(resolve => setImmediate(resolve)); });
    assert.ok(s18AuthPassword(workspace));
    s18AuthPassword(workspace).value = "synthetic-password";
    await workspace.act(async () => { await s18Props(s18AuthConfirm(workspace)).onClick(); });
    assert.equal(s18AuthPassword(workspace).value, "");
    assert.doesNotMatch(workspace.container.textContent, /PRIVATE_AUTH_CREDENTIAL_FAILURE|synthetic-password/u);
    assert.ok(findElements(workspace.container, node => node.getAttribute("role") === "alert").length);
    await workspace.act(async () => { s18Props(s18AuthCancel(workspace)).onClick(); await submission; });
    assert.equal(calls, 1); assert.equal(s18AuthPassword(workspace), undefined);
    assert.equal(findElements(workspace.container, node => node.tagName === "TEXTAREA")[0].value, "보존할 질문");
  } finally { await workspace.cleanup(); await submission; }
});

for (const scope of ["Notebook", "Source"]) for (const outcome of ["resolve", "reject"]) {
  test(`S18 질문 ${scope} 전환은 재인증을 취소하고 늦은 ${outcome}의 제출을 차단한다`, async () => {
    const pending = deferred(); let calls = 0, submission, confirmation, signal;
    const workspace = await mountS17ReconnectWorkspace(s18Adapter({
      askQuestion: async () => { calls++; throw new Error("STEP_UP_REQUIRED"); },
      authorizeQuestion: async (_input, options) => { signal = options.signal; return pending.promise; },
    }));
    try {
      await s18Type(workspace);
      await workspace.act(async () => { submission = s18Submit(workspace); await new Promise(resolve => setImmediate(resolve)); });
      assert.ok(s18AuthPassword(workspace)); s18AuthPassword(workspace).value = "synthetic-password";
      await workspace.act(async () => { confirmation = s18Props(s18AuthConfirm(workspace)).onClick(); await Promise.resolve(); });
      if (scope === "Notebook") await workspace.render(s18Adapter({ notebookContext: { notebook_id: "notebook-other", sources: [] } }));
      else await workspace.act(async () => {
        findElements(workspace.container, node => node.tagName === "BUTTON" && node.textContent.includes("other.pdf"))[0].dispatchEvent(new MinimalEvent("click"));
      });
      assert.equal(signal.aborted, true); assert.equal(s18AuthPassword(workspace), undefined);
      await workspace.act(async () => {
        if (outcome === "resolve") pending.resolve({ step_up_authorization_id: "grant-stale" });
        else pending.reject(new Error("PRIVATE_STALE_AUTH"));
        await confirmation; await submission;
      });
      assert.equal(calls, 1); assert.doesNotMatch(workspace.container.textContent, /PRIVATE_STALE_AUTH/u);
    } finally { pending.resolve({ step_up_authorization_id: "grant-stale" }); await workspace.cleanup(); await submission; await confirmation; }
  });
}

test("S18 질문 재인증 중 unmount는 비밀번호를 비우고 늦은 인증 실패를 처리한다", async () => {
  const pending = deferred(); let submission, confirmation, signal, password;
  const workspace = await mountS17ReconnectWorkspace(s18Adapter({
    askQuestion: async () => { throw new Error("STEP_UP_REQUIRED"); },
    authorizeQuestion: async (_input, options) => { signal = options.signal; return pending.promise; },
  }));
  try {
    await s18Type(workspace);
    await workspace.act(async () => { submission = s18Submit(workspace); await new Promise(resolve => setImmediate(resolve)); });
    password = s18AuthPassword(workspace); assert.ok(password); password.value = "synthetic-password";
    await workspace.act(async () => { confirmation = s18Props(s18AuthConfirm(workspace)).onClick(); await Promise.resolve(); });
  } finally { await workspace.cleanup(); }
  pending.reject(new Error("PRIVATE_AUTH_AFTER_UNMOUNT")); await confirmation; await submission;
  assert.equal(signal.aborted, true); assert.equal(password.value, "");
});

test("S18 질문 정책/권한의 다른 안전 오류는 재인증을 자동 요청하지 않는다", async () => {
  let authCalls = 0;
  const workspace = await mountS17ReconnectWorkspace(s18Adapter({
    askQuestion: async () => { throw new Error("EGRESS_POLICY_DENIED"); },
    authorizeQuestion: async () => { authCalls++; },
  }));
  try {
    await s18Type(workspace); await workspace.act(async () => { await s18Submit(workspace); });
    assert.equal(authCalls, 0); assert.equal(s18AuthPassword(workspace), undefined);
    assert.ok(findElements(workspace.container, node => node.getAttribute("role") === "alert").length);
  } finally { await workspace.cleanup(); }
});

test("작업 상담과 명시 Source 확인은 서로 다른 conversation mode로 분류한다", () => {
  assert.equal(classifyConversationIntent("다음 작업을 어떻게 진행할까?"), "work_support");
  assert.equal(classifyConversationIntent("선택한 문서에서 보존 기간을 찾아줘"), "explicit_source_lookup");
  assert.equal(classifyConversationIntent("이 자료로 보고서를 만들어줘"), "source_backed_action");
  assert.equal(classifyConversationIntent("최신 정책을 웹에서 찾아줘"), "approved_web_research");
});

test("S18 질문 내부 모델의 정상 답변은 추가 인증을 요구하지 않는다", async () => {
  let authCalls = 0;
  const workspace = await mountS17ReconnectWorkspace(s18Adapter({
    askQuestion: async () => s18Answer("내부 모델 답변"),
    authorizeQuestion: async () => { authCalls++; throw new Error("UNEXPECTED_AUTHORIZATION"); },
  }));
  try {
    await s18Type(workspace); await workspace.act(async () => { await s18Submit(workspace); });
    assert.equal(authCalls, 0); assert.equal(s18AuthPassword(workspace), undefined);
    assert.match(workspace.container.textContent, /내부 모델 답변/u);
  } finally { await workspace.cleanup(); }
});

test("Source 범위 불일치는 단독 refusal이 아니라 구조화된 다음 행동을 반환한다", () => {
  const result = buildSourceScopeMismatch({
    sourceScopeSummary: "보존 정책과 문서 처리 절차",
    mismatch: "질문은 최신 주가를 요구하지만 선택 Source에는 주가 정보가 없습니다.",
  });
  assert.deepEqual(result, {
    source_scope_summary: "보존 정책과 문서 처리 절차",
    mismatch: "질문은 최신 주가를 요구하지만 선택 Source에는 주가 정보가 없습니다.",
    next_actions: ["다른 Source 선택", "Source 추가", "승인된 웹 조사 요청"],
  });
});

async function mountSourceRetryWorkspace(effectAdapter, suffix) {
  const root = path.resolve(import.meta.dirname, "../..");
  const output = await mkdtemp(path.join(root, `.workspace-source-retry-${suffix}-`));
  const dom = installMinimalDom();
  const { build } = await import("vite");
  const { createElement, act } = await import("react");
  const { createRoot } = await import("react-dom/client");
  await build({ configFile: false, logLevel: "silent", root, build: {
    outDir: output, emptyOutDir: false,
    lib: { entry: path.join(root, "packages/ui/src/product-workspace-shell.jsx"), formats: ["es"], fileName: "source-retry" },
    rollupOptions: { external: ["react", "react-dom", "react-dom/client"] },
  } });
  const entry = (await readdir(output)).find((name) => name.startsWith("source-retry") && /\.m?js$/u.test(name));
  const { ProductWorkspaceShell } = await import(`${pathToFileURL(path.join(output, entry)).href}?sourceRetry=${Date.now()}`);
  const container = dom.document.createElement("div");
  dom.document.body.appendChild(container);
  const reactRoot = createRoot(container);
  await act(async () => {
    reactRoot.render(createElement(ProductWorkspaceShell, { workspaceId: "workspace-1", adapter: effectAdapter }));
    await Promise.resolve();
    await Promise.resolve();
  });
  return {
    container,
    act,
    wait: (ms) => new Promise((resolve) => setTimeout(resolve, ms)),
    cleanup: async () => {
      await act(async () => reactRoot.unmount());
      dom.restore();
      await rm(output, { recursive: true, force: true });
    },
  };
}

const sourceRetryPayload = {
  source_id: "source-1", source_version_id: "version-1", filename: "ready.pdf",
  source_state: "ready", processing_state: "completed", job_state: "completed",
};

test("sheet_cell 실제 React 원문 표는 재진입·강조·safe text·늦은 응답 결속을 유지한다", async (t) => {
  for (const scenario of ['success', 'sheet-markup', 'invalid', 'late-selection', 'late-other-source', 'late-close']) await t.test(scenario, async () => {
    const originalFetch = globalThis.fetch;
    const pending = deferred(); const calls = []; let workspace;
    const sheetName = scenario === 'sheet-markup' ? '<img src=x>' : '납품 계획';
    const locator = { kind: 'sheet_cell', value: JSON.stringify({ sheet: sheetName, range: 'A1' }) };
    const citation = { citation_id: 'citation-cell', source_id: 'source-1', source_version_id: 'version-1', evidence_span_id: 'span-cell', page: 1, origin: 'raw_source', context_item_id: 'source-1', locator };
    const content = { source_version_id: 'version-1', source_sha256: 'a'.repeat(64), sheet_name: sheetName, sheet_visibility: 'visible', selected_range: 'A1', view_range: 'A1:B2', cells: ['A1','B1','A2','B2'].map(address => ({ address, value_type: 'blank', raw_value: null, display_value: null, formula: null, cached_value: null, number_format: null, hidden_row: false, hidden_column: false })), merged_ranges: ['A1:B1'] };
    content.cells[0] = { ...content.cells[0], value_type: 'string', raw_value: '<img onerror=evil()>', display_value: '<script>literal</script>', formula: 'HYPERLINK("https://evil",1)', cached_value: 'saved original' };
    if (scenario === 'invalid') content.source_version_id = 'version-other';
    globalThis.fetch = async (url, init) => { calls.push({ url, init }); if (scenario.startsWith('late-')) await pending.promise; return Response.json(content); };
    try {
      workspace = await mountSourceRetryWorkspace({ ...adapter, async listSources() { return [{ ...sourceRetryPayload, filename: 'qa.xlsx' }, { ...sourceRetryPayload, source_id: 'source-other', source_version_id: 'version-other', filename: 'other.xlsx' }]; }, async listStudioOutputs() { return []; }, citationUrl(value) { return citationContentUrl('workspace-1', value, { notebookId: 'notebook-1' }); }, async loadNotebookConversation() { return { run_id: 'run-cell', run_result_id: 'result-cell', answer: '저장된 셀 근거 답변', insufficient: false, citations: [{ ...citation, content_url: citationContentUrl('workspace-1', citation, { notebookId: 'notebook-1' }) }] }; } }, `xlsx-${scenario}`);
      const link = findElements(workspace.container, node => node.tagName === 'A' && isCitationChip(node))[0];
      assert.ok(link, '저장된 셀 citation이 실제 DOM에 복원되어야 한다');
      assert.ok(link.textContent.includes(`${sheetName} · A1`));
      assert.ok(link.textContent.startsWith('qa.xlsx · '), 'raw_source Citation 앞머리는 소스 이름이다(NB2-U1)');
      await workspace.act(async () => link.dispatchEvent(new MinimalEvent('click')));
      assert.equal(calls.length, 1);
      assert.equal(calls[0].url, '/bff/api/workspaces/workspace-1/citations/citation-cell/content?notebook_id=notebook-1');
      assert.equal(calls[0].init.credentials, 'same-origin');
      if (scenario === 'late-selection') {
        const selected = findElements(workspace.container, node => node.tagName === 'BUTTON' && node.getAttribute?.('aria-pressed') === 'true' && node.textContent.includes('qa.xlsx'))[0];
        await workspace.act(async () => selected.dispatchEvent(new MinimalEvent('click')));
      }
      if (scenario === 'late-other-source') {
        const other = findElements(workspace.container, node => node.tagName === 'BUTTON' && node.textContent.includes('other.xlsx'))[0];
        await workspace.act(async () => other.dispatchEvent(new MinimalEvent('click')));
        assert.equal(other.getAttribute('aria-pressed'), 'true');
      }
      if (scenario === 'late-close') {
        const close = findElements(workspace.container, node => node.tagName === 'BUTTON' && node.textContent === '원문 닫기')[0];
        assert.ok(close); await workspace.act(async () => close.dispatchEvent(new MinimalEvent('click')));
      }
      if (scenario.startsWith('late-')) await workspace.act(async () => { pending.resolve(); await Promise.resolve(); });
      const tables = findElements(workspace.container, node => node.tagName === 'TABLE');
      if (['success', 'sheet-markup'].includes(scenario)) {
        assert.equal(tables.length, 1);
        assert.equal(findElements(tables[0], node => node.tagName === 'TD').length, 4);
        assert.equal(findElements(tables[0], node => node.getAttribute?.('aria-selected') === 'true').length, 1);
        assert.match(tables[0].textContent, /<script>literal<\/script>/);
        assert.match(tables[0].textContent, /HYPERLINK\("https:\/\/evil",1\)/);
        assert.equal(findElements(tables[0], node => ['IMG','SCRIPT','A'].includes(node.tagName)).length, 0);
        const viewer = findElements(workspace.container, node => node.getAttribute?.('aria-label') === '셀 원문')[0];
        assert.ok(viewer.textContent.includes(sheetName));
        assert.equal(findElements(viewer, node => ['IMG','SCRIPT','A'].includes(node.tagName)).length, 0);
        assert.match(workspace.container.textContent, /cached.*재계산/);
        assert.match(workspace.container.textContent, /A1:B1/);
        assert.ok(findElements(workspace.container, node => node.getAttribute?.('class') === 'citation-sheet-scroll').length);
      } else { assert.equal(tables.length, 0); if (scenario === 'invalid') assert.match(workspace.container.textContent, /CITATION_CONTENT_UNAVAILABLE/); }
      if (!['late-selection', 'late-other-source'].includes(scenario)) assert.match(workspace.container.textContent, /저장된 셀 근거 답변/);
    } finally { pending.resolve(); if (workspace) await workspace.cleanup(); globalThis.fetch = originalFetch; }
  });
});

test("PPTX 실제 React 원문은 emoji codepoint 강조·표 위치·safe text·늦은 응답을 결속한다", async(t)=>{
  for(const scenario of ['success','invalid','late-selection','late-other-source','late-close']) await t.test(scenario,async()=>{
    const oldFetch=globalThis.fetch;const pending=deferred();const calls=[];let workspace;
    const locator={kind:'pptx_block',value:'{"block":"s:2:tb:3:r:1:c:2:p:1","start":1,"end":2}'};
    const citation={citation_id:'citation-pptx',source_id:'source-1',source_version_id:'version-1',evidence_span_id:'span-pptx',page:1,origin:'raw_source',context_item_id:'source-1',locator};
    const content={source_version_id:'version-1',source_sha256:'a'.repeat(64),serialization_version:'pptx-structure-v1',selected_block_id:'s:2:tb:3:r:1:c:2:p:1',selected_start:1,selected_end:2,blocks:[
      {block_id:'s:2:sp:2:p:1',ordinal:2,slide:2,object_id:2,block_type:'shape_paragraph',text:'',table:null},
      {block_id:'s:2:tb:3:r:1:c:2:p:1',ordinal:3,slide:2,object_id:3,block_type:'table_cell_paragraph',text:'한😀글 <script>literal</script> https://evil',table:{row:1,column:2,paragraph:1}},
    ]};
    if(scenario==='invalid')content.source_version_id='wrong';
    globalThis.fetch=async(url,init)=>{calls.push({url,init});if(scenario.startsWith('late'))await pending.promise;return Response.json(content);};
    try{
      workspace=await mountSourceRetryWorkspace({...adapter,listSources:async()=>[{...sourceRetryPayload,filename:'qa.pptx'},{...sourceRetryPayload,source_id:'other-source',source_version_id:'other-version',filename:'other.pptx'}],listStudioOutputs:async()=>[],citationUrl:value=>citationContentUrl('workspace-1',value,{notebookId:'notebook-1'}),loadNotebookConversation:async()=>({run_id:'run-pptx',run_result_id:'result-pptx',answer:'저장된 PPTX 답변',insufficient:false,citations:[{...citation,content_url:citationContentUrl('workspace-1',citation,{notebookId:'notebook-1'})}]})},`pptx-${scenario}`);
      const link=findElements(workspace.container,node=>node.tagName==='A'&&isCitationChip(node))[0];
      assert.ok(link);assert.match(link.textContent,/슬라이드 2 · 객체 3 · 표 행 1 · 열 2/);assert.doesNotMatch(link.getAttribute('href'),/#page/);
      await workspace.act(async()=>link.dispatchEvent(new MinimalEvent('click')));
      assert.equal(calls.length,1);assert.equal(calls[0].init.credentials,'same-origin');
      if(scenario.startsWith('late')) assert.match(workspace.container.textContent,/PPTX 원문을 불러오는 중입니다/u);
      if(scenario==='late-selection'){const selected=findElements(workspace.container,node=>node.tagName==='BUTTON'&&node.getAttribute?.('aria-pressed')==='true'&&node.textContent.includes('qa.pptx'))[0];await workspace.act(async()=>selected.dispatchEvent(new MinimalEvent('click')));}
      if(scenario==='late-other-source'){const other=findElements(workspace.container,node=>node.tagName==='BUTTON'&&node.textContent.includes('other.pptx'))[0];await workspace.act(async()=>other.dispatchEvent(new MinimalEvent('click')));assert.equal(other.getAttribute('aria-pressed'),'true');}
      if(scenario==='late-close'){const close=findElements(workspace.container,node=>node.tagName==='BUTTON'&&node.textContent==='원문 닫기')[0];await workspace.act(async()=>close.dispatchEvent(new MinimalEvent('click')));}
      if(scenario.startsWith('late'))await workspace.act(async()=>{pending.resolve();await Promise.resolve();});
      const viewer=findElements(workspace.container,node=>node.getAttribute?.('aria-label')==='PPTX 원문')[0];
      if(scenario==='success'){
        assert.ok(viewer);assert.match(viewer.textContent,/행 1 · 열 2/);assert.doesNotMatch(viewer.textContent,/1쪽|page=1/);
        assert.equal(findElements(viewer,node=>node.tagName==='MARK')[0].textContent,'😀');
        assert.match(viewer.textContent,/<script>literal<\/script>/);assert.equal(findElements(viewer,node=>['A','SCRIPT','IMG'].includes(node.tagName)).length,0);
        assert.ok(findElements(viewer,node=>node.getAttribute?.('class')==='citation-docx-scroll').length);
      }else if(scenario==='invalid'){
        assert.match(viewer.textContent,/PPTX 원문을 확인할 수 없습니다/u);
        assert.match(viewer.textContent,/CITATION_CONTENT_UNAVAILABLE/);
      }
      else assert.equal(viewer,undefined);
    }finally{pending.resolve();if(workspace)await workspace.cleanup();globalThis.fetch=oldFetch;}
  });
});

test('오피스 글자층 근거(pptx_slide·docx_part)는 그 슬라이드·부분의 블록 목록을 원문 창에 그린다',async(t)=>{
  const cases={
    slide:{file:'qa.pptx',label:'PPTX 원문',chip:/슬라이드 3/,locator:{kind:'pptx_slide',value:'{"slide":3}'},page:3,content:{source_version_id:'version-1',source_sha256:'a'.repeat(64),serialization_version:'pptx-structure-v2',slide:3,truncated:true,blocks:[
      {block_id:'s:3:sp:2:p:1',ordinal:7,slide:3,object_id:2,block_type:'shape_paragraph',text:'제목 😀 <script>literal</script>',table:null,kind:'shape'},
      {block_id:'s:3:sp:2:p:2',ordinal:8,slide:3,object_id:2,block_type:'shape_paragraph',text:'',table:null,kind:'shape'},
      {block_id:'s:3:tb:5:r:1:c:2:p:1',ordinal:9,slide:3,object_id:5,block_type:'table_cell_paragraph',text:'57000',table:{row:1,column:2,paragraph:1},kind:'table'},
      {block_id:'s:3:nt:4:p:1',ordinal:10,slide:3,object_id:4,block_type:'notes_paragraph',text:'발표 노트',table:null,kind:'notes'}]}},
    part:{file:'qa.docx',label:'DOCX 원문',chip:/부분 2/,locator:{kind:'docx_part',value:'{"part":2}'},page:2,content:{source_version_id:'version-1',source_sha256:'b'.repeat(64),serialization_version:'docx-structure-v2',part:2,truncated:false,blocks:[
      {block_id:'p:12',ordinal:20,block_type:'paragraph',text:'본문 문단',style_id:null,outline_level:0,table:null,kind:'body'},
      {block_id:'t:13:r:1:c:2:p:1',ordinal:21,block_type:'table_cell_paragraph',text:'KRW',style_id:null,outline_level:null,table:{body_index:13,row:1,column:2,paragraph:1},kind:'table'},
      {block_id:'fn:1:p:1',ordinal:22,block_type:'footnote_paragraph',text:'각주 글자',style_id:null,outline_level:null,table:null,kind:'footnote'}]}},
  };
  for(const [name,item] of Object.entries(cases))for(const scenario of ['success','invalid'])await t.test(`${name}-${scenario}`,async()=>{
    const oldFetch=globalThis.fetch,calls=[];let workspace;
    const citation={citation_id:`citation-${name}`,source_id:'source-1',source_version_id:'version-1',evidence_span_id:`span-${name}`,page:item.page,origin:'raw_source',context_item_id:'source-1',locator:item.locator};
    const content=structuredClone(item.content);if(scenario==='invalid')content.source_version_id='wrong';
    globalThis.fetch=async(url,init)=>{calls.push({url,init});return Response.json(content);};
    try{
      workspace=await mountSourceRetryWorkspace({...adapter,listSources:async()=>[{...sourceRetryPayload,filename:item.file}],listStudioOutputs:async()=>[],citationUrl:value=>citationContentUrl('workspace-1',value,{notebookId:'notebook-1'}),loadNotebookConversation:async()=>({run_id:`run-${name}`,run_result_id:`result-${name}`,answer:'저장된 오피스 답변',insufficient:false,citations:[{...citation,content_url:citationContentUrl('workspace-1',citation,{notebookId:'notebook-1'})}]})},`office-${name}-${scenario}`);
      const link=findElements(workspace.container,node=>node.tagName==='A'&&isCitationChip(node))[0];
      assert.ok(link);assert.match(link.textContent,item.chip);assert.doesNotMatch(link.getAttribute('href'),/#page/);
      await workspace.act(async()=>link.dispatchEvent(new MinimalEvent('click')));
      assert.equal(calls.length,1);assert.equal(calls[0].init.credentials,'same-origin');
      const viewer=findElements(workspace.container,node=>node.getAttribute?.('aria-label')===item.label)[0];
      assert.ok(viewer);
      if(scenario==='success'){
        const articles=findElements(viewer,node=>node.tagName==='ARTICLE');
        assert.equal(articles.length,item.content.blocks.filter(block=>block.text.trim()).length);
        for(const block of item.content.blocks.filter(block=>block.text.trim()))assert.ok(viewer.textContent.includes(block.text));
        assert.equal(findElements(viewer,node=>['A','SCRIPT','IMG'].includes(node.tagName)).length,0);
        assert.ok(findElements(viewer,node=>node.getAttribute?.('class')==='citation-docx-scroll').length);
        if(name==='slide'){assert.match(viewer.textContent,/노트/);assert.match(viewer.textContent,/표 행 1 · 열 2/);assert.match(viewer.textContent,/앞부분만/);}
        else{assert.match(viewer.textContent,/각주/);assert.doesNotMatch(viewer.textContent,/앞부분만/);}
      }else{
        assert.match(viewer.textContent,/원문을 확인할 수 없습니다/u);
        assert.match(viewer.textContent,/CITATION_CONTENT_UNAVAILABLE/);
      }
    }finally{if(workspace)await workspace.cleanup();globalThis.fetch=oldFetch;}
  });
});

test('audio React transcript keeps time, Unicode, lazy binary and stale-response boundary',async(t)=>{
  for(const scenario of ['success','invalid','late-close','late-other-source'])await t.test(scenario,async()=>{
    const oldFetch=globalThis.fetch,pending=deferred(),calls=[];let workspace;
    const locator={kind:'audio_segment',value:'{"segment":"s:1","start_ms":0,"end_ms":1000,"start":1,"end":2}'};
    const citation={citation_id:'citation-audio',source_id:'source-1',source_version_id:'version-1',evidence_span_id:'span-audio',page:1,origin:'raw_source',context_item_id:'source-1',locator};
    const content={source_version_id:'version-1',source_sha256:'a'.repeat(64),transcript_sha256:'b'.repeat(64),duration_ms:1000,
      selected_segment_id:'s:1',selected_start:1,selected_end:2,segments:[{segment_id:'s:1',start_ms:0,end_ms:1000,text:'한😀글 <script>literal</script>'}]};
    if(scenario==='invalid')content.source_version_id='other';
    globalThis.fetch=async(url,init)=>{calls.push({url,init});if(scenario.startsWith('late'))await pending.promise;return Response.json(content);};
    try{
      workspace=await mountSourceRetryWorkspace({...adapter,
        listSources:async()=>[{...sourceRetryPayload,filename:'qa.wav'},{...sourceRetryPayload,source_id:'other-source',source_version_id:'other-version',filename:'other.wav'}],
        listStudioOutputs:async()=>[],citationUrl:value=>citationContentUrl('workspace-1',value,{notebookId:'notebook-1'}),
        loadNotebookConversation:async()=>({run_id:'run-audio',run_result_id:'result-audio',answer:'저장된 음성 답변',insufficient:false,
          citations:[{...citation,content_url:citationContentUrl('workspace-1',citation,{notebookId:'notebook-1'})}]})},`audio-${scenario}`);
      const link=findElements(workspace.container,node=>node.tagName==='A'&&isCitationChip(node))[0];
      assert.ok(link);assert.match(link.textContent,/음성 00:00.000–00:01.000/u);assert.equal(calls.length,0);
      await workspace.act(async()=>link.dispatchEvent(new MinimalEvent('click')));
      assert.equal(calls.length,1);assert.doesNotMatch(calls[0].url,/representation=audio/);
      if(scenario==='late-close'){const close=findElements(workspace.container,node=>node.tagName==='BUTTON'&&node.textContent==='원문 닫기')[0];await workspace.act(async()=>close.dispatchEvent(new MinimalEvent('click')));}
      if(scenario==='late-other-source'){const other=findElements(workspace.container,node=>node.tagName==='BUTTON'&&node.textContent.includes('other.wav'))[0];await workspace.act(async()=>other.dispatchEvent(new MinimalEvent('click')));}
      if(scenario.startsWith('late'))await workspace.act(async()=>{pending.resolve();await Promise.resolve();});
      const viewer=findElements(workspace.container,node=>node.getAttribute?.('aria-label')==='음성 전사 원문')[0];
      if(scenario==='success'){
        assert.ok(viewer);assert.equal(findElements(viewer,node=>node.tagName==='MARK')[0].textContent,'😀');
        assert.match(viewer.textContent,/<script>literal<\/script>/);assert.equal(findElements(viewer,node=>['SCRIPT','AUDIO'].includes(node.tagName)).length,0);
        assert.doesNotMatch(viewer.textContent,/1쪽|page=1/);
      }else if(scenario==='invalid')assert.match(viewer.textContent,/CITATION_CONTENT_UNAVAILABLE/);
      else assert.equal(viewer,undefined);
    }finally{pending.resolve();if(workspace)await workspace.cleanup();globalThis.fetch=oldFetch;}
  });
});

test('audio React binary verifies SHA, seeks only after metadata, ends at bound and releases playback',async()=>{
  const {createHash}=await import('node:crypto');
  const raw=new Uint8Array([82,73,70,70]),hash=createHash('sha256').update(raw).digest('hex');
  const oldFetch=globalThis.fetch,oldCreate=URL.createObjectURL,oldRevoke=URL.revokeObjectURL;
  const oldTimer=globalThis.setTimeout;
  const calls=[],revoked=[];let workspace,pauses=0,plays=0,stopAtEnd;
  globalThis.setTimeout=(callback,delay,...args)=>{if(delay===600)stopAtEnd=callback;return oldTimer(callback,delay,...args);};
  const locator={kind:'audio_segment',value:'{"segment":"s:1","start_ms":200,"end_ms":800,"start":0,"end":1}'};
  const citation={citation_id:'citation-audio',source_id:'source-1',source_version_id:'version-1',evidence_span_id:'span-audio',page:1,origin:'raw_source',context_item_id:'source-1',locator};
  const content={source_version_id:'version-1',source_sha256:hash,transcript_sha256:'b'.repeat(64),duration_ms:1000,
    selected_segment_id:'s:1',selected_start:0,selected_end:1,segments:[{segment_id:'s:1',start_ms:200,end_ms:800,text:'fixture'}]};
  URL.createObjectURL=()=> 'blob:audio-test';URL.revokeObjectURL=url=>revoked.push(url);
  globalThis.fetch=async(url,init)=>{calls.push({url,init});return url.endsWith('&representation=audio')?
    new Response(raw,{headers:{'Content-Type':'audio/wav'}}):Response.json(content);};
  try{
    workspace=await mountSourceRetryWorkspace({...adapter,listSources:async()=>[{...sourceRetryPayload,filename:'qa.wav'}],listStudioOutputs:async()=>[],
      citationUrl:value=>citationContentUrl('workspace-1',value,{notebookId:'notebook-1'}),
      loadNotebookConversation:async()=>({run_id:'run-audio',run_result_id:'result-audio',answer:'fixture',insufficient:false,
        citations:[{...citation,content_url:citationContentUrl('workspace-1',citation,{notebookId:'notebook-1'})}]})},'audio-binary');
    const link=findElements(workspace.container,node=>node.tagName==='A'&&isCitationChip(node))[0];
    await workspace.act(async()=>link.dispatchEvent(new MinimalEvent('click')));
    const prepare=findElements(workspace.container,node=>node.tagName==='BUTTON'&&node.textContent==='원본 불러오기')[0];
    assert.ok(prepare);assert.equal(calls.length,1);
    await workspace.act(async()=>{prepare.dispatchEvent(new MinimalEvent('click'));await new Promise(resolve=>setTimeout(resolve,20));});
    assert.equal(calls.length,2);assert.match(calls[1].url,/&representation=audio$/);
    const player=findElements(workspace.container,node=>node.tagName==='AUDIO')[0];assert.ok(player);
    player.pause=()=>pauses++;player.play=async()=>{plays++;};player.duration=1;player.currentTime=0;
    assert.equal(plays,0);
    await workspace.act(async()=>player.dispatchEvent(new MinimalEvent('loadedmetadata')));
    assert.equal(player.currentTime,0.2);assert.equal(plays,0);
    const play=findElements(workspace.container,node=>node.tagName==='BUTTON'&&node.textContent==='선택 구간 재생')[0];
    await workspace.act(async()=>play.dispatchEvent(new MinimalEvent('click')));assert.equal(plays,1);
    assert.equal(typeof stopAtEnd,'function');
    await workspace.act(async()=>stopAtEnd());
    assert.equal(player.currentTime,0.8);assert.equal(pauses,1);
    player.currentTime=0.9;await workspace.act(async()=>player.dispatchEvent(new MinimalEvent('timeupdate')));
    assert.equal(player.currentTime,0.8);assert.equal(pauses,2);
    player.duration=1.06;
    await workspace.act(async()=>player.dispatchEvent(new MinimalEvent('loadedmetadata')));
    assert.match(workspace.container.textContent,/AUDIO_DURATION_MISMATCH/);
    await workspace.act(async()=>play.dispatchEvent(new MinimalEvent('click')));
    assert.equal(plays,1);assert.equal(pauses,3);
    const close=findElements(workspace.container,node=>node.tagName==='BUTTON'&&node.textContent==='원문 닫기')[0];
    await workspace.act(async()=>close.dispatchEvent(new MinimalEvent('click')));
    assert.equal(pauses,4);assert.deepEqual(revoked,['blob:audio-test']);
  }finally{if(workspace)await workspace.cleanup();globalThis.fetch=oldFetch;URL.createObjectURL=oldCreate;URL.revokeObjectURL=oldRevoke;globalThis.setTimeout=oldTimer;}
});

test('S20 HTTP audio without SubtleCrypto creates AUDIO only after verifying exact original SHA',async()=>{
  const {createHash}=await import('node:crypto');
  // Valid one-second mono PCM16 WAV; no ASR/model/browser decoding is simulated.
  const raw=Buffer.alloc(32044);
  raw.write('RIFF',0);raw.writeUInt32LE(32036,4);raw.write('WAVE',8);
  raw.write('fmt ',12);raw.writeUInt32LE(16,16);raw.writeUInt16LE(1,20);
  raw.writeUInt16LE(1,22);raw.writeUInt32LE(16000,24);raw.writeUInt32LE(32000,28);
  raw.writeUInt16LE(2,32);raw.writeUInt16LE(16,34);raw.write('data',36);raw.writeUInt32LE(32000,40);
  const hash=createHash('sha256').update(raw).digest('hex');
  const oldFetch=globalThis.fetch,originalCrypto=Object.getOwnPropertyDescriptor(globalThis,'crypto');
  const originalCryptoValue=globalThis.crypto,oldCreate=URL.createObjectURL,oldRevoke=URL.revokeObjectURL;
  const calls=[],revoked=[];let workspace;
  const locator={kind:'audio_segment',value:'{"segment":"s:1","start_ms":200,"end_ms":800,"start":0,"end":1}'};
  const citation={citation_id:'citation-audio',source_id:'source-1',source_version_id:'version-1',evidence_span_id:'span-audio',page:1,origin:'raw_source',context_item_id:'source-1',locator};
  const content={source_version_id:'version-1',source_sha256:hash,transcript_sha256:'b'.repeat(64),duration_ms:1000,
    selected_segment_id:'s:1',selected_start:0,selected_end:1,segments:[{segment_id:'s:1',start_ms:200,end_ms:800,text:'원문'}]};
  URL.createObjectURL=()=> 'blob:s20-http-audio';URL.revokeObjectURL=url=>revoked.push(url);
  globalThis.fetch=async(url,init)=>{calls.push({url,init});return url.endsWith('&representation=audio')?
    new Response(raw,{headers:{'Content-Type':'audio/wav'}}):Response.json(content);};
  try{
    Object.defineProperty(globalThis,'crypto',{configurable:true,value:{
      getRandomValues:originalCryptoValue.getRandomValues.bind(originalCryptoValue),
    }});
    assert.equal(globalThis.crypto.subtle,undefined,'HTTP capability double, not a live browser assertion');
    workspace=await mountSourceRetryWorkspace({...adapter,
      listSources:async()=>[{...sourceRetryPayload,filename:'qa.wav'}],listStudioOutputs:async()=>[],
      citationUrl:value=>citationContentUrl('workspace-1',value,{notebookId:'notebook-1'}),
      loadNotebookConversation:async()=>({run_id:'run-audio',run_result_id:'result-audio',answer:'저장된 음성 답변',insufficient:false,
        citations:[{...citation,content_url:citationContentUrl('workspace-1',citation,{notebookId:'notebook-1'})}]})
    },'s20-http-audio');
    const link=findElements(workspace.container,node=>node.tagName==='A'&&isCitationChip(node))[0];
    await workspace.act(async()=>link.dispatchEvent(new MinimalEvent('click')));
    assert.equal(calls.length,1,'전사 표시만으로 바이너리를 가져오지 않는다');
    const mark=findElements(workspace.container,node=>node.tagName==='MARK')[0];
    assert.ok(mark);assert.equal(mark.textContent,'원');
    const foreground=mark.style.color,background=mark.style.backgroundColor;
    assert.equal(typeof foreground,'string','음성 강조는 상속된 밝은 글자색에 의존하지 않는다');
    assert.match(foreground,/^#[0-9a-f]{6}$/iu);
    assert.equal(background,'#fff0a5','기존 음성 강조 배경은 유지한다');
    const luminance=color=>{
      const channels=[1,3,5].map(offset=>parseInt(color.slice(offset,offset+2),16)/255)
        .map(value=>value<=0.04045?value/12.92:((value+0.055)/1.055)**2.4);
      return channels[0]*0.2126+channels[1]*0.7152+channels[2]*0.0722;
    };
    const light=luminance(background),dark=luminance(foreground);
    const contrast=(Math.max(light,dark)+0.05)/(Math.min(light,dark)+0.05);
    assert.ok(contrast>=4.5,`렌더된 음성 mark 색상 대비 ${contrast}:1`);
    const load=findElements(workspace.container,node=>node.tagName==='BUTTON'&&node.textContent==='원본 불러오기')[0];
    assert.ok(load);
    await workspace.act(async()=>{load.dispatchEvent(new MinimalEvent('click'));await new Promise(resolve=>setTimeout(resolve,20));});
    assert.equal(calls.length,2);assert.equal(calls[1].url,'/bff/api/workspaces/workspace-1/citations/citation-audio/content?notebook_id=notebook-1&representation=audio');
    assert.equal(calls[1].init.credentials,'same-origin');assert.equal(calls[1].init.cache,'no-store');
    const player=findElements(workspace.container,node=>node.tagName==='AUDIO')[0];
    assert.ok(player,`검증된 WAV는 SubtleCrypto 없이도 AUDIO를 생성해야 한다: ${workspace.container.textContent}`);
    player.pause=()=>{}; // MinimalDom has no browser media methods; cleanup still runs in React.
    assert.equal(player.getAttribute('src'),'blob:s20-http-audio');
    assert.doesNotMatch(workspace.container.textContent,/AUDIO_CONTENT_UNAVAILABLE/);
    await workspace.act(async()=>findElements(workspace.container,node=>node.tagName==='BUTTON'&&node.textContent==='원문 닫기')[0].dispatchEvent(new MinimalEvent('click')));
    assert.deepEqual(revoked,['blob:s20-http-audio']);
  }finally{
    if(workspace)await workspace.cleanup();
    globalThis.fetch=oldFetch;URL.createObjectURL=oldCreate;URL.revokeObjectURL=oldRevoke;
    if(originalCrypto)Object.defineProperty(globalThis,'crypto',originalCrypto);else delete globalThis.crypto;
  }
});

test('S20 audio wrong SHA creates no AUDIO or Blob URL in HTTP and secure capabilities',async(t)=>{
  for(const secure of [false,true])await t.test(secure?'secure':'HTTP',async()=>{
    const raw=Buffer.alloc(32044);
    raw.write('RIFF',0);raw.writeUInt32LE(32036,4);raw.write('WAVE',8);
    raw.write('fmt ',12);raw.writeUInt32LE(16,16);raw.writeUInt16LE(1,20);
    raw.writeUInt16LE(1,22);raw.writeUInt32LE(16000,24);raw.writeUInt32LE(32000,28);
    raw.writeUInt16LE(2,32);raw.writeUInt16LE(16,34);raw.write('data',36);raw.writeUInt32LE(32000,40);
    const originalCrypto=Object.getOwnPropertyDescriptor(globalThis,'crypto'),originalCryptoValue=globalThis.crypto;
    const oldFetch=globalThis.fetch,oldCreate=URL.createObjectURL;let workspace,created=0;
    const calls=[];
    const citation={citation_id:'citation-audio',source_id:'source-1',source_version_id:'version-1',evidence_span_id:'span-audio',page:1,
      origin:'raw_source',context_item_id:'source-1',locator:{kind:'audio_segment',value:'{"segment":"s:1","start_ms":200,"end_ms":800,"start":0,"end":1}'}};
    const content={source_version_id:'version-1',source_sha256:'0'.repeat(64),transcript_sha256:'b'.repeat(64),duration_ms:1000,
      selected_segment_id:'s:1',selected_start:0,selected_end:1,segments:[{segment_id:'s:1',start_ms:200,end_ms:800,text:'원문'}]};
    URL.createObjectURL=()=>{created++;return 'blob:must-not-exist';};
    globalThis.fetch=async(url,init)=>{calls.push({url,init});return url.endsWith('&representation=audio')?
      new Response(raw,{headers:{'Content-Type':'audio/wav'}}):Response.json(content);};
    try{
      if(!secure)Object.defineProperty(globalThis,'crypto',{configurable:true,value:{getRandomValues:originalCryptoValue.getRandomValues.bind(originalCryptoValue)}});
      workspace=await mountSourceRetryWorkspace({...adapter,
        listSources:async()=>[{...sourceRetryPayload,filename:'qa.wav'}],listStudioOutputs:async()=>[],
        citationUrl:value=>citationContentUrl('workspace-1',value,{notebookId:'notebook-1'}),
        loadNotebookConversation:async()=>({run_id:'run-audio',run_result_id:'result-audio',answer:'저장된 음성 답변',insufficient:false,
          citations:[{...citation,content_url:citationContentUrl('workspace-1',citation,{notebookId:'notebook-1'})}]})
      },'s20-wrong-sha');
      await workspace.act(async()=>findElements(workspace.container,node=>node.tagName==='A'&&isCitationChip(node))[0].dispatchEvent(new MinimalEvent('click')));
      assert.equal(calls.length,1);
      await workspace.act(async()=>{findElements(workspace.container,node=>node.tagName==='BUTTON'&&node.textContent==='원본 불러오기')[0].dispatchEvent(new MinimalEvent('click'));await new Promise(resolve=>setTimeout(resolve,20));});
      assert.equal(calls.length,2);
      assert.match(workspace.container.textContent,/AUDIO_CONTENT_UNAVAILABLE/);
      assert.equal(findElements(workspace.container,node=>node.tagName==='AUDIO').length,0);
      assert.equal(created,0,'해시 불일치 원본의 Blob URL 생성 금지');
    }finally{
      if(workspace)await workspace.cleanup();globalThis.fetch=oldFetch;URL.createObjectURL=oldCreate;
      if(originalCrypto)Object.defineProperty(globalThis,'crypto',originalCrypto);else delete globalThis.crypto;
    }
  });
});

test("DOCX 실제 React 원문은 emoji codepoint 강조·표 위치·safe text·늦은 응답을 결속한다", async(t)=>{
  for(const scenario of ['success','invalid','late-selection','late-other-source','late-close']) await t.test(scenario,async()=>{
    const oldFetch=globalThis.fetch;const pending=deferred();const calls=[];let workspace;
    const locator={kind:'docx_block',value:'{"block":"t:3:r:1:c:2:p:1","start":1,"end":2}'};
    const citation={citation_id:'citation-docx',source_id:'source-1',source_version_id:'version-1',evidence_span_id:'span-docx',page:1,origin:'raw_source',context_item_id:'source-1',locator};
    const content={source_version_id:'version-1',source_sha256:'a'.repeat(64),serialization_version:'docx-structure-v1',selected_block_id:'t:3:r:1:c:2:p:1',selected_start:1,selected_end:2,blocks:[
      {block_id:'p:2',ordinal:2,block_type:'paragraph',text:'',style_id:null,outline_level:null,table:null},
      {block_id:'t:3:r:1:c:2:p:1',ordinal:3,block_type:'table_cell_paragraph',text:'한😀글 <script>literal</script> https://evil',style_id:null,outline_level:null,table:{body_index:3,row:1,column:2,paragraph:1}},
    ]};
    if(scenario==='invalid')content.source_version_id='wrong';
    globalThis.fetch=async(url,init)=>{calls.push({url,init});if(scenario.startsWith('late'))await pending.promise;return Response.json(content);};
    try{
      workspace=await mountSourceRetryWorkspace({...adapter,listSources:async()=>[{...sourceRetryPayload,filename:'qa.docx'},{...sourceRetryPayload,source_id:'other-source',source_version_id:'other-version',filename:'other.docx'}],listStudioOutputs:async()=>[],citationUrl:value=>citationContentUrl('workspace-1',value,{notebookId:'notebook-1'}),loadNotebookConversation:async()=>({run_id:'run-docx',run_result_id:'result-docx',answer:'저장된 DOCX 답변',insufficient:false,citations:[{...citation,content_url:citationContentUrl('workspace-1',citation,{notebookId:'notebook-1'})}]})},`docx-${scenario}`);
      const link=findElements(workspace.container,node=>node.tagName==='A'&&isCitationChip(node))[0];
      assert.ok(link);assert.match(link.textContent,/t:3:r:1:c:2:p:1/);assert.doesNotMatch(link.getAttribute('href'),/#page/);
      await workspace.act(async()=>link.dispatchEvent(new MinimalEvent('click')));
      assert.equal(calls.length,1);assert.equal(calls[0].init.credentials,'same-origin');
      if(scenario==='late-selection'){const selected=findElements(workspace.container,node=>node.tagName==='BUTTON'&&node.getAttribute?.('aria-pressed')==='true'&&node.textContent.includes('qa.docx'))[0];await workspace.act(async()=>selected.dispatchEvent(new MinimalEvent('click')));}
      if(scenario==='late-other-source'){const other=findElements(workspace.container,node=>node.tagName==='BUTTON'&&node.textContent.includes('other.docx'))[0];await workspace.act(async()=>other.dispatchEvent(new MinimalEvent('click')));assert.equal(other.getAttribute('aria-pressed'),'true');}
      if(scenario==='late-close'){const close=findElements(workspace.container,node=>node.tagName==='BUTTON'&&node.textContent==='원문 닫기')[0];await workspace.act(async()=>close.dispatchEvent(new MinimalEvent('click')));}
      if(scenario.startsWith('late'))await workspace.act(async()=>{pending.resolve();await Promise.resolve();});
      const viewer=findElements(workspace.container,node=>node.getAttribute?.('aria-label')==='DOCX 원문')[0];
      if(scenario==='success'){
        assert.ok(viewer);assert.match(viewer.textContent,/행 1 · 열 2/);assert.doesNotMatch(viewer.textContent,/1쪽|page=1/);
        assert.equal(findElements(viewer,node=>node.tagName==='MARK')[0].textContent,'😀');
        assert.match(viewer.textContent,/<script>literal<\/script>/);assert.equal(findElements(viewer,node=>['A','SCRIPT','IMG'].includes(node.tagName)).length,0);
        assert.ok(findElements(viewer,node=>node.getAttribute?.('class')==='citation-docx-scroll').length);
      }else if(scenario==='invalid')assert.match(viewer.textContent,/CITATION_CONTENT_UNAVAILABLE/);
      else assert.equal(viewer,undefined);
    }finally{pending.resolve();if(workspace)await workspace.cleanup();globalThis.fetch=oldFetch;}
  });
});

test("Image Citation은 같은 출처 원문과 EXIF 표시 기준 Region을 화면에서 연다", async () => {
  const citation = { citation_id: "citation-image", source_id: "source-1", source_version_id: "version-1", evidence_span_id: "span-image", page: 1, origin: "raw_source", context_item_id: "source-1", locator: { kind: "image_region", value: "5,7,80,20,120,60" } };
  const workspace = await mountSourceRetryWorkspace({ ...adapter,
    citationUrl(value) { return citationContentUrl("workspace-1", value, { notebookId: "notebook-1" }); },
    async listSources() { return [{ ...sourceRetryPayload, filename: "qa.png" }]; },
    async listStudioOutputs() { return []; },
    async loadNotebookConversation() { return { run_id: "run-image", run_result_id: "result-image", answer: "이미지의 근거 답변", insufficient: false, citations: [{ ...citation, content_url: citationContentUrl("workspace-1", citation, { notebookId: "notebook-1" }) }] }; },
  }, "image-region");
  try {
    const link = findElements(workspace.container, (node) => node.tagName === "A" && isCitationChip(node))[0];
    assert.ok(link);
    await workspace.act(async () => link.dispatchEvent(new MinimalEvent("click")));
    const image = findElements(workspace.container, (node) => node.tagName === "IMG")[0];
    assert.ok(image, "원문 이미지가 실제 DOM에 있어야 한다");
    assert.equal(image.getAttribute("src"), link.getAttribute("href"));
    assert.match(image.getAttribute("src"), /^\/bff\//u);
    Object.defineProperties(image, { naturalWidth: { value: 120 }, naturalHeight: { value: 60 } });
    await workspace.act(async () => image.dispatchEvent(new MinimalEvent("load")));
    const highlight = findElements(workspace.container, (node) => node.getAttribute?.("class") === "citation-image-region")[0];
    assert.ok(highlight);
    assert.equal(highlight.style.left, `${5 / 120 * 100}%`);
    assert.equal(highlight.style.top, `${7 / 60 * 100}%`);
    assert.equal(highlight.style.width, `${80 / 120 * 100}%`);
    assert.equal(highlight.style.height, `${20 / 60 * 100}%`);
    assert.match(workspace.container.textContent, /이미지의 근거 답변/u);
    const selection = findElements(workspace.container, (node) => node.tagName === "BUTTON" && node.getAttribute?.("aria-pressed") === "true" && node.textContent.includes("qa.png"))[0];
    assert.ok(selection);
    await workspace.act(async () => selection.dispatchEvent(new MinimalEvent("click")));
    assert.equal(findElements(workspace.container, (node) => node.tagName === "IMG").length, 0, "선택 해제 후 이전 원문 영역이 남지 않아야 한다");
  } finally { await workspace.cleanup(); }
});

test("Image Citation 닫기는 원문 표시만 제거한다", async () => {
  const citation = { citation_id: "citation-image", source_id: "source-1", source_version_id: "version-1", evidence_span_id: "span-image", page: 1, origin: "raw_source", context_item_id: "source-1", locator: { kind: "image_region", value: "5,7,80,20,120,60" }, content_url: "/bff/api/workspaces/workspace-1/citations/citation-image/content?notebook_id=notebook-1" };
  const workspace = await mountSourceRetryWorkspace({ ...adapter,
    async listSources() { return [sourceRetryPayload]; }, async listStudioOutputs() { return []; },
    async loadNotebookConversation() { return { run_id: "run-image", run_result_id: "result-image", answer: "원문 근거 답변", insufficient: false, citations: [citation] }; },
  }, "image-close");
  try {
    const link = findElements(workspace.container, (node) => node.tagName === "A" && isCitationChip(node))[0];
    await workspace.act(async () => link.dispatchEvent(new MinimalEvent("click")));
    const close = findElements(workspace.container, (node) => node.tagName === "BUTTON" && node.textContent === "원문 닫기")[0];
    await workspace.act(async () => close.dispatchEvent(new MinimalEvent("click")));
    assert.equal(findElements(workspace.container, (node) => node.tagName === "IMG").length, 0);
    assert.match(workspace.container.textContent, /원문 근거 답변/u);
  } finally { await workspace.cleanup(); }
});

test("HTTP QA React 질문은 randomUUID 없이 실제 adapter와 secure idempotency key를 사용한다", async () => {
  const originalCrypto = Object.getOwnPropertyDescriptor(globalThis, "crypto");
  const calls = [];
  let workspace;
  try {
    Object.defineProperty(globalThis, "crypto", {
      configurable: true,
      value: { getRandomValues(bytes) { bytes.fill(7); return bytes; } },
    });
    workspace = await mountSourceRetryWorkspace({
      ...adapter,
      async listSources() { return []; },
      async listStudioOutputs() { return []; },
      async askQuestion(input, options) {
        calls.push({ input, options });
        return { run_id: "run-1", run_result_id: "result-1", answer: "응답", insufficient: false, citations: [] };
      },
    }, "http-qa-question");
    const textarea = findElements(workspace.container, (node) => node.tagName === "TEXTAREA")[0];
    const textareaProps = textarea[Object.keys(textarea).find((key) => key.startsWith("__reactProps$"))];
    textarea.value = "다음 작업은?";
    await workspace.act(async () => textareaProps.onChange({ currentTarget: textarea, target: textarea }));
    const form = findElements(workspace.container, (node) => node.tagName === "FORM" && node.getAttribute("class") === "conversation-composer")[0];
    const formProps = form[Object.keys(form).find((key) => key.startsWith("__reactProps$"))];
    await workspace.act(async () => formProps.onSubmit({ preventDefault() {} }));
    assert.equal(calls.length, 1);
    assert.equal(calls[0].input.question, "다음 작업은?");
    assert.match(calls[0].options.idempotencyKey, /^[0-9a-f]{8}-[0-9a-f]{4}-4[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$/u);
  } finally {
    if (workspace) await workspace.cleanup();
    if (originalCrypto) Object.defineProperty(globalThis, "crypto", originalCrypto);
    else delete globalThis.crypto;
  }
});

test("HTTP QA React TXT 선택은 randomUUID 없이 실제 Source POST를 전송한다", async () => {
  const originalCrypto = Object.getOwnPropertyDescriptor(globalThis, "crypto");
  const calls = [];
  let workspace;
  try {
    Object.defineProperty(globalThis, "crypto", {
      configurable: true,
      value: { getRandomValues(bytes) { bytes.fill(7); return bytes; } },
    });
    workspace = await mountSourceRetryWorkspace({
      ...adapter,
      async listSources() { return []; },
      async listStudioOutputs() { return []; },
      async uploadPdf(file) {
        return uploadSource("workspace-1", file, {
          notebookId: "notebook-1",
          fetchImpl: async (url, init) => {
            calls.push({ url, init });
            return Response.json({ data: {
              source_id: "source-1", source_version_id: "version-1", object_id: "a".repeat(32),
              digest_sha256: "b".repeat(64), byte_size: file.size, status: "accepted", replayed: false,
              processing_run_id: "processing-1", processing_state: "processing", job_state: "queued",
            }, meta: { trace_id: "trace-1", workspace_id: "workspace-1" } }, { status: 202 });
          },
        });
      },
      async getProcessingStatus() { return {
        processing_run_id: "processing-1", source_id: "source-1", source_version_id: "version-1",
        processing_state: "completed", source_state: "ready", job_state: "completed", safe_error_code: null,
      }; },
    }, "http-qa-upload");
    const addButton = findElements(workspace.container, (node) => node.tagName === "BUTTON" && node.getAttribute?.("class") === "source-add-button")[0];
    await workspace.act(async () => addButton.dispatchEvent(new MinimalEvent("click")));
    assert.match(workspace.container.textContent, /질문·Studio 처리 지원: PDF\(문서 모델 필요\), TXT\/MD\/CSV/u);
    assert.match(workspace.container.textContent, /PNG\/JPG\/JPEG\(내부 Vision 모델·OCR 필요\)/u);
    assert.match(workspace.container.textContent, /XLSX\(내부 모델·셀 검증 필요\)/u);
    assert.match(workspace.container.textContent, /PPTX·DOCX\(원본 그대로 받음: 병합 표·묶음 도형·노트·머리말 포함, 내부 모델 필요\. 매크로·암호·외부 그림 연결 파일은 받지 않음\)/u);
    assert.doesNotMatch(workspace.container.textContent, /제한형|병합 없는 단순 표/u);
    assert.match(workspace.container.textContent, /WAV\(PCM16·1~120초·25MiB, QA 내부 ASR와 의미 모델 필요\)/u);
    assert.match(workspace.container.textContent, /MP3\/M4A는 미지원/u);
    assert.ok(findElements(workspace.container,node=>node.tagName==='INPUT'&&node.getAttribute?.('accept')?.split(',').includes('.wav')).length);
    const fileInput = findElements(workspace.container, (node) => node.tagName === "INPUT" && node.getAttribute?.("accept")?.includes(".txt"))[0];
    assert.ok(fileInput.getAttribute('accept').split(',').includes('.xlsx'));
    assert.ok(fileInput.getAttribute('accept').split(',').includes('.docx'));
    assert.ok(fileInput.getAttribute('accept').split(',').includes('.pptx'));
    // WO-N11 ③-0: 템플릿 파일(.potx·.dotx)도 올릴 수 있다(문서 템플릿 전용).
    assert.ok(fileInput.getAttribute('accept').split(',').includes('.potx'));
    assert.ok(fileInput.getAttribute('accept').split(',').includes('.dotx'));
    assert.match(workspace.container.textContent, /POTX·DOTX\(문서 템플릿 전용/u);
    assert.equal(fileInput.getAttribute('accept').split(',').includes('.mp3'), false);
    Object.defineProperty(fileInput, "files", {
      configurable: true, value: [new File(["ORANGE-COMPASS-42"], "notes.txt", { type: "text/plain" })],
    });
    await workspace.act(async () => { fileInput.dispatchEvent(new MinimalEvent("change")); await Promise.resolve(); await Promise.resolve(); });
    assert.equal(calls.length, 1);
    assert.equal(calls[0].url, "/bff/api/workspaces/workspace-1/sources");
    assert.match(calls[0].init.headers["Idempotency-Key"], /^source-[0-9a-f]{8}-[0-9a-f]{4}-4[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$/u);
  } finally {
    if (workspace) await workspace.cleanup();
    if (originalCrypto) Object.defineProperty(globalThis, "crypto", originalCrypto);
    else delete globalThis.crypto;
  }
});

test("같은 PDF를 다시 선택해도 Source 업로드 change가 재실행된다", async () => {
  let uploadCalls = 0;
  let listSourcesCalls = 0;
  const submissions = new Map();
  const workspace = await mountSourceRetryWorkspace({
    ...adapter,
    async listSources() {
      listSourcesCalls += 1;
      const latest = [...submissions.values()].at(-1);
      return latest ? [{
        source_id: latest.source_id,
        source_version_id: latest.source_version_id,
        filename: "same.pdf",
        source_state: "ready",
        processing_state: "completed",
        job_state: "completed",
      }] : [];
    },
    async listStudioOutputs() { return []; },
    async uploadPdf() {
      uploadCalls += 1;
      const submission = {
        processing_run_id: `processing-${uploadCalls}`,
        source_id: `source-${uploadCalls}`,
        source_version_id: `version-${uploadCalls}`,
      };
      submissions.set(submission.processing_run_id, submission);
      return submission;
    },
    async getProcessingStatus(processingRunId) {
      const submission = submissions.get(processingRunId);
      return {
        ...submission,
        processing_state: "completed",
        source_state: "ready",
        job_state: "completed",
        safe_error_code: null,
      };
    },
  }, "same-file");
  try {
    const fileInput = findElements(workspace.container, (node) => (
      node.tagName === "INPUT" && node.getAttribute?.("accept") === "application/pdf"
    ))[0];
    const sameFile = { name: "same.pdf", type: "application/pdf", size: 4 };
    const selectSameFile = () => {
      const browserValue = "C:\\fakepath\\same.pdf";
      if (fileInput.value === browserValue) return;
      fileInput.value = browserValue;
      Object.defineProperty(fileInput, "files", { configurable: true, value: [sameFile] });
      fileInput.dispatchEvent(new MinimalEvent("change"));
    };

    await workspace.act(async () => { selectSameFile(); await Promise.resolve(); await Promise.resolve(); });
    await workspace.act(async () => { selectSameFile(); await Promise.resolve(); await Promise.resolve(); });
    await workspace.act(async () => workspace.wait(50));

    assert.equal(uploadCalls, 2);
    assert.equal(fileInput.value, "");
    assert.equal(listSourcesCalls, 3);
    assert.match(workspace.container.textContent, /same\.pdf/u);
    assert.doesNotMatch(workspace.container.textContent, /처리 중 · 잠시만 기다려 주세요/u);
  } finally {
    await workspace.cleanup();
  }
});

test("Source transient fetch TypeError는 bounded 1회 retry 후 정상 복구한다", async () => {
  let calls = 0;
  const workspace = await mountSourceRetryWorkspace({
    ...adapter,
    async listSources() {
      calls += 1;
      if (calls === 1) throw new TypeError("Failed to fetch");
      return [sourceRetryPayload];
    },
    async listStudioOutputs() { return []; },
  }, "transient");
  try {
    await workspace.act(async () => workspace.wait(350));
    assert.equal(calls, 2);
    assert.match(workspace.container.textContent, /ready\.pdf/u);
    assert.doesNotMatch(workspace.container.textContent, /Source를 불러오지 못했습니다/u);
  } finally {
    await workspace.cleanup();
  }
});

test("Source retry 대기 중 AbortError는 재호출하지 않는다", async () => {
  let calls = 0;
  let observedSignal;
  const workspace = await mountSourceRetryWorkspace({
    ...adapter,
    async listSources({ signal }) {
      calls += 1;
      observedSignal = signal;
      await new Promise((resolve, reject) => {
        signal.addEventListener("abort", () => reject(Object.assign(new Error("aborted"), { name: "AbortError" })), { once: true });
      });
      return [sourceRetryPayload];
    },
    async listStudioOutputs() { return []; },
  }, "abort");
  try {
    assert.equal(calls, 1);
    assert.equal(observedSignal.aborted, false);
  } finally {
    await workspace.cleanup();
    await new Promise((resolve) => setTimeout(resolve, 300));
    assert.equal(calls, 1);
  }
});

test("Source contract 오류는 retry하지 않고 1회 호출로 안전 오류를 유지한다", async () => {
  let calls = 0;
  const workspace = await mountSourceRetryWorkspace({
    ...adapter,
    async listSources() {
      calls += 1;
      throw new Error("SOURCE_LIST_RESPONSE_INVALID");
    },
    async listStudioOutputs() { return []; },
  }, "contract");
  try {
    await workspace.act(async () => workspace.wait(350));
    assert.equal(calls, 1);
    assert.match(workspace.container.textContent, /Source를 불러오지 못했습니다/u);
  } finally {
    await workspace.cleanup();
  }
});

test("질문 실패는 로드된 Source·Studio 잠금을 보존하고 안전 오류만 투영한다", () => {
  const current = {
    ...createProductWorkspaceState({ status: "ready" }),
    sources: [{ sourceId: "source-1", sourceVersionId: "version-1", filename: "ready.pdf", ready: true }],
    selectedSource: { sourceId: "source-1", sourceVersionId: "version-1", filename: "ready.pdf", ready: true },
    studioLocks: [{ lock_type: "ruleset", version: "v1" }],
    studioOutputs: [{ studio_output_id: "output-1" }],
  };

  const failed = projectQuestionFailureState(current, new Error("TEXT_MODEL_NOT_SELECTED"));

  assert.equal(failed.status, "ready");
  assert.equal(failed.safeError, null);
  assert.equal(failed.conversationSafeError, "TEXT_MODEL_NOT_SELECTED");
  assert.deepEqual(failed.sources, current.sources);
  assert.deepEqual(failed.selectedSource, current.selectedSource);
  assert.deepEqual(failed.studioLocks, current.studioLocks);
  assert.deepEqual(failed.studioOutputs, current.studioOutputs);
});

test("Product Workspace Adapter는 exact 7개 메서드를 요구한다", () => {
  assert.equal(assertProductWorkspaceAdapter(adapter), adapter);
  assert.throws(
    () => assertProductWorkspaceAdapter({ ...adapter, createReport: undefined }),
    /WORKSPACE_ADAPTER_INVALID/,
  );
});

test("근거 보고서는 Raw·Daon 혼합 Context의 sufficient Citation 답변이면 생성 가능하다", () => {
  const ready = {
    ...createProductWorkspaceState({ status: "ready" }),
    selectedSource: { sourceId: "source-1", sourceVersionId: "version-1" },
    answer: {
      run_id: "run-1", run_result_id: "result-1", answer: "근거 답변",
      insufficient: false,
      citations: [{ citation_id: "citation-1", source_id: "source-1", source_version_id: "version-1", evidence_span_id: "span-1", page: 2, origin: "raw_source", context_item_id: "source-1", locator: { kind: "page", value: "2" } }],
    },
  };
  assert.equal(canCreateGroundedReport(ready), true);
  assert.equal(canCreateGroundedReport({ ...ready, answer: { ...ready.answer, insufficient: true } }), false);
  assert.equal(canCreateGroundedReport({ ...ready, answer: { ...ready.answer, citations: [] } }), false);
  const daonOnly = {
    ...ready, selectedSource: null,
    answer: { ...ready.answer, citations: [{
      ...ready.answer.citations[0], source_id: "source-daon", source_version_id: "version-daon",
      origin: "daon_knowledge", context_item_id: "package-daon", locator: { kind: "section", value: "summary" },
    }] },
  };
  assert.equal(canCreateGroundedReport(daonOnly), true);
  assert.equal(canCreateGroundedReport({ ...daonOnly, answer: { ...daonOnly.answer, citations: [{ ...daonOnly.answer.citations[0], source_version_id: "" }] } }), false);
});

test("재진입은 명시 선택이 없을 때만 최근 Citation의 정확한 ready Notebook Source를 복원한다", async () => {
  const root = path.resolve(import.meta.dirname, "../..");
  const output = await mkdtemp(path.join(root, ".workspace-citation-selection-react-"));
  const dom = installMinimalDom(); let reactRoot;
  try {
    const { build } = await import("vite"); const { createElement, act } = await import("react"); const { createRoot } = await import("react-dom/client");
    await build({ configFile: false, logLevel: "silent", root, build: { outDir: output, emptyOutDir: false,
      lib: { entry: path.join(root, "packages/ui/src/product-workspace-shell.jsx"), formats: ["es"], fileName: "citation-selection" },
      rollupOptions: { external: ["react", "react-dom", "react-dom/client"] } } });
    const entry = (await readdir(output)).find((name) => /\.m?js$/u.test(name));
    const { ProductWorkspaceShell } = await import(pathToFileURL(path.join(output, entry)).href);
    const first = { source_id: "source-original", source_version_id: "version-original", filename: "original.txt", source_state: "ready", processing_state: "completed", job_state: "completed" };
    const knowledge = { ...first, source_id: "source-knowledge", source_version_id: "version-knowledge", filename: "registered.json" };
    const citation = { citation_id: "citation-1", source_id: knowledge.source_id, source_version_id: knowledge.source_version_id,
      evidence_span_id: "span-1", page: 1, origin: "raw_source", context_item_id: knowledge.source_id, locator: { kind: "page", value: "1" } };
    for (const scenario of [
      { name: "restore", expected: knowledge, citation },
      { name: "wrong-version", expected: first, citation: { ...citation, source_version_id: "old-version" } },
      { name: "not-in-notebook", expected: first, citation: { ...citation, source_id: "private-source" } },
      { name: "unready", expected: first, citation, unready: true },
      { name: "history-failed", expected: first, failure: true },
      { name: "explicit", expected: first, citation, explicit: first },
      { name: "explicit-knowledge", expected: knowledge, citation: { ...citation, source_id: first.source_id, source_version_id: first.source_version_id }, explicit: knowledge },
    ]) {
      const effectAdapter = { ...adapter,
        async listSources() { return [first, scenario.unready ? { ...knowledge, job_state: "pending" } : knowledge]; },
        async listStudioOutputs() { return []; },
        async loadNotebookConversation() { if (scenario.failure) throw new Error("CONVERSATION_UNAVAILABLE");
          return { run_id: "run-1", run_result_id: "result-1", answer: "저장된 지식 답변", insufficient: false, citations: [scenario.citation] }; },
      };
      const state = createProductWorkspaceState({ status: "loading" });
      if (scenario.explicit) state.selectedSource = { sourceId: scenario.explicit.source_id, sourceVersionId: scenario.explicit.source_version_id, ready: true };
      const container = dom.document.createElement("div"); dom.document.body.appendChild(container); reactRoot = createRoot(container);
      await act(async () => { reactRoot.render(createElement(ProductWorkspaceShell, { workspaceId: "workspace-1", adapter: effectAdapter, state })); await Promise.resolve(); await Promise.resolve(); });
      const sourceButton = (filename) => findElements(container, (node) => node.tagName === "BUTTON" && node.textContent.includes(filename) && node.getAttribute("aria-pressed") !== null)[0];
      assert.equal(sourceButton(scenario.expected.filename).getAttribute("aria-pressed"), "true", scenario.name);
      if (scenario.name === "restore") {
        assert.match(container.textContent, /빠른 근거 보고서/);
        await act(async () => { sourceButton(first.filename).dispatchEvent(new MinimalEvent("click")); });
        assert.equal(sourceButton(first.filename).getAttribute("aria-pressed"), "true", "explicit click must select original Source");
      }
      await act(async () => reactRoot.unmount()); reactRoot = null; dom.document.body.removeChild(container);
    }
  } finally { if (reactRoot) await import("react").then(({ act }) => act(async () => reactRoot.unmount())); dom.restore(); await rm(output, { recursive: true, force: true }); }
});

test("생산 지식 등록 성공은 실제 Notebook Source 재조회 후 새 자료를 선택 가능하게 한다", async () => {
  const root = path.resolve(import.meta.dirname, "../..");
  const output = await mkdtemp(path.join(root, ".workspace-knowledge-link-react-"));
  const dom = installMinimalDom(); let reactRoot;
  try {
    const { build } = await import("vite"); const { createElement, act } = await import("react"); const { createRoot } = await import("react-dom/client");
    await build({ configFile: false, logLevel: "silent", root, build: { outDir: output, emptyOutDir: false,
      lib: { entry: path.join(root, "packages/ui/src/product-workspace-shell.jsx"), formats: ["es"], fileName: "knowledge-link" },
      rollupOptions: { external: ["react", "react-dom", "react-dom/client"] } } });
    const entry = (await readdir(output)).find((name) => /\.m?js$/u.test(name));
    const { ProductWorkspaceShell } = await import(pathToFileURL(path.join(output, entry)).href);
    let registered = false; let listCalls = 0; const writes = [];
    const source = { source_id: "source-1", source_version_id: "version-1", filename: "original.txt", source_state: "ready", processing_state: "completed", job_state: "completed" };
    const knowledge = { source_id: "source-k", source_version_id: "version-k", filename: "approved.knowledge.json", source_state: "ready", processing_state: "completed", job_state: "completed" };
    const effectAdapter = { ...adapter,
      async listSources() { listCalls++; return registered ? [source, knowledge] : [source]; },
      async listStudioOutputs() { return []; },
      async listProductStudioOutputs() { return { outputs: [{ studio_output_id: "output-1", output_version_id: "output-version-1", output_type: "evidence_report", title: "승인 보고서", status: "approved" }], studioLocks: [] }; },
      async listStudioVersions() { return [{ output_version_id: "output-version-1", status: "approved", content: { summary: "승인 본문" } }]; },
      async issueStudioStepUp(group, target) { assert.equal(group, "final_approval_or_knowledge_registration"); assert.equal(target, "output-version-1"); return "fixture-grant"; },
      async createStudioAction(action, payload) { writes.push([action, payload]); registered = true;
        return { record_id: "registration-1", action: "knowledge_registration", status: "registered", output_version_id: "output-version-1", registered_source_version_id: "version-k", searchable: true }; },
    };
    const container = dom.document.createElement("div"); dom.document.body.appendChild(container); reactRoot = createRoot(container);
    await act(async () => { reactRoot.render(createElement(ProductWorkspaceShell, { workspaceId: "workspace-1", adapter: effectAdapter })); await Promise.resolve(); await Promise.resolve(); });
    const click = async (label) => { const button = findElements(container, (node) => node.tagName === "BUTTON" && node.textContent.trim() === label)[0]; assert.ok(button, label);
      await act(async () => { button.dispatchEvent(new MinimalEvent("click")); await Promise.resolve(); await Promise.resolve(); }); };
    assert.equal(listCalls, 1); assert.doesNotMatch(container.textContent, /approved\.knowledge\.json/);
    const originalButton = () => findElements(container, (node) => node.tagName === "BUTTON" && node.textContent.includes("original.txt") && node.getAttribute("aria-pressed") !== null)[0];
    await act(async () => { originalButton().dispatchEvent(new MinimalEvent("click")); });
    await act(async () => { originalButton().dispatchEvent(new MinimalEvent("click")); });
    assert.equal(originalButton().getAttribute("aria-pressed"), "true");
    await click("승인 보고서"); await click("생산 지식 등록");
    const label = findElements(container, (node) => node.tagName === "LABEL" && node.textContent.includes("추가 인증 비밀번호"))[0];
    const input = findElements(label, (node) => node.tagName === "INPUT")[0];
    const props = input[Object.keys(input).find((key) => key.startsWith("__reactProps"))];
    await act(async () => props.onChange({ currentTarget: { value: "fixture password only" } }));
    await click("추가 인증 확인");
    await act(async () => { await new Promise((resolve) => setTimeout(resolve, 20)); });
    assert.equal(writes.length, 1); assert.equal(writes[0][0], "knowledge-registrations");
    assert.equal(writes[0][1].step_up_authorization, "fixture-grant");
    assert.equal(listCalls, 2);
    assert.equal(originalButton().getAttribute("aria-pressed"), "true", "same-adapter Source refresh must preserve explicit selection");
    assert.match(container.textContent, /생산 지식이 등록되었습니다/);
    assert.match(container.textContent, /approved\.knowledge\.json/);
    const sourceButton = findElements(container, (node) => node.tagName === "BUTTON" && node.textContent.includes("approved.knowledge.json") && node.getAttribute("aria-pressed") !== null)[0];
    assert.ok(sourceButton); assert.equal(sourceButton.disabled, false);
    await act(async () => sourceButton.dispatchEvent(new MinimalEvent("click")));
    assert.equal(sourceButton.getAttribute("aria-pressed"), "true");
  } finally { if (reactRoot) await import("react").then(({ act }) => act(async () => reactRoot.unmount())); dom.restore(); await rm(output, { recursive: true, force: true }); }
});

test("Source 작업은 Notebook 연결 해제와 즉시 삭제를 분리한다", async () => {
  const root = path.resolve(import.meta.dirname, "../..");
  const output = await mkdtemp(path.join(root, ".workspace-source-actions-react-"));
  const dom = installMinimalDom();
  const originalCrypto = Object.getOwnPropertyDescriptor(globalThis, "crypto");
  let reactRoot;
  try {
    Object.defineProperty(globalThis, "crypto", {
      configurable: true, value: { getRandomValues(bytes) { bytes.fill(7); return bytes; } },
    });
    const { build } = await import("vite");
    const { createElement, act } = await import("react");
    const { createRoot } = await import("react-dom/client");
    await build({ configFile: false, logLevel: "silent", root, build: {
      outDir: output, emptyOutDir: false,
      lib: { entry: path.join(root, "packages/ui/src/product-workspace-shell.jsx"), formats: ["es"], fileName: "source-actions" },
      rollupOptions: { external: ["react", "react-dom", "react-dom/client"] },
    } });
    const entry = (await readdir(output)).find((name) => name.startsWith("source-actions") && /\.m?js$/u.test(name));
    const { ProductWorkspaceShell } = await import(`${pathToFileURL(path.join(output, entry)).href}?sourceActions=${Date.now()}`);
    const calls = [];
    const effectAdapter = {
      ...adapter,
      bindingEtag: '"notebook-binding:1"',
      async listSources() { return [{ source_id: "source-1", source_version_id: "version-1", filename: "ready.pdf", source_state: "ready", processing_state: "completed", job_state: "completed" }]; },
      async listStudioOutputs() { return []; },
      async unbindSource(source, options) { calls.push(["unbind", source.sourceId, options.bindingEtag]); },
      async issueSourceDeletionStepUp(sourceId, password) { calls.push(["step-up", sourceId, password]); return "source-delete-grant"; },
      async requestSourceDeletion(source, options) { calls.push(["request", source.sourceId, options.idempotencyKey, options.stepUpAuthorization]); return { data: { request_id: "request-1", source_id: source.sourceId, state: "purged" }, etag: '"deletion:request-1:1"' }; },
    };
    const container = dom.document.createElement("div"); dom.document.body.appendChild(container);
    reactRoot = createRoot(container);
    await act(async () => { reactRoot.render(createElement(ProductWorkspaceShell, { workspaceId: "workspace-1", adapter: effectAdapter })); await Promise.resolve(); await Promise.resolve(); });
    const action = findElements(container, (node) => node.tagName === "BUTTON" && /ready\.pdf 작업/u.test(node.getAttribute?.("aria-label") ?? ""))[0];
    await act(async () => action.dispatchEvent(new MinimalEvent("click")));
    assert.match(container.textContent, /원본 Source는 보존/u);
    const deletion = findElements(container, (node) => node.tagName === "BUTTON" && node.textContent === "Source 삭제 요청")[0];
    await act(async () => deletion.dispatchEvent(new MinimalEvent("click")));
    const confirm = findElements(container, (node) => node.tagName === "BUTTON" && node.textContent === "삭제 요청 확인")[0];
    assert.equal(calls.length, 0, "삭제 확인 전 추가 인증과 삭제 요청 모두 실행하지 않는다");
    const password = findElements(container, (node) => node.tagName === "INPUT" && node.getAttribute("aria-label") === "Source 삭제 추가 인증 비밀번호")[0];
    assert.ok(password); password.value = "fixture-source-delete-confirmation";
    await act(async () => { confirm.dispatchEvent(new MinimalEvent("click")); await Promise.resolve(); });
    assert.deepEqual(calls, [["step-up", "source-1", "fixture-source-delete-confirmation"],
      ["request", "source-1", "source-1", "source-delete-grant"]]);
    assert.match(container.textContent, /Source 원문과 파생 자료의 실제 정리가 완료되었습니다/u);
    assert.equal(findElements(container, (node) => node.tagName === "BUTTON" && node.textContent === "삭제 요청 취소").length, 0);
    assert.equal(calls.length, 2);
  } finally {
    if (reactRoot) await import("react").then(({ act }) => act(async () => reactRoot.unmount()));
    if (originalCrypto) Object.defineProperty(globalThis, "crypto", originalCrypto);
    else delete globalThis.crypto;
    dom.restore(); await rm(output, { recursive: true, force: true });
  }
});

test("새로고침 뒤 완료된 즉시 삭제 상태를 복원하고 취소 동작을 제공하지 않는다", async () => {
  const root = path.resolve(import.meta.dirname, "../..");
  const output = await mkdtemp(path.join(root, ".workspace-source-deletion-restore-"));
  const dom = installMinimalDom(); let reactRoot;
  try {
    const { build } = await import("vite");
    const { createElement, act } = await import("react");
    const { createRoot } = await import("react-dom/client");
    await build({ configFile: false, logLevel: "silent", root, build: { outDir: output, emptyOutDir: false,
      lib: { entry: path.join(root, "packages/ui/src/product-workspace-shell.jsx"), formats: ["es"], fileName: "deletion-restore" },
      rollupOptions: { external: ["react", "react-dom", "react-dom/client"] } } });
    const entry = (await readdir(output)).find((name) => name.startsWith("deletion-restore") && /\.m?js$/u.test(name));
    const { ProductWorkspaceShell } = await import(`${pathToFileURL(path.join(output, entry)).href}?restore=${Date.now()}`);
    const calls = [];
    const effectAdapter = { ...adapter, async listSources() { return []; }, async listStudioOutputs() { return []; },
      async listSourceDeletionRequests() { return [{ request_id: "request-1", source_id: "source-1", state: "purged", version: 2, grace_until: "2026-09-20T00:00:00Z", legal_hold_active: false }]; } };
    const container = dom.document.createElement("div"); dom.document.body.appendChild(container); reactRoot = createRoot(container);
    await act(async () => { reactRoot.render(createElement(ProductWorkspaceShell, { workspaceId: "workspace-1", adapter: effectAdapter })); await Promise.resolve(); await Promise.resolve(); });
    const action = findElements(container, (node) => node.tagName === "BUTTON" && /source-1 삭제 요청 상태/u.test(node.getAttribute?.("aria-label") ?? ""))[0];
    assert.ok(action); await act(async () => action.dispatchEvent(new MinimalEvent("click")));
    assert.match(container.textContent, /Source 원문과 파생 자료의 실제 정리가 완료되었습니다/u);
    assert.equal(findElements(container, (node) => node.tagName === "BUTTON" && node.textContent === "삭제 요청 취소").length, 0);
    assert.deepEqual(calls, []);
  } finally { if (reactRoot) await import("react").then(({ act }) => act(async () => reactRoot.unmount())); dom.restore(); await rm(output, { recursive: true, force: true }); }
});

test("Source lifecycle pending 응답은 Adapter·Notebook 전환 즉시 폐기된다", async () => {
  const root = path.resolve(import.meta.dirname, "../..");
  const output = await mkdtemp(path.join(root, ".workspace-source-lifecycle-epoch-"));
  const dom = installMinimalDom(); let reactRoot;
  try {
    const { build } = await import("vite"); const { createElement, act } = await import("react"); const { createRoot } = await import("react-dom/client");
    await build({ configFile: false, logLevel: "silent", root, build: { outDir: output, emptyOutDir: false,
      lib: { entry: path.join(root, "packages/ui/src/product-workspace-shell.jsx"), formats: ["es"], fileName: "lifecycle-epoch" },
      rollupOptions: { external: ["react", "react-dom", "react-dom/client"] } } });
    const entry = (await readdir(output)).find((name) => name.startsWith("lifecycle-epoch") && /\.m?js$/u.test(name));
    const { ProductWorkspaceShell } = await import(`${pathToFileURL(path.join(output, entry)).href}?epoch=${Date.now()}`);
    const pending = deferred(); const calls = [];
    const oldAdapter = { ...adapter, notebookContext: { notebook_id: "notebook-old" },
      async listSources() { return [{ source_id: "source-old", source_version_id: "version-old", filename: "old.pdf", source_state: "ready", processing_state: "completed", job_state: "completed" }]; },
      async issueSourceDeletionStepUp(sourceId, password) { assert.equal(sourceId, "source-old"); assert.equal(password, "fixture-old-source-confirmation"); return "old-source-grant"; },
      async listStudioOutputs() { return []; }, async requestSourceDeletion() { calls.push("old-request"); return pending.promise; } };
    const newAdapter = { ...adapter, notebookContext: { notebook_id: "notebook-new" }, async listSources() { return []; }, async listStudioOutputs() { return []; },
      async listSourceDeletionRequests() { return [{ request_id: "request-new", source_id: "source-new", state: "grace_period", version: 1, grace_until: "2026-09-20T00:00:00Z", legal_hold_active: false }]; },
      async cancelSourceDeletionRequest() { calls.push("new-cancel"); return { data: { request_id: "request-new", source_id: "source-new", state: "cancelled" }, etag: '"deletion:request-new:2"' }; } };
    const container = dom.document.createElement("div"); dom.document.body.appendChild(container); reactRoot = createRoot(container);
    await act(async () => { reactRoot.render(createElement(ProductWorkspaceShell, { workspaceId: "workspace-old", adapter: oldAdapter })); await Promise.resolve(); await Promise.resolve(); });
    await act(async () => findElements(container, (node) => node.tagName === "BUTTON" && /old\.pdf 작업/u.test(node.getAttribute?.("aria-label") ?? ""))[0].dispatchEvent(new MinimalEvent("click")));
    await act(async () => findElements(container, (node) => node.tagName === "BUTTON" && node.textContent === "Source 삭제 요청")[0].dispatchEvent(new MinimalEvent("click")));
    const password = findElements(container, (node) => node.tagName === "INPUT" && node.getAttribute("aria-label") === "Source 삭제 추가 인증 비밀번호")[0];
    assert.ok(password); password.value = "fixture-old-source-confirmation";
    await act(async () => findElements(container, (node) => node.tagName === "BUTTON" && node.textContent === "삭제 요청 확인")[0].dispatchEvent(new MinimalEvent("click")));
    await act(async () => { reactRoot.render(createElement(ProductWorkspaceShell, { workspaceId: "workspace-new", adapter: newAdapter })); await Promise.resolve(); await Promise.resolve(); });
    assert.doesNotMatch(container.textContent, /old\.pdf|요청을 처리하지 못/u);
    pending.resolve({ data: { request_id: "request-old", source_id: "source-old", state: "grace_period" }, etag: '"deletion:request-old:1"' });
    await act(async () => { await Promise.resolve(); await Promise.resolve(); });
    assert.doesNotMatch(container.textContent, /old\.pdf|request-old/u);
    const action = findElements(container, (node) => node.tagName === "BUTTON" && /source-new 삭제 요청 상태/u.test(node.getAttribute?.("aria-label") ?? ""))[0];
    await act(async () => action.dispatchEvent(new MinimalEvent("click")));
    await act(async () => { findElements(container, (node) => node.tagName === "BUTTON" && node.textContent === "삭제 요청 취소")[0].dispatchEvent(new MinimalEvent("click")); await Promise.resolve(); });
    assert.deepEqual(calls, ["old-request", "new-cancel"]);
  } finally { if (reactRoot) await import("react").then(({ act }) => act(async () => reactRoot.unmount())); dom.restore(); await rm(output, { recursive: true, force: true }); }
});

test("Studio 목록 실패는 ready Source 질문을 보존하고 별도 안전 경고로 투영한다", async () => {
  const root = path.resolve(import.meta.dirname, "../..");
  const output = await mkdtemp(path.join(root, ".workspace-studio-unavailable-react-"));
  const dom = installMinimalDom();
  let reactRoot;
  try {
    const { build } = await import("vite");
    const { createElement, act } = await import("react");
    const { createRoot } = await import("react-dom/client");
    await build({ configFile: false, logLevel: "silent", root, build: {
      outDir: output, emptyOutDir: false,
      lib: { entry: path.join(root, "packages/ui/src/product-workspace-shell.jsx"), formats: ["es"], fileName: "studio-unavailable" },
      rollupOptions: { external: ["react", "react-dom", "react-dom/client"] },
    } });
    const entry = (await readdir(output)).find((name) => name.startsWith("studio-unavailable") && /\.m?js$/u.test(name));
    const { ProductWorkspaceShell } = await import(`${pathToFileURL(path.join(output, entry)).href}?studioUnavailable=${Date.now()}`);
    const effectAdapter = {
      ...adapter,
      async listSources() { return [{ source_id: "source-1", source_version_id: "version-1", filename: "ready.pdf", source_state: "ready", processing_state: "completed", job_state: "completed" }]; },
      async listStudioOutputs() { throw new Error("STUDIO_DATABASE_UNAVAILABLE http://internal.invalid stack"); },
      async loadNotebookConversation() { throw new Error("CONVERSATION_DATABASE_UNAVAILABLE http://internal.invalid stack"); },
    };
    const container = dom.document.createElement("div"); dom.document.body.appendChild(container);
    reactRoot = createRoot(container);
    await act(async () => { reactRoot.render(createElement(ProductWorkspaceShell, { workspaceId: "workspace-1", adapter: effectAdapter })); await Promise.resolve(); await Promise.resolve(); });
    assert.match(container.textContent, /ready\.pdf/u);
    const questionInput = findElements(container, (node) => node.tagName === "TEXTAREA" && node.parentNode?.textContent.startsWith("질문"))[0];
    assert.equal(questionInput.disabled, false);
    assert.match(container.textContent, /불러오지 못했습니다/u);
    assert.doesNotMatch(container.textContent, /대화를 불러오지 못했습니다/u);
    assert.doesNotMatch(container.textContent, /STUDIO_LIST_FAILED/u);
    assert.doesNotMatch(container.textContent, /internal\.invalid|stack/u);

    await act(async () => reactRoot.unmount());
    reactRoot = null;
    let sourceLoads = 0;
    const retryAdapter = {
      ...adapter,
      async listSources() {
        sourceLoads += 1;
        if (sourceLoads === 1) throw new Error("SOURCE_LIST_FAILED http://internal.invalid stack");
        return [{ source_id: "source-1", source_version_id: "version-1", filename: "retried.pdf", source_state: "ready", processing_state: "completed", job_state: "completed" }];
      },
      async listStudioOutputs() { return []; },
    };
    const retryContainer = dom.document.createElement("div"); dom.document.body.appendChild(retryContainer);
    reactRoot = createRoot(retryContainer);
    await act(async () => { reactRoot.render(createElement(ProductWorkspaceShell, { workspaceId: "workspace-1", adapter: retryAdapter })); await Promise.resolve(); await Promise.resolve(); });
    const retryButton = findElements(retryContainer, (node) => node.tagName === "BUTTON" && node.textContent === "다시 시도")[0];
    assert.ok(retryButton);
    assert.doesNotMatch(retryContainer.textContent, /Source를 추가해 주세요/u);
    await act(async () => { retryButton.dispatchEvent(new MinimalEvent("click")); await Promise.resolve(); await Promise.resolve(); });
    assert.equal(sourceLoads, 2);
    assert.match(retryContainer.textContent, /retried\.pdf/u);
    assert.doesNotMatch(retryContainer.textContent, /internal\.invalid|stack/u);

    await act(async () => reactRoot.unmount());
    reactRoot = null;
    let transientLoads = 0;
    const initialSourceLoad = deferred();
    const transientAdapter = {
      ...adapter,
      async listSources() {
        transientLoads += 1;
        if (transientLoads === 1) return initialSourceLoad.promise;
        return [];
      },
      async listStudioOutputs() { return []; },
    };
    const transientContainer = dom.document.createElement("div"); dom.document.body.appendChild(transientContainer);
    reactRoot = createRoot(transientContainer);
    await act(async () => {
      reactRoot.render(createElement(ProductWorkspaceShell, { workspaceId: "workspace-1", adapter: transientAdapter }));
      await Promise.resolve(); await Promise.resolve();
    });
    assert.equal(transientLoads, 1);
    const initialError = new Error("STUDIO_DATABASE_UNAVAILABLE");
    initialError.retryable = true;
    await act(async () => { initialSourceLoad.reject(initialError); await Promise.resolve(); });
    await act(async () => { await new Promise((resolve) => setTimeout(resolve, 300)); });
    assert.equal(transientLoads, 2);
    assert.match(transientContainer.textContent, /Source를 추가해 주세요/u);
    assert.doesNotMatch(transientContainer.textContent, /Source를 불러오지 못했습니다/u);

    await act(async () => reactRoot.unmount());
    reactRoot = null;
    const delayedKnowledge = deferred();
    const delayedStudio = deferred();
    let emptyContextSourceLoads = 0;
    const emptyContextContainer = dom.document.createElement("div"); dom.document.body.appendChild(emptyContextContainer);
    const emptyContextAdapter = {
      ...adapter,
      notebookContext: { notebook_id: "notebook-empty", sources: [] },
      async listSources() {
        emptyContextSourceLoads += 1;
        return [{ source_id: "source-after-upload", source_version_id: "version-after-upload", filename: "after-upload.pdf", source_state: "ready", processing_state: "completed", job_state: "completed" }];
      },
      async listKnowledgePackages() { return delayedKnowledge.promise; },
      async listStudioOutputs() { return delayedStudio.promise; },
    };
    reactRoot = createRoot(emptyContextContainer);
    await act(async () => {
      reactRoot.render(createElement(ProductWorkspaceShell, {
        workspaceId: "workspace-1",
        adapter: emptyContextAdapter,
        state: createProductWorkspaceState({ status: "error", safeError: "SOURCE_LIST_FAILED" }),
      }));
      await Promise.resolve(); await Promise.resolve();
    });
    assert.equal(emptyContextSourceLoads, 1);
    delayedKnowledge.resolve([]);
    delayedStudio.resolve([]);
    await act(async () => { await Promise.resolve(); await Promise.resolve(); });
    assert.match(emptyContextContainer.textContent, /after-upload\.pdf/u);

    await act(async () => reactRoot.unmount());
    reactRoot = null;
    let cloudOverallStatus = "ready";
    const splitStatusContainer = dom.document.createElement("div"); dom.document.body.appendChild(splitStatusContainer);
    const splitStatusAdapter = {
      ...adapter,
      async listSources() { throw new Error("SOURCE_LIST_FAILED"); },
      async listStudioOutputs() { return []; },
      async getOperationsStatus() { return { overall_status: cloudOverallStatus, components: [] }; },
    };
    reactRoot = createRoot(splitStatusContainer);
    await act(async () => {
      reactRoot.render(createElement(ProductWorkspaceShell, { workspaceId: "workspace-1", adapter: splitStatusAdapter }));
      await Promise.resolve(); await Promise.resolve();
    });
    assert.match(splitStatusContainer.textContent, /Source 확인 필요/u);
    assert.match(splitStatusContainer.textContent, /Cloud 미확인/u);
    assert.doesNotMatch(splitStatusContainer.textContent, /주의 · Cloud/u);
    const operationsButton = findElements(splitStatusContainer, (node) => node.tagName === "BUTTON" && node.textContent === "운영상태")[0];
    await act(async () => { operationsButton.dispatchEvent(new MinimalEvent("click")); await Promise.resolve(); await Promise.resolve(); });
    assert.match(splitStatusContainer.textContent, /Cloud 정상/u);
    assert.match(splitStatusContainer.textContent, /Source 확인 필요/u);
    cloudOverallStatus = "error";
    const closeButton = findElements(splitStatusContainer, (node) => node.tagName === "BUTTON" && node.getAttribute?.("aria-label") === "닫기")[0];
    await act(async () => { closeButton.dispatchEvent(new MinimalEvent("click")); await Promise.resolve(); });
    await act(async () => { operationsButton.dispatchEvent(new MinimalEvent("click")); await Promise.resolve(); await Promise.resolve(); });
    assert.match(splitStatusContainer.textContent, /Cloud 주의/u);
  } finally {
    if (reactRoot) await import("react").then(({ act }) => act(async () => reactRoot.unmount()));
    dom.restore(); await rm(output, { recursive: true, force: true });
  }
});

test("Source 로드는 다른 pane projection 오류와 stale 결과에서 독립적이다", async () => {
  const root = path.resolve(import.meta.dirname, "../..");
  const output = await mkdtemp(path.join(root, ".workspace-source-ownership-react-"));
  const dom = installMinimalDom();
  let reactRoot;
  try {
    const { build } = await import("vite");
    const { createElement, act } = await import("react");
    const { createRoot } = await import("react-dom/client");
    await build({ configFile: false, logLevel: "silent", root, build: {
      outDir: output, emptyOutDir: false,
      lib: { entry: path.join(root, "packages/ui/src/product-workspace-shell.jsx"), formats: ["es"], fileName: "source-ownership" },
      rollupOptions: { external: ["react", "react-dom", "react-dom/client"] },
    } });
    const entry = (await readdir(output)).find((name) => name.startsWith("source-ownership") && /\.m?js$/u.test(name));
    const { ProductWorkspaceShell } = await import(`${pathToFileURL(path.join(output, entry)).href}?sourceOwnership=${Date.now()}`);
    const source = { source_id: "source-current", source_version_id: "version-current", filename: "current.pdf", source_state: "ready", processing_state: "completed", job_state: "completed" };
    const projectionFailureAdapter = {
      ...adapter,
      async listSources() { return [source]; },
      async listKnowledgePackages() { return { invalid: true }; },
      async listStudioOutputs() { return { outputs: null, studioLocks: [{ lock_type: "ruleset" }] }; },
      async loadNotebookConversation() { throw new Error("CONVERSATION_UNAVAILABLE"); },
    };
    const container = dom.document.createElement("div"); dom.document.body.appendChild(container);
    reactRoot = createRoot(container);
    await act(async () => {
      reactRoot.render(createElement(ProductWorkspaceShell, { workspaceId: "workspace-current", adapter: projectionFailureAdapter }));
      await Promise.resolve(); await Promise.resolve(); await Promise.resolve();
    });
    assert.match(container.textContent, /current\.pdf/u);
    assert.doesNotMatch(container.textContent, /Source를 불러오지 못했습니다/u);
    assert.match(container.textContent, /지식을 불러오지 못했습니다/u);

    const oldSource = deferred();
    const oldAdapter = { ...adapter, async listSources() { return oldSource.promise; }, async listStudioOutputs() { return []; } };
    const newAdapter = { ...adapter, async listSources() { return [source]; }, async listStudioOutputs() { return []; } };
    await act(async () => { reactRoot.render(createElement(ProductWorkspaceShell, { workspaceId: "workspace-old", adapter: oldAdapter })); await Promise.resolve(); });
    await act(async () => { reactRoot.render(createElement(ProductWorkspaceShell, { workspaceId: "workspace-current", adapter: newAdapter })); await Promise.resolve(); await Promise.resolve(); });
    await act(async () => { oldSource.reject(new Error("OLD_SOURCE_FAILED")); await Promise.resolve(); await Promise.resolve(); });
    assert.match(container.textContent, /current\.pdf/u);
    assert.doesNotMatch(container.textContent, /OLD_SOURCE_FAILED|Source를 불러오지 못했습니다/u);
  } finally {
    if (reactRoot) await import("react").then(({ act }) => act(async () => reactRoot.unmount()));
    dom.restore(); await rm(output, { recursive: true, force: true });
  }
});

test("Source 재로드 오류는 기존 populated 목록을 빈 목록으로 덮지 않는다", async () => {
  const root = path.resolve(import.meta.dirname, "../..");
  const output = await mkdtemp(path.join(root, ".workspace-source-preserve-react-"));
  const dom = installMinimalDom();
  let reactRoot;
  try {
    const { build } = await import("vite");
    const { createElement, act } = await import("react");
    const { createRoot } = await import("react-dom/client");
    await build({ configFile: false, logLevel: "silent", root, build: {
      outDir: output, emptyOutDir: false,
      lib: { entry: path.join(root, "packages/ui/src/product-workspace-shell.jsx"), formats: ["es"], fileName: "source-preserve" },
      rollupOptions: { external: ["react", "react-dom", "react-dom/client"] },
    } });
    const entry = (await readdir(output)).find((name) => name.startsWith("source-preserve") && /\.m?js$/u.test(name));
    const { ProductWorkspaceShell } = await import(`${pathToFileURL(path.join(output, entry)).href}?sourcePreserve=${Date.now()}`);
    const source = { source_id: "source-current", source_version_id: "version-current", filename: "current.pdf", source_state: "ready", processing_state: "completed", job_state: "completed" };
    const initialState = {
      ...createProductWorkspaceState({ status: "ready" }),
      sources: [{ sourceId: source.source_id, sourceVersionId: source.source_version_id, filename: source.filename, ready: true }],
      selectedSource: { sourceId: source.source_id, sourceVersionId: source.source_version_id, filename: source.filename, ready: true },
    };
    const failedAdapter = { ...adapter, async listSources() { throw new Error("SOURCE_LIST_UNAVAILABLE"); }, async listStudioOutputs() { return []; } };
    const container = dom.document.createElement("div"); dom.document.body.appendChild(container);
    reactRoot = createRoot(container);
    await act(async () => { reactRoot.render(createElement(ProductWorkspaceShell, { workspaceId: "workspace-current", adapter: failedAdapter, state: initialState })); await new Promise((resolve) => setTimeout(resolve, 350)); });
    assert.match(container.textContent, /current\.pdf/u);
    assert.match(container.textContent, /Source를 불러오지 못했습니다/u);
  } finally {
    if (reactRoot) await import("react").then(({ act }) => act(async () => reactRoot.unmount()));
    dom.restore(); await rm(output, { recursive: true, force: true });
  }
});

test("빈 Notebook은 작업 상담을 실행하고 근거 미사용을 표시한다", async () => {
  const root = path.resolve(import.meta.dirname, "../..");
  const output = await mkdtemp(path.join(root, ".workspace-general-conversation-react-"));
  const dom = installMinimalDom();
  let reactRoot;
  try {
    const { build } = await import("vite");
    const { createElement, act } = await import("react");
    const { createRoot } = await import("react-dom/client");
    await build({ configFile: false, logLevel: "silent", root, build: {
      outDir: output, emptyOutDir: false,
      lib: { entry: path.join(root, "packages/ui/src/product-workspace-shell.jsx"), formats: ["es"], fileName: "general-conversation" },
      rollupOptions: { external: ["react", "react-dom", "react-dom/client"] },
    } });
    const entry = (await readdir(output)).find((name) => name.startsWith("general-conversation") && /\.m?js$/u.test(name));
    const { ProductWorkspaceShell } = await import(`${pathToFileURL(path.join(output, entry)).href}?general=${Date.now()}`);
    const calls = [];
    let authorizeCalls = 0;
    const effectAdapter = {
      ...adapter,
      async authorizeQuestion() { authorizeCalls += 1; throw new Error("QUESTION_AUTHORIZATION_MUST_NOT_RUN"); },
      async listSources() { return []; },
      async listStudioOutputs() { return []; },
      async askQuestion(input) {
        calls.push(input);
        return { run_id: "run-general", run_result_id: "result-general", answer: "안녕하세요.", insufficient: false, citations: [] };
      },
    };
    const container = dom.document.createElement("div"); dom.document.body.appendChild(container);
    reactRoot = createRoot(container);
    await act(async () => { reactRoot.render(createElement(ProductWorkspaceShell, { workspaceId: "workspace-1", adapter: effectAdapter })); await Promise.resolve(); await Promise.resolve(); });
    assert.equal(findElements(container, (node) => node.tagName === "INPUT" && node.getAttribute("autocomplete") === "current-password").length, 0);
    assert.doesNotMatch(container.textContent, /추가 인증|현재 비밀번호/u);
    const textarea = findElements(container, (node) => node.tagName === "TEXTAREA")[0];
    assert.equal(textarea.disabled, false);
    const textareaProps = textarea[Object.keys(textarea).find((key) => key.startsWith("__reactProps$"))];
    textarea.value = "다음 작업을 어떻게 진행할까?";
    await act(async () => textareaProps.onChange({ currentTarget: textarea, target: textarea }));
    const submit = findElements(container, (node) => node.tagName === "BUTTON" && node.getAttribute("aria-label") === "질문 실행")[0];
    assert.equal(submit.disabled, false);
    const form = findElements(container, (node) => node.tagName === "FORM" && node.getAttribute("class") === "conversation-composer")[0];
    const formProps = form[Object.keys(form).find((key) => key.startsWith("__reactProps$"))];
    await act(async () => formProps.onSubmit({ preventDefault() {} }));
    assert.deepEqual(calls, [{ knowledgeContext: null, question: "다음 작업을 어떻게 진행할까?" }]);
    assert.equal(authorizeCalls, 0);
    assert.match(container.textContent, /작업 상담 · 근거 미사용/u);

    await act(async () => reactRoot.unmount());
    reactRoot = null;
    const groundedContainer = dom.document.createElement("div"); dom.document.body.appendChild(groundedContainer);
    const groundedCalls = [];
    const groundedAdapter = {
      ...effectAdapter,
      async listSources() {
        return [{ source_id: "source-1", source_version_id: "version-1", filename: "ready.pdf", source_state: "ready", processing_state: "completed", job_state: "completed" }];
      },
      async askQuestion(input) {
        groundedCalls.push(input);
        return { run_id: "run-grounded", run_result_id: "result-grounded", answer: "근거 부족 모양", insufficient: false, citations: [] };
      },
    };
    reactRoot = createRoot(groundedContainer);
    await act(async () => { reactRoot.render(createElement(ProductWorkspaceShell, { workspaceId: "workspace-1", adapter: groundedAdapter })); await Promise.resolve(); await Promise.resolve(); });
    const groundedTextarea = findElements(groundedContainer, (node) => node.tagName === "TEXTAREA")[0];
    const groundedTextareaProps = groundedTextarea[Object.keys(groundedTextarea).find((key) => key.startsWith("__reactProps$"))];
    groundedTextarea.value = "선택 Source를 근거로 답해줘";
    await act(async () => groundedTextareaProps.onChange({ currentTarget: groundedTextarea, target: groundedTextarea }));
    const groundedForm = findElements(groundedContainer, (node) => node.tagName === "FORM" && node.getAttribute("class") === "conversation-composer")[0];
    const groundedFormProps = groundedForm[Object.keys(groundedForm).find((key) => key.startsWith("__reactProps$"))];
    await act(async () => groundedFormProps.onSubmit({ preventDefault() {} }));
    assert.equal(authorizeCalls, 0);
    assert.deepEqual(groundedCalls, [{
      knowledgeContext: {
        mode: "raw_only",
        resources: [{ resourceKind: "source", resourceId: "source-1", versionId: "version-1" }],
      },
      question: "선택 Source를 근거로 답해줘",
    }]);
    assert.doesNotMatch(groundedContainer.textContent, /일반 대화 · 근거 미사용/u);

    await act(async () => reactRoot.unmount());
    reactRoot = null;
    let resolveOldQuestion;
    const oldQuestion = new Promise((resolve) => { resolveOldQuestion = resolve; });
    const staleAdapter = { ...effectAdapter, async askQuestion() { return oldQuestion; } };
    const staleContainer = dom.document.createElement("div"); dom.document.body.appendChild(staleContainer);
    reactRoot = createRoot(staleContainer);
    await act(async () => { reactRoot.render(createElement(ProductWorkspaceShell, { workspaceId: "workspace-old", adapter: staleAdapter })); await Promise.resolve(); await Promise.resolve(); });
    const staleTextarea = findElements(staleContainer, (node) => node.tagName === "TEXTAREA")[0];
    const staleTextareaProps = staleTextarea[Object.keys(staleTextarea).find((key) => key.startsWith("__reactProps$"))];
    staleTextarea.value = "안녕하세요!";
    await act(async () => staleTextareaProps.onChange({ currentTarget: staleTextarea, target: staleTextarea }));
    const staleForm = findElements(staleContainer, (node) => node.tagName === "FORM" && node.getAttribute("class") === "conversation-composer")[0];
    const staleFormProps = staleForm[Object.keys(staleForm).find((key) => key.startsWith("__reactProps$"))];
    let oldSubmission;
    await act(async () => { oldSubmission = staleFormProps.onSubmit({ preventDefault() {} }); await Promise.resolve(); });
    await act(async () => { reactRoot.render(createElement(ProductWorkspaceShell, { workspaceId: "workspace-new", adapter: effectAdapter })); await Promise.resolve(); await Promise.resolve(); });
    await act(async () => { resolveOldQuestion({ run_id: "run-old", run_result_id: "result-old", answer: "오래된 응답", insufficient: false, citations: [] }); await oldSubmission; });
    assert.doesNotMatch(staleContainer.textContent, /오래된 응답|일반 대화 · 근거 미사용/u);
  } finally {
    if (reactRoot) await import("react").then(({ act }) => act(async () => reactRoot.unmount()));
    dom.restore(); await rm(output, { recursive: true, force: true });
  }
});

test("Source·지식 Pane은 검증된 Knowledge와 Raw Source 상태·Version·선택을 함께 표시한다", async () => {
  const root = path.resolve(import.meta.dirname, "../..");
  const output = await mkdtemp(path.join(root, ".workspace-source-knowledge-react-"));
  const dom = installMinimalDom();
  let reactRoot;
  try {
    const { build } = await import("vite");
    const { createElement, act } = await import("react");
    const { createRoot } = await import("react-dom/client");
    await build({ configFile: false, logLevel: "silent", root, build: {
      outDir: output, emptyOutDir: false,
      lib: { entry: path.join(root, "packages/ui/src/product-workspace-shell.jsx"), formats: ["es"], fileName: "source-knowledge" },
      rollupOptions: { external: ["react", "react-dom", "react-dom/client"] },
    } });
    const entry = (await readdir(output)).find((name) => name.startsWith("source-knowledge") && /\.m?js$/u.test(name));
    const { ProductWorkspaceShell, buildQuestionKnowledgeContext } = await import(`${pathToFileURL(path.join(output, entry)).href}?sourceKnowledge=${Date.now()}`);
    const effectAdapter = {
      ...adapter,
      async listSources() {
        return [
          { source_id: "source-ready", source_version_id: "version-ready", filename: "ready.pdf", source_state: "ready", processing_state: "completed", job_state: "completed" },
          { source_id: "source-review", source_version_id: "version-review", filename: "review.pdf", source_state: "needs_review", processing_state: "completed", job_state: "completed" },
        ];
      },
      async listKnowledgePackages() {
        return [{
          package_id: "knowledge-package-1", producer: "daon2_5", producer_version: "2.5.7",
          knowledge_registration_id: "knowledge-registration-1", output_version_id: "output-version-7",
          authority: "approved", registration_state: "registered", review_state: "approved",
          digest_sha256: "a".repeat(64), byte_size: 4096,
          content_type: "application/vnd.daon.knowledge+json",
          effective_at: "2026-08-14T00:00:00Z", expires_at: "2027-08-14T00:00:00Z",
        }];
      },
      async listStudioOutputs() { return []; },
    };
    const container = dom.document.createElement("div"); dom.document.body.appendChild(container);
    reactRoot = createRoot(container);
    await act(async () => { reactRoot.render(createElement(ProductWorkspaceShell, { workspaceId: "workspace-1", adapter: effectAdapter })); await Promise.resolve(); await Promise.resolve(); await Promise.resolve(); });
    assert.match(container.textContent, /Daon 승인 지식/u);
    assert.match(container.textContent, /Daon 2\.5 · 2\.5\.7/u);
    assert.match(container.textContent, /승인 · 등록됨/u);
    assert.match(container.textContent, /Raw Source/u);
    assert.match(container.textContent, /ready\.pdf/u);
    assert.match(container.textContent, /Version version-ready · 사용 가능/u);
    assert.match(container.textContent, /review\.pdf/u);
    assert.match(container.textContent, /검토 필요/u);

    const knowledgeButton = findElements(container, (node) => node.tagName === "BUTTON" && node.textContent.includes("Daon 2.5"))[0];
    assert.ok(knowledgeButton);
    assert.equal(knowledgeButton.getAttribute("aria-pressed"), "false");
    await act(async () => { knowledgeButton.dispatchEvent(new MinimalEvent("click")); await Promise.resolve(); });
    assert.equal(knowledgeButton.getAttribute("aria-pressed"), "true");
    assert.deepEqual(buildQuestionKnowledgeContext(
      { sourceId: "source-ready", sourceVersionId: "version-ready" }, "knowledge-package-1",
    ), {
      mode: "mixed",
      resources: [
        { resourceKind: "knowledge_package", resourceId: "knowledge-package-1" },
        { resourceKind: "source", resourceId: "source-ready", versionId: "version-ready" },
      ],
    });
    assert.match(container.textContent, /질문 컨텍스트 · Daon 승인 지식 \+ Raw Source/u);
    assert.doesNotMatch(container.textContent, /internal\.invalid|digest_sha256|knowledge-registration-1/u);
  } finally {
    if (reactRoot) await import("react").then(({ act }) => act(async () => reactRoot.unmount()));
    dom.restore(); await rm(output, { recursive: true, force: true });
  }
});

test("Product Studio 실제 React는 근거 충족 전 생성 비활성, 충족 후 보고서 입력·목록을 렌더한다", async () => {
  const root = path.resolve(import.meta.dirname, "../..");
  const output = await mkdtemp(path.join(root, ".stage-b-product-react-"));
  try {
    const { build } = await import("vite");
    const { createElement } = await import("react");
    const { renderToStaticMarkup } = await import("react-dom/server");
    await build({
      configFile: false, logLevel: "silent", root,
      build: {
        outDir: output, emptyOutDir: false,
        lib: { entry: path.join(root, "packages/ui/src/product-workspace-shell.jsx"), formats: ["es"], fileName: "product-workspace" },
        rollupOptions: { external: ["react", "react-dom", "react-dom/server"] },
      },
    });
    const entry = (await readdir(output)).find((name) => name.startsWith("product-workspace") && /\.m?js$/u.test(name));
    const {
      ProductWorkspaceShell, projectSafeQuestionAnswer, submitGroundedReport,
      submitGroundedReportForm, openNativeCitation,
    } = await import(`${pathToFileURL(path.join(output, entry)).href}?stageB=${Date.now()}`);
    const disabled = renderToStaticMarkup(createElement(ProductWorkspaceShell, {
      workspaceId: "workspace-1", state: createProductWorkspaceState({ status: "loading" }), adapter,
    }));
    assert.match(disabled, /근거 기반 보고서/);
    assert.doesNotMatch(disabled, /빠른 근거 보고서/);
    assert.match(disabled, /disabled/);
    const ready = {
      ...createProductWorkspaceState({ status: "ready" }),
      selectedSource: { sourceId: "source-1", sourceVersionId: "version-1" },
      answer: { run_id: "run-1", run_result_id: "result-1", answer: "근거", insufficient: false,
        citations: [{ citation_id: "citation-1", source_id: "source-1", source_version_id: "version-1", evidence_span_id: "span-1", page: 2, origin: "raw_source", context_item_id: "source-1", locator: { kind: "page", value: "2" } }] },
      studioOutputs: [{ studio_output_id: "output-1", title: "기존 보고서", status: "draft", citations: [] }],
    };
    const enabled = renderToStaticMarkup(createElement(ProductWorkspaceShell, { workspaceId: "workspace-1", state: ready, adapter }));
    assert.match(enabled, /보고서 제목/);
    assert.match(enabled, /<nav class="workspace-bottom-tabs" role="tablist"[^>]*>.*Source.*대화.*Studio/su);
    assert.match(enabled, /data-narrow-active="conversation"/);
    assert.match(enabled, /role="tab" aria-selected="true" aria-controls="product-pane-conversation"/);
    assert.match(enabled, /결과 목적/);
    assert.match(enabled, /기존 보고서/);
    assert.doesNotMatch(enabled, /Prototype|Fixture|Delivery|Registration/);
    const enrichedAnswer = projectSafeQuestionAnswer({
      ...ready.answer,
      mode: "explicit_source_lookup",
      grounding: "source_backed",
      source_scope_summary: "선택한 Source 범위",
      mismatch: null,
      next_actions: [],
    }, "workspace-1", (citation) => `/bff/api/workspaces/workspace-1/citations/${citation.citation_id}/content#page=${citation.page}`, ready.selectedSource);
    assert.equal(enrichedAnswer.mode, "explicit_source_lookup");
    assert.equal(enrichedAnswer.grounding, "source_backed");
    assert.throws(() => projectSafeQuestionAnswer({
      ...ready.answer,
      mode: "unknown_mode",
      grounding: "source_backed",
      source_scope_summary: null,
      mismatch: null,
      next_actions: [],
    }, "workspace-1", (citation) => `/bff/api/workspaces/workspace-1/citations/${citation.citation_id}/content#page=${citation.page}`, ready.selectedSource), /QUESTION_RESPONSE_INVALID/);
    assert.throws(() => projectSafeQuestionAnswer(
      { ...ready.answer, citations: [{ ...ready.answer.citations[0], source_version_id: "version-other" }] },
      "workspace-1",
      (citation) => `/bff/api/workspaces/workspace-1/citations/${citation.citation_id}/content#page=${citation.page}`,
      ready.selectedSource,
    ), /QUESTION_RESPONSE_INVALID/);

    let resolveCitation;
    let opened = 0;
    const citationController = new AbortController();
    const lateCitation = openNativeCitation({ preventDefault() {} }, {
      adapter: { citationContent: async () => new Promise((resolve) => { resolveCitation = resolve; }) },
      citation: ready.answer.citations[0], signal: citationController.signal,
      openWindow: () => { opened += 1; }, objectUrl: { createObjectURL: () => "blob:late", revokeObjectURL() {} },
      BlobType: Blob, schedule() {}
    });
    citationController.abort();
    resolveCitation({ content_type: "application/pdf", page: 2, bytes: [0x25, 0x50, 0x44, 0x46, 0x2d] });
    assert.equal(await lateCitation, false);
    assert.equal(opened, 0, "Session 종료 뒤 늦은 Citation PDF를 열면 안 된다");

    let createCalls = 0;
    let listCalls = 0;
    const keys = [];
    const stored = [];
    const behaviorAdapter = {
      ...adapter,
      async createReport(_request, options) {
        createCalls += 1;
        keys.push(options.idempotencyKey);
        if (!stored.length) stored.push({ studio_output_id: "output-2", title: "새 보고서", status: "draft", citations: [] });
      },
      async listStudioOutputs() { listCalls += 1; return [...stored]; },
    };
    const blocked = await submitGroundedReport({
      adapter: behaviorAdapter, state: createProductWorkspaceState({ status: "loading" }),
      title: "차단 보고서", purpose: "차단", idempotencyKey: "report-blocked",
    });
    assert.deepEqual(blocked, { submitted: false, outputs: [] });
    assert.equal(createCalls, 0);
    const mismatched = await submitGroundedReport({
      adapter: behaviorAdapter,
      state: {
        ...ready,
        answer: { ...ready.answer, citations: [{ ...ready.answer.citations[0], source_id: "source-other" }] },
      },
      title: "불일치 보고서", purpose: "불일치", idempotencyKey: "report-mismatch-0001",
    });
    assert.deepEqual(mismatched, { submitted: false, outputs: ready.studioOutputs });
    assert.equal(createCalls, 0);
    const first = await submitGroundedReport({
      adapter: behaviorAdapter, state: ready, title: "새 보고서", purpose: "근거 정리",
      idempotencyKey: "report-replay-1",
    });
    const replay = await submitGroundedReport({
      adapter: behaviorAdapter, state: ready, title: "새 보고서", purpose: "근거 정리",
      idempotencyKey: "report-replay-1",
    });
    assert.equal(first.outputs.length, 1);
    assert.equal(replay.outputs.length, 1);
    assert.deepEqual(keys, ["report-replay-1", "report-replay-1"]);
    assert.equal(createCalls, 2);
    assert.equal(listCalls, 2);

    const formKeys = [];
    const formOutputs = [];
    const formAdapter = {
      ...adapter,
      async createReport(request, options) {
        formKeys.push(options.idempotencyKey);
        if (!formOutputs.some((output) => output.idempotency_key === options.idempotencyKey)) {
          formOutputs.push({
            studio_output_id: `form-output-${formOutputs.length + 1}`, title: request.title,
            status: "draft", citations: [], idempotency_key: options.idempotencyKey,
          });
        }
      },
      async listStudioOutputs() { return formOutputs.map(({ idempotency_key: _key, ...output }) => output); },
    };
    const idempotencyRef = { current: null };
    const uuids = [
      "00000000-0000-4000-8000-000000000001", "00000000-0000-4000-8000-000000000002",
      "00000000-0000-4000-8000-000000000003", "00000000-0000-4000-8000-000000000004",
      "00000000-0000-4000-8000-000000000005",
    ];
    let prevented = 0;
    const event = { preventDefault() { prevented += 1; } };
    const submitForm = (nextState, title, purpose) => submitGroundedReportForm(event, {
      adapter: formAdapter, state: nextState, title, purpose, idempotencyRef, uuid: () => uuids.shift(),
    });
    await submitForm(ready, "양식 보고서", "목적 1");
    await submitForm(ready, "양식 보고서", "목적 1");
    await submitForm(ready, "양식 보고서 변경", "목적 1");
    await submitForm(ready, "양식 보고서 변경", "목적 2");
    const sourceChanged = {
      ...ready,
      selectedSource: { sourceId: "source-2", sourceVersionId: "version-2" },
      answer: {
        ...ready.answer,
        citations: [{ ...ready.answer.citations[0], source_id: "source-2", source_version_id: "version-2" }],
      },
    };
    await submitForm(sourceChanged, "양식 보고서 변경", "목적 2");
    const runChanged = { ...sourceChanged, answer: { ...sourceChanged.answer, run_id: "run-2", run_result_id: "result-2" } };
    const accumulated = await submitForm(runChanged, "양식 보고서 변경", "목적 2");
    assert.equal(prevented, 6);
    assert.equal(formKeys[0], formKeys[1]);
    assert.equal(new Set(formKeys).size, 5);
    assert.equal(accumulated.outputs.length, 5);
    assert.ok(formKeys.every((key) => /^[A-Za-z0-9][A-Za-z0-9._:-]{15,127}$/u.test(key)));
    const failedOutputs = [];
    await assert.rejects(() => submitGroundedReport({
      adapter: { ...behaviorAdapter, async createReport() { throw new Error("STUDIO_DATABASE_UNAVAILABLE"); }, async listStudioOutputs() { failedOutputs.push("unexpected"); return []; } },
      state: ready, title: "실패 보고서", purpose: "실패", idempotencyKey: "report-failure-1",
    }), /STUDIO_DATABASE_UNAVAILABLE/);
    assert.deepEqual(failedOutputs, []);
  } finally {
    await rm(output, { recursive: true, force: true });
  }
});

test("저장된 공통 Studio DTO 1건으로 재진입해도 신규 Pane과 기존 보고서 계보가 함께 렌더된다", async () => {
  const root = path.resolve(import.meta.dirname, "../..");
  const output = await mkdtemp(path.join(root, ".studio-reentry-react-"));
  try {
    const { build } = await import("vite");
    const { createElement } = await import("react");
    const { renderToStaticMarkup } = await import("react-dom/server");
    await build({ configFile: false, logLevel: "silent", root, build: {
      outDir: output, emptyOutDir: false,
      lib: { entry: path.join(root, "packages/ui/src/product-workspace-shell.jsx"), formats: ["es"], fileName: "product-reentry" },
      rollupOptions: { external: ["react", "react-dom", "react-dom/server"] },
    } });
    const entry = (await readdir(output)).find((name) => name.startsWith("product-reentry") && /\.m?js$/u.test(name));
    const { ProductWorkspaceShell } = await import(`${pathToFileURL(path.join(output, entry)).href}?reentry=${Date.now()}`);
    const stored = {
      studio_output_id: "output-1", output_version_id: "version-1", output_type: "comparison_table",
      title: "저장 비교표", status: "draft", citations: 2,
      version: { output_format: "xlsx", rows: [{ key: "항목", baseline: "A", current: "B", evidence: ["citation-1", "citation-2"] }] },
    };
    const text = renderToStaticMarkup(createElement(ProductWorkspaceShell, {
      workspaceId: "workspace-1", adapter,
      state: { ...createProductWorkspaceState({ status: "ready" }), studioOutputs: [stored] },
    }));
    assert.match(text, /저장 비교표/);
    assert.match(text, /저장된 산출물/);
    assert.match(text, /저장된 보고서/);
  } finally {
    await rm(output, { recursive: true, force: true });
  }
});


// ---- 채팅 답변 "메모에 저장"(S1-15) ----
function memoStorage(initial = {}) {
  const store = new Map(Object.entries(initial));
  const prior = Object.getOwnPropertyDescriptor(globalThis, "localStorage");
  Object.defineProperty(globalThis, "localStorage", { configurable: true, value: {
    getItem: (key) => store.get(key) ?? null, setItem: (key, value) => { store.set(key, String(value)); } } });
  return { store, restore: () => { if (prior) Object.defineProperty(globalThis, "localStorage", prior); else delete globalThis.localStorage; } };
}
const memoAdapter = (overrides = {}, createMemo = async () => ({ output_id: "sv2-memo" })) => s18Adapter({
  studioV2: { listTypes: async () => [], listOutputs: async () => ({ items: [], nextCursor: null }), createMemo }, ...overrides });

test("답변의 '메모에 저장'은 run_result_id로 메모를 만들고 최초 1회만 공개 범위 안내를 보인다", async () => {
  const storage = memoStorage(); const calls = [];
  const workspace = await mountS17ReconnectWorkspace(memoAdapter({ askQuestion: async () => s18Answer("면책 기간은 30일입니다.") }, async (input) => { calls.push(input); return { output_id: "sv2-memo" }; }));
  try {
    await s18Type(workspace, "면책 기간은?");
    await workspace.act(async () => s18Submit(workspace));
    const save = () => findElements(workspace.container, (node) => node.tagName === "BUTTON" && node.textContent === "메모에 저장")[0];
    assert.ok(save(), "답변이 있으면 메모에 저장 버튼이 보여야 한다");
    await workspace.act(async () => { save().dispatchEvent(new MinimalEvent("click")); });
    await workspace.act(async () => { await new Promise((resolve) => setTimeout(resolve, 10)); });
    assert.deepEqual(calls, [{ fromRunResultId: "result-s18" }]);
    assert.match(workspace.container.textContent, /노트북을 보는 모든 사람에게 보입니다/u);
    assert.equal(storage.store.get("daon2.studio.memoNoticeSeen"), "1");
    await workspace.act(async () => { save().dispatchEvent(new MinimalEvent("click")); });
    await workspace.act(async () => { await new Promise((resolve) => setTimeout(resolve, 10)); });
    assert.equal(calls.length, 2);
    assert.doesNotMatch(workspace.container.textContent, /모든 사람에게 보입니다/u);
    assert.match(workspace.container.textContent, /메모에 저장했습니다\./u);
  } finally { await workspace.cleanup(); storage.restore(); }
});

test("근거 부족 답변은 메모 저장이 비활성이고, 저장 실패는 내부 오류 없이 안전한 문구만 보인다", async () => {
  const storage = memoStorage({ "daon2.studio.memoNoticeSeen": "1" });
  const insufficient = await mountS17ReconnectWorkspace(memoAdapter({ askQuestion: async () => ({ ...s18Answer("근거가 부족합니다."), insufficient: true, mode: "explicit_source_lookup", grounding: "source_evidence_unavailable", source_scope_summary: "선택한 자료 범위", mismatch: { code: "SOURCE_SCOPE_MISMATCH", detail: "필요한 근거가 없습니다." }, next_actions: ["Source 추가"] }) },
    async () => { throw new Error("must not call"); }));
  try {
    await s18Type(insufficient, "모르는 질문");
    await insufficient.act(async () => s18Submit(insufficient));
    const save = findElements(insufficient.container, (node) => node.tagName === "BUTTON" && node.textContent === "메모에 저장")[0];
    assert.equal(save.disabled, true);
  } finally { await insufficient.cleanup(); }
  const failing = await mountS17ReconnectWorkspace(memoAdapter({ askQuestion: async () => s18Answer() }, async () => { throw new Error("PRIVATE_DETAIL"); }));
  try {
    await s18Type(failing, "질문");
    await failing.act(async () => s18Submit(failing));
    const save = findElements(failing.container, (node) => node.tagName === "BUTTON" && node.textContent === "메모에 저장")[0];
    await failing.act(async () => { save.dispatchEvent(new MinimalEvent("click")); });
    await failing.act(async () => { await new Promise((resolve) => setTimeout(resolve, 10)); });
    assert.match(failing.container.textContent, /메모에 저장하지 못했습니다/u);
    assert.doesNotMatch(failing.container.textContent, /PRIVATE_DETAIL/u);
  } finally { await failing.cleanup(); storage.restore(); }
});


// ---- 다중 소스 질문 범위(S0-13) ----
const multiSources = Array.from({ length: 10 }, (_, index) => ({ source_id: `source-m${index + 1}`, source_version_id: `version-m${index + 1}`, filename: `m${index + 1}.pdf`,
  source_state: "ready", processing_state: "completed", job_state: "completed" }));
const useCheck = (workspace, filename) => findElements(workspace.container, (node) => node.tagName === "INPUT" && node.getAttribute?.("aria-label") === `${filename} 사용`)[0];
const multiCitation = (n) => ({ citation_id: `citation-m${n}`, source_id: `source-m${n}`, source_version_id: `version-m${n}`, evidence_span_id: `span-m${n}`, page: 1,
  origin: "raw_source", context_item_id: `source-m${n}`, locator: { kind: "page", value: "1" } });

test("체크한 소스만 질문 범위가 되고, 체크된 어느 소스의 인용이든 통과하며 해제한 소스의 인용은 거부한다", async () => {
  const calls = [];
  const workspace = await mountS17ReconnectWorkspace(memoAdapter({ listSources: async () => multiSources.slice(0, 3), citationUrl: (citation) => `/c/${citation.citation_id}#page=${citation.page}`,
    askQuestion: async (input) => { calls.push(input); return { ...s18Answer("두 번째 소스 근거"), citations: [multiCitation(calls.length === 1 ? 2 : 3)] }; } }));
  try {
    await workspace.act(async () => { useCheck(workspace, "m3.pdf").dispatchEvent(new MinimalEvent("change")); useCheck(workspace, "m3.pdf").dispatchEvent(new MinimalEvent("click")); });
    await s18Type(workspace, "무엇이 다른가요?");
    await workspace.act(async () => s18Submit(workspace));
    assert.deepEqual(calls[0].knowledgeContext.resources.map((item) => item.resourceId), ["source-m1", "source-m2"]);
    assert.equal(calls[0].knowledgeContext.mode, "raw_only");
    assert.match(workspace.container.textContent, /두 번째 소스 근거/u);
    await s18Type(workspace, "다시 질문");
    await workspace.act(async () => s18Submit(workspace));
    assert.match(workspace.container.textContent, /QUESTION_RESPONSE_INVALID/u);
  } finally { await workspace.cleanup(); }
});

test("소스가 9개 이상 체크되면 앞의 8개만 쓰고 안내한다. 0개면 일반 상담(컨텍스트 없음)", async () => {
  const calls = [];
  const workspace = await mountS17ReconnectWorkspace(memoAdapter({ listSources: async () => multiSources,
    askQuestion: async (input) => { calls.push(input); return s18Answer("응답"); } }));
  try {
    await s18Type(workspace, "전체 요약");
    await workspace.act(async () => s18Submit(workspace));
    assert.equal(calls[0].knowledgeContext.resources.length, 8);
    assert.deepEqual(calls[0].knowledgeContext.resources.map((item) => item.resourceId), multiSources.slice(0, 8).map((item) => item.source_id));
    assert.match(workspace.container.textContent, /최대 8개 소스/u);
    for (const source of multiSources) {
      const box = useCheck(workspace, source.filename);
      if (box.checked) await workspace.act(async () => { box.dispatchEvent(new MinimalEvent("click")); });
    }
    await s18Type(workspace, "일반 질문");
    await workspace.act(async () => s18Submit(workspace));
    assert.equal(calls[1].knowledgeContext, null);
  } finally { await workspace.cleanup(); }
});


// ---- Source 처리 실패 원인 안내 ----
test("기본 모델 미지정으로 Source 등록이 실패하면 원인(설정에서 지정)을 한국어로 안내하고 코드도 함께 보인다", async () => {
  const workspace = await mountS17ReconnectWorkspace(s18Adapter({ uploadSource: async () => { throw new Error("WORKSPACE_MODEL_DEFAULT_UNAVAILABLE"); } }));
  try {
    const open = findElements(workspace.container, (node) => node.tagName === "BUTTON" && node.textContent.includes("Source 추가"))[0];
    await workspace.act(async () => { open.dispatchEvent(new MinimalEvent("click")); });
    const text = findElements(workspace.container, (node) => node.tagName === "BUTTON" && node.textContent.trim() === "복사한 텍스트")[0];
    await workspace.act(async () => { text.dispatchEvent(new MinimalEvent("click")); });
    const area = findElements(workspace.container, (node) => node.tagName === "TEXTAREA" && /붙여 넣으세요/u.test(node.getAttribute("placeholder") ?? ""))[0];
    area.value = "약관 본문";
    await workspace.act(async () => s18Props(area).onChange({ currentTarget: area, target: area }));
    const submit = findElements(workspace.container, (node) => node.tagName === "BUTTON" && node.textContent.trim() === "텍스트 등록")[0];
    await workspace.act(async () => { submit.dispatchEvent(new MinimalEvent("click")); await Promise.resolve(); await Promise.resolve(); });
    const alert = findElements(workspace.container, (node) => node.getAttribute?.("role") === "alert" && /Source를 등록하지 못했습니다/u.test(node.textContent))[0];
    assert.ok(alert, "등록 실패 안내가 보여야 한다");
    assert.match(alert.textContent, /기본 모델이 지정되지 않았습니다\. 설정의 모델 연결에서 기본 모델을 지정하세요/u);
    assert.match(alert.textContent, /\(WORKSPACE_MODEL_DEFAULT_UNAVAILABLE\)/u);
  } finally { await workspace.cleanup(); }
});

test("PPTX·DOCX 업로드 거부 코드는 고칠 방법을 한국어로 안내하고 코드도 함께 보인다", async () => {
  for (const [code, expected] of [
    ["SOURCE_ENCRYPTED", /암호가 걸린 문서는 처리할 수 없습니다\. 암호를 해제한 파일을 다시 올려 주세요/u],
    ["MACRO_NOT_ALLOWED", /매크로 없는 \.pptx·\.docx로 저장해/u],
    ["EXTERNAL_LINK_NOT_ALLOWED", /외부 그림·개체 연결을 끊거나 문서에 포함해 저장한 뒤/u],
    ["LIMIT_EXCEEDED", /파일 크기·장 수·내용 양이 처리할 수 있는 한도를 넘었습니다/u],
    ["UNSUPPORTED_FORMAT", /지원하지 않는 파일 형식입니다/u],
  ]) {
    const workspace = await mountS17ReconnectWorkspace(s18Adapter({ uploadSource: async () => { throw new Error(code); } }));
    try {
      const open = findElements(workspace.container, (node) => node.tagName === "BUTTON" && node.textContent.includes("Source 추가"))[0];
      await workspace.act(async () => { open.dispatchEvent(new MinimalEvent("click")); });
      const text = findElements(workspace.container, (node) => node.tagName === "BUTTON" && node.textContent.trim() === "복사한 텍스트")[0];
      await workspace.act(async () => { text.dispatchEvent(new MinimalEvent("click")); });
      const area = findElements(workspace.container, (node) => node.tagName === "TEXTAREA" && /붙여 넣으세요/u.test(node.getAttribute("placeholder") ?? ""))[0];
      area.value = "약관 본문";
      await workspace.act(async () => s18Props(area).onChange({ currentTarget: area, target: area }));
      const submit = findElements(workspace.container, (node) => node.tagName === "BUTTON" && node.textContent.trim() === "텍스트 등록")[0];
      await workspace.act(async () => { submit.dispatchEvent(new MinimalEvent("click")); await Promise.resolve(); await Promise.resolve(); });
      const alert = findElements(workspace.container, (node) => node.getAttribute?.("role") === "alert" && /Source를 등록하지 못했습니다/u.test(node.textContent))[0];
      assert.ok(alert, `${code} 등록 실패 안내가 보여야 한다`);
      assert.match(alert.textContent, expected);
      assert.ok(alert.textContent.includes(`(${code})`));
    } finally { await workspace.cleanup(); }
  }
});

// ---- 마인드맵 노드 질문(S2-05, F2-16) ----
test("마인드맵 노드의 '이 개념으로 질문'은 입력창을 채우고 이번 질문의 범위만 노드 근거 소스로 바꾼다(체크 상태 유지, 자동 전송 없음)", async () => {
  const calls = [];
  const mindMap = { output_id: `sv2-${"m".repeat(32)}`, type_id: "mind_map", format_id: null, title: "개념 지도", status: "completed", error_code: null, source_count: 3,
    current_revision: 1, created_at: "2026-10-20T00:00:00Z", updated_at: "2026-10-20T00:00:00Z", stale: false };
  const studioV2 = {
    listTypes: async () => Object.assign([{ type_id: "mind_map", available: true, formats: [], presets: [], export_formats: ["svg"], default_format: null, settings_schema: { type: "object", properties: {} } }], { limits: { userConcurrency: 2 } }),
    listOutputs: async () => ({ items: [mindMap], nextCursor: null }),
    getOutput: async (id) => ({ ...mindMap, output_id: id, settings: {}, assets: [], evidence: [
      { ref_id: "S1", source_version_id: "version-m2", locator_kind: "page", locator_value: "1", origin: "notebook_source", has_snapshot: false },
      { ref_id: "S2", source_version_id: "version-m3", locator_kind: "page", locator_value: "1", origin: "notebook_source", has_snapshot: false }],
      revision: { content: { body: { title: "개념 지도", nodes: [{ id: "root", parent: null, label: "보험", summary: "", refs: [] }, { id: "n1", parent: "root", label: "면책 기간", summary: "30일", refs: ["S1", "S2"] }] }, warnings: [] } } }),
    exportFormats: () => ["svg"],
  };
  const workspace = await mountS17ReconnectWorkspace(memoAdapter({ listSources: async () => multiSources.slice(0, 3), studioV2,
    askQuestion: async (input) => { calls.push(input); return s18Answer("응답"); } }));
  try {
    await workspace.act(async () => { await new Promise((resolve) => setTimeout(resolve, 20)); });
    const open = findElements(workspace.container, (node) => node.tagName === "BUTTON" && (node.getAttribute?.("aria-label") ?? "").includes("개념 지도"))[0];
    await workspace.act(async () => { open.dispatchEvent(new MinimalEvent("click")); });
    await workspace.act(async () => { await new Promise((resolve) => setTimeout(resolve, 20)); });
    const node = findElements(workspace.container, (n) => String(n.tagName).toLowerCase() === "g" && n.textContent === "면책 기간")[0];
    await workspace.act(async () => { node.dispatchEvent(new MinimalEvent("click")); });
    const ask = findElements(workspace.container, (n) => n.tagName === "BUTTON" && n.textContent === "이 개념으로 질문")[0];
    assert.ok(ask, "노드를 고르면 질문 버튼이 보여야 한다");
    await workspace.act(async () => { ask.dispatchEvent(new MinimalEvent("click")); await Promise.resolve(); });
    const textarea = findElements(workspace.container, (n) => n.tagName === "TEXTAREA")[0];
    assert.equal(textarea.value, '"면책 기간"에 대해 설명해 줘');
    assert.equal(calls.length, 0, "자동으로 전송하지 않는다");
    assert.match(workspace.container.textContent, /근거 소스 2개로만 답합니다/u);
    await workspace.act(async () => s18Submit(workspace));
    assert.deepEqual(calls[0].knowledgeContext.resources.map((item) => item.resourceId), ["source-m2", "source-m3"]);
    // 임시 범위는 한 번만 쓴다: 다음 질문은 체크한 소스(3개) 전체로 돌아간다.
    await s18Type(workspace, "다음 질문");
    await workspace.act(async () => s18Submit(workspace));
    assert.equal(calls[1].knowledgeContext.resources.length, 3);
  } finally { await workspace.cleanup(); }
});

test("승인 지식 답변은 근거 사용으로 표시되고 본문 형식과 문서명이 보이며 Enter로 전송된다", async () => {
  const root = path.resolve(import.meta.dirname, "../..");
  const output = await mkdtemp(path.join(root, ".workspace-approved-answer-react-"));
  const dom = installMinimalDom();
  let reactRoot;
  try {
    const { build } = await import("vite");
    const { createElement, act } = await import("react");
    const { createRoot } = await import("react-dom/client");
    await build({ configFile: false, logLevel: "silent", root, build: {
      outDir: output, emptyOutDir: false,
      lib: { entry: path.join(root, "packages/ui/src/product-workspace-shell.jsx"), formats: ["es"], fileName: "approved-answer" },
      rollupOptions: { external: ["react", "react-dom", "react-dom/client"] },
    } });
    const entry = (await readdir(output)).find((name) => name.startsWith("approved-answer") && /\.m?js$/u.test(name));
    const { ProductWorkspaceShell } = await import(`${pathToFileURL(path.join(output, entry)).href}?approved=${Date.now()}`);
    const calls = [];
    const citation = { citation_id: "extcit-1", source_id: "doc-1", source_version_id: "ver-1", evidence_span_id: "block-1", page: 3, origin: "mcp_daon_rag", context_item_id: "wp-1", locator: { kind: "section", value: "block-1" }, document_name: "제안요청서.pdf" };
    const effectAdapter = {
      ...adapter,
      async listSources() { return []; },
      async listStudioOutputs() { return []; },
      citationUrl: () => "/bff/api/workspaces/workspace-1/citations/extcit-1/content?notebook_id=notebook-1",
      async askQuestion(input) {
        calls.push(input);
        return { run_id: "run-approved", run_result_id: "result-approved", answer: "요약입니다.\n\n- **자격**: 등록 업체\n- 서류 제출", insufficient: false, citations: [citation] };
      },
    };
    const container = dom.document.createElement("div"); dom.document.body.appendChild(container);
    reactRoot = createRoot(container);
    await act(async () => { reactRoot.render(createElement(ProductWorkspaceShell, { workspaceId: "workspace-1", adapter: effectAdapter })); await Promise.resolve(); await Promise.resolve(); });
    const textarea = findElements(container, (node) => node.tagName === "TEXTAREA")[0];
    const props = () => textarea[Object.keys(textarea).find((key) => key.startsWith("__reactProps$"))];
    textarea.value = "제안서 작업을 확인해";
    await act(async () => props().onChange({ currentTarget: textarea, target: textarea }));
    const key = (overrides) => ({ key: "Enter", shiftKey: false, nativeEvent: { isComposing: false, keyCode: 13 }, preventDefault() {}, ...overrides });
    await act(async () => props().onKeyDown(key({ nativeEvent: { isComposing: true, keyCode: 229 } })));
    await act(async () => props().onKeyDown(key({ shiftKey: true })));
    assert.equal(calls.length, 0);
    await act(async () => { props().onKeyDown(key()); await Promise.resolve(); await Promise.resolve(); await Promise.resolve(); });
    assert.equal(calls.length, 1);
    assert.doesNotMatch(container.textContent, /근거 미사용/u);
    assert.match(container.textContent, /승인 지식 사용/u);
    assert.doesNotMatch(container.textContent, /\*\*/u);
    const message = findElements(container, (node) => node.tagName === "ARTICLE" && node.getAttribute("class") === "assistant-message")[0];
    assert.deepEqual(findElements(message, (node) => node.tagName === "STRONG").map((node) => node.textContent), ["자격"]);
    assert.deepEqual(findElements(message, (node) => node.tagName === "LI").map((node) => node.textContent), ["자격: 등록 업체", "서류 제출"]);
    const link = findElements(container, (node) => node.tagName === "A" && /제안요청서/u.test(node.textContent))[0];
    // NB2-U1: 문서 근거(mcp_daon_rag) Citation은 "문서 근거 · 문서명 N쪽"으로 보인다(이전 "문서 · 문서명 N쪽").
    assert.equal(link.textContent, "문서 근거 · 제안요청서.pdf 3쪽");
    assert.equal(link.getAttribute("target"), "_blank");
  } finally {
    if (reactRoot) await import("react").then(({ act }) => act(async () => reactRoot.unmount()));
    dom.restore(); await rm(output, { recursive: true, force: true });
  }
});
