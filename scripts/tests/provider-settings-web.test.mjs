import assert from "node:assert/strict";
import { mkdtemp, readFile, readdir, rm } from "node:fs/promises";
import path from "node:path";
import test from "node:test";
import { pathToFileURL } from "node:url";

import { providerSettingsApi } from "../../packages/ui/src/provider-settings-api.js";
import { MinimalEvent, buttonByText, findElements, installMinimalDom } from "./product-studio-dom.mjs";

const read = (file) => readFile(new URL(`../../${file}`, import.meta.url), "utf8");

test("pending compatible registration is a distinct no-cost UI action", async () => {
  const source = await read("packages/ui/src/provider-settings-workspace.jsx");
  assert.match(source, /사용 대기 연결 등록/u);
  assert.match(source, /시험 없이 사용 대기/u);
});

async function bundleProvider(root, output, fileName) {
  const { build } = await import("vite");
  await build({ configFile: false, logLevel: "silent", root, build: {
    outDir: output, emptyOutDir: false,
    lib: { entry: path.join(root, "packages/ui/src/provider-settings-workspace.jsx"), formats: ["es"], fileName },
    rollupOptions: { external: ["react", "react-dom", "react-dom/client"] },
  } });
  const entry = (await readdir(output)).find((name) => name.startsWith(fileName) && /\.m?js$/u.test(name));
  return import(`${pathToFileURL(path.join(output, entry)).href}?v=${Date.now()}`);
}

function controlFor(root, label) {
  const field = findElements(root, (node) => node.tagName === "LABEL" && node.textContent.startsWith(label))[0];
  assert.ok(field, `missing field: ${label}`);
  const control = findElements(field, (node) => ["INPUT", "SELECT", "TEXTAREA"].includes(node.tagName))[0];
  assert.ok(control, `missing control: ${label}`);
  return control;
}

function reactProps(control) {
  const propsKey = Object.keys(control).find((key) => key.startsWith("__reactProps$"));
  assert.ok(propsKey, "React control props unavailable");
  return control[propsKey];
}

async function fill(act, control, value) {
  control.value = value;
  await act(async () => reactProps(control).onChange({ target: control }));
}

async function setChecked(act, control, checked) {
  control.checked = checked;
  await act(async () => reactProps(control).onChange({ target: control }));
}

async function click(act, button) {
  assert.ok(button);
  await act(async () => { button.dispatchEvent(new MinimalEvent("click")); await Promise.resolve(); });
}

function adminFixture({ previewModels = [], previewFails = false, saveFailures = 0, existingConnections = [], refreshResult = null, userCredentials = [], acceptNewOwnKey = false } = {}) {
  const requests = [];
  let connections = existingConnections;
  let pendingSaveFailures = saveFailures;
  let nativeDefault=null;
  return {
    requests,
    async fetch(url, options = {}) {
      const path = String(url);
      const method = options.method ?? "GET";
      const body = options.body ? JSON.parse(options.body) : null;
      requests.push({ path, method, body });
      if (path === "/bff/api/session") return Response.json({ data: { workspace_id: "workspace-001", is_system_admin: true } });
      if (path === "/bff/api/admin/provider-connections" && method === "GET") return Response.json({ data: connections });
      if (path === "/bff/api/provider-credentials" && method === "GET") return Response.json({ data: { credentials: userCredentials } });
      if (path.startsWith("/bff/api/provider-credentials/") && method === "PUT") {
        const credential = userCredentials.find((item) => path.endsWith(encodeURIComponent(item.connection_id)));
        if (!credential && acceptNewOwnKey) {
          const connection_id = decodeURIComponent(path.slice("/bff/api/provider-credentials/".length));
          return Response.json({ data: { connection_id, provider_code: "CUSTOM", configured: true, credential_version: body.expected_version + 1, verification_status: "verified" } });
        }
        if (!credential) return Response.json({ error: { code: "PROVIDER_CONNECTION_NOT_FOUND" } }, { status: 404 });
        return Response.json({ data: { ...credential, configured: true, credential_version: body.expected_version + 1, verification_status: "verified" } });
      }
      if (path === "/bff/api/admin/provider-health-settings") return Response.json({ data: { interval_minutes: 60, version: 1 } });
      if (path === "/bff/api/workspaces/workspace-001/model-defaults" && method === "GET") return Response.json({
        data: { workspace_id: "workspace-001", available_models: connections.filter(item=>item.adapter_type==='asr_base_native').map(item=>({
          connection_id:item.connection_id,model_id:'faster-whisper-base',display_name:item.display_name,
          catalog_status:'ready',effective_capabilities:['speech_to_text']})), defaults: nativeDefault?[nativeDefault]:[], version:nativeDefault?1:0 },
      }, { headers: { etag: nativeDefault?'"defaults-v1"':'"defaults-v0"' } });
      if(path === '/bff/api/workspaces/workspace-001/model-defaults' && method==='PATCH'){
        assert.equal(body.capability,'speech_to_text');
        nativeDefault={capability:body.capability,connection_id:body.connection_id,model_id:body.model_id,version:1};
        return Response.json({data:{workspace_id:'workspace-001',available_models:connections.filter(item=>item.adapter_type==='asr_base_native').map(item=>({connection_id:item.connection_id,model_id:'faster-whisper-base',display_name:item.display_name,catalog_status:'ready',effective_capabilities:['speech_to_text']})),defaults:[nativeDefault],version:1}},{headers:{etag:'"defaults-v1"'}});
      }
      if (path === "/bff/api/admin/provider-connections/model-preview") {
        return previewFails
          ? Response.json({ error: { code: "PROVIDER_CATALOG_UNAVAILABLE" } }, { status: 503 })
          : Response.json({ data: { model_ids: previewModels } });
      }
      if (refreshResult && path === `/bff/api/admin/provider-catalog/${refreshResult.connection_id}/refresh` && method === "POST") {
        connections = [refreshResult];
        return Response.json({ data: refreshResult });
      }
      if (path.startsWith("/bff/api/admin/provider-connections/") && method === "PUT" && !path.endsWith("/credential")) {
        const id = decodeURIComponent(path.slice("/bff/api/admin/provider-connections/".length));
        const current = connections.find((item) => item.connection_id === id);
        if (!current) throw new Error(`UNEXPECTED_REQUEST: ${path}`);
        const item = { ...current, ...body, version: current.version + 1,
          models: body.allowed_model_ids.map((model_id) => ({ model_id, catalog_status: "ready", catalog_version: 1, effective_capabilities: ["text_generation"] })) };
        delete item.credential; delete item.test_credential; delete item.skip_verification; delete item.expected_version;
        connections = connections.map((entry) => entry.connection_id === id ? item : entry);
        return Response.json({ data: item });
      }
      if (path === "/bff/api/admin/provider-connections" && method === "POST") {
        if (pendingSaveFailures > 0) {
          pendingSaveFailures -= 1;
          return Response.json({ error: { code: "PROVIDER_VERIFICATION_FAILED" } }, { status: 503 });
        }
        const item = { ...body, version: 1, configured: body.access_mode === "public" && Boolean(body.credential), verification_status: body.access_mode === "personal" ? "unverified" : "verified", catalog_status: "ready", catalog_version: 1,
          models: body.allowed_model_ids.map((model_id) => ({ model_id, catalog_status: "ready", catalog_version: 1, effective_capabilities: ["text_generation"] })) };
        delete item.credential;
        delete item.test_credential;
        connections = [item];
        return Response.json({ data: item });
      }
      throw new Error(`UNEXPECTED_REQUEST: ${path}`);
    },
  };
}

async function mountAdminFixture(fixture, fileName) {
  const root = path.resolve(import.meta.dirname, "../..");
  const output = await mkdtemp(path.join(root, "node_modules", `.provider-${fileName}-`));
  const dom = installMinimalDom();
  const originalFetch = globalThis.fetch;
  globalThis.fetch = fixture.fetch;
  const { createElement, act } = await import("react");
  const { createRoot } = await import("react-dom/client");
  const { ProviderSettingsWorkspace } = await bundleProvider(root, output, fileName);
  const container = dom.document.createElement("div"); dom.document.body.appendChild(container);
  const reactRoot = createRoot(container);
  await act(async () => { reactRoot.render(createElement(ProviderSettingsWorkspace, { workspaceId: "workspace-001", embedded: true, qaAsrBaseUrl: "http://asr-base:8080" })); await Promise.resolve(); await Promise.resolve(); });
  let unmounted=false;
  const unmount=async()=>{if(!unmounted){await act(async()=>reactRoot.unmount());unmounted=true;}};
  return { container, act, unmount,
    async render(props={}) { await act(async()=>reactRoot.render(createElement(ProviderSettingsWorkspace,{workspaceId:'workspace-001',embedded:true,...props}))); },
    async cleanup() { await unmount(); globalThis.fetch = originalFetch; dom.restore(); await rm(output, { recursive: true, force: true }); } };
}

function s26Connection(id) {
  return { connection_id:`s26-${id}`,provider_code:'CUSTOM',adapter_type:'openai_compatible',provider_name:`S26 ${id}`,display_name:`S26 connection ${id}`,
    base_url:`https://${id}.example/v1`,short_code:id==='a'?'SA':'SB',access_mode:'public',credential_requirement:'none',
    allowed_model_ids:[],enabled:true,configured:false,verification_status:'unverified',version:1,catalog_status:'unverified',catalog_version:0,models:[] };
}
function s26DelayedFixture(existingConnections=[]) {
  const fixture=adminFixture({existingConnections}),base=fixture.fetch,pending=[];
  fixture.fetch=async(url,options={})=>{
    if(String(url).endsWith('/model-preview')) {
      fixture.requests.push({path:String(url),method:options.method,body:JSON.parse(options.body)});
      return new Promise((resolve,reject)=>pending.push({resolve,reject}));
    }
    return base(url,options);
  };
  return {fixture,pending};
}

test('S26 delayed preview success and failure cannot mutate a different connection endpoint protocol or Workspace',async t=>{
  for(const boundary of ['connection','new_connection','endpoint','protocol','workspace'])for(const outcome of ['success','failure']) {
    await t.test(`${boundary}-${outcome}`,async()=>{
      const fresh=boundary==='endpoint'||boundary==='protocol';
      const {fixture,pending}=s26DelayedFixture(fresh?[]:[s26Connection('a'),s26Connection('b')]);
      const view=await mountAdminFixture(fixture,`S26-${boundary}-${outcome}`);
      try {
        if(fresh) {await fill(view.act,controlFor(view.container,'Endpoint'),'https://a.example/v1');await fill(view.act,controlFor(view.container,'인증 유형'),'none');}
        await click(view.act,buttonByText(view.container,'모델 목록 조회'));
        assert.equal(pending.length,1);
        assert.equal(fixture.requests.find(row=>row.path.endsWith('/model-preview')).body.base_url,'https://a.example/v1');
        if(boundary==='connection')await click(view.act,findElements(view.container,node=>node.tagName==='BUTTON'&&node.textContent.includes('S26 connection b'))[0]);
        else if(boundary==='new_connection') {await click(view.act,buttonByText(view.container,'연결 추가'));await fill(view.act,controlFor(view.container,'Endpoint'),'https://new.example/v1');await fill(view.act,controlFor(view.container,'인증 유형'),'none');}
        else if(boundary==='endpoint') {assert.notEqual(reactProps(controlFor(view.container,'Endpoint')).disabled,true);await fill(view.act,controlFor(view.container,'Endpoint'),'https://b.example/v1');}
        else if(boundary==='protocol') {assert.notEqual(reactProps(controlFor(view.container,'호환 방식')).disabled,true);await fill(view.act,controlFor(view.container,'호환 방식'),'anthropic_compatible');await fill(view.act,controlFor(view.container,'Endpoint'),'https://b.example/v1');await fill(view.act,controlFor(view.container,'인증 유형'),'none');}
        else await view.render({workspaceId:'workspace-002'});
        const before=view.container.textContent;
        await view.act(async()=>outcome==='success'?pending[0].resolve(Response.json({data:{model_ids:['stale-a-model']}})):pending[0].reject(new Error('private stale provider response')));
        assert.equal(view.container.textContent,before,'old response must not alter current models or status');
        assert.doesNotMatch(view.container.textContent,/stale-a-model|private stale provider response/);
        assert.equal(buttonByText(view.container,'모델 목록 조회').disabled,false,'new scope must not remain busy for the discarded preview');
        assert.equal(fixture.requests.filter(row=>row.method!=='GET'&&!row.path.endsWith('/model-preview')).length,0);
      } finally { for(const item of pending)item.resolve(Response.json({data:{model_ids:[]}}));await view.cleanup(); }
    });
  }
});

test('S26 preview synchronous duplicate handlers issue one request and old failure cannot release a newer preview',async()=>{
  const {fixture,pending}=s26DelayedFixture([s26Connection('a'),s26Connection('b')]);
  const view=await mountAdminFixture(fixture,'S26-singleflight');
  try {
    const handler=reactProps(buttonByText(view.container,'모델 목록 조회')).onClick;
    await view.act(async()=>{handler();handler();});assert.equal(pending.length,1);
    await click(view.act,findElements(view.container,node=>node.tagName==='BUTTON'&&node.textContent.includes('S26 connection b'))[0]);
    assert.equal(buttonByText(view.container,'모델 목록 조회').disabled,false);
    await click(view.act,buttonByText(view.container,'모델 목록 조회'));assert.equal(pending.length,2);
    await view.act(async()=>pending[0].reject(new Error('private old response')));
    assert.equal(buttonByText(view.container,'모델 목록 조회').disabled,true);
    assert.match(view.container.textContent,/모델 목록을 조회하는 중/);
    await view.act(async()=>pending[1].resolve(Response.json({data:{model_ids:['current-b-model']}})));
    assert.match(view.container.textContent,/current-b-model/);assert.doesNotMatch(view.container.textContent,/private old response/);
    assert.equal(buttonByText(view.container,'모델 목록 조회').disabled,false);
    assert.equal(controlFor(view.container,'모델 ID 직접 입력').value,'','preview may not expand the allowlist');
  } finally {for(const item of pending)item.resolve(Response.json({data:{model_ids:[]}}));await view.cleanup();}
});

test('S26 unmounted preview late resolution and rejection produce no UI or unhandled rejection',async t=>{
  for(const outcome of ['success','failure'])await t.test(outcome,async()=>{
    const {fixture,pending}=s26DelayedFixture([s26Connection('a')]);const view=await mountAdminFixture(fixture,`S26-unmount-${outcome}`);
    try {
      await click(view.act,buttonByText(view.container,'모델 목록 조회'));assert.equal(pending.length,1);
      await view.unmount();
      await view.act(async()=>outcome==='success'?pending[0].resolve(Response.json({data:{model_ids:['stale-a-model']}})):pending[0].reject(new Error('private unmounted response')));
      assert.equal(view.container.textContent,'');
    } finally {for(const item of pending)item.resolve(Response.json({data:{model_ids:[]}}));await view.cleanup();}
  });
});

test("admin can save zero minutes to disable periodic provider checks", async () => {
  const fixture = adminFixture();
  const originalFetch = fixture.fetch;
  let savedBody;
  fixture.fetch = async (url, options = {}) => {
    if (String(url) === "/bff/api/admin/provider-health-settings" && options.method === "PATCH") {
      savedBody = JSON.parse(options.body);
      return Response.json({ data: { interval_minutes: 0, version: 2 } });
    }
    return originalFetch(url, options);
  };
  const view = await mountAdminFixture(fixture, "health-zero");
  try {
    const interval = controlFor(view.container, "상태 확인 주기");
    const choices = findElements(interval, (node) => node.tagName === "OPTION");
    assert.ok(choices.some((option) => option.value === "0" && /안 함|중지/u.test(option.textContent)));
    await fill(view.act, interval, "0");
    await click(view.act, buttonByText(view.container, "주기 저장"));
    assert.deepEqual(savedBody, { interval_minutes: 0, expected_version: 1 });
    assert.equal(reactProps(interval).value, 0);
    assert.match(view.container.textContent, /정기 확인을 중지했습니다/u);
  } finally { await view.cleanup(); }
});

test("new connection offers OpenAI, Anthropic and approved pinned QA Native ASR, not legacy providers", async () => {
  const view = await mountAdminFixture(adminFixture(), "compatible-only-new");
  try {
    const mode = controlFor(view.container, "호환 방식");
    const options = findElements(mode, (node) => node.tagName === "OPTION");
    assert.deepEqual(options.map((option) => option.value), ["openai_compatible", "anthropic_compatible", "asr_base_native"]);
    assert.equal(reactProps(mode).value, "openai_compatible");
    assert.equal(controlFor(view.container, "API 유형").value, "Chat Completions");
    assert.equal(findElements(view.container, (node) => node.tagName === "LABEL" && node.textContent.startsWith("Provider 방식")).length, 0);
  } finally { await view.cleanup(); }
});

test("new compatible connection can use no API Key", async () => {
  const fixture = adminFixture();
  const view = await mountAdminFixture(fixture, "compatible-no-key");
  try {
    await fill(view.act, controlFor(view.container, "Provider 표시 이름"), "Local Gateway");
    await fill(view.act, controlFor(view.container, "연결 이름"), "Keyless Gateway");
    await fill(view.act, controlFor(view.container, "두 글자 약어"), "KG");
    await fill(view.act, controlFor(view.container, "Endpoint"), "https://local.example/v1");
    await fill(view.act, controlFor(view.container, "인증 유형"), "none");
    assert.equal(buttonByText(view.container, "모델 목록 조회").disabled, false);
    await click(view.act, buttonByText(view.container, "모델 목록 조회"));
    const preview = fixture.requests.find((item) => item.path.endsWith("/model-preview"));
    assert.equal(Object.hasOwn(preview.body, "credential"), false);
    await fill(view.act, controlFor(view.container, "모델 ID 직접 입력"), "local-model");
    // 저장 → (연결 시험) → 모델 저장
    assert.equal(buttonByText(view.container, "저장").disabled, false);
    await click(view.act, buttonByText(view.container, "저장"));
    const create = fixture.requests.find((item) => item.path === "/bff/api/admin/provider-connections" && item.method === "POST");
    assert.equal(create.body.provider_code, "CUSTOM");
    assert.equal(create.body.credential_requirement, "none");
    assert.equal(Object.hasOwn(create.body, "credential"), false);
    assert.deepEqual(create.body.allowed_model_ids, []);
    assert.equal(controlFor(view.container, "모델 ID 직접 입력").value, "local-model");
    assert.equal(buttonByText(view.container, "모델 저장").disabled, false);
    await click(view.act, buttonByText(view.container, "모델 저장"));
    const update = fixture.requests.find((item) => item.method === "PUT" && item.path === `/bff/api/admin/provider-connections/${encodeURIComponent(create.body.connection_id)}`);
    assert.deepEqual(update.body.allowed_model_ids, ["local-model"]);
    assert.equal(Object.hasOwn(update.body, "skip_verification"), false);
    assert.equal(buttonByText(view.container, "모델 조회").disabled, false);
  } finally { await view.cleanup(); }
});

test('QA native ASR registration fixes endpoint model and keyless contract without chat probe',async()=>{
  const fixture=adminFixture(),view=await mountAdminFixture(fixture,'qa-native-asr');
  try{
    const mode=controlFor(view.container,'호환 방식');
    assert.ok(findElements(mode,node=>node.tagName==='OPTION'&&node.value==='asr_base_native').length);
    await fill(view.act,mode,'asr_base_native');
    assert.equal(controlFor(view.container,'Endpoint').value,'http://asr-base:8080');
    assert.equal(reactProps(controlFor(view.container,'Endpoint')).readOnly,true);
    assert.equal(controlFor(view.container,'인증 유형').value,'Key 불필요');
    assert.equal(findElements(view.container,node=>node.tagName==='INPUT'&&node.getAttribute?.('type')==='password').length,0);
    assert.equal(findElements(view.container,node=>node.tagName==='TEXTAREA').length,0);
    await click(view.act,buttonByText(view.container,'ASR 준비 확인 및 저장'));
    const saved=fixture.requests.find(item=>item.path==='/bff/api/admin/provider-connections'&&item.method==='POST');
    assert.ok(saved);assert.equal(saved.body.adapter_type,'asr_base_native');
    assert.equal(saved.body.base_url,'http://asr-base:8080');assert.equal(saved.body.credential_requirement,'none');
    assert.equal(saved.body.access_mode,'public');assert.equal(saved.body.auto_model_id,null);
    assert.deepEqual(saved.body.allowed_model_ids,['faster-whisper-base']);assert.deepEqual(saved.body.logical_model_ids,[]);
    assert.equal(Object.hasOwn(saved.body,'credential'),false);
    assert.equal(fixture.requests.some(item=>item.path.endsWith('/model-preview')),false);
    assert.match(view.container.textContent,/ready\/metadata/u);
    const asr=controlFor(view.container,'QA 음성 인식 기본 모델');
    await fill(view.act,asr,JSON.stringify([saved.body.connection_id,'faster-whisper-base']));
    await click(view.act,buttonByText(view.container,'QA ASR 역할 저장'));
    const role=fixture.requests.find(item=>item.path.endsWith('/model-defaults')&&item.method==='PATCH');
    assert.ok(role);assert.equal(role.body.capability,'speech_to_text');assert.equal(role.body.model_id,'faster-whisper-base');
    assert.equal(role.body.connection_id,saved.body.connection_id);
  }finally{await view.cleanup();}
});

test("custom router Auto is offered only after an admin enables it and saves its real ID", async () => {
  const fixture = adminFixture();
  const view = await mountAdminFixture(fixture, "custom-router-auto");
  try {
    assert.equal(findElements(view.container, (node) => node.tagName === "LABEL" && node.textContent.startsWith("Auto 모델 ID")).length, 0);
    const routerToggle = findElements(view.container, (node) => node.tagName === "INPUT" && node.parentNode?.textContent.includes("라우터 Auto 사용"))[0];
    assert.ok(routerToggle);
    await setChecked(view.act, routerToggle, true);
    assert.equal(controlFor(view.container, "Auto 모델 ID").value, "auto");
    assert.match(view.container.textContent, /Auto · auto/u);
    await fill(view.act, controlFor(view.container, "Provider 표시 이름"), "Media Bridge Server");
    await fill(view.act, controlFor(view.container, "연결 이름"), "Media Bridge Server");
    await fill(view.act, controlFor(view.container, "두 글자 약어"), "MS");
    await fill(view.act, controlFor(view.container, "Endpoint"), "https://media-bridge-gateway.sinsan.kr/v1");
    await fill(view.act, controlFor(view.container, "인증 유형"), "none");
    const autoCheckbox = findElements(view.container, (node) => node.tagName === "INPUT" && node.parentNode?.textContent.includes("Auto · auto"))[0];
    await setChecked(view.act, autoCheckbox, true);
    await click(view.act, buttonByText(view.container, "저장"));
    const create = fixture.requests.find((item) => item.path === "/bff/api/admin/provider-connections" && item.method === "POST");
    assert.equal(create.body.auto_model_id, null);
    assert.deepEqual(create.body.allowed_model_ids, []);
    await click(view.act, buttonByText(view.container, "모델 저장"));
    const update = fixture.requests.find((item) => item.method === "PUT");
    assert.equal(update.body.auto_model_id, "auto");
    assert.deepEqual(update.body.allowed_model_ids, ["auto"]);
  } finally { await view.cleanup(); }
});

test("regular Anthropic-compatible provider has no router Auto setting", async () => {
  const view = await mountAdminFixture(adminFixture(), "regular-no-auto");
  try {
    await fill(view.act, controlFor(view.container, "호환 방식"), "anthropic_compatible");
    assert.equal(findElements(view.container, (node) => node.tagName === "INPUT" && node.parentNode?.textContent.includes("라우터 Auto 사용")).length, 0);
    assert.equal(findElements(view.container, (node) => node.tagName === "LABEL" && node.textContent.startsWith("Auto 모델 ID")).length, 0);
  } finally { await view.cleanup(); }
});

test("system admin can save a compatible connection without a second password", async () => {
  const fixture = adminFixture();
  const view = await mountAdminFixture(fixture, "admin-session-save");
  try {
    assert.equal(findElements(view.container, (node) => node.tagName === "LABEL" && node.textContent.startsWith("관리자 재인증 비밀번호")).length, 0);
    await fill(view.act, controlFor(view.container, "Provider 표시 이름"), "Compatible Gateway");
    await fill(view.act, controlFor(view.container, "연결 이름"), "공용 Gateway");
    await fill(view.act, controlFor(view.container, "두 글자 약어"), "OO");
    await fill(view.act, controlFor(view.container, "Endpoint"), "https://gateway.example/v1");
    await fill(view.act, controlFor(view.container, "인증 유형"), "none");
    await fill(view.act, controlFor(view.container, "모델 ID 직접 입력"), "model-a");
    assert.equal(buttonByText(view.container, "저장").disabled, false);
    await click(view.act, buttonByText(view.container, "저장"));
    assert.equal(fixture.requests.filter((item) => item.path === "/bff/api/session/step-up").length, 0);
    const created = fixture.requests.find((item) => item.path === "/bff/api/admin/provider-connections" && item.method === "POST");
    assert.ok(created);
    assert.equal(Object.hasOwn(created.body, "step_up_authorization_id"), false);
  } finally { await view.cleanup(); }
});

test("provider settings helper uses only the approved same-origin admin routes", async () => {
  const originalFetch = globalThis.fetch;
  const requests = [];
  globalThis.fetch = async (url, options = {}) => {
    requests.push({ url: String(url), options });
    if (String(url) === "/bff/api/admin/provider-connections" && options.method === "GET") {
      return Response.json({ data: [], meta: { trace_id: "trace-list" } }, { headers: { etag: '"connections:1"' } });
    }
    if (options.method === "DELETE") return new Response(null, { status: 204, headers: { etag: '"connection:3"' } });
    return Response.json({ data: { connection_id: "ollama-lan", version: 2, catalog_version: 3 }, meta: { trace_id: "trace-mutation" } });
  };
  try {
    await providerSettingsApi.listConnections();
    await providerSettingsApi.previewModels({ connection_id: "custom-1", provider_code: "CUSTOM", adapter_type: "openai_compatible", base_url: "https://models.example/v1", credential: "fixture-preview-key" });
    await providerSettingsApi.getModelDefaults("workspace-001");
    await providerSettingsApi.createConnection({ connection_id: "ollama-lan" }, "create-0001");
    await providerSettingsApi.updateConnection("ollama-lan", { expected_version: 1 }, "update-0001");
    await providerSettingsApi.replaceCredential("ollama-lan", { credential: "replacement", expected_version: 2 }, "credential-0001");
    await providerSettingsApi.deleteCredential("ollama-lan", { expected_version: 2 }, "delete-0001");
    await providerSettingsApi.deleteConnection("ollama-lan", { expected_version: 3 }, "connection-delete-0001");
    await providerSettingsApi.refreshCatalog("ollama-lan", { expected_version: 2 }, "refresh-0001");
    await providerSettingsApi.correctCapabilities("ollama-lan", "qwen3", { effective_capabilities: ["text_generation"], expected_version: 3 }, "capability-0001");
    await providerSettingsApi.saveModelDefault("workspace-001", { capability: "text_generation", connection_id: "ollama-lan", model_id: "qwen3", expected_version: 0 }, '"defaults-v0"', "default-0001");
  } finally {
    globalThis.fetch = originalFetch;
  }

  assert.deepEqual(requests.map(({ url, options }) => [options.method ?? "GET", url]), [
    ["GET", "/bff/api/admin/provider-connections"],
    ["POST", "/bff/api/admin/provider-connections/model-preview"],
    ["GET", "/bff/api/workspaces/workspace-001/model-defaults"],
    ["POST", "/bff/api/admin/provider-connections"],
    ["PUT", "/bff/api/admin/provider-connections/ollama-lan"],
    ["POST", "/bff/api/admin/provider-connections/ollama-lan/credential"],
    ["DELETE", "/bff/api/admin/provider-connections/ollama-lan/credential"],
    ["DELETE", "/bff/api/admin/provider-connections/ollama-lan"],
    ["POST", "/bff/api/admin/provider-catalog/ollama-lan/refresh"],
    ["PATCH", "/bff/api/admin/provider-models/ollama-lan/qwen3/capabilities"],
    ["PATCH", "/bff/api/workspaces/workspace-001/model-defaults"],
  ]);
  assert.equal(requests.at(-1).options.headers["If-Match"], '"defaults-v0"');
  assert.deepEqual(JSON.parse(requests[1].options.body), {
    connection_id: "custom-1", provider_code: "CUSTOM", adapter_type: "openai_compatible",
    base_url: "https://models.example/v1", credential: "fixture-preview-key",
  });
  for (const request of requests) assert.equal(request.options.credentials, "same-origin");
  const source = await read("packages/ui/src/provider-settings-api.js");
  assert.doesNotMatch(source, /["'`]\/api\/v1\//u);
  assert.doesNotMatch(source, /https?:\/\/|localhost|127\.0\.0\.1|NEXT_PUBLIC_API_BASE_URL/iu);
});

test("new OpenAI-compatible public connection keeps generated ID after preview failure and clears Key only after save", async () => {
  const fixture = adminFixture({ previewFails: true, saveFailures: 1 });
  const view = await mountAdminFixture(fixture, "custom-openai");
  const { container, act } = view;
  try {
    assert.equal(findElements(container, (node) => node.tagName === "LABEL" && node.textContent.startsWith("Connection ID")).length, 0);
    assert.equal(buttonByText(container, "저장")?.disabled, true);
    assert.equal(buttonByText(container, "연결 시험"), undefined);  // 저장 전에는 연결 시험이 없다
    await fill(act, controlFor(container, "호환 방식"), "openai_compatible");
    assert.equal(controlFor(container, "API 유형").value, "Chat Completions");
    assert.doesNotMatch(container.textContent, /Responses API|임베딩 API/u);
    await fill(act, controlFor(container, "Provider 표시 이름"), "자유 Provider");
    await fill(act, controlFor(container, "연결 이름"), "자유 연결");
    await fill(act, controlFor(container, "두 글자 약어"), "CU");
    await fill(act, controlFor(container, "Endpoint"), "https://models.example/v1");
    await fill(act, controlFor(container, "API Key 또는 Client Key"), "fixture-key");
    assert.equal(buttonByText(container, "모델 목록 조회")?.disabled, false);
    await click(act, buttonByText(container, "모델 목록 조회"));
    assert.match(container.textContent, /모델 ID를 직접 입력/u);
    assert.equal(controlFor(container, "API Key 또는 Client Key").value, "fixture-key");
    const generatedId = fixture.requests.find((item) => item.path.endsWith("/model-preview"))?.body.connection_id;
    assert.match(generatedId, /^provider-[A-Za-z0-9._:-]+$/u);
    assert.equal(fixture.requests.some((item) => item.path === "/bff/api/session/step-up"), false);
    assert.deepEqual(fixture.requests.find((item) => item.path.endsWith("/model-preview"))?.body, {
      connection_id: generatedId, provider_code: "CUSTOM", adapter_type: "openai_compatible",
      base_url: "https://models.example/v1", credential: "fixture-key",
    });

    await fill(act, controlFor(container, "모델 ID 직접 입력"), "manual-a");
    assert.match(container.textContent, /시험 없이 사용 대기/u);
    assert.equal(buttonByText(container, "저장")?.disabled, false);
    await click(act, buttonByText(container, "저장"));
    assert.match(container.textContent, /저장하지 못했습니다/u);
    assert.equal(controlFor(container, "API Key 또는 Client Key").value, "fixture-key");
    await click(act, buttonByText(container, "저장"));
    const creates = fixture.requests.filter((item) => item.path === "/bff/api/admin/provider-connections" && item.method === "POST");
    assert.equal(creates.length, 2);
    assert.equal(creates[0].body.connection_id, generatedId);
    assert.equal(creates[1].body.connection_id, generatedId);
    assert.equal(creates[1].body.provider_code, "CUSTOM");
    assert.equal(creates[1].body.adapter_type, "openai_compatible");
    assert.equal(creates[1].body.provider_name, "자유 Provider");
    assert.deepEqual(creates[1].body.allowed_model_ids, []);
    assert.equal(creates[1].body.credential, "fixture-key");
    assert.equal(creates[1].body.test_credential, undefined);
    assert.equal(controlFor(container, "API Key 또는 Client Key").value, "");  // 공용 Key는 저장되었다
    assert.match(container.textContent, /Provider를 저장했습니다\(사용 대기\)/u);
    await fill(act, controlFor(container, "모델 ID 직접 입력"), "m1\nm2\nm3\nm4\nm5");
    assert.equal(buttonByText(container, "모델 저장")?.disabled, false);  // 허용 모델 개수 제한 없음(5개도 저장 가능)
    await fill(act, controlFor(container, "모델 ID 직접 입력"), "manual-a");
    await click(act, buttonByText(container, "모델 저장"));
    const update = fixture.requests.find((item) => item.method === "PUT");
    assert.deepEqual(update.body.allowed_model_ids, ["manual-a"]);
    assert.equal(Object.hasOwn(update.body, "credential"), false);
    await click(act, buttonByText(container, "새로고침"));
    assert.equal(findElements(container, (node) => node.tagName === "LABEL" && node.textContent.startsWith("Connection ID")).length, 0);
    assert.equal(controlFor(container, "호환 방식").value, "OpenAI 호환");
    assert.equal(reactProps(controlFor(container, "호환 방식")).readOnly, true);
    assert.equal(controlFor(container, "모델 ID 직접 입력").value, "manual-a");
  } finally { await view.cleanup(); }
});

test("new Anthropic-compatible personal connection selects previewed model and sends ephemeral test Key", async () => {
  const fixture = adminFixture({ previewModels: ["anthropic-a", "anthropic-b"], acceptNewOwnKey: true });
  const view = await mountAdminFixture(fixture, "custom-anthropic");
  const { container, act } = view;
  try {
    await fill(act, controlFor(container, "호환 방식"), "anthropic_compatible");
    assert.equal(controlFor(container, "API 유형").value, "Messages");
    assert.match(container.textContent, /첫 페이지만 표시될 수 있습니다/u);
    await fill(act, controlFor(container, "Provider 표시 이름"), "별도 Provider");
    await fill(act, controlFor(container, "연결 이름"), "별도 연결");
    await fill(act, controlFor(container, "두 글자 약어"), "AT");
    await fill(act, controlFor(container, "Endpoint"), "https://anthropic.example/v1");
    await fill(act, controlFor(container, "API Key 또는 Client Key"), "fixture-once-key");
    const publicCheckbox = findElements(container, (node) => node.tagName === "INPUT" && (node.type === "checkbox" || node.getAttribute("type") === "checkbox") && node.parentNode?.textContent.includes("공용 사용"))[0];
    assert.ok(publicCheckbox);
    await setChecked(act, publicCheckbox, false);
    assert.equal(buttonByText(container, "모델 목록 조회")?.disabled, false);
    await click(act, buttonByText(container, "모델 목록 조회"));
    assert.match(container.textContent, /anthropic-a/u);
    const modelCheckbox = findElements(container, (node) => node.tagName === "INPUT" && (node.type === "checkbox" || node.getAttribute("type") === "checkbox") && node.parentNode?.textContent.includes("anthropic-a"))[0];
    assert.ok(modelCheckbox);
    await setChecked(act, modelCheckbox, true);
    await click(act, buttonByText(container, "저장"));
    const create = fixture.requests.find((item) => item.path === "/bff/api/admin/provider-connections" && item.method === "POST");
    assert.match(create.body.connection_id, /^provider-[A-Za-z0-9._:-]+$/u);
    assert.equal(create.body.adapter_type, "anthropic_compatible");
    assert.equal(create.body.access_mode, "personal");
    assert.deepEqual(create.body.allowed_model_ids, []);
    assert.equal(create.body.test_credential, undefined);
    assert.equal(create.body.credential, undefined);
    assert.equal(controlFor(container, "API Key 또는 Client Key").value, "fixture-once-key");
    // 연결 시험: 골라 둔(아직 저장 전) 모델을 입력한 Key로 시험한다. 서버가 결과를 기억해 '모델 저장'에서 다시 시험하지 않는다.
    await click(act, buttonByText(container, "연결 시험"));
    const tested = fixture.requests.find((item) => item.path === "/bff/api/admin/provider-connections/test");
    assert.equal(tested.body.persist, false);
    assert.deepEqual(tested.body.model_ids, ["anthropic-a"]);
    assert.equal(tested.body.credential, "fixture-once-key");
    // 모델 저장: 추가한 모델만 시험 Key로 확인한다.
    assert.match(container.textContent, /확인할 모델 1개/u);
    await click(act, buttonByText(container, "모델 저장"));
    const update = fixture.requests.find((item) => item.method === "PUT" && item.path.startsWith("/bff/api/admin/provider-connections/"));
    assert.deepEqual(update.body.allowed_model_ids, ["anthropic-a"]);
    assert.equal(update.body.test_credential, "fixture-once-key");
    // 시험을 통과한 Key는 칸에 남겨 두고, '내 계정 키 저장'을 눌렀을 때만 내 계정에 저장한다(다시 입력하지 않게).
    assert.equal(controlFor(container, "API Key 또는 Client Key").value, "fixture-once-key");
    assert.doesNotMatch(container.textContent, /fixture-once-key/u);
    const ownPath = `/bff/api/provider-credentials/${encodeURIComponent(create.body.connection_id)}`;
    assert.equal(fixture.requests.some((item) => item.method === "PUT" && item.path === ownPath), false);
    assert.match(container.textContent, /내 계정 키 저장/u);
    assert.equal(buttonByText(container, "내 계정 키 저장")?.disabled, false);
    await click(act, buttonByText(container, "내 계정 키 저장"));
    const own = fixture.requests.find((item) => item.method === "PUT" && item.path === ownPath);
    assert.ok(own, "personal Key was not saved to the admin account");
    assert.equal(own.body.credential, "fixture-once-key");
    assert.equal(controlFor(container, "API Key 또는 Client Key").value, "");
  } finally { await view.cleanup(); }
});

test("new personal compatible connection registers pending without models, Key, preview or provider test", async () => {
  const fixture = adminFixture();
  const view = await mountAdminFixture(fixture, "custom-pending");
  const { container, act } = view;
  try {
    await fill(act, controlFor(container, "호환 방식"), "openai_compatible");
    await fill(act, controlFor(container, "Provider 표시 이름"), "대기 Provider");
    await fill(act, controlFor(container, "연결 이름"), "대기 연결");
    await fill(act, controlFor(container, "두 글자 약어"), "PD");
    await fill(act, controlFor(container, "Endpoint"), "https://pending.example/v1");
    const publicCheckbox = findElements(container, (node) => node.tagName === "INPUT" && (node.type === "checkbox" || node.getAttribute("type") === "checkbox") && node.parentNode?.textContent.includes("공용 사용"))[0];
    await setChecked(act, publicCheckbox, false);

    assert.equal(buttonByText(container, "연결 시험 및 저장"), undefined);
    assert.equal(buttonByText(container, "저장")?.disabled, false);
    assert.match(container.textContent, /시험 없이 사용 대기/u);
    await click(act, buttonByText(container, "저장"));

    const create = fixture.requests.find((item) => item.path === "/bff/api/admin/provider-connections" && item.method === "POST");
    assert.ok(create);
    assert.equal(create.body.provider_code, "CUSTOM");
    assert.equal(create.body.access_mode, "personal");
    assert.deepEqual(create.body.allowed_model_ids, []);
    assert.deepEqual(create.body.logical_model_ids, []);
    assert.equal(Object.hasOwn(create.body, "credential"), false);
    assert.equal(Object.hasOwn(create.body, "test_credential"), false);
    assert.equal(fixture.requests.some((item) => item.path.endsWith("/model-preview")), false);
    assert.match(container.textContent, /Provider를 저장했습니다\(사용 대기\)/u);
  } finally { await view.cleanup(); }
});

test("saved personal CUSTOM needs a one-time test Key when enabling router Auto", async () => {
  const fixture = adminFixture({ existingConnections: [{
    connection_id: "custom-pending", provider_code: "CUSTOM", adapter_type: "openai_compatible",
    provider_name: "Pending", display_name: "Pending", base_url: "https://pending.example/v1",
    short_code: "PD", access_mode: "personal", credential_requirement: "required",
    allowed_model_ids: [], enabled: true, configured: false, verification_status: "unverified", version: 1,
    models: [],
  }] });
  const view = await mountAdminFixture(fixture, "custom-pending-auto-key");
  try {
    const routerToggle = findElements(view.container, (node) => node.tagName === "INPUT" && node.parentNode?.textContent.includes("라우터 Auto 사용"))[0];
    await setChecked(view.act, routerToggle, true);
    assert.equal(buttonByText(view.container, "모델 저장").disabled, true);
    await fill(view.act, controlFor(view.container, "API Key 또는 Client Key"), "fixture-one-time-key");
    assert.equal(buttonByText(view.container, "모델 저장").disabled, false);
  } finally { await view.cleanup(); }
});

test("saved legacy CUSTOM connection retains its old catalog and credential actions", async () => {
  const fixture = adminFixture({ existingConnections: [{
    connection_id: "legacy-custom", provider_code: "CUSTOM", adapter_type: "CUSTOM", provider_name: "기존 공급자", display_name: "기존 연결",
    base_url: "https://legacy.example/v1", short_code: "LC", access_mode: "public", credential_requirement: "required",
    allowed_model_ids: ["legacy-a"], enabled: true, configured: true, verification_status: "verified", version: 2,
    catalog_status: "ready", models: [{ model_id: "legacy-a", catalog_status: "ready", effective_capabilities: ["text_generation"] }],
  }] });
  const view = await mountAdminFixture(fixture, "legacy-custom");
  try {
    assert.equal(controlFor(view.container, "호환 방식").value, "기존 CUSTOM (OpenAI 호환)");
    assert.equal(reactProps(controlFor(view.container, "호환 방식")).readOnly, true);
    assert.equal(buttonByText(view.container, "모델 목록 조회"), undefined);
    assert.ok(buttonByText(view.container, "모델 조회"));
    assert.ok(buttonByText(view.container, "시스템 키 시험 및 저장"));
    assert.doesNotMatch(view.container.textContent, /시험 대상 .*사용료|모델 ID 직접 입력/u);
  } finally { await view.cleanup(); }
});

test("saved public compatible CUSTOM refreshes with stored Key without replacing its manual allowlist", async () => {
  const connection = {
    connection_id: "custom-public", provider_code: "CUSTOM", adapter_type: "openai_compatible", provider_name: "공용 공급자", display_name: "공용 연결",
    base_url: "https://models.example/v1", short_code: "CP", access_mode: "public", credential_requirement: "required",
    allowed_model_ids: ["manual-a"], enabled: true, configured: true, verification_status: "verified", version: 2,
    catalog_status: "ready", catalog_version: 2,
    models: [{ model_id: "manual-a", catalog_status: "ready", catalog_version: 2, effective_capabilities: ["text_generation"] }],
  };
  const fixture = adminFixture({ existingConnections: [connection], refreshResult: {
    ...connection, version: 3, catalog_version: 3,
    models: [...connection.models, { model_id: "listed-only", catalog_status: "ready", catalog_version: 3, effective_capabilities: ["text_generation"] }],
  } });
  const view = await mountAdminFixture(fixture, "stored-custom-refresh");
  try {
    assert.ok(buttonByText(view.container, "모델 조회"), "stored-Key catalog refresh action is missing");
    assert.ok(buttonByText(view.container, "모델 목록 조회"), "input-Key preview remains separate");
    assert.equal(buttonByText(view.container, "모델 목록 조회").disabled, false);  // 저장된 Key로 조회한다
    await click(view.act, buttonByText(view.container, "모델 조회"));
    const refresh = fixture.requests.find((item) => item.path === "/bff/api/admin/provider-catalog/custom-public/refresh");
    assert.deepEqual(refresh?.body, { expected_version: 2 });
    assert.equal(fixture.requests.some((item) => item.path.endsWith("/model-preview")), false);
    assert.equal(controlFor(view.container, "모델 ID 직접 입력").value, "manual-a");
    assert.match(view.container.textContent, /listed-only/u);
    assert.match(view.container.textContent, /모델 카탈로그를 새로고침했습니다/u);
  } finally { await view.cleanup(); }
});

test("saved keyless Media Bridge shows model lookup and displays its catalog", async () => {
  const connection = {
    connection_id: "media-bridge", provider_code: "MEDIA_BRIDGE", adapter_type: "MEDIA_BRIDGE",
    provider_name: "Media Bridge", display_name: "Media Bridge", base_url: "http://127.0.0.1:8642/v1",
    short_code: "MB", access_mode: "public", credential_requirement: "none",
    allowed_model_ids: [], enabled: true, configured: false, verification_status: "verified",
    version: 2, catalog_status: "ready", catalog_version: 2, models: [],
  };
  const fixture = adminFixture({ existingConnections: [connection], refreshResult: {
    ...connection, version: 3, catalog_version: 3,
    models: [{ model_id: "solar-pro4", catalog_status: "ready", catalog_version: 3, effective_capabilities: ["text_generation"] }],
  } });
  const view = await mountAdminFixture(fixture, "media-bridge-catalog");
  try {
    const lookup = buttonByText(view.container, "모델 조회");
    assert.ok(lookup, "Media Bridge model lookup is hidden");
    assert.equal(lookup.disabled, false);
    await click(view.act, lookup);
    assert.deepEqual(fixture.requests.find((item) => item.path === "/bff/api/admin/provider-catalog/media-bridge/refresh")?.body, { expected_version: 2 });
    assert.match(view.container.textContent, /solar-pro4/u);
  } finally { await view.cleanup(); }
});

test("saved legacy OmniRoute with five allowed models can replace its Key without changing allowlist", async () => {
  const existing = {
    connection_id: "route-legacy", provider_code: "OMNIROUTE", adapter_type: "OMNIROUTE", provider_name: "OmniRoute", display_name: "Legacy Route",
    base_url: "https://omniroute.example/v1", short_code: "LR", access_mode: "public", credential_requirement: "required",
    allowed_model_ids: ["auto", "m1", "m2", "m3", "m4"], enabled: true, configured: true, verification_status: "verified", version: 1,
    models: ["auto", "m1", "m2", "m3", "m4"].map((model_id) => ({ model_id, catalog_status: "ready", effective_capabilities: ["text_generation"] })),
  };
  const fixture = adminFixture({ existingConnections: [existing] });
  const originalFetch = fixture.fetch;
  fixture.fetch = async (url, options = {}) => {
    if (String(url) === "/bff/api/admin/provider-connections/route-legacy/credential" && options.method === "POST") {
      fixture.requests.push({ path: String(url), method: options.method, body: JSON.parse(options.body) });
      return Response.json({ data: { ...existing, version: 2 } });
    }
    return originalFetch(url, options);
  };
  const view = await mountAdminFixture(fixture, "route-legacy-key");
  try {
    assert.match(view.container.textContent, /시험 대상 5개 모델.*정기 점검/u);
    await fill(view.act, controlFor(view.container, "API Key 또는 Client Key"), "fixture-replacement-key");
    assert.equal(buttonByText(view.container, "시스템 키 시험 및 저장").disabled, false);
    await click(view.act, buttonByText(view.container, "시스템 키 시험 및 저장"));
    const replaced = fixture.requests.find((item) => item.path === "/bff/api/admin/provider-connections/route-legacy/credential");
    assert.ok(replaced);
    assert.equal(replaced.body.expected_version, 1);
    assert.equal(replaced.body.credential, "fixture-replacement-key");
    assert.deepEqual(existing.allowed_model_ids, ["auto", "m1", "m2", "m3", "m4"]);
  } finally { await view.cleanup(); }
});

for (const [caseName, legacyAllowed] of [
  ["five explicit", ["m1", "m2", "m3", "m4", "m5"]],
  ["auto plus four explicit", ["auto", "m1", "m2", "m3", "m4"]],
]) {
  test(`saved legacy OmniRoute ${caseName} allows unrelated admin save without changing models`, async () => {
    const existing = {
      connection_id: "route-legacy-save", provider_code: "OMNIROUTE", adapter_type: "OMNIROUTE", provider_name: "OmniRoute", display_name: "Legacy Route",
      base_url: "https://omniroute.example/v1", short_code: "LR", access_mode: "public", credential_requirement: "required",
      allowed_model_ids: legacyAllowed, enabled: true, configured: true, verification_status: "verified", version: 1,
      models: legacyAllowed.map((model_id) => ({ model_id, catalog_status: "ready", effective_capabilities: ["text_generation"] })),
    };
    const fixture = adminFixture({ existingConnections: [existing] });
    const originalFetch = fixture.fetch;
    fixture.fetch = async (url, options = {}) => {
      if (String(url) === "/bff/api/admin/provider-connections/route-legacy-save" && options.method === "PUT") {
        const body = JSON.parse(options.body);
        fixture.requests.push({ path: String(url), method: options.method, body });
        return Response.json({ data: { ...existing, ...body, models: existing.models, version: 2 } });
      }
      return originalFetch(url, options);
    };
    const view = await mountAdminFixture(fixture, `route-legacy-${caseName.replaceAll(" ", "-")}`);
    try {
      // 허용 모델 개수 제한은 없다(5개 이상도 저장 가능).
      await fill(view.act, controlFor(view.container, "모델 ID 직접 입력"), legacyAllowed.join("\n"));
      await fill(view.act, controlFor(view.container, "연결 이름"), "Renamed Route");
      const enabledCheckbox = findElements(view.container, (node) => node.tagName === "INPUT" && node.type === "checkbox" && node.parentNode?.textContent.includes("사용 후보에 포함"))[0];
      await setChecked(view.act, enabledCheckbox, false);
      assert.equal(buttonByText(view.container, "연결 시험 및 저장").disabled, false);
      await click(view.act, buttonByText(view.container, "연결 시험 및 저장"));
      const update = fixture.requests.find((item) => item.path === "/bff/api/admin/provider-connections/route-legacy-save" && item.method === "PUT");
      assert.ok(update);
      assert.equal(update.body.display_name, "Renamed Route");
      assert.equal(update.body.enabled, false);
      assert.deepEqual(update.body.allowed_model_ids, legacyAllowed);
      assert.deepEqual(update.body.logical_model_ids, legacyAllowed);
    } finally { await view.cleanup(); }
  });
}

test("saved legacy OpenRouter with five allowed models permits an unrelated admin save", async () => {
  const legacyAllowed = ["openrouter/auto", "m1", "m2", "m3", "m4"];
  const existing = {
    connection_id: "openrouter-legacy-save", provider_code: "OPENROUTER", adapter_type: "OPENROUTER",
    provider_name: "OpenRouter", display_name: "Legacy OpenRouter", base_url: "https://openrouter.ai/api/v1",
    short_code: "OR", access_mode: "public", credential_requirement: "required", auto_model_id: "openrouter/auto",
    allowed_model_ids: legacyAllowed, enabled: true, configured: true, verification_status: "verified", version: 1,
    models: legacyAllowed.map((model_id) => ({ model_id, catalog_status: "ready", effective_capabilities: ["text_generation"] })),
  };
  const fixture = adminFixture({ existingConnections: [existing] });
  const originalFetch = fixture.fetch;
  fixture.fetch = async (url, options = {}) => {
    if (String(url) === "/bff/api/admin/provider-connections/openrouter-legacy-save" && options.method === "PUT") {
      const body = JSON.parse(options.body);
      fixture.requests.push({ path: String(url), method: options.method, body });
      return Response.json({ data: { ...existing, ...body, models: existing.models, version: 2 } });
    }
    return originalFetch(url, options);
  };
  const view = await mountAdminFixture(fixture, "openrouter-legacy-save");
  try {
    await fill(view.act, controlFor(view.container, "연결 이름"), "Renamed OpenRouter");
    const enabledCheckbox = findElements(view.container, (node) => node.tagName === "INPUT" && node.type === "checkbox" && node.parentNode?.textContent.includes("사용 후보에 포함"))[0];
    await setChecked(view.act, enabledCheckbox, false);
    assert.equal(buttonByText(view.container, "연결 시험 및 저장").disabled, false);
    await click(view.act, buttonByText(view.container, "연결 시험 및 저장"));
    const update = fixture.requests.find((item) => item.path === "/bff/api/admin/provider-connections/openrouter-legacy-save" && item.method === "PUT");
    assert.ok(update);
    assert.equal(update.body.enabled, false);
    assert.deepEqual(update.body.allowed_model_ids, legacyAllowed);
  } finally { await view.cleanup(); }
});

test("saved OmniRoute reads catalog through existing same-origin refresh without allowing listed models", async () => {
  const connection = {
    connection_id: "route-1", provider_code: "OMNIROUTE", adapter_type: "OMNIROUTE", provider_name: "OmniRoute", display_name: "Route 연결",
    base_url: "https://omniroute.example/v1", short_code: "RM", access_mode: "public", credential_requirement: "required",
    allowed_model_ids: ["auto"], enabled: true, configured: true, verification_status: "verified", version: 2,
    catalog_status: "ready", catalog_version: 2,
    models: [{ model_id: "auto", catalog_status: "ready", catalog_version: 2, effective_capabilities: ["text_generation"] }],
  };
  const fixture = adminFixture({ existingConnections: [connection], refreshResult: {
    ...connection, version: 3, catalog_version: 3,
    models: [...connection.models, ...["cc/claude-sonnet", "combo-writing"].map((model_id) => ({ model_id, catalog_status: "ready", catalog_version: 3, effective_capabilities: ["text_generation"] }))],
  } });
  const view = await mountAdminFixture(fixture, "route-catalog-refresh");
  try {
    assert.equal(buttonByText(view.container, "모델 조회")?.disabled, false);
    await click(view.act, buttonByText(view.container, "모델 조회"));
    assert.deepEqual(fixture.requests.find((item) => item.path === "/bff/api/admin/provider-catalog/route-1/refresh")?.body, { expected_version: 2 });
    assert.match(view.container.textContent, /cc\/claude-sonnet|combo-writing/u);
    assert.equal(controlFor(view.container, "모델 ID 직접 입력").value, "auto");
    const option = findElements(view.container, (node) => node.tagName === "INPUT" && node.type === "checkbox" && node.parentNode?.textContent.includes("cc/claude-sonnet"))[0];
    assert.ok(option);
    await setChecked(view.act, option, true);
    assert.equal(controlFor(view.container, "모델 ID 직접 입력").value, "auto\ncc/claude-sonnet");
    assert.equal(fixture.requests.filter((item) => item.path === "/bff/api/admin/provider-connections/route-1" && item.method === "PUT").length, 0);
  } finally { await view.cleanup(); }
});

test("OpenRouter Auto uses the actual openrouter/auto ID in the admin save", async () => {
  const connection = {
    connection_id: "openrouter-1", provider_code: "OPENROUTER", adapter_type: "OPENROUTER",
    provider_name: "OpenRouter", display_name: "OpenRouter", base_url: "https://openrouter.ai/api/v1",
    short_code: "OR", access_mode: "public", credential_requirement: "required", auto_model_id: "openrouter/auto",
    allowed_model_ids: [], enabled: true, configured: true, verification_status: "verified", version: 1,
    models: [{ model_id: "openrouter/auto", catalog_origin: "upstream", catalog_status: "ready", effective_capabilities: ["text_generation"] }],
  };
  const fixture = adminFixture({ existingConnections: [connection] });
  const originalFetch = fixture.fetch;
  fixture.fetch = async (url, options = {}) => {
    if (String(url) === "/bff/api/admin/provider-connections/openrouter-1" && options.method === "PUT") {
      const body = JSON.parse(options.body); fixture.requests.push({ path: String(url), method: "PUT", body });
      return Response.json({ data: { ...connection, ...body, version: 2 } });
    }
    return originalFetch(url, options);
  };
  const view = await mountAdminFixture(fixture, "openrouter-auto-real-id");
  try {
    assert.equal(controlFor(view.container, "Auto 모델 ID").value, "openrouter/auto");
    assert.equal(reactProps(controlFor(view.container, "Auto 모델 ID")).readOnly, true);
    const option = findElements(view.container, (node) => node.tagName === "INPUT" && node.parentNode?.textContent.includes("Auto · openrouter/auto"))[0];
    await setChecked(view.act, option, true);
    await click(view.act, buttonByText(view.container, "연결 시험 및 저장"));
    const update = fixture.requests.find((item) => item.path === "/bff/api/admin/provider-connections/openrouter-1" && item.method === "PUT");
    assert.equal(update.body.auto_model_id, "openrouter/auto");
    assert.deepEqual(update.body.allowed_model_ids, ["openrouter/auto"]);
    assert.doesNotMatch(view.container.textContent, /Auto · auto(?!\w)|combo/u);
  } finally { await view.cleanup(); }
});

test("available model card labels Auto without replacing its real ID", async () => {
  const root = path.resolve(import.meta.dirname, "../..");
  const output = await mkdtemp(path.join(root, "node_modules", ".provider-model-choice-"));
  try {
    const { formatModelChoice } = await bundleProvider(root, output, "provider-model-choice");
    assert.equal(formatModelChoice(
      { display_name: "OpenRouter", auto_model_id: "openrouter/auto" },
      { model_id: "openrouter/auto" },
    ), "OpenRouter · Auto · openrouter/auto");
    assert.equal(formatModelChoice(
      { display_name: "OpenRouter", auto_model_id: "openrouter/auto" },
      { model_id: "ordinary-model" },
    ), "OpenRouter · ordinary-model");
  } finally { await rm(output, { recursive: true, force: true }); }
});

test("logical Auto is labeled separately and no Combo is invented", async () => {
  const connection = {
    connection_id: "route-auto", provider_code: "OMNIROUTE", adapter_type: "OMNIROUTE", provider_name: "OmniRoute",
    display_name: "OmniRoute", base_url: "https://omniroute.example/v1", short_code: "OM", auto_model_id: "auto",
    access_mode: "public", credential_requirement: "required", allowed_model_ids: ["auto"], enabled: true,
    configured: true, verification_status: "verified", version: 1,
    models: [{ model_id: "auto", catalog_origin: "logical", catalog_status: "ready", effective_capabilities: ["text_generation"] }],
  };
  const view = await mountAdminFixture(adminFixture({ existingConnections: [connection] }), "logical-auto-only");
  try {
    assert.match(view.container.textContent, /Auto · auto · 논리 모델/u);
    assert.doesNotMatch(view.container.textContent, /combo/u);
  } finally { await view.cleanup(); }
});

test("ordinary personal CUSTOM user sees only admin-allowed models and no admin controls", async () => {
  const root = path.resolve(import.meta.dirname, "../..");
  const output = await mkdtemp(path.join(root, "node_modules", ".provider-personal-user-"));
  const dom = installMinimalDom();
  const originalFetch = globalThis.fetch;
  globalThis.fetch = async (url) => {
    if (String(url) === "/bff/api/session") return Response.json({ data: { workspace_id: "workspace-001", is_system_admin: false } });
    if (String(url) === "/bff/api/admin/provider-connections") return Response.json({ data: [{
      connection_id: "custom-personal", provider_code: "CUSTOM", adapter_type: "anthropic_compatible", provider_name: "개인 공급자", display_name: "개인 연결",
      base_url: "https://models.example/v1", short_code: "PC", access_mode: "personal", credential_requirement: "required",
      allowed_model_ids: ["allowed-a"], enabled: true, configured: false, verification_status: "verified", catalog_status: "ready", version: 1,
      models: ["allowed-a", "catalog-only-b"].map((model_id) => ({ model_id, catalog_status: "ready", effective_capabilities: ["text_generation"] })),
    }] });
    if (String(url) === "/bff/api/provider-credentials") return Response.json({ data: { credentials: [{ connection_id: "custom-personal", credential_version: 1, verification_status: "verified" }] } });
    throw new Error(`UNEXPECTED_REQUEST: ${url}`);
  };
  let reactRoot;
  try {
    const { createElement, act } = await import("react");
    const { createRoot } = await import("react-dom/client");
    const { ProviderSettingsWorkspace } = await bundleProvider(root, output, "provider-personal-user");
    const container = dom.document.createElement("div"); dom.document.body.appendChild(container);
    reactRoot = createRoot(container);
    await act(async () => { reactRoot.render(createElement(ProviderSettingsWorkspace, { workspaceId: "workspace-001", embedded: true })); await Promise.resolve(); await Promise.resolve(); });
    assert.match(container.textContent, /allowed-a|내 계정 키 저장/u);
    assert.doesNotMatch(container.textContent, /catalog-only-b|연결 시험 및 저장|모델 목록 조회|관리자 재인증/u);
  } finally {
    if (reactRoot) await import("react").then(({ act }) => act(async () => reactRoot.unmount()));
    globalThis.fetch = originalFetch;
    dom.restore();
    await rm(output, { recursive: true, force: true });
  }
});

test("ordinary user cannot save a Key for pending personal CUSTOM without allowed models", async () => {
  const root = path.resolve(import.meta.dirname, "../..");
  const output = await mkdtemp(path.join(root, "node_modules", ".provider-pending-user-"));
  const dom = installMinimalDom();
  const originalFetch = globalThis.fetch;
  const requests = [];
  let reactRoot;
  globalThis.fetch = async (url, options = {}) => {
    requests.push({ url: String(url), method: options.method ?? "GET" });
    if (String(url) === "/bff/api/session") return Response.json({ data: { workspace_id: "workspace-001", is_system_admin: false } });
    if (String(url) === "/bff/api/admin/provider-connections") return Response.json({ data: [{
      connection_id: "custom-pending", provider_code: "CUSTOM", adapter_type: "openai_compatible", provider_name: "Pending", display_name: "Pending personal",
      base_url: "https://models.example/v1", short_code: "PC", access_mode: "personal", credential_requirement: "required",
      allowed_model_ids: [], enabled: true, configured: false, verification_status: "unverified", version: 1, models: [],
    }] });
    if (String(url) === "/bff/api/provider-credentials") return Response.json({ data: { credentials: [] } });
    if (String(url) === "/bff/api/workspaces/workspace-001/model-defaults") return Response.json({ data: { workspace_id: "workspace-001", available_models: [], defaults: [], version: 0 } }, { headers: { etag: '"defaults-v0"' } });
    throw new Error(`UNEXPECTED_REQUEST: ${String(url)}`);
  };
  try {
    const { createElement, act } = await import("react");
    const { createRoot } = await import("react-dom/client");
    const { ProviderSettingsWorkspace } = await bundleProvider(root, output, "provider-pending-user");
    const container = dom.document.createElement("div"); dom.document.body.appendChild(container);
    reactRoot = createRoot(container);
    await act(async () => { reactRoot.render(createElement(ProviderSettingsWorkspace, { workspaceId: "workspace-001", embedded: true })); await Promise.resolve(); await Promise.resolve(); });
    assert.equal(controlFor(container, "API Key 또는 Client Key").disabled, true);
    assert.equal(buttonByText(container, "내 계정 키 저장").disabled, true);
    assert.match(container.textContent, /관리자가 사용할 모델을 허용한 뒤 Key를 시험/u);
    assert.equal(buttonByText(container, "연결 시험 및 저장"), undefined);
    assert.equal(requests.some((item) => item.method === "POST"), false);
  } finally {
    if (reactRoot) await import("react").then(({ act }) => act(async () => reactRoot.unmount()));
    globalThis.fetch = originalFetch; dom.restore();
    await rm(output, { recursive: true, force: true });
  }
});

test("system admin sees named multi-connections, password-only secrets, catalogs and capability readiness", async () => {
  const root = path.resolve(import.meta.dirname, "../..");
  const output = await mkdtemp(path.join(root, "node_modules", ".provider-settings-react-"));
  const dom = installMinimalDom();
  const originalFetch = globalThis.fetch;
  let reactRoot;
  const endpoint = "http://192.0.2.44:11434";
  const rawCredential = "fixture-client-key-never-render";
  const connections = [
    {
      connection_id: "ollama-lan", provider_code: "OLLAMA", provider_name: "내부 추론 엔진", display_name: "LAN Ollama",
      base_url: endpoint,
      short_code: "OL", access_mode: "public", credential_requirement: "none", adapter_type: "OLLAMA", allowed_model_ids: ["qwen3"],
      enabled: true, configured: false, credential_version: 0, verification_status: "verified",
      verified_at: "2026-09-17T00:00:00Z", version: 2, catalog_status: "ready", catalog_version: 4,
      models: [{ connection_id: "ollama-lan", model_id: "qwen3", reported_capabilities: ["text_generation", "embedding"], effective_capabilities: ["text_generation", "embedding"], override_applied: false, catalog_status: "ready", catalog_version: 4 }],
    },
    {
      connection_id: "ollama-lab", provider_code: "OLLAMA", display_name: "Lab Ollama",
      short_code: "LA", access_mode: "public", credential_requirement: "none", adapter_type: "OLLAMA", allowed_model_ids: ["qwen3"],
      enabled: true, configured: false, credential_version: 0, verification_status: "verified",
      verified_at: "2026-09-17T00:00:00Z", version: 1, catalog_status: "ready", catalog_version: 1,
      models: [{ connection_id: "ollama-lab", model_id: "qwen3", reported_capabilities: ["text_generation"], effective_capabilities: ["text_generation"], override_applied: false, catalog_status: "ready", catalog_version: 1 }],
    },
  ];
  globalThis.fetch = async (url) => {
    if (String(url) === "/bff/api/session") return Response.json({ data: { workspace_id: "workspace-001", is_system_admin: true }, meta: { trace_id: "trace-session" } });
    if (String(url) === "/bff/api/admin/provider-connections") return Response.json({ data: connections, meta: { trace_id: "trace-list" } }, { headers: { etag: '"provider-connections:4"' } });
    if (String(url) === "/bff/api/provider-credentials") return Response.json({ data: { credentials: [] } });
    if (String(url) === "/bff/api/admin/provider-health-settings") return Response.json({ data: { interval_minutes: 60, version: 1 } });
    if (String(url) === "/bff/api/workspaces/workspace-001/model-defaults") return Response.json({ data: { workspace_id: "workspace-001", available_models: connections.flatMap((connection) => connection.models.map((model) => ({ ...model, display_name: connection.display_name, provider_code: connection.provider_code, configured: connection.configured, connection_version: connection.version }))), defaults: [], version: 0 }, meta: { trace_id: "trace-defaults" } }, { headers: { etag: '"defaults-v0"' } });
    throw new Error("UNEXPECTED_REQUEST");
  };
  try {
    const { createElement, act } = await import("react");
    const { createRoot } = await import("react-dom/client");
    const { ProviderSettingsWorkspace } = await bundleProvider(root, output, "provider-settings");
    const container = dom.document.createElement("div");
    dom.document.body.appendChild(container);
    reactRoot = createRoot(container);
    await act(async () => {
      reactRoot.render(createElement(ProviderSettingsWorkspace, { workspaceId: "workspace-001", embedded: true }));
      await Promise.resolve(); await Promise.resolve(); await Promise.resolve();
    });

    for (const label of ["Provider 표시 이름", "연결 이름", "Endpoint", "LAN Ollama · qwen3", "Lab Ollama · qwen3", "공용 사용", "연결 삭제", "모델 조회", "텍스트 생성", "임베딩"]) {
      assert.match(container.textContent, new RegExp(label, "u"));
    }
    assert.ok(findElements(container, (node) => node.tagName === "INPUT" && node.value === endpoint).length >= 1);
    assert.ok(findElements(container, (node) => node.tagName === "INPUT" && node.value === "내부 추론 엔진").length >= 1);
    const passwordInputs = findElements(container, (node) => node.tagName === "INPUT" && (node.type === "password" || node.getAttribute("type") === "password"));
    assert.equal(passwordInputs.length, 0);
    assert.doesNotMatch(container.textContent, /관리자 재인증 비밀번호/u);
    assert.doesNotMatch(container.textContent, new RegExp(`${endpoint}|${rawCredential}|역할 매핑 저장|기능별 모델 선택|모델 기능 보정`, "u"));
  } finally {
    if (reactRoot) await import("react").then(({ act }) => act(async () => reactRoot.unmount()));
    globalThis.fetch = originalFetch;
    dom.restore();
    await rm(output, { recursive: true, force: true });
  }
});

test("ordinary user sees public connection without personal key actions", async () => {
  const root = path.resolve(import.meta.dirname, "../..");
  const output = await mkdtemp(path.join(root, "node_modules", ".provider-settings-workspace-react-"));
  const dom = installMinimalDom();
  const originalFetch = globalThis.fetch;
  const requests = [];
  let reactRoot;
  globalThis.fetch = async (url) => {
    requests.push(String(url));
    if (String(url) === "/bff/api/session") return Response.json({ data: { workspace_id: "workspace-001", is_system_admin: false } });
    if (String(url) === "/bff/api/admin/provider-connections") return Response.json({ data: [{ connection_id: "ollama-lan", provider_code: "OLLAMA", display_name: "LAN Ollama", short_code: "OL", access_mode: "public", credential_requirement: "none", adapter_type: "OLLAMA", allowed_model_ids: ["qwen3"], enabled: true, configured: false, verification_status: "verified", version: 1, models: [{ model_id: "qwen3", catalog_status: "ready", effective_capabilities: ["text_generation"] }] }] });
    if (String(url) === "/bff/api/provider-credentials") return Response.json({ data: { credentials: [] } });
    if (String(url) === "/bff/api/workspaces/workspace-001/model-defaults") return Response.json({ data: { workspace_id: "workspace-001", available_models: [{ connection_id: "ollama-lan", provider_code: "OLLAMA", display_name: "LAN Ollama", model_id: "qwen3", catalog_status: "ready", effective_capabilities: ["text_generation"] }], defaults: [], version: 0 } }, { headers: { etag: '"defaults-v0"' } });
    throw new Error("UNEXPECTED_REQUEST");
  };
  try {
    const { createElement, act } = await import("react");
    const { createRoot } = await import("react-dom/client");
    const { ProviderSettingsWorkspace } = await bundleProvider(root, output, "provider-workspace");
    const container = dom.document.createElement("div"); dom.document.body.appendChild(container);
    reactRoot = createRoot(container);
    await act(async () => { reactRoot.render(createElement(ProviderSettingsWorkspace, { workspaceId: "workspace-001", embedded: true })); await Promise.resolve(); await Promise.resolve(); });
    assert.deepEqual(requests, ["/bff/api/session", "/bff/api/admin/provider-connections", "/bff/api/provider-credentials", "/bff/api/workspaces/workspace-001/model-defaults"]);
    assert.equal(findElements(container, (node) => node.tagName === "INPUT" && (node.type === "password" || node.getAttribute("type") === "password")).length, 0);
    assert.match(container.textContent, /공용|qwen3/u);
    assert.doesNotMatch(container.textContent, /내 계정 키 저장|내 계정 키 삭제|연결 저장|연결 삭제|모델 조회/u);
  } finally {
    if (reactRoot) await import("react").then(({ act }) => act(async () => reactRoot.unmount()));
    globalThis.fetch = originalFetch;
    dom.restore();
    await rm(output, { recursive: true, force: true });
  }
});

test("ordinary user saves own Workspace text_generation default with current ETag and version", async () => {
  const root = path.resolve(import.meta.dirname, "../..");
  const output = await mkdtemp(path.join(root, "node_modules", ".provider-text-default-"));
  const dom = installMinimalDom();
  const originalFetch = globalThis.fetch;
  const requests = [];
  let reactRoot;
  const model = { connection_id: "ollama-public", provider_code: "OLLAMA", display_name: "Public Ollama",
    model_id: "llama3.2:3b", effective_capabilities: ["text_generation"], catalog_status: "ready", catalog_version: 1 };
  globalThis.fetch = async (url, options = {}) => {
    const path = String(url);
    requests.push({ path, method: options.method ?? "GET", headers: options.headers, body: options.body });
    if (path === "/bff/api/session") return Response.json({ data: { workspace_id: "workspace-personal", is_system_admin: false } });
    if (path === "/bff/api/admin/provider-connections") return Response.json({ data: [] });
    if (path === "/bff/api/provider-credentials") return Response.json({ data: { credentials: [] } });
    if (path === "/bff/api/workspaces/workspace-personal/model-defaults" && (options.method ?? "GET") === "GET") {
      return Response.json({ data: { workspace_id: "workspace-personal", available_models: [model], defaults: [], version: 0 } },
        { headers: { etag: '"defaults-v0"' } });
    }
    if (path === "/bff/api/workspaces/workspace-personal/model-defaults" && options.method === "PATCH") {
      return Response.json({ data: { workspace_id: "workspace-personal", available_models: [model],
        defaults: [{ capability: "text_generation", connection_id: "ollama-public", model_id: "llama3.2:3b", version: 1 }], version: 1 } },
      { headers: { etag: '"defaults-v1"' } });
    }
    throw new Error(`UNEXPECTED_REQUEST: ${path}`);
  };
  try {
    const { createElement, act } = await import("react");
    const { createRoot } = await import("react-dom/client");
    const { ProviderSettingsWorkspace } = await bundleProvider(root, output, "text-default");
    const container = dom.document.createElement("div"); dom.document.body.appendChild(container);
    reactRoot = createRoot(container);
    await act(async () => { reactRoot.render(createElement(ProviderSettingsWorkspace, { workspaceId: "workspace-personal", embedded: true })); await Promise.resolve(); await Promise.resolve(); });
    await fill(act, controlFor(container, "텍스트 생성 기본 모델"), JSON.stringify(["ollama-public", "llama3.2:3b"]));
    assert.equal(buttonByText(container, "기본 모델 저장")?.disabled, false, JSON.stringify(requests));
    await click(act, buttonByText(container, "기본 모델 저장"));
    const patch = requests.find((item) => item.method === "PATCH");
    assert.equal(patch.path, "/bff/api/workspaces/workspace-personal/model-defaults");
    assert.equal(patch.headers["If-Match"], '"defaults-v0"');
    assert.ok(patch.headers["Idempotency-Key"]);
    assert.deepEqual(JSON.parse(patch.body), {
      capability: "text_generation", connection_id: "ollama-public", model_id: "llama3.2:3b", expected_version: 0,
    });
    assert.match(container.textContent, /기본 모델을 저장했습니다/u);
  } finally {
    if (reactRoot) await import("react").then(({ act }) => act(async () => reactRoot.unmount()));
    globalThis.fetch = originalFetch; dom.restore();
    await rm(output, { recursive: true, force: true });
  }
});

test("image_generation default selector lists only image models, starts at 연결 안 함 and keeps chat selector text-only", async () => {
  const root = path.resolve(import.meta.dirname, "../..");
  const output = await mkdtemp(path.join(root, "node_modules", ".provider-image-default-"));
  const dom = installMinimalDom();
  const originalFetch = globalThis.fetch;
  const requests = [];
  let reactRoot;
  const textModel = { connection_id: "gem", provider_code: "CUSTOM", display_name: "Gemini",
    model_id: "gemini-2.5-flash", effective_capabilities: ["text_generation"], catalog_status: "ready", catalog_version: 1 };
  const imageModel = { connection_id: "gem", provider_code: "CUSTOM", display_name: "Gemini",
    model_id: "gemini-3-pro-image", effective_capabilities: ["image_generation"], catalog_status: "ready", catalog_version: 1 };
  globalThis.fetch = async (url, options = {}) => {
    const path = String(url);
    requests.push({ path, method: options.method ?? "GET", headers: options.headers, body: options.body });
    if (path === "/bff/api/session") return Response.json({ data: { workspace_id: "workspace-personal", is_system_admin: false } });
    if (path === "/bff/api/admin/provider-connections") return Response.json({ data: [] });
    if (path === "/bff/api/provider-credentials") return Response.json({ data: { credentials: [] } });
    if (path === "/bff/api/workspaces/workspace-personal/model-defaults" && (options.method ?? "GET") === "GET") {
      return Response.json({ data: { workspace_id: "workspace-personal", available_models: [textModel, imageModel], defaults: [], version: 0 } },
        { headers: { etag: '"defaults-v0"' } });
    }
    if (path === "/bff/api/workspaces/workspace-personal/model-defaults" && options.method === "PATCH") {
      const clearing = JSON.parse(options.body).connection_id === null;
      return Response.json({ data: { workspace_id: "workspace-personal", available_models: [textModel, imageModel],
        defaults: clearing ? [] : [{ capability: "image_generation", connection_id: "gem", model_id: "gemini-3-pro-image", version: 1 }], version: clearing ? 0 : 1 } },
      { headers: { etag: clearing ? '"defaults-v2"' : '"defaults-v1"' } });
    }
    throw new Error(`UNEXPECTED_REQUEST: ${path}`);
  };
  try {
    const { createElement, act } = await import("react");
    const { createRoot } = await import("react-dom/client");
    const { ProviderSettingsWorkspace } = await bundleProvider(root, output, "image-default");
    const container = dom.document.createElement("div"); dom.document.body.appendChild(container);
    reactRoot = createRoot(container);
    await act(async () => { reactRoot.render(createElement(ProviderSettingsWorkspace, { workspaceId: "workspace-personal", embedded: true })); await Promise.resolve(); await Promise.resolve(); });
    const imageSelect = controlFor(container, "이미지 생성 기본 모델");
    const optionTexts = (select) => findElements(select, (node) => node.tagName === "OPTION").map((node) => node.textContent);
    assert.deepEqual(optionTexts(imageSelect), ["연결 안 함", "Gemini · gemini-3-pro-image"]);
    assert.equal(imageSelect.value, "");
    assert.deepEqual(optionTexts(controlFor(container, "텍스트 생성 기본 모델")), ["선택해 주세요", "Gemini · gemini-2.5-flash"]);
    assert.equal(buttonByText(container, "이미지 생성 모델 저장")?.disabled, true);
    await fill(act, imageSelect, JSON.stringify(["gem", "gemini-3-pro-image"]));
    await click(act, buttonByText(container, "이미지 생성 모델 저장"));
    const patch = requests.find((item) => item.method === "PATCH");
    assert.equal(patch.headers["If-Match"], '"defaults-v0"');
    assert.deepEqual(JSON.parse(patch.body), {
      capability: "image_generation", connection_id: "gem", model_id: "gemini-3-pro-image", expected_version: 0,
    });
    assert.match(container.textContent, /이미지 생성 기본 모델을 저장했습니다/u);
    // 「연결 안 함」을 다시 고르고 저장하면 기본값을 지우는 요청(null 모델)이 간다.
    assert.equal(buttonByText(container, "이미지 생성 모델 저장")?.disabled, true);
    await fill(act, controlFor(container, "이미지 생성 기본 모델"), "");
    assert.equal(buttonByText(container, "이미지 생성 모델 저장")?.disabled, false);
    await click(act, buttonByText(container, "이미지 생성 모델 저장"));
    const patches = requests.filter((item) => item.method === "PATCH");
    assert.equal(patches.length, 2);
    assert.equal(patches[1].headers["If-Match"], '"defaults-v1"');
    assert.deepEqual(JSON.parse(patches[1].body), {
      capability: "image_generation", connection_id: null, model_id: null, expected_version: 1,
    });
    assert.match(container.textContent, /이미지 생성 기본 모델 연결을 해제했습니다/u);
    assert.equal(controlFor(container, "이미지 생성 기본 모델").value, "");
    assert.equal(buttonByText(container, "이미지 생성 모델 저장")?.disabled, true);
  } finally {
    if (reactRoot) await import("react").then(({ act }) => act(async () => reactRoot.unmount()));
    globalThis.fetch = originalFetch; dom.restore();
    await rm(output, { recursive: true, force: true });
  }
});

test("personal key readiness and UPSTAGE selected models stay separate from the full catalog", async () => {
  const root = path.resolve(import.meta.dirname, "../..");
  const output = await mkdtemp(path.join(root, "node_modules", ".provider-settings-personal-"));
  const dom = installMinimalDom();
  const originalFetch = globalThis.fetch;
  let reactRoot;
  const connection = {
    connection_id: "upstage-personal", provider_code: "UPSTAGE", display_name: "Upstage personal",
    base_url: "https://api.upstage.ai/v1", short_code: "UP", access_mode: "personal",
    credential_requirement: "required", adapter_type: "UPSTAGE", enabled: true,
    configured: false, verification_status: "unverified", version: 2,
    catalog_status: "ready", catalog_version: 3, allowed_model_ids: ["solar-pro4"],
    models: ["solar-pro4", "other-model"].map((model_id) => ({ model_id, catalog_status: "ready", catalog_version: 3, effective_capabilities: ["text_generation"] })),
  };
  globalThis.fetch = async (url) => {
    if (String(url) === "/bff/api/session") return Response.json({ data: { workspace_id: "workspace-001", is_system_admin: false } });
    if (String(url) === "/bff/api/admin/provider-connections") return Response.json({ data: [connection] });
    if (String(url) === "/bff/api/provider-credentials") return Response.json({ data: { credentials: [{ connection_id: "upstage-personal", provider_code: "UPSTAGE", configured: true, credential_version: 1, verification_status: "verified" }] } });
    throw new Error("UNEXPECTED_REQUEST");
  };
  try {
    const { createElement, act } = await import("react");
    const { createRoot } = await import("react-dom/client");
    const { ProviderSettingsWorkspace } = await bundleProvider(root, output, "provider-personal");
    const container = dom.document.createElement("div"); dom.document.body.appendChild(container);
    reactRoot = createRoot(container);
    await act(async () => { reactRoot.render(createElement(ProviderSettingsWorkspace, { workspaceId: "workspace-001", embedded: true })); await Promise.resolve(); await Promise.resolve(); });
    assert.match(container.textContent, /비공용 · 개인 Key 필요 · 사용 가능/u);
    assert.match(container.textContent, /내 계정 키 저장|내 계정 키 삭제/u);
    assert.match(container.textContent, /solar-pro4/u);
    assert.doesNotMatch(container.textContent, /other-model/u);
  } finally {
    if (reactRoot) await import("react").then(({ act }) => act(async () => reactRoot.unmount()));
    globalThis.fetch = originalFetch; dom.restore();
    await rm(output, { recursive: true, force: true });
  }
});

test("system admin can re-enter their own legacy personal Key without replacing the system Key", async () => {
  const root = path.resolve(import.meta.dirname, "../..");
  const output = await mkdtemp(path.join(root, "node_modules", ".provider-admin-personal-reentry-"));
  const dom = installMinimalDom();
  const originalFetch = globalThis.fetch;
  const connection = {
    connection_id: "upstage-admin-personal", provider_code: "UPSTAGE", provider_name: "Upstage",
    display_name: "Admin personal connection", base_url: "https://api.upstage.ai/v1", short_code: "AP",
    access_mode: "personal", credential_requirement: "required", adapter_type: "UPSTAGE",
    enabled: true, configured: false, verification_status: "unverified", version: 3,
    catalog_status: "ready", catalog_version: 4, allowed_model_ids: ["solar-pro4"], auto_model_id: "",
    models: [{ model_id: "solar-pro4", catalog_status: "ready", catalog_version: 4, effective_capabilities: ["text_generation"] }],
  };
  const fixture = adminFixture({
    existingConnections: [connection],
    userCredentials: [{
      connection_id: connection.connection_id, provider_code: "UPSTAGE", configured: false,
      credential_version: 7, verification_status: "unverified",
    }],
  });
  let reactRoot;
  try {
    globalThis.fetch = fixture.fetch;
    const { createElement, act } = await import("react");
    const { createRoot } = await import("react-dom/client");
    const { ProviderSettingsWorkspace } = await bundleProvider(root, output, "provider-admin-personal-reentry");
    const container = dom.document.createElement("div"); dom.document.body.appendChild(container);
    reactRoot = createRoot(container);
    await act(async () => { reactRoot.render(createElement(ProviderSettingsWorkspace, { workspaceId: "workspace-001", embedded: true })); await Promise.resolve(); await Promise.resolve(); });

    assert.deepEqual(fixture.requests.map(({ path, method }) => [path, method]), [
      ["/bff/api/session", "GET"],
      ["/bff/api/admin/provider-connections", "GET"],
      ["/bff/api/provider-credentials", "GET"],
      ["/bff/api/admin/provider-health-settings", "GET"],
      ["/bff/api/workspaces/workspace-001/model-defaults", "GET"],
      ["/bff/api/admin/studio-image-policy", "GET"],
    ]);
    assert.match(container.textContent, /Key 재입력 필요/u);
    assert.equal(buttonByText(container, "시스템 키 시험 및 저장"), undefined);
    await fill(act, controlFor(container, "API Key 또는 Client Key"), "owner-personal-key");
    await click(act, buttonByText(container, "내 계정 키 저장"));

    assert.deepEqual(fixture.requests.filter((item) => item.method === "PUT"), [{
      path: "/bff/api/provider-credentials/upstage-admin-personal",
      method: "PUT",
      body: { credential: "owner-personal-key", expected_version: 7 },
    }]);
    assert.equal(fixture.requests.some((item) => item.path.includes("/admin/provider-connections/") && item.method === "POST"), false);
    assert.match(container.textContent, /개인 Key 연결 시험에 성공했습니다/u);
    assert.doesNotMatch(container.textContent, /Key 재입력 필요/u);
  } finally {
    if (reactRoot) await import("react").then(({ act }) => act(async () => reactRoot.unmount()));
    globalThis.fetch = originalFetch; dom.restore();
    await rm(output, { recursive: true, force: true });
  }
});

test("공용이 아닌 연결에 관리자가 넣은 Key는 처음이어도 관리자 본인 계정 Key로 저장한다(시스템 Key 아님)", async () => {
  const connection = {
    connection_id: "anthropic-admin-personal", provider_code: "UPSTAGE", provider_name: "Upstage",
    display_name: "Admin personal first key", base_url: "https://api.upstage.ai/v1", short_code: "AQ",
    access_mode: "personal", credential_requirement: "required", adapter_type: "UPSTAGE",
    enabled: true, configured: false, verification_status: "unverified", version: 2,
    catalog_status: "ready", catalog_version: 1, allowed_model_ids: ["solar-pro4"], auto_model_id: "",
    models: [{ model_id: "solar-pro4", catalog_status: "ready", catalog_version: 1, effective_capabilities: ["text_generation"] }],
  };
  const fixture = adminFixture({ existingConnections: [connection] });
  const baseFetch = fixture.fetch;
  fixture.fetch = async (url, options = {}) => {
    const path = String(url);
    if (path === "/bff/api/provider-credentials/anthropic-admin-personal" && options.method === "PUT") {
      const body = JSON.parse(options.body); fixture.requests.push({ path, method: "PUT", body });
      return Response.json({ data: { connection_id: connection.connection_id, provider_code: "UPSTAGE", configured: true, credential_version: 1, verification_status: "verified" } });
    }
    return baseFetch(url, options);
  };
  const view = await mountAdminFixture(fixture, "admin-personal-first-key");
  try {
    assert.match(view.container.textContent, /내 계정에만 저장/u);
    assert.equal(buttonByText(view.container, "시스템 키 시험 및 저장"), undefined);
    await fill(view.act, controlFor(view.container, "API Key 또는 Client Key"), "admin-own-key");
    await click(view.act, buttonByText(view.container, "내 계정 키 저장"));
    assert.deepEqual(fixture.requests.filter((item) => item.method !== "GET"), [{
      path: "/bff/api/provider-credentials/anthropic-admin-personal", method: "PUT",
      body: { credential: "admin-own-key", expected_version: 0 },
    }]);
    assert.match(view.container.textContent, /개인 Key 연결 시험에 성공했습니다/u);
    assert.match(view.container.textContent, /사용 가능/u);
    assert.ok(buttonByText(view.container, "내 계정 키 삭제"));
  } finally { await view.cleanup(); }
});

test("공용이 아닌 연결에서 관리자가 Key만 입력하면 설정 저장 대상이 아니어서 설정 저장으로 Key가 사라지지 않는다", async () => {
  const fixture = adminFixture({ existingConnections: [{ ...upstage(), access_mode: "personal", configured: false, verification_status: "unverified" }] });
  const view = await mountAdminFixture(fixture, "admin-own-key-not-a-setting");
  try {
    await fill(view.act, controlFor(view.container, "API Key 또는 Client Key"), "admin-own-key");
    assert.doesNotMatch(view.container.textContent, /미저장 변경:[^\n]*Key/u);
    const plainSave = buttonByText(view.container, "저장");
    if (plainSave) assert.equal(plainSave.disabled, true);
    assert.ok(buttonByText(view.container, "내 계정 키 저장"));
  } finally { await view.cleanup(); }
});

test("OmniRoute 개인 연결에서도 관리자는 내 계정 Key를 입력·저장할 수 있다", async () => {
  const existing = {
    connection_id: "route-personal", provider_code: "OMNIROUTE", adapter_type: "OMNIROUTE", provider_name: "OmniRoute", display_name: "Personal Route",
    base_url: "https://omniroute.example/v1", short_code: "PR", access_mode: "personal", credential_requirement: "required",
    allowed_model_ids: ["auto", "m1"], enabled: true, configured: false, verification_status: "unverified", version: 3,
    models: ["auto", "m1"].map((model_id) => ({ model_id, catalog_status: "ready", effective_capabilities: ["text_generation"] })),
  };
  const fixture = adminFixture({ existingConnections: [existing] });
  const baseFetch = fixture.fetch;
  fixture.fetch = async (url, options = {}) => {
    const path = String(url);
    if (path === "/bff/api/provider-credentials/route-personal" && options.method === "PUT") {
      const body = JSON.parse(options.body); fixture.requests.push({ path, method: "PUT", body });
      return Response.json({ data: { connection_id: "route-personal", provider_code: "OMNIROUTE", configured: true, credential_version: 1, verification_status: "verified" } });
    }
    return baseFetch(url, options);
  };
  const view = await mountAdminFixture(fixture, "admin-omniroute-personal-own-key");
  try {
    assert.equal(buttonByText(view.container, "시스템 키 시험 및 저장"), undefined);
    await fill(view.act, controlFor(view.container, "API Key 또는 Client Key"), "route-own-key");
    await click(view.act, buttonByText(view.container, "내 계정 키 저장"));
    assert.deepEqual(fixture.requests.filter((item) => item.method !== "GET"), [{
      path: "/bff/api/provider-credentials/route-personal", method: "PUT",
      body: { credential: "route-own-key", expected_version: 0 },
    }]);
  } finally { await view.cleanup(); }
});

test("관리자가 공용 사용으로 바꾸면 Key 칸은 다시 시스템 Key 저장으로 돌아간다", async () => {
  const fixture = adminFixture({ existingConnections: [{ ...upstage(), access_mode: "personal", configured: false, verification_status: "unverified" }] });
  const view = await mountAdminFixture(fixture, "admin-personal-to-public-label");
  try {
    assert.match(view.container.textContent, /내 계정에만 저장/u);
    const shared = findElements(view.container, (node) => node.tagName === "INPUT" && node.parentNode?.textContent.startsWith("공용 사용"))[0];
    await setChecked(view.act, shared, true);
    assert.doesNotMatch(view.container.textContent, /내 계정에만 저장/u);
    assert.equal(buttonByText(view.container, "내 계정 키 저장"), undefined);
  } finally { await view.cleanup(); }
});

test("관리자 본인 Key가 있는 비공용 연결은 공용 사용에 체크하고 Key 없이 저장해도 막지 않는다(서버가 본인 Key를 공용 Key로 올림)", async () => {
  const fixture = adminFixture({
    existingConnections: [{ ...upstage(), access_mode: "personal", configured: false, verification_status: "unverified" }],
    userCredentials: [{ connection_id: "upstage-1", provider_code: "UPSTAGE", configured: true, credential_version: 2, verification_status: "verified" }],
  });
  const baseFetch = fixture.fetch;
  fixture.fetch = async (url, options = {}) => {
    const path = String(url);
    if (path === "/bff/api/admin/provider-connections/upstage-1" && options.method === "PUT") {
      const body = JSON.parse(options.body); fixture.requests.push({ path, method: "PUT", body });
      return Response.json({ data: { ...upstage(), access_mode: "public", configured: true, version: 4 } });
    }
    return baseFetch(url, options);
  };
  const view = await mountAdminFixture(fixture, "admin-own-key-promote");
  try {
    const shared = findElements(view.container, (node) => node.tagName === "INPUT" && node.parentNode?.textContent.startsWith("공용 사용"))[0];
    await setChecked(view.act, shared, true);
    assert.doesNotMatch(view.container.textContent, /저장된 시스템 Key가 없어/u);
    assert.match(view.container.textContent, /내 계정 Key가 공용 Key가 됩니다/u);
    await click(view.act, buttonByText(view.container, "저장"));
    await view.act(async () => { await new Promise((resolve) => setTimeout(resolve, 50)); });
    const update = fixture.requests.find((item) => item.method === "PUT");
    assert.equal(update.body.access_mode, "public");
    assert.equal(Object.hasOwn(update.body, "credential"), false);
  } finally { await view.cleanup(); }
});

test("provider view helpers expose safe status and connection-name model choices only", async () => {
  const root = path.resolve(import.meta.dirname, "../..");
  const output = await mkdtemp(path.join(root, "node_modules", ".provider-settings-helpers-"));
  try {
    const { formatModelChoice, projectProviderConnection, safeProviderErrorMessage } = await bundleProvider(root, output, "provider-helpers");
    assert.equal(formatModelChoice({ display_name: "LAN Ollama" }, { model_id: "qwen3" }), "LAN Ollama · qwen3");
    assert.deepEqual(projectProviderConnection({ enabled: true, configured: true, verification_status: "verified" }), { label: "활성 · Credential 설정됨 · 확인됨", verified: true });
    assert.deepEqual(projectProviderConnection({ enabled: true, access_mode: "personal", credential_requirement: "required", verification_status: "unverified" }), { label: "비공용 · 개인 Key 필요 · 사용 대기", verified: false });
    assert.deepEqual(projectProviderConnection({ enabled: true, access_mode: "personal", credential_requirement: "required", verification_status: "unverified" }, { verification_status: "verified" }), { label: "비공용 · 개인 Key 필요 · 사용 가능", verified: true });
    assert.deepEqual(projectProviderConnection({ enabled: true, access_mode: "public", credential_requirement: "none", verification_status: "verified" }), { label: "공용 · Key 불필요 · 사용 가능", verified: true });
    const staleRoute = { provider_code: "OMNIROUTE", enabled: true, access_mode: "public", credential_requirement: "required", verification_status: "verified", allowed_model_ids: ["auto"], models: [{ model_id: "auto", catalog_status: "stale", effective_capabilities: ["text_generation"] }] };
    assert.deepEqual(projectProviderConnection(staleRoute), { label: "공용 · 관리자 Key 필요 · 확인 필요", verified: false });
    assert.deepEqual(projectProviderConnection({ ...staleRoute, models: [{ ...staleRoute.models[0], catalog_status: "ready" }] }), { label: "공용 · 관리자 Key 필요 · 사용 가능", verified: true });
    assert.deepEqual(projectProviderConnection({ ...staleRoute, access_mode: "personal" }, { verification_status: "verified" }), { label: "비공용 · 개인 Key 필요 · 사용 대기", verified: false });
    assert.equal(safeProviderErrorMessage("credential", { code: "INTERNAL_DOCKER_HOST_api:8000" }), "Credential을 저장하지 못했습니다. 다시 시도해 주세요.");
    assert.doesNotMatch(safeProviderErrorMessage("credential", { code: "INTERNAL_DOCKER_HOST_api:8000" }), /api:8000|INTERNAL/iu);
  } finally {
    await rm(output, { recursive: true, force: true });
  }
});

const upstage = () => ({ connection_id: "upstage-1", provider_code: "UPSTAGE", adapter_type: "UPSTAGE", provider_name: "UPSTAGE", display_name: "UPSTAGE", short_code: "US",
  base_url: "https://api.upstage.ai/v1", access_mode: "public", credential_requirement: "required", enabled: true, configured: true, version: 3,
  verification_status: "verified", catalog_status: "ready", allowed_model_ids: ["solar-pro3"],
  models: ["solar-pro3", "solar-pro4"].map((model_id) => ({ model_id, catalog_status: "ready", catalog_version: 1, effective_capabilities: ["text_generation"] })) });

function upstageFixture({ updateFails = null } = {}) {
  const fixture = adminFixture({ existingConnections: [upstage()] });
  const originalFetch = fixture.fetch;
  fixture.updates = 0;
  fixture.fetch = async (url, options = {}) => {
    if (String(url) === "/bff/api/admin/provider-connections/upstage-1" && options.method === "PUT") {
      const body = JSON.parse(options.body); fixture.requests.push({ path: String(url), method: "PUT", body });
      fixture.updates += 1;
      await new Promise((resolve) => setTimeout(resolve, 20));
      if (updateFails) return Response.json({ error: { code: updateFails.code } }, { status: updateFails.status });
      return Response.json({ data: { ...upstage(), allowed_model_ids: body.allowed_model_ids, version: 4 } });
    }
    return originalFetch(url, options);
  };
  return fixture;
}

test("모델 체크 변경은 미저장으로 표시되고 '변경사항 저장'은 연결 시험 없이 한 번만 저장한다", async () => {
  const fixture = upstageFixture();
  const view = await mountAdminFixture(fixture, "upstage-plain-save");
  try {
    const option = findElements(view.container, (node) => node.tagName === "INPUT" && node.parentNode?.textContent.includes("solar-pro4"))[0];
    assert.equal(buttonByText(view.container, "저장")?.disabled, true, "변경이 없으면 저장할 수 없다");
    await setChecked(view.act, option, true);
    assert.match(view.container.textContent, /미저장 변경: 사용 허용 모델/u);
    assert.match(view.container.textContent, /저장은 Provider를 호출하지 않습니다/u);
    assert.equal(buttonByText(view.container, "연결 시험 및 저장"), undefined, "저장과 연결 시험은 서로 다른 버튼이다");
    assert.ok(buttonByText(view.container, "연결 시험"));
    assert.equal(buttonByText(view.container, "저장")?.disabled, false);
    // 같은 버튼을 연달아 눌러도 요청은 한 번이다.
    await view.act(async () => {
      const button = buttonByText(view.container, "저장");
      button.dispatchEvent(new MinimalEvent("click")); button.dispatchEvent(new MinimalEvent("click"));
      await new Promise((resolve) => setTimeout(resolve, 80));
    });
    assert.equal(fixture.updates, 1);
    const sent = fixture.requests.find((item) => item.method === "PUT").body;
    assert.deepEqual(sent.allowed_model_ids.sort(), ["solar-pro3", "solar-pro4"]);
    assert.equal(sent.skip_verification, true);
    assert.match(view.container.textContent, /설정을 저장했습니다\. 연결 시험은 하지 않았습니다/u);
    assert.match(view.container.textContent, /저장 완료/u);
    assert.doesNotMatch(view.container.textContent, /미저장 변경/u);
  } finally { await view.cleanup(); }
});

test("저장된 Key가 없는 공용 연결은 저장 전에 이유를 알려 준다", async () => {
  const fixture = adminFixture({ existingConnections: [{ ...upstage(), configured: false, verification_status: "unverified" }] });
  const view = await mountAdminFixture(fixture, "upstage-no-key");
  try {
    const option = findElements(view.container, (node) => node.tagName === "INPUT" && node.parentNode?.textContent.includes("solar-pro4"))[0];
    await setChecked(view.act, option, true);
    assert.match(view.container.textContent, /저장된 시스템 Key가 없어 저장할 수 없습니다/u);
    assert.equal(buttonByText(view.container, "저장")?.disabled, true);
  } finally { await view.cleanup(); }
});

test("연결 시험은 저장하지 않는다: 시험 요청에는 설정 저장이 없고 성공해도 '아직 저장하지 않았습니다'로 알린다. 변경 취소는 저장된 값으로 되돌린다", async () => {
  const fixture = upstageFixture();
  const originalFetch = fixture.fetch;
  fixture.tests = [];
  fixture.fetch = async (url, options = {}) => {
    if (String(url) === "/bff/api/admin/provider-connections/test") {
      const body = JSON.parse(options.body); fixture.tests.push(body); fixture.requests.push({ path: String(url), method: "POST", body });
      return Response.json({ data: { ok: true, persisted: false, model_count: 0, checked_at: "2026-10-27T00:00:00Z" } });
    }
    return originalFetch(url, options);
  };
  const view = await mountAdminFixture(fixture, "upstage-test-only");
  try {
    await fill(view.act, controlFor(view.container, "Endpoint"), "https://other.example/v1");
    await fill(view.act, controlFor(view.container, "API Key 또는 Client Key"), "fixture-new-key");
    await click(view.act, buttonByText(view.container, "연결 시험"));
    assert.equal(fixture.tests.length, 1);
    assert.equal(fixture.tests[0].base_url, "https://other.example/v1");
    assert.equal(fixture.tests[0].persist, false, "저장되지 않은 값의 시험은 어떤 상태도 바꾸지 않는다");
    assert.equal(fixture.updates, 0, "시험은 연결을 수정하지 않는다");
    assert.match(view.container.textContent, /연결 시험에 성공했습니다\. 아직 저장하지 않았습니다/u);
    await click(view.act, buttonByText(view.container, "변경 취소"));
    assert.equal(controlFor(view.container, "Endpoint").value, "https://api.upstage.ai/v1");
    assert.equal(fixture.updates, 0);
  } finally { await view.cleanup(); }
});

test("연결 시험 실패는 원인을 보여 주고 설정을 바꾸지 않는다", async () => {
  const fixture = upstageFixture();
  const originalFetch = fixture.fetch;
  fixture.fetch = async (url, options = {}) => {
    if (String(url) === "/bff/api/admin/provider-connections/test") return Response.json({ error: { code: "PROVIDER_AUTHENTICATION_FAILED" } }, { status: 502 });
    return originalFetch(url, options);
  };
  const view = await mountAdminFixture(fixture, "upstage-test-fail");
  try {
    await fill(view.act, controlFor(view.container, "API Key 또는 Client Key"), "fixture-bad-key");
    await click(view.act, buttonByText(view.container, "연결 시험"));
    assert.match(view.container.textContent, /연결 시험에 실패했습니다.*Key를 거부.*PROVIDER_AUTHENTICATION_FAILED.*설정을 바꾸지 않았습니다/u);
    assert.equal(fixture.updates, 0);
  } finally { await view.cleanup(); }
});

test("저장 실패는 원인과 조치·오류 코드를 보여 주고 입력과 기존 설정을 그대로 둔다", async () => {
  const fixture = upstageFixture({ updateFails: { code: "PROVIDER_ALLOWED_MODEL_UNKNOWN", status: 409 } });
  const view = await mountAdminFixture(fixture, "upstage-cause");
  try {
    const option = findElements(view.container, (node) => node.tagName === "INPUT" && node.parentNode?.textContent.includes("solar-pro4"))[0];
    await setChecked(view.act, option, true);
    await click(view.act, buttonByText(view.container, "저장"));
    await view.act(async () => { await new Promise((resolve) => setTimeout(resolve, 60)); });
    const text = view.container.textContent;
    assert.match(text, /모델 목록에 없습니다.*모델 조회 후 다시 선택/u);
    assert.match(text, /기존 정상 설정은 바뀌지 않았습니다/u);
    assert.match(text, /오류 코드: PROVIDER_ALLOWED_MODEL_UNKNOWN/u);
    assert.match(text, /저장 실패/u);
    assert.match(text, /미저장 변경: 사용 허용 모델/u, "입력은 그대로 남는다");
  } finally { await view.cleanup(); }
});

test("원인별 오류 안내: 서버 오류·권한·충돌·알 수 없는 코드", async () => {
  const root = path.resolve(import.meta.dirname, "../..");
  const output = await mkdtemp(path.join(root, "node_modules", ".provider-errors-"));
  const dom = installMinimalDom();
  try {
    const { safeProviderErrorMessage, providerChangeNeedsProbe } = await bundleProvider(root, output, "errors");
    assert.match(safeProviderErrorMessage("provider", { code: "PROVIDER_AUTHENTICATION_FAILED", status: 502 }), /Key를 거부.*PROVIDER_AUTHENTICATION_FAILED/u);
    assert.match(safeProviderErrorMessage("provider", { code: "DATABASE_UNAVAILABLE", status: 503 }), /서버 또는 DB.*DATABASE_UNAVAILABLE/u);
    // 개인 Key 저장의 Provider 확인 실패는 원인 그대로 안내한다(예전에는 서버가 INVALID_REQUEST로 뭉개 「입력·형식 확인」으로 보였다).
    assert.match(safeProviderErrorMessage("credential", { code: "PROVIDER_CONNECTION_FAILED", status: 503 }), /Provider에 연결하지 못했습니다.*PROVIDER_CONNECTION_FAILED/u);
    assert.match(safeProviderErrorMessage("credential", { code: "PROVIDER_PERSONAL_KEY_NOT_ALLOWED", status: 409 }), /개인 Key를 받지 않는 연결.*PROVIDER_PERSONAL_KEY_NOT_ALLOWED/u);
    assert.match(safeProviderErrorMessage("provider", { code: "PROVIDER_OWN_CREDENTIAL_UNAVAILABLE", status: 409 }), /내 계정 Key를 읽지 못했습니다.*PROVIDER_OWN_CREDENTIAL_UNAVAILABLE/u);
    assert.match(safeProviderErrorMessage("provider", { code: "INVALID_REQUEST", status: 400 }), /입력값을 받아들이지 않았습니다.*INVALID_REQUEST/u);
    assert.match(safeProviderErrorMessage("provider", { code: "VERSION_CONFLICT" }), /충돌/u);
    assert.match(safeProviderErrorMessage("provider", { code: "ACTION_DENIED" }), /권한이 없습니다/u);
    assert.equal(safeProviderErrorMessage("provider", { code: "INTERNAL_DOCKER_HOST_api:8000" }), "Provider 연결을 저장하지 못했습니다. 다시 시도해 주세요.");
    const saved = { ...upstage() };
    const draft = { connection_id: "upstage-1", provider_code: "UPSTAGE", display_name: "UPSTAGE", provider_name: "UPSTAGE", base_url: saved.base_url, logical_model_ids: "solar-pro3", auto_model_id: "", short_code: "US", access_mode: "public", credential_requirement: "required", adapter_type: "UPSTAGE", enabled: true, version: 3 };
    assert.equal(providerChangeNeedsProbe(draft, saved, ""), false);
    assert.equal(providerChangeNeedsProbe({ ...draft, logical_model_ids: "solar-pro3\nsolar-pro4" }, saved, ""), false);
    assert.equal(providerChangeNeedsProbe(draft, saved, "new-key"), true);
    assert.equal(providerChangeNeedsProbe({ ...draft, access_mode: "personal" }, saved, ""), true);
    assert.equal(providerChangeNeedsProbe({ ...draft, base_url: "https://x.example/v1" }, saved, ""), true);
  } finally { dom.restore(); await rm(output, { recursive: true, force: true }); }
});

test("개인 연결을 공용으로 바꾸며 Key를 저장하면 연결 수정 한 번에 보낸다(Key만 먼저 저장하지 않는다)", async () => {
  const fixture = adminFixture({ existingConnections: [{ ...upstage(), access_mode: "personal", configured: false, verification_status: "unverified" }] });
  const originalFetch = fixture.fetch;
  fixture.fetch = async (url, options = {}) => {
    const path = String(url);
    if (path === "/bff/api/admin/provider-connections/upstage-1" && options.method === "PUT") {
      const body = JSON.parse(options.body); fixture.requests.push({ path, method: "PUT", body });
      return Response.json({ data: { ...upstage(), access_mode: body.access_mode, version: 4 } });
    }
    if (path.endsWith("/credential")) { fixture.requests.push({ path, method: options.method, body: null }); return Response.json({ error: { code: "PROVIDER_PERSONAL_SYSTEM_KEY_FORBIDDEN" } }, { status: 409 }); }
    return originalFetch(url, options);
  };
  const view = await mountAdminFixture(fixture, "upstage-personal-to-public");
  try {
    const shared = findElements(view.container, (node) => node.tagName === "INPUT" && node.parentNode?.textContent.startsWith("공용 사용"))[0];
    await setChecked(view.act, shared, true);
    await fill(view.act, controlFor(view.container, "API Key 또는 Client Key"), "fixture-upstage-key");
    assert.equal(buttonByText(view.container, "시스템 키 시험 및 저장"), undefined);
    await click(view.act, buttonByText(view.container, "저장"));
    await view.act(async () => { await new Promise((resolve) => setTimeout(resolve, 50)); });
    assert.equal(fixture.requests.some((item) => item.path.endsWith("/credential")), false);
    const update = fixture.requests.find((item) => item.method === "PUT");
    assert.equal(update.body.access_mode, "public");
    assert.equal(update.body.credential, "fixture-upstage-key");
    assert.equal(update.body.skip_verification, true);
    assert.match(view.container.textContent, /저장했습니다|저장 완료|사용 대기/u);
    assert.doesNotMatch(view.container.textContent, /저장하지 못했습니다/u);
  } finally { await view.cleanup(); }
});

test("saved public compatible connection can replace only its system Key with 저장, then 연결 시험", async () => {
  const connection = {
    connection_id: "custom-public", provider_code: "CUSTOM", adapter_type: "openai_compatible", provider_name: "공용 공급자", display_name: "공용 연결",
    base_url: "https://models.example/v1", short_code: "CP", access_mode: "public", credential_requirement: "required",
    allowed_model_ids: ["manual-a"], enabled: true, configured: true, verification_status: "verified", version: 2,
    catalog_status: "ready", catalog_version: 2,
    models: [{ model_id: "manual-a", catalog_status: "ready", catalog_version: 2, effective_capabilities: ["text_generation"] }],
  };
  const fixture = adminFixture({ existingConnections: [connection] });
  const view = await mountAdminFixture(fixture, "public-key-only");
  try {
    assert.equal(buttonByText(view.container, "저장").disabled, true);
    await fill(view.act, controlFor(view.container, "API Key 또는 Client Key"), "new-system-key");
    assert.equal(buttonByText(view.container, "저장").disabled, false);
    await click(view.act, buttonByText(view.container, "저장"));
    const update = fixture.requests.find((item) => item.method === "PUT" && item.path === "/bff/api/admin/provider-connections/custom-public");
    assert.equal(update.body.credential, "new-system-key");
    assert.equal(update.body.skip_verification, true);
    assert.deepEqual(update.body.allowed_model_ids, ["manual-a"]);
  } finally { await view.cleanup(); }
});

test("new public compatible connection needs a Key before 저장", async () => {
  const view = await mountAdminFixture(adminFixture(), "public-new-needs-key");
  try {
    await fill(view.act, controlFor(view.container, "호환 방식"), "openai_compatible");
    await fill(view.act, controlFor(view.container, "Provider 표시 이름"), "공용");
    await fill(view.act, controlFor(view.container, "연결 이름"), "공용 연결");
    await fill(view.act, controlFor(view.container, "두 글자 약어"), "PB");
    await fill(view.act, controlFor(view.container, "Endpoint"), "https://models.example/v1");
    assert.equal(buttonByText(view.container, "저장").disabled, true);
    await fill(view.act, controlFor(view.container, "API Key 또는 Client Key"), "k");
    assert.equal(buttonByText(view.container, "저장").disabled, false);
  } finally { await view.cleanup(); }
});

test("연결 시험이 성공해 확인 상태가 갱신돼도 입력한 Key·모델 입력·조회 목록은 그대로 둔다(화면이 스스로 초기화되지 않는다)", async () => {
  const connection = {
    connection_id: "custom-personal", provider_code: "CUSTOM", adapter_type: "openai_compatible", provider_name: "개인 공급자", display_name: "개인 연결",
    base_url: "https://models.example/v1", short_code: "PP", access_mode: "personal", credential_requirement: "required",
    allowed_model_ids: ["manual-a"], enabled: true, configured: false, verification_status: "unverified", version: 2,
    catalog_status: "ready", catalog_version: 2,
    models: [{ model_id: "manual-a", catalog_status: "ready", catalog_version: 2, effective_capabilities: ["text_generation"] }],
  };
  const fixture = adminFixture({ existingConnections: [connection] });
  const originalFetch = fixture.fetch;
  let listed = 0;
  fixture.fetch = async (url, options = {}) => {
    const target = String(url);
    if (target === "/bff/api/admin/provider-connections/test") {
      fixture.requests.push({ path: target, method: "POST", body: JSON.parse(options.body) });
      connection.verification_status = "verified"; connection.version = 3;
      return Response.json({ data: { ok: true, persisted: true, model_count: 1, checked_at: "2026-12-10T00:00:00Z" } });
    }
    if (target === "/bff/api/admin/provider-connections/model-preview") {
      return Response.json({ data: { model_ids: ["listed-b", "listed-c"] } });
    }
    if (target === "/bff/api/admin/provider-connections" && (!options.method || options.method === "GET")) listed += 1;
    return originalFetch(url, options);
  };
  const view = await mountAdminFixture(fixture, "test-keeps-inputs");
  try {
    await fill(view.act, controlFor(view.container, "API Key 또는 Client Key"), "typed-own-key");
    await click(view.act, buttonByText(view.container, "모델 목록 조회"));
    await fill(view.act, controlFor(view.container, "모델 ID 직접 입력"), "manual-a\nlisted-b");
    const listedBefore = listed;
    await click(view.act, buttonByText(view.container, "연결 시험"));
    assert.match(view.container.textContent, /연결 시험에 성공했습니다/u);
    assert.ok(listed > listedBefore, "확인 상태는 목록을 다시 받아 갱신한다");
    assert.equal(controlFor(view.container, "API Key 또는 Client Key").value, "typed-own-key", "입력한 Key가 지워지지 않는다");
    assert.equal(controlFor(view.container, "모델 ID 직접 입력").value, "manual-a\nlisted-b", "모델 입력이 되돌아가지 않는다");
    assert.match(view.container.textContent, /listed-c/u, "조회한 모델 목록이 사라지지 않는다");
    assert.equal(buttonByText(view.container, "내 계정 키 저장").disabled, false);
  } finally { await view.cleanup(); }
});

test("모델 목록 조회 실패는 원인·상위 응답·오류 코드를 보여 준다", async () => {
  const connection = {
    connection_id: "custom-personal", provider_code: "CUSTOM", adapter_type: "openai_compatible", provider_name: "개인 공급자", display_name: "개인 연결",
    base_url: "https://models.example/v1", short_code: "PP", access_mode: "personal", credential_requirement: "required",
    allowed_model_ids: [], enabled: true, configured: false, verification_status: "unverified", version: 2, models: [],
  };
  const fixture = adminFixture({ existingConnections: [connection] });
  const originalFetch = fixture.fetch;
  fixture.fetch = async (url, options = {}) => {
    if (String(url) === "/bff/api/admin/provider-connections/model-preview") {
      return Response.json({ error: { code: "PROVIDER_AUTHENTICATION_FAILED", details: {} } }, { status: 401 });
    }
    return originalFetch(url, options);
  };
  const view = await mountAdminFixture(fixture, "preview-fail-cause");
  try {
    await fill(view.act, controlFor(view.container, "API Key 또는 Client Key"), "typed-own-key");
    await click(view.act, buttonByText(view.container, "모델 목록 조회"));
    assert.match(view.container.textContent, /모델 목록을 조회하지 못했습니다.*Key를 거부.*PROVIDER_AUTHENTICATION_FAILED/u);
    assert.equal(controlFor(view.container, "API Key 또는 Client Key").value, "typed-own-key");
  } finally { await view.cleanup(); }
});

test("모델 저장 실패 뒤 내 계정 키 저장이 성공하면 이전 '저장 실패' 표시는 사라진다", async () => {
  const connection = {
    connection_id: "custom-personal", provider_code: "CUSTOM", adapter_type: "openai_compatible", provider_name: "개인 공급자", display_name: "개인 연결",
    base_url: "https://models.example/v1", short_code: "PP", access_mode: "personal", credential_requirement: "required",
    allowed_model_ids: ["manual-a"], enabled: true, configured: false, verification_status: "unverified", version: 2,
    catalog_status: "ready", catalog_version: 2,
    models: [{ model_id: "manual-a", catalog_status: "ready", catalog_version: 2, effective_capabilities: ["text_generation"] }],
  };
  const fixture = adminFixture({ existingConnections: [connection], acceptNewOwnKey: true });
  const originalFetch = fixture.fetch;
  fixture.fetch = async (url, options = {}) => {
    if (String(url) === "/bff/api/admin/provider-connections/custom-personal" && options.method === "PUT") {
      return Response.json({ error: { code: "PROVIDER_CATALOG_UNAVAILABLE" } }, { status: 503 });
    }
    return originalFetch(url, options);
  };
  const view = await mountAdminFixture(fixture, "stale-save-failure");
  try {
    await fill(view.act, controlFor(view.container, "API Key 또는 Client Key"), "typed-own-key");
    await fill(view.act, controlFor(view.container, "모델 ID 직접 입력"), "manual-a\nimage-model");
    await click(view.act, buttonByText(view.container, "모델 저장"));
    assert.match(view.container.textContent, /저장 실패/u);
    await fill(view.act, controlFor(view.container, "모델 ID 직접 입력"), "manual-a");
    await click(view.act, buttonByText(view.container, "내 계정 키 저장"));
    assert.match(view.container.textContent, /개인 Key 연결 시험에 성공했습니다/u);
    assert.doesNotMatch(view.container.textContent, /저장 실패/u);
  } finally { await view.cleanup(); }
});

test("내 계정 Key로 쓰는 비공용 연결에서 '모델 저장'이 성공하면 실패 문구가 아니라 저장했다고 알린다", async () => {
  const connection = {
    connection_id: "custom-personal", provider_code: "CUSTOM", adapter_type: "openai_compatible", provider_name: "개인 공급자", display_name: "개인 연결",
    base_url: "https://models.example/v1", short_code: "PP", access_mode: "personal", credential_requirement: "required",
    allowed_model_ids: ["manual-a"], enabled: true, configured: false, verification_status: "unverified", version: 2,
    catalog_status: "ready", catalog_version: 2,
    models: [{ model_id: "manual-a", catalog_status: "ready", catalog_version: 2, effective_capabilities: ["text_generation"] }],
  };
  const fixture = adminFixture({
    existingConnections: [connection],
    userCredentials: [{ connection_id: "custom-personal", provider_code: "CUSTOM", configured: true, credential_version: 1, verification_status: "verified" }],
  });
  const view = await mountAdminFixture(fixture, "model-save-message");
  try {
    await fill(view.act, controlFor(view.container, "모델 ID 직접 입력"), "manual-a\nimage-model");
    await click(view.act, buttonByText(view.container, "모델 저장"));
    assert.ok(fixture.requests.some((item) => item.method === "PUT" && item.path === "/bff/api/admin/provider-connections/custom-personal"));
    assert.doesNotMatch(view.container.textContent, /시험은 통과하지 않았습니다/u);
    assert.match(view.container.textContent, /모델을 저장했습니다/u);
  } finally { await view.cleanup(); }
});

test("Provider 화면은 설명문을 본문에 두지 않고 ⓘ 풍선 도움말로 둔다(누르면 열리고 Esc로 닫힘)", async () => {
  const view = await mountAdminFixture(adminFixture(), "info-tip");
  try {
    const tips = findElements(view.container, (node) => node.getAttribute?.("role") === "button" && node.textContent === "ⓘ");
    assert.ok(tips.length >= 2, "ⓘ 도움말 버튼이 있다");
    const tip = tips[0];
    assert.match(tip.getAttribute("aria-label"), /도움말$/u);
    assert.equal(tip.getAttribute("aria-expanded"), "false");
    await click(view.act, tip);
    assert.equal(tip.getAttribute("aria-expanded"), "true");
    await click(view.act, tip);
    assert.equal(tip.getAttribute("aria-expanded"), "false", "다시 누르면 닫힌다");
    const labelsWithButton = findElements(view.container, (node) => node.tagName === "LABEL"
      && findElements(node, (child) => child.tagName === "BUTTON").length > 0);
    assert.deepEqual(labelsWithButton.map((node) => node.textContent.slice(0, 20)), [], "라벨 안 ⓘ가 입력칸의 짝(button)을 빼앗지 않는다");
    const bodyText = (node) => findElements(node, (child) => child.getAttribute?.("role") === "tooltip")
      .reduce((text, bubble) => text.replace(bubble.textContent, ""), node.textContent);
    const smalls = findElements(view.container, (node) => (node.tagName === "SMALL" || node.tagName === "P") && bodyText(node).length > 40);
    assert.deepEqual(smalls.map(bodyText), [], "본문에 긴 설명문이 없다");
  } finally { await view.cleanup(); }
});

test("첫 조회가 끝나기 전에는 기본 모델 영역을 먼저 그리지 않아, 목록이 들어오며 화면이 뛰지(깜박이지) 않는다", async () => {
  const fixture = adminFixture();
  const base = fixture.fetch;
  let release;
  const gate = new Promise((resolve) => { release = resolve; });
  fixture.fetch = async (url, options = {}) => {
    if (String(url) === "/bff/api/admin/provider-connections" && (!options.method || options.method === "GET")) await gate;
    return base(url, options);
  };
  const view = await mountAdminFixture(fixture, "no-flash");
  try {
    assert.equal(findElements(view.container, (node) => (node.getAttribute?.("class") ?? node.className) === "workspace-model-defaults").length, 0, "조회 중에는 기본 모델 영역이 없다");
    await view.act(async () => { release(); for (let index = 0; index < 20; index += 1) await Promise.resolve(); await new Promise((resolve) => setTimeout(resolve, 0)); });
    assert.equal(findElements(view.container, (node) => (node.getAttribute?.("class") ?? node.className) === "workspace-model-defaults").length, 1, "조회가 끝나면 함께 그린다");
    assert.ok(findElements(view.container, (node) => (node.getAttribute?.("class") ?? node.className) === "provider-admin-panel").length === 1);
  } finally { await view.cleanup(); }
});
