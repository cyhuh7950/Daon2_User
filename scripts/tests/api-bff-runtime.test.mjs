import assert from "node:assert/strict";
import test from "node:test";
import { createServer } from "node:http";
import { once } from "node:events";
import { channel } from "node:diagnostics_channel";
import { gzipSync, deflateSync, brotliCompressSync } from "node:zlib";

import {
  BffConfigurationError,
  browserSessionCookieName,
  createBffProxy,
  parseInternalApiBase,
  parsePublicGatewayOrigin,
  selectGatewayOrigin,
} from "../../apps/web/lib/bff-api-proxy.js";

test('S44 capacity BFF forwards only literal1 on workspace and system paths',async()=>{
  const calls=[];
  const proxy=createBffProxy({baseUrl:new URL('https://api.example.com'),fetchImpl:async url=>{
    calls.push(String(url));return Response.json({data:{}});
  }});
  for(const parts of [['workspaces','workspace-a','operations','status'],['system','operations','status']]){
    const suffix=parts.join('/'),root='https://app.example.com/bff/api/'+suffix;
    assert.equal((await proxy(new Request(root+'?include_capacity=1'),parts)).status,200);
    assert.equal(calls.at(-1),'https://api.example.com/api/v1/'+suffix+'?include_capacity=1');
    const before=calls.length;
    for(const query of ['include_capacity=0','include_capacity=true','include_capacity=',
      'include_capacity=1&include_capacity=1','include_capacity=1&actor_id=other']){
      assert.equal((await proxy(new Request(root+'?'+query),parts)).status,400);
    }
    assert.equal(calls.length,before);
  }
});

test("R4 readiness workspace BFF forwards only literal1 without duplicate or hidden scope",async()=>{
  const calls=[];
  const proxy=createBffProxy({baseUrl:new URL("https://api.example.com"),fetchImpl:async url=>{
    calls.push(String(url));return Response.json({data:{}});
  }});
  const root="https://app.example.com/bff/api/workspaces/workspace-a/operations/status";
  const parts=["workspaces","workspace-a","operations","status"];
  assert.equal((await proxy(new Request(root+"?scope=workspace_visible&include_readiness=1"),parts)).status,200);
  assert.deepEqual(calls,["https://api.example.com/api/v1/workspaces/workspace-a/operations/status?scope=workspace_visible&include_readiness=1"]);
  for(const query of ["include_readiness=0","include_readiness=true","include_readiness=",
    "include_readiness=1&include_readiness=1","scope=self&scope=self&include_readiness=1",
    "scope=all&include_readiness=1","include_readiness=1&actor_id=foreign"]){
    assert.equal((await proxy(new Request(root+"?"+query),parts)).status,400,query);
  }
  assert.equal(calls.length,1);
});

test("M2 workspace status BFF preserves only exact self or workspace_visible scope",async()=>{
  const calls=[];
  const proxy=createBffProxy({baseUrl:new URL("https://api.example.com"),fetchImpl:async(url)=>{calls.push(String(url));return Response.json({data:{}});}});
  const url="https://app.example.com/bff/api/workspaces/workspace-a/operations/status",parts=["workspaces","workspace-a","operations","status"];
  assert.equal((await proxy(new Request(url+"?scope=workspace_visible"),parts)).status,200);
  assert.deepEqual(calls,["https://api.example.com/api/v1/workspaces/workspace-a/operations/status?scope=workspace_visible"]);
  for(const query of ["?scope=all","?scope=","?scope=self&scope=workspace_visible","?workspace_id=foreign"]){
    assert.equal((await proxy(new Request(url+query),parts)).status,400);
  }
  assert.equal(calls.length,1);
});

test("M2-S system status GET literal is closed in web and native",async()=>{
  const {createNativeBffProxy}=await import("../../apps/web/lib/bff-api-proxy.js");
  for(const native of [false,true]){
    const calls=[];const proxy=(native?createNativeBffProxy:createBffProxy)({baseUrl:new URL("https://api.example.com"),fetchImpl:async(url)=>{
      calls.push(String(url));return Response.json({data:{}});
    }});
    const headers=native?{Authorization:"Bearer synthetic-native-credential"}:{};
    const url="https://app.example.com/"+(native?"api/v1/":"bff/api/")+"system/operations/status";
    const parts=["system","operations","status"];
    assert.equal((await proxy(new Request(url,{headers}),parts)).status,200);
    assert.deepEqual(calls,["https://api.example.com/api/v1/system/operations/status"]);
    assert.equal((await proxy(new Request(url+"?scope=workspace_visible",{headers}),parts)).status,native?404:400);
    assert.equal((await proxy(new Request(url,{method:"POST",headers:{...headers,Origin:"https://app.example.com","Content-Type":"application/json"},body:"{}"}),parts)).status,405);
    assert.equal((await proxy(new Request(url+"/extra",{headers}),[...parts,"extra"])).status,404);
    assert.equal(calls.length,1);
  }
});

test("R4 registered destination GET literal is exact in web and native",async()=>{
  const {createNativeBffProxy}=await import("../../apps/web/lib/bff-api-proxy.js");
  for(const native of [false,true]){
    const calls=[];
    const proxy=(native?createNativeBffProxy:createBffProxy)({baseUrl:new URL("https://api.example.com"),fetchImpl:async(url,init)=>{
      calls.push({url:String(url),method:init.method});return Response.json({data:[]});
    }});
    const headers=native?{Authorization:"Bearer opaque-native-credential"}:{};
    const root="https://app.example.com/"+(native?"api/v1/":"bff/api/")+"backups/backup-a/restore-destinations";
    const parts=["backups","backup-a","restore-destinations"];
    assert.equal((await proxy(new Request(root,{headers}),parts)).status,200);
    assert.equal(calls[0].url,"https://api.example.com/api/v1/backups/backup-a/restore-destinations");
    assert.equal((await proxy(new Request(root+"?destination_id=forged",{headers}),parts)).status,native?404:400);
    assert.equal((await proxy(new Request(root,{method:"POST",headers:{...headers,Origin:"https://app.example.com","Content-Type":"application/json"},body:"{}"}),parts)).status,405);
    assert.equal((await proxy(new Request(root+"/extra",{headers}),[...parts,"extra"])).status,404);
    assert.equal(calls.length,1);
  }
});

test("R1-C exact preflight literal precedes generic backup id in web and native", async () => {
  const { createNativeBffProxy } = await import("../../apps/web/lib/bff-api-proxy.js");
  const body = JSON.stringify({workspace_id:"workspace-a",notebook_id:"notebook-a",source_version_ids:["version-a"],lineage_mode:"exact"});
  for (const native of [false,true]) {
    const calls=[];
    const proxy=(native?createNativeBffProxy:createBffProxy)({baseUrl:new URL("https://api.example.com"),fetchImpl:async(url,init)=>{
      calls.push({url:String(url),body:Buffer.from(init.body).toString(),headers:init.headers});return Response.json({data:{}});
    }});
    const headers=native?{Authorization:"Bearer opaque-native-credential","content-type":"application/json"}:{Origin:"https://app.example.com","content-type":"application/json"};
    const url="https://app.example.com/"+(native?"api/v1/":"bff/api/")+"backups/selection-previews";
    const segments=["backups","selection-previews"];
    assert.equal((await proxy(new Request(url,{method:"POST",headers,body}),segments)).status,200);
    assert.equal(calls.length,1);assert.equal(calls[0].url,"https://api.example.com/api/v1/backups/selection-previews");
    assert.equal(calls[0].body,body);
    assert.equal((await proxy(new Request(url,{headers}),segments)).status,405);
    assert.equal((await proxy(new Request(url+"?actor_id=other",{method:"POST",headers,body}),segments)).status,native?404:400);
    assert.equal(calls.length,1);
  }
});

test('S24 lifecycle BFF routes preserve only exact notebook body conditional and idempotency headers',async()=>{
  const calls=[]; const proxy=createBffProxy({baseUrl:new URL('https://api.example.com'),fetchImpl:async(url,init)=>{
    calls.push({url:String(url),init}); return Response.json({data:{},meta:{}});
  }});
  const paths=[['workspaces/workspace-1/studio/approval-policy','GET',null],
    ['workspaces/workspace-1/studio/approval-policy','PATCH',{ttl_days:1,expected_policy_version:0,step_up_authorization:'opaque-fixture'}],
    ['approval-requests/request-1/withdraw','POST',{workspace_id:'workspace-1',notebook_id:'notebook-1',output_version_id:'version-1'}],
    ['workspaces/workspace-1/studio/approval-notices?notebook_id=notebook-1','GET',null],
    ['workspaces/workspace-1/studio/approval-notices/notice-1','PATCH',{notebook_id:'notebook-1',state:'read'}]];
  for(const [path,method,body] of paths) {
    const req=new Request('https://app.example.com/bff/api/'+path,{method,headers:{Origin:'https://app.example.com','Content-Type':'application/json',
      'Idempotency-Key':'s24-lifecycle-key-001','If-Match':'"studio-approval-notice:notice-1:1"','X-Daon-Step-Up-Authorization':'do-not-forward'},...(body?{body:JSON.stringify(body)}:{})});
    assert.equal((await proxy(req,path.split('?')[0].split('/'))).status,200);
  }
  assert.equal(calls.length,5);
  assert.equal(calls[4].init.headers.get('If-Match'),'"studio-approval-notice:notice-1:1"');
  assert.ok(calls.every(call=>!call.init.headers.has('X-Daon-Step-Up-Authorization')));
  const invalid=await proxy(new Request('https://app.example.com/bff/api/workspaces/workspace-1/studio/approval-policy?actor_id=other'),['workspaces','workspace-1','studio','approval-policy']);
  assert.equal(invalid.status,400); assert.equal(calls.length,5);
});

test('S24 BFF forwards export proof only to the exact Studio export route', async () => {
  const calls=[];
  const proxy=createBffProxy({baseUrl:new URL('https://api.example.com'),fetchImpl:async(url,init)=>{
    calls.push({url:String(url),init}); return new Response('%PDF-',{headers:{'content-type':'application/pdf'}});
  }});
  for(const segments of [
    ['studio-outputs','output-1','versions','version-1','exports','pdf'],
    ['studio-outputs','output-1','versions'],
    ['workspaces','workspace-1','sources'],
  ]) {
    const response=await proxy(new Request('https://app.example.com/bff/api/'+segments.join('/')+'?workspace_id=workspace-1&notebook_id=notebook-1',
      {headers:{'X-Daon-Step-Up-Authorization':'opaque-s24-proof','Idempotency-Key':'s24-download-key-001'}}),segments);
    assert.equal(response.status,200);
  }
  assert.equal(calls[0].init.headers.get('X-Daon-Step-Up-Authorization'),'opaque-s24-proof');
  assert.equal(calls[0].init.headers.get('Idempotency-Key'),'s24-download-key-001');
  assert.ok(calls.slice(1).every(call=>!call.init.headers.has('X-Daon-Step-Up-Authorization')));
  const {createNativeBffProxy}=await import('../../apps/web/lib/bff-api-proxy.js');
  let nativeHeaders;
  const native=createNativeBffProxy({baseUrl:new URL('https://api.example.com'),fetchImpl:async(_url,init)=>{nativeHeaders=init.headers;return Response.json({data:{}});}});
  const response=await native(new Request('https://app.example.com/api/v1/workspaces/workspace-1/sources?notebook_id=notebook-1',
    {headers:{Authorization:'Bearer opaque-native-fixture', 'X-Daon-Step-Up-Authorization':'s24-must-not-forward'}}),['workspaces','workspace-1','sources']);
  assert.equal(response.status,200);assert.equal(nativeHeaders.has('X-Daon-Step-Up-Authorization'),false);
});

test('open law BFF admits exactly four same-origin Notebook routes and rejects extra query/method',async()=>{
  const calls=[];
  const proxy=createBffProxy({baseUrl:new URL('https://api.example.com'),fetchImpl:async(url,init)=>{
    calls.push({url:String(url),init});return Response.json({data:{},meta:{trace_id:'trace-law'}});
  }});
  const root=['workspaces','workspace-law','connectors','mcp-open-law-go-kr'];
  for(const tail of ['law-search','law-preview','law-imports']){
    const segments=[...root,tail],url='https://app.example.com/bff/api/'+segments.join('/');
    const response=await proxy(new Request(url,{method:'POST',headers:{'content-type':'application/json','origin':'https://app.example.com','referer':'https://app.example.com/notebooks/qa'},body:'{}'}),segments);
    assert.equal(response.status,200);
    assert.equal((await proxy(new Request(url),segments)).status,405);
    assert.equal((await proxy(new Request(url+'?actor_id=other',{method:'POST',headers:{'content-type':'application/json','origin':'https://app.example.com','referer':'https://app.example.com/notebooks/qa'},body:'{}'}),segments)).status,400);
  }
  const segments=['workspaces','workspace-law','source-versions','law-version-1','law-snapshot'];
  const url='https://app.example.com/bff/api/'+segments.join('/');
  assert.equal((await proxy(new Request(url+'?notebook_id=notebook-law'),segments)).status,200);
  assert.equal((await proxy(new Request(url+'?notebook_id=notebook-law&notebook_id=other'),segments)).status,400);
  assert.equal((await proxy(new Request(url),segments)).status,400);
  assert.equal(calls.length,4);
  assert.ok(calls.every(call=>call.init.signal instanceof AbortSignal));
});

test('open law BFF reads the bounded stream instead of allocating an unbounded request body',async()=>{
  let calls=0;
  const proxy=createBffProxy({baseUrl:new URL('https://api.example.com'),fetchImpl:async()=>{calls++;return Response.json({});}});
  const segments=['workspaces','workspace-law','connectors','mcp-open-law-go-kr','law-search'];
  const request=new Request('https://app.example.com/bff/api/'+segments.join('/'),{method:'POST',headers:{'content-type':'application/json','origin':'https://app.example.com','referer':'https://app.example.com/notebooks/qa'},body:'{}'});
  request.arrayBuffer=()=>{throw Error('unbounded allocation forbidden');};
  const result=await proxy(request,segments);assert.equal(result.status,200);assert.equal(calls,1);
});

test('audio BFF keeps same-origin Notebook scope and fixed binary MIME',async()=>{
  const calls=[];
  const proxy=createBffProxy({baseUrl:new URL('https://api.example.com'),fetchImpl:async(url,init)=>{
    calls.push({url:String(url),init});return new Response(new Uint8Array([82,73,70,70]),
      {headers:{'Content-Type':'audio/wav','X-Citation-Locator-Kind':'audio_segment'}});
  }});
  const response=await proxy(new Request('https://app.example.com/bff/api/workspaces/workspace-1/citations/citation-audio/content?notebook_id=notebook-1&representation=audio'),
    ['workspaces','workspace-1','citations','citation-audio','content']);
  assert.equal(response.status,200);
  assert.equal(response.headers.get('content-type'),'audio/wav');
  assert.equal(response.headers.get('cache-control'),'private, no-store');
  assert.match(calls[0].url,/notebook_id=notebook-1&representation=audio$/);
});

test("native BFF forwards only the exact sync preview and transfer routes with conditional headers", async () => {
  const { createNativeBffProxy } = await import("../../apps/web/lib/bff-api-proxy.js");
  const calls = [];
  const proxy = createNativeBffProxy({ baseUrl: new URL("https://api.example.com"), fetchImpl: async (url, init) => {
    calls.push([new URL(url).pathname, new Headers(init.headers)]);
    return Response.json({ data: {} });
  } });
  const post = (path, authenticated = true) => proxy(new Request(`https://app.example.com/api/v1/${path}`, {
    method: "POST",
    headers: {
      ...(authenticated ? { Authorization: "Bearer opaque-native-credential" } : {}),
      "Content-Type": "application/json", "If-Match": "*", "Idempotency-Key": "windows-sync-preview-1",
    },
    body: "{}",
  }), path.split("/"));
  assert.equal((await post("workspaces/workspace-1/sync-operations", false)).status, 401);
  assert.equal((await post("workspaces/workspace-1/sync-operations")).status, 200);
  assert.equal((await post("sync-operations/op-1/transfer-batches")).status, 200);
  assert.equal((await post("sync-operations/op-1/transfer-batches/other")).status, 404);
  assert.deepEqual(calls.map(([path]) => path), [
    "/api/v1/workspaces/workspace-1/sync-operations", "/api/v1/sync-operations/op-1/transfer-batches",
  ]);
  for (const [, headers] of calls) {
    assert.equal(headers.get("if-match"), "*");
    assert.equal(headers.get("idempotency-key"), "windows-sync-preview-1");
  }
});

test('native audio BFF requires exact scope and refuses unknown or duplicate representation',async()=>{
  const {createNativeBffProxy}=await import('../../apps/web/lib/bff-api-proxy.js');
  const calls=[];
  const proxy=createNativeBffProxy({baseUrl:new URL('https://api.example.com'),fetchImpl:async(url,init)=>{
    calls.push(String(url));return init.method==='POST'?Response.json({data:{}},{status:202}):new Response(new Uint8Array([82,73,70,70]),{headers:{'Content-Type':'audio/wav'}});
  }});
  const headers={Authorization:'Bearer opaque-native-credential'};
  const path=['workspaces','workspace-1','citations','citation-audio','content'];
  const base='https://app.example.com/api/v1/workspaces/workspace-1/citations/citation-audio/content?';
  assert.equal((await proxy(new Request(base+'notebook_id=notebook-1&representation=audio',{headers}),path)).status,200);
  const count=calls.length;
  for(const query of ['notebook_id=notebook-1&representation=invalid','notebook_id=notebook-1&representation=audio&representation=audio','representation=audio'])
    assert.notEqual((await proxy(new Request(base+query,{headers}),path)).status,200);
  assert.equal(calls.length,count);
  const uploaded=await proxy(new Request('https://app.example.com/api/v1/workspaces/workspace-1/sources',{method:'POST',headers:{...headers,'Content-Type':'audio/wav','X-Source-Filename':'qa.wav'},body:new Uint8Array([82,73,70,70])}),['workspaces','workspace-1','sources']);
  assert.equal(uploaded.status,202);
});

test("DOCX BFF existing route permits exact MIME, scoped JSON and CSRF while retaining kind header", async () => {
  const calls=[];const proxy=createBffProxy({baseUrl:new URL("https://api.example.com"),fetchImpl:async(url,init)=>{
    calls.push({url:String(url),init});return init.method==="POST"?Response.json({data:{}},{status:202}):Response.json({source_version_id:"sv-docx"},{headers:{"X-Citation-Locator-Kind":"docx_block"}});
  }});
  const mime="application/vnd.openxmlformats-officedocument.wordprocessingml.document";
  const upload=origin=>new Request("https://app.example.com/bff/api/workspaces/workspace-1/sources",{method:"POST",headers:{Origin:origin,Cookie:"__Host-daon_session=fixture","Content-Type":mime,"Idempotency-Key":"docx-1","X-Source-Filename":"qa.docx","X-Notebook-Id":"notebook-1"},body:new Uint8Array([80,75,3,4])});
  assert.equal((await proxy(upload("https://app.example.com"),["workspaces","workspace-1","sources"])).status,202);
  assert.equal(new Headers(calls[0].init.headers).get("content-type"),mime);
  assert.equal((await proxy(upload("https://evil.example"),["workspaces","workspace-1","sources"])).status,403);
  assert.equal(calls.length,1);
  const content=await proxy(new Request("https://app.example.com/bff/api/workspaces/workspace-1/citations/citation-docx/content?notebook_id=notebook-1",{headers:{Cookie:"__Host-daon_session=fixture"}}),["workspaces","workspace-1","citations","citation-docx","content"]);
  assert.equal(content.status,200);assert.equal(content.headers.get("x-citation-locator-kind"),"docx_block");
  assert.equal(content.headers.get("x-citation-page"),null);assert.equal((await content.json()).source_version_id,"sv-docx");
});

test("XLSX BFF forwards upload and exact original-cell JSON through existing scoped routes", async () => {
  const calls = [];
  const body = { source_version_id: "version-1", source_sha256: "a".repeat(64), sheet_name: "예산", sheet_visibility: "visible", selected_range: "A1", view_range: "A1:B2", cells: [], merged_ranges: [] };
  const proxy = createBffProxy({ baseUrl: new URL("https://api.example.com"), fetchImpl: async (url, init) => {
    calls.push({ url: String(url), init });
    return init.method === "POST" ? Response.json({ data: {} }, { status: 202 }) : Response.json(body, { headers: { "X-Citation-Locator-Kind": "sheet_cell" } });
  } });
  const mime = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet";
  const uploaded = await proxy(new Request("https://app.example.com/bff/api/workspaces/workspace-1/sources", { method: "POST", headers: { Origin: "https://app.example.com", Cookie: "__Host-daon_session=fixture", "Content-Type": mime, "Idempotency-Key": "xlsx-upload-1", "X-Source-Filename": "qa.xlsx", "X-Notebook-Id": "notebook-1" }, body: new Uint8Array([80, 75, 3, 4]) }), ["workspaces", "workspace-1", "sources"]);
  assert.equal(uploaded.status, 202);
  assert.equal(new Headers(calls[0].init.headers).get("content-type"), mime);
  const content = await proxy(new Request("https://app.example.com/bff/api/workspaces/workspace-1/citations/citation-1/content?notebook_id=notebook-1", { headers: { Cookie: "__Host-daon_session=fixture" } }), ["workspaces", "workspace-1", "citations", "citation-1", "content"]);
  assert.equal(content.status, 200);
  assert.deepEqual(await content.json(), body);
  assert.equal(content.headers.get("x-citation-locator-kind"), "sheet_cell");
  assert.equal(calls[1].url, "https://api.example.com/api/v1/workspaces/workspace-1/citations/citation-1/content?notebook_id=notebook-1");
});

test("Native DOCX BFF permits approved exact MIME without changing authentication", async()=>{
  const {createNativeBffProxy}=await import("../../apps/web/lib/bff-api-proxy.js");let calls=0;
  const proxy=createNativeBffProxy({baseUrl:new URL("https://api.example.com"),fetchImpl:async()=>{calls++;return Response.json({data:{}},{status:202});}});
  const response=await proxy(new Request("https://app.example.com/api/v1/workspaces/workspace-1/sources",{method:"POST",headers:{Authorization:"Bearer opaque-native-credential","Content-Type":"application/vnd.openxmlformats-officedocument.wordprocessingml.document","X-Source-Filename":"qa.docx"},body:new Uint8Array([80,75,3,4])}),["workspaces","workspace-1","sources"]);
  assert.equal(response.status,202);assert.equal(calls,1);
});
test("Native XLSX BFF permits only registered upload MIME and scoped JSON content", async () => {
  const { createNativeBffProxy } = await import("../../apps/web/lib/bff-api-proxy.js");
  const calls = [];
  const proxy = createNativeBffProxy({ baseUrl: new URL("https://api.example.com"), fetchImpl: async (url, init) => {
    calls.push(String(url));
    return init.method === "POST" ? Response.json({ data: {} }, { status: 202 }) : Response.json({ source_version_id: "version-1" }, { headers: { "X-Citation-Locator-Kind": "sheet_cell" } });
  } });
  const headers = { Authorization: "Bearer opaque-native-credential" };
  const upload = await proxy(new Request("https://app.example.com/api/v1/workspaces/workspace-1/sources", { method: "POST", headers: { ...headers, "Content-Type": "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet", "X-Source-Filename": "qa.xlsx" }, body: new Uint8Array([80, 75, 3, 4]) }), ["workspaces", "workspace-1", "sources"]);
  assert.equal(upload.status, 202);
  const content = await proxy(new Request("https://app.example.com/api/v1/workspaces/workspace-1/citations/citation-1/content?notebook_id=notebook-1", { headers }), ["workspaces", "workspace-1", "citations", "citation-1", "content"]);
  assert.equal(content.status, 200);
  assert.equal((await content.json()).source_version_id, "version-1");
  assert.equal(content.headers.get("x-citation-locator-kind"), "sheet_cell");
  assert.equal(calls.length, 2);
});

test("Image BFF는 PNG/JPEG 업로드와 Region 원문 header를 기존 인증 경계로 연결한다", async () => {
  for (const mime of ["image/png", "image/jpeg"]) {
    const calls = [];
    const proxy = createBffProxy({ baseUrl: new URL("https://api.example.com"), fetchImpl: async (url, init) => {
      calls.push({ url: String(url), init });
      return init.method === "POST" ? Response.json({ data: {} }, { status: 202 }) : new Response(new Uint8Array([1, 2, 3]), { headers: { "Content-Type": mime, "X-Citation-Locator-Kind": "image_region", "X-Citation-Region": "5,7,80,20,120,60" } });
    } });
    const uploaded = await proxy(new Request("https://app.example.com/bff/api/workspaces/workspace-1/sources", { method: "POST", headers: { Origin: "https://app.example.com", Cookie: "__Host-daon_session=fixture", "Content-Type": mime, "Idempotency-Key": "image-upload-1", "X-Source-Filename": mime === "image/png" ? "qa.png" : "qa.jpg", "X-Notebook-Id": "notebook-1" }, body: new Uint8Array([1, 2, 3]) }), ["workspaces", "workspace-1", "sources"]);
    assert.equal(uploaded.status, 202);
    const content = await proxy(new Request("https://app.example.com/bff/api/workspaces/workspace-1/citations/citation-1/content?notebook_id=notebook-1", { headers: { Cookie: "__Host-daon_session=fixture" } }), ["workspaces", "workspace-1", "citations", "citation-1", "content"]);
    assert.equal(content.status, 200);
    assert.equal(content.headers.get("content-type"), mime);
    assert.equal(content.headers.get("x-citation-region"), "5,7,80,20,120,60");
    assert.equal(calls.length, 2);
  }
});

test("실패 Source 재처리 BFF는 기존 POST 경로와 Cookie·Origin 경계를 유지한다", async () => {
  const calls = [];
  const proxy = createBffProxy({ baseUrl: new URL("https://api.example.com"), fetchImpl: async (url, init) => {
    calls.push({ url: String(url), init });
    return Response.json({ data: { id: "run-2", kind: "processing_run", version: "2", attributes: {} }, trace_id: "trace-1" }, { status: 201 });
  } });
  const request = (origin) => new Request("https://app.example.com/bff/api/sources/source-1/processing-runs", {
    method: "POST", headers: { Origin: origin, Cookie: "__Host-daon_session=fixture", "Content-Type": "application/json", "Idempotency-Key": "retry-1" },
    body: JSON.stringify({ kind: "processing_run", attributes: { workspace_id: "workspace-1", notebook_id: "notebook-1", source_version_id: "version-1" } }),
  });
  const result = await proxy(request("https://app.example.com"), ["sources", "source-1", "processing-runs"]);
  assert.equal(result.status, 201);
  assert.equal(calls[0].url, "https://api.example.com/api/v1/sources/source-1/processing-runs");
  assert.equal(new Headers(calls[0].init.headers).get("Idempotency-Key"), "retry-1");
  const rejected = await proxy(request("https://other.example.com"), ["sources", "source-1", "processing-runs"]);
  assert.equal(rejected.status, 403);
  assert.equal(calls.length, 1);
});

test("BFF local_test public origin은 exact loopback HTTP만 허용하고 production은 계속 HTTPS를 강제한다", () => {
  assert.equal(parsePublicGatewayOrigin("http://localhost:3080", "local_test").origin, "http://localhost:3080");
  assert.equal(parsePublicGatewayOrigin("http://127.0.0.1:3080", "local_test").origin, "http://127.0.0.1:3080");
  for (const invalid of ["http://0.0.0.0:3080", "http://host.docker.internal:3080", "http://localhost:3080/path", "https://localhost:3080"]) {
    assert.throws(() => parsePublicGatewayOrigin(invalid, "local_test"), BffConfigurationError);
  }
  assert.throws(() => parsePublicGatewayOrigin("http://localhost:3080", "production"), BffConfigurationError);
  assert.equal(parsePublicGatewayOrigin("https://app.example.com", "production").origin, "https://app.example.com");
});

test("BFF wsl_http_qa public origin은 RFC1918 IP HTTP만 허용한다", () => {
  assert.equal(
    parsePublicGatewayOrigin("http://172.27.253.53:3330", "wsl_http_qa").origin,
    "http://172.27.253.53:3330",
  );
  assert.equal(browserSessionCookieName("wsl_http_qa"), "daon_session");
  assert.equal(browserSessionCookieName("production"), "__Host-daon_session");
  for (const invalid of [
    "http://8.8.8.8:3330",
    "http://0.0.0.0:3330",
    "http://daon2-user.sinsan.kr:3330",
    "https://172.27.253.53:3330",
    "http://172.27.253.53:3330/path",
  ]) {
    assert.throws(() => parsePublicGatewayOrigin(invalid, "wsl_http_qa"), BffConfigurationError);
  }
});

test("추가 접속 주소는 요청 Host와 같을 때만 고르고, 아니면 공개 주소를 쓴다", () => {
  const main = "http://192.168.40.84:3340";
  const extra = "http://100.69.135.19:3340, http://10.0.0.5:3340";
  const pick = (host, list = extra) => selectGatewayOrigin(main, list, host, "wsl_http_qa").origin;
  assert.equal(pick("100.69.135.19:3340"), "http://100.69.135.19:3340");
  assert.equal(pick("10.0.0.5:3340"), "http://10.0.0.5:3340");
  for (const host of ["192.168.40.84:3340", "100.69.135.20:3340", "evil.example.com", "", null]) assert.equal(pick(host), main);
  for (const empty of [undefined, "", "  "]) assert.equal(selectGatewayOrigin(main, empty, "100.69.135.19:3340", "wsl_http_qa").origin, main);
  assert.equal(selectGatewayOrigin("https://app.example.com", "https://alt.example.com", "alt.example.com", "production").origin, "https://alt.example.com");
});

test("추가 접속 주소 목록에 잘못된 값이 있으면 조용히 넘기지 않고 설정 오류로 막는다", () => {
  for (const bad of ["http://8.8.8.8:3340", "http://100.63.0.1:3340", "http://100.128.0.1:3340", "http://100.69.135.19", "http://daon.example.com:3340",
    "https://100.69.135.19:3340", "http://100.69.135.19:3340/path", "http://user:pw@100.69.135.19:3340", "*", "http://100.69.135.19:3340,", "http://100.64.0.0/10"]) {
    assert.throws(() => selectGatewayOrigin("http://192.168.40.84:3340", bad, "192.168.40.84:3340", "wsl_http_qa"), BffConfigurationError, bad);
  }
  // 공개 주소가 https인 서버에서 http 주소를 섞으면 로그인 쿠키가 저장되지 않으므로 받지 않는다.
  assert.throws(() => selectGatewayOrigin("https://app.example.com", "http://100.69.135.19:3340", "app.example.com", "production"), BffConfigurationError);
  // 공개 주소 자리에는 Tailscale 대역을 지금처럼 받지 않는다.
  assert.throws(() => parsePublicGatewayOrigin("http://100.69.135.19:3340", "wsl_http_qa"), BffConfigurationError);
});

test("BFF Route는 추가 주소에서도 로그인 쓰기를 받고, 목록 밖과 서로 다른 주소는 403으로 막는다", async () => {
  const route = await import("../../apps/web/app/bff/api/[...path]/route.js");
  const values = {
    DAON_API_INTERNAL_URL: "http://api:8000", DAON_RUNTIME_PROFILE: "wsl_http_qa", DAON_BFF_PROFILE: "wsl_http_qa",
    DAON_PUBLIC_GATEWAY_URL: "http://192.168.40.84:3340", DAON_ADDITIONAL_GATEWAY_URLS: "http://100.69.135.19:3340",
  };
  const before = Object.fromEntries(Object.keys(values).map((key) => [key, process.env[key]]));
  const originalFetch = globalThis.fetch;
  const forwarded = [];
  try {
    Object.assign(process.env, values);
    globalThis.fetch = async (_url, init) => {
      forwarded.push(new Headers(init.headers).get("x-daon-csrf-origin"));
      return Response.json({ data: {}, meta: {} });
    };
    const send = (host, origin) => route.POST(new Request(`http://${host}/bff/api/session/logout`, {
      method: "POST", body: "{}",
      headers: { Host: host, Origin: origin, Referer: `${origin}/notebooks`, "Content-Type": "application/json", Cookie: "daon_session=opaque-session" },
    }), { params: Promise.resolve({ path: ["session", "logout"] }) });
    const main = "http://192.168.40.84:3340", extra = "http://100.69.135.19:3340", other = "http://100.69.135.20:3340";
    assert.equal((await send("192.168.40.84:3340", main)).status, 200);
    assert.equal((await send("100.69.135.19:3340", extra)).status, 200);
    assert.deepEqual(forwarded, [main, extra]);
    for (const [host, origin] of [["100.69.135.20:3340", other], ["100.69.135.19:3340", main], ["192.168.40.84:3340", extra], ["100.69.135.19:3340", other]]) {
      assert.equal((await send(host, origin)).status, 403, `${host} ${origin}`);
    }
    assert.equal(forwarded.length, 2);
    process.env.DAON_ADDITIONAL_GATEWAY_URLS = "http://8.8.8.8:3340";
    assert.equal((await send("192.168.40.84:3340", main)).status, 503);
  } finally {
    globalThis.fetch = originalFetch;
    for (const [key, value] of Object.entries(before)) if (value === undefined) delete process.env[key]; else process.env[key] = value;
  }
});

test("BFF wsl_http_qa는 브라우저 HTTP 쿠키를 API Secure 쿠키 경계로 양방향 변환한다", async () => {
  let forwardedCookie;
  const proxy = createBffProxy({
    baseUrl: new URL("http://api:8000"),
    publicOrigin: new URL("http://172.27.253.53:3330"),
    browserCookieName: browserSessionCookieName("wsl_http_qa"),
    fetchImpl: async (_url, init) => {
      forwardedCookie = init.headers.get("cookie");
      return Response.json({ data: { status: "ok" }, meta: {} }, {
        headers: {
          "Set-Cookie": "__Host-daon_session=opaque-session; HttpOnly; Max-Age=3600; Path=/; SameSite=lax; Secure",
        },
      });
    },
  });
  const response = await proxy(new Request("http://172.27.253.53:3330/bff/api/session", {
    headers: { Cookie: "analytics=private; daon_session=opaque-session" },
  }), ["session"]);
  assert.equal(response.status, 200);
  assert.equal(forwardedCookie, "__Host-daon_session=opaque-session");
  const setCookie = response.headers.get("set-cookie");
  assert.match(setCookie, /^daon_session=opaque-session;/);
  assert.match(setCookie, /HttpOnly/i);
  assert.match(setCookie, /SameSite=lax/i);
  assert.doesNotMatch(setCookie, /(?:^|;)\s*Secure(?:;|$)/i);
});

test("조직 전체 디렉터리 BFF는 same-origin GET만 내부 관리자 계약으로 전달한다", async () => {
  const captured = [];
  const proxy = createBffProxy({
    baseUrl: new URL("https://api.example.com"),
    publicOrigin: new URL("https://app.example.com"),
    fetchImpl: async (url, init) => {
      captured.push({ url: String(url), method: init.method });
      return Response.json({ data: { organizations: [], users: [] }, meta: {} });
    },
  });
  const read = await proxy(new Request("https://app.example.com/bff/api/organization/admin/directory", {
    headers: { Cookie: "__Host-daon_session=session-value" },
  }), ["organization", "admin", "directory"]);
  const write = await proxy(new Request("https://app.example.com/bff/api/organization/admin/directory", {
    method: "POST",
    headers: { Origin: "https://app.example.com", Cookie: "__Host-daon_session=session-value" },
    body: "{}",
  }), ["organization", "admin", "directory"]);
  assert.equal(read.status, 200);
  assert.equal(write.status, 405);
  assert.deepEqual(captured, [{ url: "https://api.example.com/api/v1/admin/directory", method: "GET" }]);
});

test("Native BFF는 login·refresh만 무자격이고 exact 보호 Route에는 단일 Bearer를 요구한다", async () => {
  const { createNativeBffProxy } = await import("../../apps/web/lib/bff-api-proxy.js");
  assert.equal(typeof createNativeBffProxy, "function");
  const captured = [];
  const proxy = createNativeBffProxy({
    baseUrl: new URL("https://api.example.com"),
    fetchImpl: async (url, init) => {
      captured.push({
        url: String(url), method: init.method,
        authorization: init.headers.get("authorization"),
        cookie: init.headers.get("cookie"),
      });
      return Response.json({ data: { status: "accepted" }, meta: {} });
    },
  });

  const login = await proxy(new Request("https://app.example.com/api/v1/auth/native/login", {
    method: "POST",
    headers: { "Content-Type": "application/json", Authorization: "Bearer blocked-on-exchange" },
    body: JSON.stringify({ login_id: "user", password: "not-a-real-password" }),
  }), ["auth", "native", "login"]);
  const refresh = await proxy(new Request("https://app.example.com/api/v1/session/refresh", {
    method: "POST", headers: { "Content-Type": "application/json" }, body: "{}",
  }), ["session", "refresh"]);
  const session = await proxy(new Request("https://app.example.com/api/v1/session", {
    headers: { Authorization: "Bearer opaque-native-credential" },
  }), ["session"]);

  assert.deepEqual([login.status, refresh.status, session.status], [200, 200, 200]);
  assert.deepEqual(captured, [
    { url: "https://api.example.com/api/v1/auth/native/login", method: "POST", authorization: null, cookie: null },
    { url: "https://api.example.com/api/v1/session/refresh", method: "POST", authorization: null, cookie: null },
    { url: "https://api.example.com/api/v1/session", method: "GET", authorization: "Bearer opaque-native-credential", cookie: null },
  ]);
});

test("Native BFF exact Workspace·Recovery Route와 query만 허용하고 다른 입력은 upstream 0이다", async () => {
  const { createNativeBffProxy } = await import("../../apps/web/lib/bff-api-proxy.js");
  assert.equal(typeof createNativeBffProxy, "function");
  const captured = [];
  const proxy = createNativeBffProxy({
    baseUrl: new URL("https://api.example.com"),
    fetchImpl: async (url, init) => {
      captured.push({ url: String(url), method: init.method });
      return String(url).includes("/content?notebook_id=")
        ? new Response(Buffer.from("%PDF-1.4"), { headers: { "Content-Type": "application/pdf" } })
        : Response.json({ data: {}, meta: {} });
    },
  });
  const bearer = { Authorization: "Bearer opaque-native-credential" };
  const cases = [
    ["GET", "workspaces/workspace-1/sources?notebook_id=notebook-1", ["workspaces", "workspace-1", "sources"]],
    ["POST", "workspaces/workspace-1/sources", ["workspaces", "workspace-1", "sources"]],
    ["GET", "workspaces/workspace-1/processing-runs/run-1?notebook_id=notebook-1", ["workspaces", "workspace-1", "processing-runs", "run-1"]],
    ["POST", "workspaces/workspace-1/questions", ["workspaces", "workspace-1", "questions"]],
    ["GET", "workspaces/workspace-1/citations/citation-1/content?notebook_id=notebook-1", ["workspaces", "workspace-1", "citations", "citation-1", "content"]],
    ["POST", "workspaces/workspace-1/studio/reports", ["workspaces", "workspace-1", "studio", "reports"]],
    ["GET", "workspaces/workspace-1/studio/outputs?notebook_id=notebook-1", ["workspaces", "workspace-1", "studio", "outputs"]],
    ["POST", "backups", ["backups"]],
    ["GET", "backups?workspace_id=workspace-1", ["backups"]],
    ["GET", "backups/backup-1", ["backups", "backup-1"]],
    ["POST", "backups/backup-1/restore-previews", ["backups", "backup-1", "restore-previews"]],
    ["GET", "restore-requests/restore-1", ["restore-requests", "restore-1"]],
    ["POST", "restore-requests/restore-1/execute", ["restore-requests", "restore-1", "execute"]],
    ["POST", "restore-requests/restore-1/cancel", ["restore-requests", "restore-1", "cancel"]],
  ];
  for (const [method, relative, segments] of cases) {
    const sourceUpload = method === "POST" && relative.endsWith("/sources");
    const request = new Request(`https://app.example.com/api/v1/${relative}`, {
      method, headers: { ...bearer, "Content-Type": sourceUpload ? "application/pdf" : "application/json" },
      body: method === "POST" ? (sourceUpload ? "%PDF-1.4" : "{}") : undefined,
    });
    assert.equal((await proxy(request, segments)).status, 200, `${method} ${relative}`);
  }
  const acceptedCalls = captured.length;
  for (const [request, segments, status] of [
    [new Request("https://app.example.com/api/v1/session"), ["session"], 401],
    [new Request("https://app.example.com/api/v1/session", { headers: { Authorization: "Basic opaque" } }), ["session"], 401],
    [new Request("https://app.example.com/api/v1/session", { headers: { Authorization: "Bearer short" } }), ["session"], 401],
    [new Request("https://app.example.com/api/v1/session", { headers: { Authorization: "Bearer opaque-native-credential", Cookie: "x=y" } }), ["session"], 400],
    [new Request("https://app.example.com/api/v1/admin", { headers: bearer }), ["admin"], 404],
    [new Request("https://app.example.com/api/v1/session", { method: "POST", headers: bearer }), ["session"], 405],
    [new Request("https://app.example.com/api/v1/backups?workspace_id=workspace-1&extra=x", { headers: bearer }), ["backups"], 404],
  ]) {
    assert.equal((await proxy(request, segments)).status, status);
  }
  assert.equal(captured.length, acceptedCalls);
});

test("Native BFF permits exact TXT upload and original-text Citation without relaxing other media", async () => {
  const { createNativeBffProxy } = await import("../../apps/web/lib/bff-api-proxy.js");
  const calls = [];
  const proxy = createNativeBffProxy({
    baseUrl: new URL("https://api.example.com"),
    fetchImpl: async (url, init) => {
      calls.push({ url: String(url), type: init.headers.get("content-type") });
      return String(url).endsWith("/sources")
        ? Response.json({ data: {}, meta: {} }, { status: 202 })
        : new Response("Original TXT fact", { headers: { "Content-Type": "text/plain; charset=utf-8" } });
    },
  });
  const bearer = { Authorization: "Bearer opaque-native-credential" };
  const upload = await proxy(new Request("https://app.example.com/api/v1/workspaces/workspace-1/sources", {
    method: "POST", headers: { ...bearer, "Content-Type": "text/plain", "X-Source-Filename": "notes.txt" },
    body: "Original TXT fact",
  }), ["workspaces", "workspace-1", "sources"]);
  const citation = await proxy(new Request(
    "https://app.example.com/api/v1/workspaces/workspace-1/citations/citation-1/content?notebook_id=notebook-1",
    { headers: bearer },
  ), ["workspaces", "workspace-1", "citations", "citation-1", "content"]);
  assert.equal(upload.status, 202);
  assert.equal(citation.status, 200);
  assert.equal(citation.headers.get("content-type"), "text/plain; charset=utf-8");
  assert.equal(await citation.text(), "Original TXT fact");
  assert.equal(calls.length, 2);
  const unsupported = await proxy(new Request("https://app.example.com/api/v1/workspaces/workspace-1/sources", {
    method: "POST", headers: { ...bearer, "Content-Type": "application/msword" }, body: "a,b",
  }), ["workspaces", "workspace-1", "sources"]);
  assert.equal(unsupported.status, 415);
  assert.equal(calls.length, 2);
});

test("Native BFF forwards registered Markdown and CSV upload media exactly", async () => {
  const { createNativeBffProxy } = await import("../../apps/web/lib/bff-api-proxy.js");
  const seen = [];
  const proxy = createNativeBffProxy({
    baseUrl: new URL("https://api.example.com"),
    fetchImpl: async (_url, init) => {
      seen.push(init.headers.get("content-type"));
      return Response.json({ data: {}, meta: {} }, { status: 202 });
    },
  });
  for (const [filename, mime] of [["notes.md", "text/markdown"], ["notes.csv", "text/csv"]]) {
    const response = await proxy(new Request("https://app.example.com/api/v1/workspaces/workspace-1/sources", {
      method: "POST",
      headers: {
        Authorization: "Bearer opaque-native-credential", "Content-Type": mime,
        "X-Source-Filename": filename,
      },
      body: "ORANGE-COMPASS-42,active",
    }), ["workspaces", "workspace-1", "sources"]);
    assert.equal(response.status, 202);
  }
  assert.deepEqual(seen, ["text/markdown", "text/csv"]);
});

test("Native BFF는 Set-Cookie·redirect·oversize·Credential 반사를 fail-close한다", async () => {
  const { createNativeBffProxy } = await import("../../apps/web/lib/bff-api-proxy.js");
  assert.equal(typeof createNativeBffProxy, "function");
  const request = () => new Request("https://app.example.com/api/v1/session", {
    headers: { Authorization: "Bearer opaque-native-credential" },
  });
  for (const upstream of [
    new Response("", { status: 302, headers: { Location: "https://internal.example/private" } }),
    Response.json({ data: {} }, { headers: { "Set-Cookie": "secret=value" } }),
    Response.json({ data: { reflected: "opaque-native-credential" } }),
    new Response("x".repeat(131_073), { headers: { "Content-Type": "application/json" } }),
    new Response("not-json", { headers: { "Content-Type": "text/plain" } }),
    Response.json({ data: {} }, { headers: { "X-Trace-Id": "opaque-native-credential" } }),
  ]) {
    const response = await createNativeBffProxy({
      baseUrl: new URL("https://api.example.com"), fetchImpl: async () => upstream,
    })(request(), ["session"]);
    assert.equal(response.status, 502);
    const text = await response.text();
    assert.doesNotMatch(text, /opaque-native-credential|internal\.example|secret=value/);
    assert.equal(response.headers.has("set-cookie"), false);
    assert.equal(response.headers.has("location"), false);
  }

  let cookieLoginCalls = 0;
  const cookieLogin = await createNativeBffProxy({
    baseUrl: new URL("https://api.example.com"),
    fetchImpl: async () => { cookieLoginCalls += 1; return Response.json({ data: {} }); },
  })(new Request("https://app.example.com/api/v1/auth/native/login", {
    method: "POST", headers: { Cookie: "session=blocked", "Content-Type": "application/json" }, body: "{}",
  }), ["auth", "native", "login"]);
  assert.equal(cookieLogin.status, 400);
  assert.equal(cookieLoginCalls, 0);
});

test("Native Recovery JSON은 1MiB, 일반 JSON은 128KiB 응답 상한을 적용한다", async () => {
  const { createNativeBffProxy } = await import("../../apps/web/lib/bff-api-proxy.js");
  const payload = JSON.stringify({ data: "x".repeat(200_000) });
  const fetchImpl = async () => new Response(payload, { headers: { "Content-Type": "application/json" } });
  const bearer = { Authorization: "Bearer opaque-native-credential" };
  const recovery = await createNativeBffProxy({ baseUrl: new URL("https://api.example.com"), fetchImpl })(
    new Request("https://app.example.com/api/v1/backups?workspace_id=workspace-1", { headers: bearer }), ["backups"],
  );
  const ordinary = await createNativeBffProxy({ baseUrl: new URL("https://api.example.com"), fetchImpl })(
    new Request("https://app.example.com/api/v1/session", { headers: bearer }), ["session"],
  );
  assert.deepEqual([recovery.status, ordinary.status], [200, 502]);
  assert.equal(recovery.headers.get("content-length"), String(Buffer.byteLength(payload)));
  assert.equal(recovery.headers.has("transfer-encoding"), false);

  const tooLarge = JSON.stringify({ data: "x".repeat(1024 * 1024) });
  const rejected = await createNativeBffProxy({
    baseUrl: new URL("https://api.example.com"),
    fetchImpl: async () => new Response(tooLarge, { headers: { "Content-Type": "application/json" } }),
  })(new Request("https://app.example.com/api/v1/backups?workspace_id=workspace-1", { headers: bearer }), ["backups"]);
  assert.equal(rejected.status, 502);
});

test("Native media type은 parameter 제거 후 exact JSON/PDF만 허용하고 framing을 계산한다", async () => {
  const { createNativeBffProxy } = await import("../../apps/web/lib/bff-api-proxy.js");
  const calls = [];
  const proxy = createNativeBffProxy({
    baseUrl: new URL("https://api.example.com"),
    fetchImpl: async (_url, init) => {
      calls.push(init);
      return new Response(JSON.stringify({ data: {} }), {
        headers: { "Content-Type": "application/json; charset=utf-8", "Transfer-Encoding": "chunked" },
      });
    },
  });
  const login = await proxy(new Request("https://app.example.com/api/v1/auth/native/login", {
    method: "POST", headers: { "Content-Type": "application/json; charset=utf-8" }, body: JSON.stringify({ login_id: "user", password: "sensitive-login-value" }),
  }), ["auth", "native", "login"]);
  assert.equal(login.status, 200);
  assert.equal(login.headers.get("content-type"), "application/json; charset=utf-8");
  assert.equal(login.headers.get("content-length"), String(Buffer.byteLength(JSON.stringify({ data: {} }))));
  assert.equal(login.headers.has("transfer-encoding"), false);

  let invalidCalls = 0;
  const invalid = await createNativeBffProxy({
    baseUrl: new URL("https://api.example.com"),
    fetchImpl: async () => { invalidCalls += 1; return Response.json({ data: {} }); },
  })(new Request("https://app.example.com/api/v1/auth/native/login", {
    method: "POST", headers: { "Content-Type": "application/jsonx" }, body: JSON.stringify({ password: "sensitive-login-value" }),
  }), ["auth", "native", "login"]);
  assert.deepEqual([invalid.status, invalidCalls], [415, 0]);

  const reflected = await createNativeBffProxy({
    baseUrl: new URL("https://api.example.com"),
    fetchImpl: async () => new Response(JSON.stringify({ error: "sensitive-login-value" }), { headers: { "Content-Type": "application/json; charset=utf-8" } }),
  })(new Request("https://app.example.com/api/v1/auth/native/login", {
    method: "POST", headers: { "Content-Type": "application/json; charset=utf-8" }, body: JSON.stringify({ password: "sensitive-login-value" }),
  }), ["auth", "native", "login"]);
  assert.equal(reflected.status, 502);
});

test("public /api/v1 Route Handler는 Native proxy를 실행해 login non-404·Session 401·Cookie upstream0을 보장한다", async () => {
  const route = await import("../../apps/web/app/api/v1/[...path]/route.js");
  const originalBase = process.env.DAON_API_INTERNAL_URL;
  const originalGateway = process.env.DAON_PUBLIC_GATEWAY_URL;
  const originalProfile = process.env.DAON_RUNTIME_PROFILE;
  const originalFetch = globalThis.fetch;
  let calls = 0;
  try {
    process.env.DAON_API_INTERNAL_URL = "https://api.example.com";
    process.env.DAON_PUBLIC_GATEWAY_URL = "https://app.example.com";
    process.env.DAON_RUNTIME_PROFILE = "production";
    globalThis.fetch = async () => {
      calls += 1;
      return Response.json({ error: { code: "INPUT_INVALID", message: "safe" } }, { status: 422 });
    };
    const login = await route.POST(new Request("https://app.example.com/api/v1/auth/native/login", {
      method: "POST", headers: { "Content-Type": "application/json" }, body: "{}",
    }), { params: Promise.resolve({ path: ["auth", "native", "login"] }) });
    const session = await route.GET(new Request("https://app.example.com/api/v1/session"), {
      params: Promise.resolve({ path: ["session"] }),
    });
    const cookie = await route.GET(new Request("https://app.example.com/api/v1/session", {
      headers: { Authorization: "Bearer opaque-native-credential", Cookie: "x=y" },
    }), { params: Promise.resolve({ path: ["session"] }) });
    assert.equal(login.status, 422);
    assert.equal(session.status, 401);
    assert.equal(cookie.status, 400);
    assert.equal(calls, 1);
  } finally {
    globalThis.fetch = originalFetch;
    if (originalBase === undefined) delete process.env.DAON_API_INTERNAL_URL; else process.env.DAON_API_INTERNAL_URL = originalBase;
    if (originalGateway === undefined) delete process.env.DAON_PUBLIC_GATEWAY_URL; else process.env.DAON_PUBLIC_GATEWAY_URL = originalGateway;
    if (originalProfile === undefined) delete process.env.DAON_RUNTIME_PROFILE; else process.env.DAON_RUNTIME_PROFILE = originalProfile;
  }
});

test("BFF internal destination is server-only, fixed and profile constrained", () => {
  assert.throws(() => parseInternalApiBase("http://api.internal:8000", "production"), BffConfigurationError);
  assert.equal(parseInternalApiBase("http://api:8000", "production").origin, "http://api:8000");
  assert.equal(parseInternalApiBase("http://api:8000", "wsl_http_qa").origin, "http://api:8000");
  assert.throws(() => parseInternalApiBase("https://user:pass@api.example.com", "production"), BffConfigurationError);
  assert.throws(() => parseInternalApiBase("https://api.example.com/variable/path", "production"), BffConfigurationError);
  assert.equal(parseInternalApiBase("https://api.example.com", "production").origin, "https://api.example.com");
});

test("BFF forwards only approved method path query and headers", async () => {
  let captured;
  const proxy = createBffProxy({
    baseUrl: new URL("https://api.example.com"),
    fetchImpl: async (url, init) => {
      captured = { url: String(url), init };
      return new Response(JSON.stringify({ data: { status: "ok" }, meta: {} }), {
        status: 200,
        headers: {
          "Content-Type": "application/json",
          "X-Trace-Id": "trace-bff-001",
          "Server": "internal-banner",
          "Location": "https://api.example.com/private",
        },
      });
    },
  });
  const response = await proxy(
    new Request("https://app.example.com/bff/api/session?ignored=value", {
      headers: {
        Cookie: "__Host-daon_session=opaque",
        Host: "evil.example",
        Forwarded: "for=10.0.0.1",
        "X-Tenant-Id": "tenant-foreign",
        "X-Role": "organization_admin",
        "X-Trace-Id": "trace-bff-001",
      },
    }),
    ["session"],
  );
  assert.equal(captured.url, "https://api.example.com/api/v1/session");
  assert.equal(captured.init.redirect, "manual");
  assert.equal(captured.init.headers.get("cookie"), "__Host-daon_session=opaque");
  assert.equal(captured.init.headers.has("host"), false);
  assert.equal(captured.init.headers.has("forwarded"), false);
  assert.equal(captured.init.headers.has("x-tenant-id"), false);
  assert.equal(captured.init.headers.has("x-role"), false);
  assert.equal(response.headers.has("server"), false);
  assert.equal(response.headers.has("location"), false);
});

test("BFF rejects unapproved route method redirect and connection failures safely", async () => {
  const noFetch = createBffProxy({
    baseUrl: new URL("https://api.example.com"),
    fetchImpl: async () => { throw new TypeError("connect api.internal"); },
  });
  const disallowed = await noFetch(
    new Request("https://app.example.com/bff/api/admin", { method: "GET" }), ["admin"]
  );
  assert.equal(disallowed.status, 404);
  const method = await noFetch(
    new Request("https://app.example.com/bff/api/session", { method: "DELETE" }), ["session"]
  );
  assert.equal(method.status, 405);
  const failed = await noFetch(
    new Request("https://app.example.com/bff/api/session", { method: "GET" }), ["session"]
  );
  assert.equal(failed.status, 503);
  const failedBody = await failed.text();
  assert.equal(JSON.parse(failedBody).error.retryable, true);
  assert.doesNotMatch(failedBody, /api\.internal/i);

  const redirect = createBffProxy({
    baseUrl: new URL("https://api.example.com"),
    fetchImpl: async () => new Response(null, {
      status: 302, headers: { Location: "http://internal.example/private" },
    }),
  });
  const redirected = await redirect(
    new Request("https://app.example.com/bff/api/session"), ["session"]
  );
  assert.equal(redirected.status, 502);
  assert.equal(redirected.headers.has("location"), false);
});

test("BFF forwards only the single bounded Daon session cookie", async () => {
  let forwardedCookie;
  const proxy = createBffProxy({
    baseUrl: new URL("https://api.example.com"),
    fetchImpl: async (_url, init) => {
      forwardedCookie = init.headers.get("cookie");
      return Response.json({ data: { status: "ok" }, meta: {} });
    },
  });
  const response = await proxy(new Request("https://app.example.com/bff/api/session", {
    headers: { Cookie: "analytics=secret-other; __Host-daon_session=opaque-session; preference=private" },
  }), ["session"]);
  assert.equal(response.status, 200);
  assert.equal(forwardedCookie, "__Host-daon_session=opaque-session");

  for (const cookie of [
    "__Host-daon_session=one; __Host-daon_session=two",
    `__Host-daon_session=${"x".repeat(4097)}`,
  ]) {
    let calls = 0;
    const rejectingProxy = createBffProxy({
      baseUrl: new URL("https://api.example.com"),
      fetchImpl: async () => { calls += 1; return new Response(); },
    });
    const rejected = await rejectingProxy(new Request("https://app.example.com/bff/api/session", {
      headers: { Cookie: cookie },
    }), ["session"]);
    assert.equal(rejected.status, 400);
    assert.equal((await rejected.json()).error.code, "INVALID_SESSION_COOKIE");
    assert.equal(calls, 0);
  }

  let malformedCalls = 0;
  const malformedHeaders = {
    get(name) {
      if (name.toLowerCase() === "cookie") return "__Host-daon_session=opaque\r\ninjected=value";
      return null;
    },
    *[Symbol.iterator]() {
      yield ["cookie", "__Host-daon_session=opaque\r\ninjected=value"];
    },
  };
  const malformed = await createBffProxy({
    baseUrl: new URL("https://api.example.com"),
    fetchImpl: async () => { malformedCalls += 1; return new Response(); },
  })({
    method: "GET",
    url: "https://app.example.com/bff/api/session",
    headers: malformedHeaders,
    signal: new AbortController().signal,
  }, ["session"]);
  assert.equal(malformed.status, 400);
  assert.equal(malformedCalls, 0);
});

test("BFF write requests fail closed unless Origin and Fetch Metadata are same-origin", async () => {
  let calls = 0;
  const proxy = createBffProxy({
    baseUrl: new URL("https://api.example.com"),
    fetchImpl: async () => { calls += 1; return Response.json({ data: { allowed: true }, meta: {} }); },
  });
  const writeUrl = "https://app.example.com/bff/api/workspaces/workspace-001/authorization/evaluations";
  for (const headers of [
    {},
    { Origin: "null" },
    { Origin: "https://evil.example.com" },
    { Origin: "https://app.example.com:444" },
    { Origin: "https://app.example.com, https://evil.example.com" },
    { Origin: "https://app.example.com", "Sec-Fetch-Site": "cross-site" },
  ]) {
    const rejected = await proxy(new Request(writeUrl, {
      method: "POST",
      headers: { ...headers, Cookie: "__Host-daon_session=opaque", "Content-Type": "application/json" },
      body: "{}",
    }), ["workspaces", "workspace-001", "authorization", "evaluations"]);
    assert.equal(rejected.status, 403);
    const body = await rejected.text();
    assert.equal(JSON.parse(body).error.code, "CSRF_VALIDATION_FAILED");
    assert.doesNotMatch(body, /opaque/);
  }
  assert.equal(calls, 0);

  const accepted = await proxy(new Request(writeUrl, {
    method: "POST",
    headers: {
      Origin: "https://app.example.com",
      "Sec-Fetch-Site": "same-origin",
      Cookie: "other=private; __Host-daon_session=opaque",
      "Content-Type": "application/json",
    },
    body: JSON.stringify({ action: "view", requested_permissions: [] }),
  }), ["workspaces", "workspace-001", "authorization", "evaluations"]);
  assert.equal(accepted.status, 200);
  assert.equal(calls, 1);
});

test("BFF client abort propagates to the upstream fetch signal", async () => {
  const controller = new AbortController();
  let upstreamAborted = false;
  const proxy = createBffProxy({
    baseUrl: new URL("https://api.example.com"),
    timeoutMs: 5_000,
    fetchImpl: async (_url, init) => new Promise((_resolve, reject) => {
      init.signal.addEventListener("abort", () => {
        upstreamAborted = true;
        reject(init.signal.reason);
      }, { once: true });
      controller.abort();
    }),
  });
  const response = await proxy(new Request("https://app.example.com/bff/api/session", {
    signal: controller.signal,
  }), ["session"]);
  assert.equal(response.status, 499);
  assert.equal((await response.json()).error.code, "CLIENT_REQUEST_ABORTED");
  assert.equal(upstreamAborted, true);
});

test("BFF classifies request and response body failures without exposing raw errors", async () => {
  const requestFailureProxy = createBffProxy({
    baseUrl: new URL("https://api.example.com"),
    fetchImpl: async () => { throw new Error("must not fetch"); },
  });
  const failedRequest = await requestFailureProxy({
    method: "POST",
    url: "https://app.example.com/bff/api/access-decisions",
    headers: new Headers({ Origin: "https://app.example.com" }),
    signal: new AbortController().signal,
    async arrayBuffer() { throw new Error("raw request body secret"); },
  }, ["access-decisions"]);
  assert.equal(failedRequest.status, 400);
  const requestText = await failedRequest.text();
  assert.equal(JSON.parse(requestText).error.code, "INVALID_REQUEST_BODY");
  assert.doesNotMatch(requestText, /raw request body secret/);

  const hangingRequestProxy = createBffProxy({
    baseUrl: new URL("https://api.example.com"),
    timeoutMs: 20,
    fetchImpl: async () => { throw new Error("must not fetch"); },
  });
  const timedOutRequest = await hangingRequestProxy({
    method: "POST",
    url: "https://app.example.com/bff/api/access-decisions",
    headers: new Headers({ Origin: "https://app.example.com" }),
    signal: new AbortController().signal,
    async arrayBuffer() { return new Promise(() => {}); },
  }, ["access-decisions"]);
  assert.equal(timedOutRequest.status, 504);
  assert.equal((await timedOutRequest.json()).error.code, "GATEWAY_TIMEOUT");

  const requestAbortController = new AbortController();
  let requestAbortFetches = 0;
  const abortedRequest = await createBffProxy({
    baseUrl: new URL("https://api.example.com"),
    fetchImpl: async () => { requestAbortFetches += 1; return new Response(); },
  })({
    method: "POST",
    url: "https://app.example.com/bff/api/access-decisions",
    headers: new Headers({ Origin: "https://app.example.com" }),
    signal: requestAbortController.signal,
    async arrayBuffer() {
      requestAbortController.abort();
      return new Promise(() => {});
    },
  }, ["access-decisions"]);
  assert.equal(abortedRequest.status, 499);
  assert.equal((await abortedRequest.json()).error.code, "CLIENT_REQUEST_ABORTED");
  assert.equal(requestAbortFetches, 0);

  let responseBodyCanceled = false;
  const responseTimeoutProxy = createBffProxy({
    baseUrl: new URL("https://api.example.com"),
    timeoutMs: 20,
    fetchImpl: async () => ({
      status: 200,
      headers: new Headers({ "Content-Type": "application/json" }),
      body: { async cancel() { responseBodyCanceled = true; } },
      arrayBuffer: async () => new Promise(() => {}),
    }),
  });
  const timedOut = await responseTimeoutProxy(new Request("https://app.example.com/bff/api/session"), ["session"]);
  assert.equal(timedOut.status, 504);
  assert.equal((await timedOut.json()).error.code, "GATEWAY_TIMEOUT");
  assert.equal(responseBodyCanceled, true);

  const responseAbortController = new AbortController();
  let abortedResponseBodyCanceled = false;
  const abortedResponse = await createBffProxy({
    baseUrl: new URL("https://api.example.com"),
    fetchImpl: async () => ({
      status: 200,
      headers: new Headers(),
      body: { async cancel() { abortedResponseBodyCanceled = true; } },
      async arrayBuffer() {
        responseAbortController.abort();
        return new Promise(() => {});
      },
    }),
  })(new Request("https://app.example.com/bff/api/session", {
    signal: responseAbortController.signal,
  }), ["session"]);
  assert.equal(abortedResponse.status, 499);
  assert.equal((await abortedResponse.json()).error.code, "CLIENT_REQUEST_ABORTED");
  assert.equal(abortedResponseBodyCanceled, true);

  const invalidResponseProxy = createBffProxy({
    baseUrl: new URL("https://api.example.com"),
    fetchImpl: async () => ({
      status: 200,
      headers: new Headers(),
      body: null,
      async arrayBuffer() { throw new Error("raw upstream body secret"); },
    }),
  });
  const invalidResponse = await invalidResponseProxy(
    new Request("https://app.example.com/bff/api/session"), ["session"],
  );
  const invalidResponseText = await invalidResponse.text();
  assert.equal(invalidResponse.status, 502);
  assert.equal(JSON.parse(invalidResponseText).error.code, "UPSTREAM_RESPONSE_INVALID");
  assert.doesNotMatch(invalidResponseText, /raw upstream body secret/);
});

test("BFF route configuration and unexpected errors use unique header-matched traces", async () => {
  const route = await import("../../apps/web/app/bff/api/[...path]/route.js");
  const originalBase = process.env.DAON_API_INTERNAL_URL;
  const originalGateway = process.env.DAON_PUBLIC_GATEWAY_URL;
  const originalProfile = process.env.DAON_RUNTIME_PROFILE;
  try {
    delete process.env.DAON_API_INTERNAL_URL;
    process.env.DAON_RUNTIME_PROFILE = "production";
    const fixedClientTrace = { "X-Trace-Id": "trace-client-reused" };
    const first = await route.GET(new Request("https://app.example.com/bff/api/session", { headers: fixedClientTrace }), { params: Promise.resolve({ path: ["session"] }) });
    const second = await route.GET(new Request("https://app.example.com/bff/api/session", { headers: fixedClientTrace }), { params: Promise.resolve({ path: ["session"] }) });
    const firstBody = await first.json();
    const secondBody = await second.json();
    assert.equal(first.headers.get("x-trace-id"), firstBody.error.trace_id);
    assert.equal(second.headers.get("x-trace-id"), secondBody.error.trace_id);
    assert.notEqual(firstBody.error.trace_id, secondBody.error.trace_id);
    assert.notEqual(firstBody.error.trace_id, "trace-client-reused");

    process.env.DAON_API_INTERNAL_URL = "https://api.example.com";
    process.env.DAON_PUBLIC_GATEWAY_URL = "https://app.example.com";
    const unexpected = await route.GET(new Request("https://app.example.com/bff/api/session"), {
      params: Promise.reject(new Error("internal route secret")),
    });
    const unexpectedText = await unexpected.text();
    assert.equal(unexpected.status, 500);
    assert.equal(JSON.parse(unexpectedText).error.code, "GATEWAY_UNEXPECTED_ERROR");
    assert.equal(unexpected.headers.get("x-trace-id"), JSON.parse(unexpectedText).error.trace_id);
    assert.doesNotMatch(unexpectedText, /internal route secret/);
  } finally {
    if (originalBase === undefined) delete process.env.DAON_API_INTERNAL_URL;
    else process.env.DAON_API_INTERNAL_URL = originalBase;
    if (originalGateway === undefined) delete process.env.DAON_PUBLIC_GATEWAY_URL;
    else process.env.DAON_PUBLIC_GATEWAY_URL = originalGateway;
    if (originalProfile === undefined) delete process.env.DAON_RUNTIME_PROFILE;
    else process.env.DAON_RUNTIME_PROFILE = originalProfile;
  }
});

test("BFF removes client abort listeners and clears its timeout after success", async () => {
  const controller = new AbortController();
  const signal = controller.signal;
  const originalAdd = signal.addEventListener.bind(signal);
  const originalRemove = signal.removeEventListener.bind(signal);
  let clientAdds = 0;
  let clientRemoves = 0;
  signal.addEventListener = (...args) => { clientAdds += 1; return originalAdd(...args); };
  signal.removeEventListener = (...args) => { clientRemoves += 1; return originalRemove(...args); };
  let upstreamAbortEvents = 0;
  const proxy = createBffProxy({
    baseUrl: new URL("https://api.example.com"),
    timeoutMs: 20,
    fetchImpl: async (_url, init) => {
      init.signal.addEventListener("abort", () => { upstreamAbortEvents += 1; }, { once: true });
      return Response.json({ data: { status: "ok" }, meta: {} });
    },
  });
  const response = await proxy({
    method: "GET",
    url: "https://app.example.com/bff/api/session",
    headers: new Headers(),
    signal,
  }, ["session"]);
  assert.equal(response.status, 200);
  await new Promise((resolve) => setTimeout(resolve, 40));
  assert.equal(clientAdds, 1);
  assert.equal(clientRemoves, 1);
  assert.equal(upstreamAbortEvents, 0);
});

test("BFF exposes only approved Notification and Inbox paths with same-origin CSRF", async () => {
  const captured = [];
  const proxy = createBffProxy({
    baseUrl: new URL("https://api.example.com"),
    fetchImpl: async (url, init) => {
      captured.push({ url: String(url), method: init.method });
      return Response.json({ data: { items: [], unread_count: 0, next_cursor: null } }, {
        headers: { ETag: '"notification-v1"' },
      });
    },
  });
  const list = await proxy(new Request(
    "https://app.example.com/bff/api/notifications?limit=20&filter=state:unread&search=run",
  ), ["notifications"]);
  const detail = await proxy(new Request(
    "https://app.example.com/bff/api/notifications/notification-001",
  ), ["notifications", "notification-001"]);
  const read = await proxy(new Request(
    "https://app.example.com/bff/api/notifications/notification-001",
    {
      method: "PATCH",
      headers: {
        Origin: "https://app.example.com",
        "Sec-Fetch-Site": "same-origin",
        "Content-Type": "application/json",
        "If-Match": '"notification-v1"',
        "Idempotency-Key": "idem-notification-read-001",
      },
      body: JSON.stringify({ state: "read" }),
    },
  ), ["notifications", "notification-001"]);
  const inbox = await proxy(new Request(
    "https://app.example.com/bff/api/inbox?limit=20",
  ), ["inbox"]);
  assert.deepEqual([list.status, detail.status, read.status, inbox.status], [200, 200, 200, 200]);
  assert.deepEqual(captured, [
    { url: "https://api.example.com/api/v1/notifications?limit=20&filter=state%3Aunread&search=run", method: "GET" },
    { url: "https://api.example.com/api/v1/notifications/notification-001", method: "GET" },
    { url: "https://api.example.com/api/v1/notifications/notification-001", method: "PATCH" },
    { url: "https://api.example.com/api/v1/inbox?limit=20", method: "GET" },
  ]);
  assert.equal(read.headers.get("etag"), '"notification-v1"');

  let crossOriginCalls = 0;
  const rejected = await createBffProxy({
    baseUrl: new URL("https://api.example.com"),
    fetchImpl: async () => { crossOriginCalls += 1; return new Response(); },
  })(new Request("https://app.example.com/bff/api/notifications/notification-001", {
    method: "PATCH",
    headers: { Origin: "https://evil.example", "Content-Type": "application/json" },
    body: JSON.stringify({ state: "read" }),
  }), ["notifications", "notification-001"]);
  assert.equal(rejected.status, 403);
  assert.equal(crossOriginCalls, 0);
});

async function localQuestionServer(t, handler) {
  const server = createServer(handler);
  server.listen(0, '127.0.0.1');
  await once(server, 'listening');
  t.after(async () => {
    server.closeAllConnections();
    await new Promise(resolve => server.close(resolve));
  });
  return new URL(`http://127.0.0.1:${server.address().port}`);
}

function localQuestionRequest(body = '{}', signal) {
  return new Request('https://app.example.com/bff/api/workspaces/workspace-a/questions', {
    method: 'POST', signal, body,
    headers: { Origin: 'https://app.example.com', 'Content-Type': 'application/json',
      Cookie: '__Host-daon_session=opaque; unrelated=not-forwarded' },
  });
}

test('BFF native 질문은 실제 지연 headers/body와 압축을 읽고 일반 fetch는 유지한다', { timeout: 4000 }, async t => {
  const seen = [], timeouts = [];
  const baseUrl = await localQuestionServer(t, async (request, response) => {
    const chunks = [];
    for await (const chunk of request) chunks.push(chunk);
    const mode = JSON.parse(Buffer.concat(chunks).toString()).mode;
    seen.push({ method: request.method, path: request.url, cookie: request.headers.cookie });
    await new Promise(resolve => setTimeout(resolve, 20));
    if (mode === 'empty') { response.writeHead(204); response.end(); return; }
    const payload = Buffer.from(JSON.stringify({ data: { answer: '지연된 응답' }, meta: {} }));
    const bytes = mode === 'gzip' ? gzipSync(payload) : mode === 'deflate' ? deflateSync(payload)
      : mode === 'br' ? brotliCompressSync(payload) : payload;
    response.writeHead(200, { 'Content-Type': 'application/json',
      ...(mode === 'identity' ? {} : { 'Content-Encoding': mode }),
      'Set-Cookie': '__Host-daon_session=rotated; Path=/; Secure; HttpOnly', 'X-Trace-Id': 'trace-native' });
    response.flushHeaders();
    response.write(bytes.subarray(0, 2));
    await new Promise(resolve => setTimeout(resolve, 20));
    response.end(bytes.subarray(2));
  });
  const observe = ({ request }) => {
    if (request.getHeader('host') === baseUrl.host) request.once('response', () => timeouts.push(request.socket.timeout));
  };
  channel('http.client.request.start').subscribe(observe);
  t.after(() => channel('http.client.request.start').unsubscribe(observe));
  const priorFetch = globalThis.fetch, fetchCalls = [];
  globalThis.fetch = async url => { fetchCalls.push(String(url)); return Response.json({ ordinary: true }, { status: 202 }); };
  t.after(() => { globalThis.fetch = priorFetch; });
  const proxy = createBffProxy({ baseUrl, timeoutMs: 5 });
  for (const mode of ['identity', 'gzip', 'deflate', 'br', 'empty']) {
    const result = await proxy(localQuestionRequest(JSON.stringify({ mode })), ['workspaces', 'workspace-a', 'questions']);
    assert.equal(result.status, mode === 'empty' ? 204 : 200);
    if (mode === 'empty') assert.equal(await result.text(), '');
    else {
      assert.equal((await result.json()).data.answer, '지연된 응답');
      assert.equal(result.headers.get('set-cookie'), '__Host-daon_session=rotated; Path=/; Secure; HttpOnly');
      assert.equal(result.headers.has('content-encoding'), false);
      assert.equal(result.headers.has('content-length'), false);
      assert.equal(result.headers.get('x-trace-id'), 'trace-native');
    }
  }
  assert.deepEqual(timeouts, [0, 0, 0, 0, 0]);
  assert.equal(seen.length, 5);
  assert.ok(seen.every(value => value.method === 'POST'
    && value.path === '/api/v1/workspaces/workspace-a/questions' && value.cookie === '__Host-daon_session=opaque'));
  assert.equal((await proxy(new Request('https://app.example.com/bff/api/session'), ['session'])).status, 202);
  assert.equal((await proxy(localQuestionRequest(), ['workspaces', 'workspace-a', 'questions', 'authorization'])).status, 202);
  assert.equal(fetchCalls.length, 2);
  const injected = createBffProxy({ baseUrl, fetchImpl: async () => Response.json({ injected: true }, { status: 201 }) });
  assert.equal((await injected(localQuestionRequest(), ['workspaces', 'workspace-a', 'questions'])).status, 201);
});

test('BFF native 질문 client abort는 headers/body 대기 socket을 닫고 499로 정리한다', { timeout: 4000 }, async t => {
  for (const phase of ['headers', 'body']) {
    let received, closed;
    const ready = new Promise(resolve => { received = resolve; });
    const socketClosed = new Promise(resolve => { closed = resolve; });
    const baseUrl = await localQuestionServer(t, (request, response) => {
      request.socket.once('close', closed);
      if (phase === 'body') { response.writeHead(200, { 'Content-Type': 'application/json' }); response.write('{'); }
      received();
    });
    const proxy = createBffProxy({ baseUrl });
    const controller = new AbortController();
    const pending = proxy(localQuestionRequest('{}', controller.signal), ['workspaces', 'workspace-a', 'questions']);
    await ready;
    // Let the response stream reach the BFF for the body-phase cancellation.
    if (phase === 'body') await new Promise(resolve => setTimeout(resolve, 20));
    controller.abort();
    const result = await pending;
    assert.equal(result.status, 499);
    assert.equal((await result.json()).error.code, 'CLIENT_REQUEST_ABORTED');
    await socketClosed;
  }
});

test('BFF native 질문은 실제 socket 종료를 안전오류로 반환하고 redirect를 추적하지 않는다', { timeout: 4000 }, async t => {
  let redirectsFollowed = 0;
  const baseUrl = await localQuestionServer(t, async (request, response) => {
    if (request.url === '/redirect-target') { redirectsFollowed++; response.end('not allowed'); return; }
    const chunks = []; for await (const chunk of request) chunks.push(chunk);
    const mode = JSON.parse(Buffer.concat(chunks).toString()).mode;
    if (mode === 'redirect') { response.writeHead(302, { Location: '/redirect-target' }); response.end(); }
    else if (mode === 'broken-body') {
      response.writeHead(200, { 'Content-Type': 'application/json', 'Content-Length': '100' });
      response.write('{'); setTimeout(() => response.destroy(), 10);
    } else request.socket.destroy();
  });
  const proxy = createBffProxy({ baseUrl });
  for (const [mode, status, code] of [
    ['closed', 503, 'GATEWAY_UNAVAILABLE'], ['broken-body', 502, 'UPSTREAM_RESPONSE_INVALID'],
    ['redirect', 502, 'UPSTREAM_REDIRECT_REJECTED'],
  ]) {
    const result = await proxy(localQuestionRequest(JSON.stringify({ mode })), ['workspaces', 'workspace-a', 'questions']);
    assert.equal(result.status, status); assert.equal((await result.json()).error.code, code);
    assert.equal(result.headers.has('location'), false);
  }
  assert.equal(redirectsFollowed, 0);
});

test('BFF native 질문은 HTTP 101 upgrade를 503으로 종료하고 upgraded socket을 닫는다', { timeout: 2000 }, async t => {
  const controller = new AbortController();
  let abortTimer, closed;
  const socketClosed = new Promise(resolve => { closed = resolve; });
  const baseUrl = await localQuestionServer(t, (request, response) => {
    request.resume();
    request.socket.once('close', closed);
    response.writeHead(101, { Connection: 'Upgrade', Upgrade: 'fixture-private-protocol' });
    response.flushHeaders();
    // Observation bound only: a stranded helper returns 499 when this fires.
    abortTimer = setTimeout(() => controller.abort(), 100);
  });
  try {
    const proxy = createBffProxy({ baseUrl });
    const result = await proxy(localQuestionRequest('{}', controller.signal), ['workspaces', 'workspace-a', 'questions']);
    assert.equal(result.status, 503);
    assert.equal((await result.json()).error.code, 'GATEWAY_UNAVAILABLE');
    assert.equal(controller.signal.aborted, false);
    assert.equal(result.headers.has('upgrade'), false);
    await socketClosed;
  } finally {
    clearTimeout(abortTimer);
    controller.abort();
  }
});

test('BFF 질문 기본 대기는 timer 미등록이며 지연 응답 뒤 abort listener를 정리한다',async()=>{
  const priorSet=globalThis.setTimeout,priorClear=globalThis.clearTimeout;
  const timers=[],cleared=[];let finish,started;
  const ready=new Promise(resolve=>{started=resolve;});const controller=new AbortController();
  let adds=0,removes=0;
  const signal=controller.signal,add=signal.addEventListener.bind(signal),remove=signal.removeEventListener.bind(signal);
  signal.addEventListener=(...args)=>{if(args[0]==='abort')adds++;return add(...args);};
  signal.removeEventListener=(...args)=>{if(args[0]==='abort')removes++;return remove(...args);};
  globalThis.setTimeout=(fn,ms)=>{const id={fn,ms};timers.push(id);return id;};
  globalThis.clearTimeout=id=>cleared.push(id);
  let pending;
  try{
    const proxy=createBffProxy({baseUrl:new URL('https://api.example.com'),fetchImpl:async()=>{started();return new Promise(resolve=>{finish=resolve;});}});
    const request=new Request('https://app.example.com/bff/api/workspaces/workspace-a/questions',{method:'POST',headers:{Origin:'https://app.example.com'},body:'{}'});
    Object.defineProperty(request,'signal',{value:signal});
    pending=proxy(request,['workspaces','workspace-a','questions']);await ready;
    assert.equal(timers.length,0);
    finish(Response.json({data:{answer:'late fixture'},meta:{}}));
    assert.equal((await pending).status,200);assert.equal(adds,removes);assert.deepEqual(cleared,[]);
  }finally{finish?.(Response.json({}));await pending?.catch(()=>{});globalThis.setTimeout=priorSet;globalThis.clearTimeout=priorClear;}
});

test('BFF 무제한 질문도 client abort는 499이고 upstream과 listener를 정리한다',async()=>{
  let upstream;const controller=new AbortController();let started;
  const ready=new Promise(resolve=>{started=resolve;});
  const proxy=createBffProxy({baseUrl:new URL('https://api.example.com'),questionTimeoutMs:null,fetchImpl:async(_url,init)=>{upstream=init.signal;started();return new Promise(()=>{});}});
  let adds=0,removes=0;const add=controller.signal.addEventListener.bind(controller.signal),remove=controller.signal.removeEventListener.bind(controller.signal);
  controller.signal.addEventListener=(...args)=>{if(args[0]==='abort')adds++;return add(...args);};
  controller.signal.removeEventListener=(...args)=>{if(args[0]==='abort')removes++;return remove(...args);};
  const request=new Request('https://app.example.com/bff/api/workspaces/workspace-a/questions',{method:'POST',headers:{Origin:'https://app.example.com'},body:'{}'});
  Object.defineProperty(request,'signal',{value:controller.signal});
  const result=proxy(request,['workspaces','workspace-a','questions']);
  await ready;controller.abort();const response=await result;
  assert.equal(response.status,499);assert.equal((await response.json()).error.code,'CLIENT_REQUEST_ABORTED');assert.equal(upstream.aborted,true);assert.equal(adds,removes);
});

test('BFF 질문 authorization과 법령 조회는 기존 유한 timer를 유지한다',async()=>{
  const priorSet=globalThis.setTimeout,priorClear=globalThis.clearTimeout;const timers=[];
  globalThis.setTimeout=(fn,ms)=>{timers.push(ms);return{};};globalThis.clearTimeout=()=>{};
  try{
    const proxy=createBffProxy({baseUrl:new URL('https://api.example.com'),fetchImpl:async()=>Response.json({})});
    for(const tail of ['questions/authorization','connectors/mcp-open-law-go-kr/law-search']){
      const path=['workspaces','workspace-a',...tail.split('/')];
      const result=await proxy(new Request('https://app.example.com/bff/api/'+path.join('/'),{method:'POST',headers:{Origin:'https://app.example.com','Content-Type':'application/json',Referer:'https://app.example.com/notebooks/test'},body:'{}'}),path);
      assert.equal(result.status,200);
    }
    assert.deepEqual(timers,[240000,30000]); // WO-K6: 승인 단계에서 GraphRAG(최대 135초)와 LLM 계획·사실 읽기를 함께 기다린다
  }finally{globalThis.setTimeout=priorSet;globalThis.clearTimeout=priorClear;}
});

test('BFF 질문 timeout은 null 또는 유효한 유한값만 허용한다',()=>{
  for(const value of [undefined,null,10])assert.doesNotThrow(()=>createBffProxy({baseUrl:new URL('https://api.example.com'),questionTimeoutMs:value}));
  for(const value of [0,-1,true,false,'100',Infinity,NaN,2147483648])assert.throws(()=>createBffProxy({baseUrl:new URL('https://api.example.com'),questionTimeoutMs:value}),BffConfigurationError);
});

test("BFF는 질문의 명시 유한 예산과 일반 route의 기존 상한을 유지한다", async () => {
  const calls = [];
  const proxy = createBffProxy({
    baseUrl: new URL("https://api.example.com"),
    publicOrigin: new URL("https://app.example.com"),
    timeoutMs: 20,
    questionTimeoutMs: 60,
    fetchImpl: async (_url, init) => {
      calls.push(init.signal);
      await new Promise((resolve) => setTimeout(resolve, 30));
      return new Response(JSON.stringify({ data: {}, meta: {} }), {
        status: 200, headers: { "Content-Type": "application/json" },
      });
    },
  });
  const question = await proxy(new Request("https://app.example.com/bff/api/workspaces/workspace-a/questions", {
    method: "POST", headers: { Origin: "https://app.example.com" }, body: "{}",
  }), ["workspaces", "workspace-a", "questions"]);
  assert.equal(question.status, 200);
  const ordinary = await proxy(new Request("https://app.example.com/bff/api/access-decisions", {
    method: "POST", headers: { Origin: "https://app.example.com" }, body: "{}",
  }), ["access-decisions"]);
  assert.equal(ordinary.status, 504);
  assert.equal((await ordinary.json()).error.code, "GATEWAY_TIMEOUT");
});

test("BFF uses its configured public HTTPS origin behind a reverse proxy", async () => {
  let calls = 0;
  const proxy = createBffProxy({
    baseUrl: new URL("https://api.example.com"),
    publicOrigin: new URL("https://daon2-user.sinsan.kr"),
    fetchImpl: async () => { calls += 1; return Response.json({ data: { status: "ok" }, meta: {} }); },
  });

  const accepted = await proxy(new Request("http://daon-web:3330/bff/api/auth/signup", {
    method: "POST",
    headers: {
      Origin: "https://daon2-user.sinsan.kr",
      "Sec-Fetch-Site": "same-origin",
      "Content-Type": "application/json",
    },
    body: JSON.stringify({ login_id: "test-user", email: "test@example.com", password: "valid-password" }),
  }), ["auth", "signup"]);
  const rejected = await proxy(new Request("http://daon-web:3330/bff/api/auth/signup", {
    method: "POST",
    headers: {
      Origin: "https://untrusted.example",
      "Sec-Fetch-Site": "same-origin",
      "Content-Type": "application/json",
    },
    body: "{}",
  }), ["auth", "signup"]);

  assert.equal(accepted.status, 200);
  assert.equal(rejected.status, 403);
  assert.equal(calls, 1);
});

test("BFF current-session logout requires exact Origin and Referer and forwards only validated proof", async () => {
  const captured = [];
  const proxy = createBffProxy({
    baseUrl: new URL("https://api.example.com"),
    publicOrigin: new URL("https://app.example.com"),
    fetchImpl: async (url, init) => {
      captured.push({ url: String(url), headers: Object.fromEntries(init.headers) });
      return Response.json({ data: { status: "logged_out", replayed: false }, meta: {} }, {
        headers: { "Set-Cookie": "__Host-daon_session=; Path=/; Max-Age=0; HttpOnly; Secure; SameSite=Lax" },
      });
    },
  });
  const accepted = await proxy(new Request("https://app.example.com/bff/api/session/logout", {
    method: "POST",
    headers: {
      Origin: "https://app.example.com",
      Referer: "https://app.example.com/notebooks/notebook-001",
      "Sec-Fetch-Site": "same-origin",
      Cookie: "__Host-daon_session=opaque-session-cookie-value",
      "Content-Type": "application/json",
    },
  }), ["session", "logout"]);
  const missingReferer = await proxy(new Request("https://app.example.com/bff/api/session/logout", {
    method: "POST",
    headers: { Origin: "https://app.example.com", Cookie: "__Host-daon_session=opaque-session-cookie-value", "Content-Type": "application/json" },
  }), ["session", "logout"]);
  const crossOrigin = await proxy(new Request("https://app.example.com/bff/api/session/logout", {
    method: "POST",
    headers: { Origin: "https://evil.example", Referer: "https://evil.example/", Cookie: "__Host-daon_session=opaque-session-cookie-value", "Content-Type": "application/json" },
  }), ["session", "logout"]);

  assert.equal(accepted.status, 200);
  assert.match(accepted.headers.get("set-cookie"), /^__Host-daon_session=/u);
  assert.match(accepted.headers.get("set-cookie"), /Max-Age=0/u);
  assert.match(accepted.headers.get("set-cookie"), /(?:^|;)\s*Secure(?:;|$)/iu);
  assert.deepEqual([missingReferer.status, crossOrigin.status], [403, 403]);
  assert.equal(captured.length, 1);
  assert.equal(captured[0].url, "https://api.example.com/api/v1/session/logout");
  assert.equal(captured[0].headers["x-daon-csrf-origin"], "https://app.example.com");
  assert.equal(captured[0].headers["x-daon-csrf-referer"], "https://app.example.com/notebooks/notebook-001");
  assert.equal("origin" in captured[0].headers, false);
});

test("BFF exposes only bounded Provider settings paths and query", async () => {
  const captured = [];
  const proxy = createBffProxy({
    baseUrl: new URL("https://api.example.com"),
    fetchImpl: async (url, init) => {
      captured.push({ url: String(url), method: init.method });
      return Response.json({ data: {}, meta: {} });
    },
  });
  const getProfiles = await proxy(new Request(
    "https://app.example.com/bff/api/model-profiles?workspace_id=workspace-001&secret=blocked",
  ), ["model-profiles"]);
  const getDeployments = await proxy(new Request(
    "https://app.example.com/bff/api/model-deployments?workspace_id=workspace-001&internal=blocked",
  ), ["model-deployments"]);
  const checkConnection = await proxy(new Request(
    "https://app.example.com/bff/api/model-profiles/UPSTAGE/connection-check?workspace_id=workspace-001&secret=blocked",
  ), ["model-profiles", "UPSTAGE", "connection-check"]);
  const getPolicy = await proxy(new Request(
    "https://app.example.com/bff/api/workspaces/workspace-001/model-policy",
  ), ["workspaces", "workspace-001", "model-policy"]);
  const patchPolicy = await proxy(new Request(
    "https://app.example.com/bff/api/workspaces/workspace-001/model-policy",
    {
      method: "PATCH",
      headers: {
        Origin: "https://app.example.com",
        "Sec-Fetch-Site": "same-origin",
        "Content-Type": "application/json",
        "If-Match": '"policy-v1"',
        "Idempotency-Key": "idem-policy-001",
      },
      body: JSON.stringify({ selected_deployment_ids: [] }),
    },
  ), ["workspaces", "workspace-001", "model-policy"]);
  assert.deepEqual(
    [getProfiles.status, getDeployments.status, checkConnection.status, getPolicy.status, patchPolicy.status],
    [200, 200, 200, 200, 200],
  );
  assert.deepEqual(captured, [
    { url: "https://api.example.com/api/v1/model-profiles?workspace_id=workspace-001", method: "GET" },
    { url: "https://api.example.com/api/v1/model-deployments?workspace_id=workspace-001", method: "GET" },
    { url: "https://api.example.com/api/v1/model-profiles/UPSTAGE/connection-check?workspace_id=workspace-001", method: "GET" },
    { url: "https://api.example.com/api/v1/workspaces/workspace-001/model-policy", method: "GET" },
    { url: "https://api.example.com/api/v1/workspaces/workspace-001/model-policy", method: "PATCH" },
  ]);

  let rejectedCalls = 0;
  const rejectingProxy = createBffProxy({
    baseUrl: new URL("https://api.example.com"),
    fetchImpl: async () => { rejectedCalls += 1; return new Response(); },
  });
  const invalidId = await rejectingProxy(new Request(
    "https://app.example.com/bff/api/workspaces/%2Fetc/model-policy",
  ), ["workspaces", "/etc", "model-policy"]);
  const invalidMethod = await rejectingProxy(new Request(
    "https://app.example.com/bff/api/model-profiles",
    { method: "DELETE", headers: { Origin: "https://app.example.com" } },
  ), ["model-profiles"]);
  assert.equal(invalidId.status, 404);
  assert.equal(invalidMethod.status, 405);
  assert.equal(rejectedCalls, 0);
});

test("BFF exposes safe named connection credential and Workspace model default routes", async () => {
  const captured = [];
  const proxy = createBffProxy({
    baseUrl: new URL("https://api.example.com"),
    fetchImpl: async (url, init) => {
      captured.push({ url: String(url), method: init.method });
      return Response.json({ data: {}, meta: {} }, { headers: { ETag: '"model-defaults-v1"' } });
    },
  });
  const mutationHeaders = {
    Origin: "https://app.example.com",
    "Sec-Fetch-Site": "same-origin",
    "Content-Type": "application/json",
    "Idempotency-Key": "provider-operation-0001",
  };
  const replaced = await proxy(new Request(
    "https://app.example.com/bff/api/admin/provider-connections/upstage-primary/credential",
    { method: "POST", headers: mutationHeaders, body: JSON.stringify({ credential: "fixture-only" }) },
  ), ["admin", "provider-connections", "upstage-primary", "credential"]);
  const removed = await proxy(new Request(
    "https://app.example.com/bff/api/admin/provider-connections/upstage-primary/credential",
    { method: "DELETE", headers: mutationHeaders, body: JSON.stringify({ expected_version: 2 }) },
  ), ["admin", "provider-connections", "upstage-primary", "credential"]);
  const read = await proxy(new Request(
    "https://app.example.com/bff/api/workspaces/workspace-001/model-defaults",
  ), ["workspaces", "workspace-001", "model-defaults"]);
  const saved = await proxy(new Request(
    "https://app.example.com/bff/api/workspaces/workspace-001/model-defaults",
    {
      method: "PATCH",
      headers: { ...mutationHeaders, "If-Match": '"model-defaults-v0"' },
      body: JSON.stringify({ capability: "text_generation" }),
    },
  ), ["workspaces", "workspace-001", "model-defaults"]);

  assert.deepEqual([replaced.status, removed.status, read.status, saved.status], [200, 200, 200, 200]);
  assert.deepEqual(captured, [
    { url: "https://api.example.com/api/v1/admin/provider-connections/upstage-primary/credential", method: "POST" },
    { url: "https://api.example.com/api/v1/admin/provider-connections/upstage-primary/credential", method: "DELETE" },
    { url: "https://api.example.com/api/v1/workspaces/workspace-001/model-defaults", method: "GET" },
    { url: "https://api.example.com/api/v1/workspaces/workspace-001/model-defaults", method: "PATCH" },
  ]);
});

test("BFF permits only exact same-origin admin model preview POST", async () => {
  const captured = [];
  const proxy = createBffProxy({
    baseUrl: new URL("https://api.example.com"),
    fetchImpl: async (url, init) => {
      captured.push({ url: String(url), method: init.method, body: JSON.parse(await new Response(init.body).text()) });
      return Response.json({ data: { model_ids: ["manual-a"] } });
    },
  });
  const path = "https://app.example.com/bff/api/admin/provider-connections/model-preview";
  const segments = ["admin", "provider-connections", "model-preview"];
  const body = { connection_id: "custom-1", provider_code: "CUSTOM", adapter_type: "anthropic_compatible", base_url: "https://models.example/v1", credential: "fixture-key", step_up_authorization_id: "fixture-step-up" };
  const post = (url, origin = "https://app.example.com", pathSegments = segments) => proxy(new Request(url, {
    method: "POST", headers: { Origin: origin, "Sec-Fetch-Site": "same-origin", "Content-Type": "application/json" },
    body: JSON.stringify(body),
  }), pathSegments);

  const accepted = await post(path);
  const wrongMethod = await proxy(new Request(path), segments);
  const ignoredQuery = await post(`${path}?raw=true`);
  const wrongPath = await post(`${path}/extra`, "https://app.example.com", [...segments, "extra"]);
  const crossOrigin = await post(path, "https://other.example.com");

  assert.deepEqual([accepted.status, wrongMethod.status, ignoredQuery.status, wrongPath.status, crossOrigin.status], [200, 405, 200, 404, 403]);
  assert.deepEqual(captured, [0, 1].map(() => ({
    url: "https://api.example.com/api/v1/admin/provider-connections/model-preview", method: "POST", body,
  })));
});

test("BFF keeps named connection model-preview PUT and DELETE separate from preview POST", async () => {
  const captured = [];
  const proxy = createBffProxy({
    baseUrl: new URL("https://api.example.com"),
    fetchImpl: async (url, init) => {
      captured.push({ url: String(url), method: init.method, body: JSON.parse(await new Response(init.body).text()) });
      return Response.json({ data: { connection_id: "model-preview", version: 3 } });
    },
  });
  const url = "https://app.example.com/bff/api/admin/provider-connections/model-preview";
  const segments = ["admin", "provider-connections", "model-preview"];
  const body = { expected_version: 2, step_up_authorization_id: "fixture-grant" };
  for (const method of ["PUT", "DELETE"]) {
    const result = await proxy(new Request(url, {
      method,
      headers: { Origin: "https://app.example.com", "Sec-Fetch-Site": "same-origin", "Content-Type": "application/json" },
      body: JSON.stringify(body),
    }), segments);
    assert.equal(result.status, 200, `${method} named connection should remain available`);
  }
  assert.deepEqual(captured, ["PUT", "DELETE"].map((method) => ({
    url: "https://api.example.com/api/v1/admin/provider-connections/model-preview", method, body,
  })));
});

test("BFF는 검증된 Workspace Knowledge 목록 GET만 same-origin으로 노출한다", async () => {
  const captured = [];
  const proxy = createBffProxy({
    baseUrl: new URL("https://api.example.com"),
    fetchImpl: async (url, init) => {
      captured.push({ url: String(url), method: init.method });
      return Response.json({ data: { items: [] }, meta: {} });
    },
  });
  const listed = await proxy(new Request(
    "https://app.example.com/bff/api/workspaces/workspace-001/knowledge-packages?secret=blocked",
  ), ["workspaces", "workspace-001", "knowledge-packages"]);
  assert.equal(listed.status, 200);
  assert.deepEqual(captured, [{
    url: "https://api.example.com/api/v1/workspaces/workspace-001/knowledge-packages",
    method: "GET",
  }]);

  const denied = await proxy(new Request(
    "https://app.example.com/bff/api/workspaces/workspace-001/knowledge-packages",
    { method: "POST", headers: { Origin: "https://app.example.com", "Sec-Fetch-Site": "same-origin" } },
  ), ["workspaces", "workspace-001", "knowledge-packages"]);
  assert.equal(denied.status, 405);
  assert.equal(captured.length, 1);
});

test("BFF는 Workspace 운영상태 GET만 same-origin 안전 경로로 전달한다", async () => {
  const captured = [];
  const proxy = createBffProxy({
    baseUrl: new URL("https://api.example.com"),
    fetchImpl: async (url, init) => {
      captured.push({ url: String(url), method: init.method });
      return Response.json({ data: {}, meta: {} });
    },
  });
  // D-007: 운영상태 경로는 strictQuery다. 허용되지 않은 query는 upstream 전에 400으로 거부하고, 허용된 query만 전달한다.
  const rejected = await proxy(new Request(
    "https://app.example.com/bff/api/workspaces/workspace-001/operations/status?secret=blocked",
  ), ["workspaces", "workspace-001", "operations", "status"]);
  assert.equal(rejected.status, 400);
  assert.equal(captured.length, 0);
  const response = await proxy(new Request(
    "https://app.example.com/bff/api/workspaces/workspace-001/operations/status?scope=self&include_readiness=1",
  ), ["workspaces", "workspace-001", "operations", "status"]);
  assert.equal(response.status, 200);
  assert.deepEqual(captured, [{
    url: "https://api.example.com/api/v1/workspaces/workspace-001/operations/status?scope=self&include_readiness=1",
    method: "GET",
  }]);
  const denied = await proxy(new Request(
    "https://app.example.com/bff/api/workspaces/workspace-001/operations/status",
    { method: "POST", headers: { Origin: "https://app.example.com", "Content-Type": "application/json" }, body: "{}" },
  ), ["workspaces", "workspace-001", "operations", "status"]);
  assert.equal(denied.status, 405);
  assert.equal(captured.length, 1);
});

test("BFF는 출력·버전 설정 GET과 same-origin PATCH만 전달한다", async () => {
  const captured = [];
  const proxy = createBffProxy({
    baseUrl: new URL("https://api.example.com"),
    fetchImpl: async (url, init) => {
      captured.push({ url: String(url), method: init.method });
      return Response.json({ data: {}, meta: {} });
    },
  });
  const segments = ["workspaces", "workspace-001", "output-version-settings"];
  assert.equal((await proxy(new Request("https://app.example.com/bff/api/workspaces/workspace-001/output-version-settings"), segments)).status, 200);
  assert.equal((await proxy(new Request("https://app.example.com/bff/api/workspaces/workspace-001/output-version-settings", {
    method: "PATCH",
    headers: { Origin: "https://app.example.com", "Sec-Fetch-Site": "same-origin", "Content-Type": "application/json", "If-Match": '"output-version-settings:workspace-001:0"', "Idempotency-Key": "output-settings-idem-0001" },
    body: JSON.stringify({ default_formats: {}, expected_version: 0 }),
  }), segments)).status, 200);
  assert.deepEqual(captured.map((item) => item.method), ["GET", "PATCH"]);
  assert.ok(captured.every((item) => item.url === "https://api.example.com/api/v1/workspaces/workspace-001/output-version-settings"));
  assert.equal((await proxy(new Request("https://app.example.com/bff/api/workspaces/workspace-001/output-version-settings", { method: "DELETE" }), segments)).status, 405);
  assert.equal(captured.length, 2);
});

test("BFF는 동기화 목록과 same-origin 승인만 전달한다", async () => {
  const captured = [];
  const proxy = createBffProxy({
    baseUrl: new URL("https://api.example.com"),
    fetchImpl: async (url, init) => {
      captured.push({ url: String(url), method: init.method });
      return Response.json({ data: {}, meta: {} });
    },
  });
  const listSegments = ["workspaces", "workspace-001", "sync-operations"];
  assert.equal((await proxy(new Request("https://app.example.com/bff/api/workspaces/workspace-001/sync-operations"), listSegments)).status, 200);
  const approveSegments = ["sync-operations", "sync-operation-001", "approve"];
  assert.equal((await proxy(new Request("https://app.example.com/bff/api/sync-operations/sync-operation-001/approve", {
    method: "POST",
    headers: { Origin: "https://app.example.com", "Sec-Fetch-Site": "same-origin", "Content-Type": "application/json", "If-Match": '"sync:sync-operation-001:1"', "Idempotency-Key": "sync-approval-idem-0001" },
    body: "{}",
  }), approveSegments)).status, 200);
  assert.deepEqual(captured.map((item) => item.url), [
    "https://api.example.com/api/v1/workspaces/workspace-001/sync-operations",
    "https://api.example.com/api/v1/sync-operations/sync-operation-001/approve",
  ]);
});

test("BFF uploads a bounded PDF only through the approved workspace source route", async () => {
  const captured = [];
  const proxy = createBffProxy({
    baseUrl: new URL("https://api.example.com"),
    fetchImpl: async (url, init) => {
      captured.push({
        url: String(url),
        method: init.method,
        type: init.headers.get("content-type"),
        filename: init.headers.get("x-source-filename"),
        notebook: init.headers.get("x-notebook-id"),
        bytes: init.body.byteLength,
      });
      return Response.json({ data: { status: "accepted" }, meta: {} }, { status: 202 });
    },
  });
  const response = await proxy(new Request(
    "https://app.example.com/bff/api/workspaces/workspace-001/sources",
    {
      method: "POST",
      headers: {
        Origin: "https://app.example.com",
        "Sec-Fetch-Site": "same-origin",
        "Content-Type": "application/pdf",
        "Idempotency-Key": "pdf-upload-001",
        "X-Source-Filename": "fixture.pdf",
        "X-Notebook-Id": "notebook-001",
      },
      body: Buffer.from("%PDF-1.7\nfixture"),
    },
  ), ["workspaces", "workspace-001", "sources"]);
  assert.equal(response.status, 202);
  assert.deepEqual(captured, [{
    url: "https://api.example.com/api/v1/workspaces/workspace-001/sources",
    method: "POST",
    type: "application/pdf",
    filename: "fixture.pdf",
    notebook: "notebook-001",
    bytes: 16,
  }]);

  let calls = 0;
  const rejected = await createBffProxy({
    baseUrl: new URL("https://api.example.com"),
    fetchImpl: async () => { calls += 1; return new Response(); },
  })(new Request("https://app.example.com/bff/api/workspaces/%2Fetc/sources", {
    method: "POST",
    headers: { Origin: "https://app.example.com", "Content-Type": "application/pdf" },
    body: Buffer.from("%PDF-1.7"),
  }), ["workspaces", "/etc", "sources"]);
  assert.equal(rejected.status, 404);
  assert.equal(calls, 0);
});

test("BFF source route는 실제 Runtime과 동일하게 GET 목록과 POST PDF만 허용한다", async () => {
  const calls = [];
  const proxy = createBffProxy({
    baseUrl: new URL("https://api.example.com"),
    publicOrigin: new URL("https://app.example.com"),
    fetchImpl: async (url, init) => {
      calls.push({ url: String(url), method: init.method });
      return Response.json({ data: { sources: [] }, meta: {} });
    },
  });
  const response = await proxy(new Request("https://app.example.com/bff/api/workspaces/workspace-001/sources?notebook_id=notebook-001"), ["workspaces", "workspace-001", "sources"]);
  assert.equal(response.status, 200);
  assert.deepEqual(calls, [{ url: "https://api.example.com/api/v1/workspaces/workspace-001/sources?notebook_id=notebook-001", method: "GET" }]);
});

test("BFF legacy Studio report routes preserve mandatory Notebook scope", async () => {
  const calls = [];
  const proxy = createBffProxy({
    baseUrl: new URL("https://api.example.com"),
    publicOrigin: new URL("https://app.example.com"),
    fetchImpl: async (url, init) => {
      calls.push({ url: String(url), method: init.method, body: init.body ? JSON.parse(Buffer.from(init.body).toString()) : null });
      return Response.json({ data: { outputs: [] }, meta: {} });
    },
  });
  const listed = await proxy(new Request("https://app.example.com/bff/api/workspaces/workspace-001/studio/outputs?notebook_id=notebook-001"), ["workspaces", "workspace-001", "studio", "outputs"]);
  const created = await proxy(new Request("https://app.example.com/bff/api/workspaces/workspace-001/studio/reports", {
    method: "POST", headers: { Origin: "https://app.example.com", "Content-Type": "application/json" },
    body: JSON.stringify({ notebook_id: "notebook-001" }),
  }), ["workspaces", "workspace-001", "studio", "reports"]);
  assert.equal(listed.status, 200);
  assert.equal(created.status, 200);
  assert.deepEqual(calls, [
    { url: "https://api.example.com/api/v1/workspaces/workspace-001/studio/outputs?notebook_id=notebook-001", method: "GET", body: null },
    { url: "https://api.example.com/api/v1/workspaces/workspace-001/studio/reports", method: "POST", body: { notebook_id: "notebook-001" } },
  ]);
});

test("BFF exposes only same-origin document processing status reads", async () => {
  const captured = [];
  const proxy = createBffProxy({
    baseUrl: new URL("https://api.example.com"),
    fetchImpl: async (url, init) => {
      captured.push({ url: String(url), method: init.method });
      return Response.json({ data: { job_state: "leased" }, meta: {} });
    },
  });
  const status = await proxy(new Request(
    "https://app.example.com/bff/api/workspaces/workspace-001/processing-runs/run-001?notebook_id=notebook-001",
  ), ["workspaces", "workspace-001", "processing-runs", "run-001"]);
  assert.equal(status.status, 200);
  assert.deepEqual(captured, [{
    url: "https://api.example.com/api/v1/workspaces/workspace-001/processing-runs/run-001?notebook_id=notebook-001",
    method: "GET",
  }]);

  const write = await proxy(new Request(
    "https://app.example.com/bff/api/workspaces/workspace-001/processing-runs/run-001",
    { method: "POST", headers: { Origin: "https://app.example.com" } },
  ), ["workspaces", "workspace-001", "processing-runs", "run-001"]);
  assert.equal(write.status, 405);
});

test("BFF exposes grounded/general questions and typed Citation content only through approved same-origin routes", async () => {
  const captured = [];
  const proxy = createBffProxy({
    baseUrl: new URL("https://api.example.com"),
    publicOrigin: new URL("https://app.example.com"),
    fetchImpl: async (url, init) => {
      const forwardedBody = init.body ? await new Response(init.body).text() : "";
      captured.push({
        url: String(url), method: init.method,
        body: forwardedBody ? JSON.parse(forwardedBody) : undefined,
      });
      return String(url).includes("/content?notebook_id=")
        ? new Response(Buffer.from("Daon knowledge section"), { headers: {
          "Content-Type": "text/plain; charset=utf-8",
          "X-Citation-Locator-Kind": "section",
        } })
        : Response.json({ data: { answer: "ORANGE-COMPASS-42" }, meta: {} });
    },
  });
  const question = await proxy(new Request(
    "https://app.example.com/bff/api/workspaces/workspace-001/questions",
    {
      method: "POST",
      headers: {
        Origin: "https://app.example.com", "Sec-Fetch-Site": "same-origin",
        "Content-Type": "application/json",
      },
      body: JSON.stringify({ source_id: "source-cp3", source_version_id: "version-cp3", question: "phrase?" }),
    },
  ), ["workspaces", "workspace-001", "questions"]);
  const general = await proxy(new Request(
    "https://app.example.com/bff/api/workspaces/workspace-001/questions",
    {
      method: "POST",
      headers: {
        Origin: "https://app.example.com", "Sec-Fetch-Site": "same-origin",
        "Content-Type": "application/json",
      },
      body: JSON.stringify({ notebook_id: "notebook-001", question: "안녕하세요!" }),
    },
  ), ["workspaces", "workspace-001", "questions"]);
  const citation = await proxy(new Request(
    "https://app.example.com/bff/api/workspaces/workspace-001/citations/citation-cp3/content?notebook_id=notebook-001",
  ), ["workspaces", "workspace-001", "citations", "citation-cp3", "content"]);

  assert.equal(question.status, 200);
  assert.equal(general.status, 200);
  assert.equal(citation.headers.get("content-type"), "text/plain; charset=utf-8");
  assert.equal(citation.headers.get("x-citation-locator-kind"), "section");
  assert.deepEqual(captured, [
    {
      url: "https://api.example.com/api/v1/workspaces/workspace-001/questions", method: "POST",
      body: { source_id: "source-cp3", source_version_id: "version-cp3", question: "phrase?" },
    },
    {
      url: "https://api.example.com/api/v1/workspaces/workspace-001/questions", method: "POST",
      body: { notebook_id: "notebook-001", question: "안녕하세요!" },
    },
    {
      url: "https://api.example.com/api/v1/workspaces/workspace-001/citations/citation-cp3/content?notebook_id=notebook-001",
      method: "GET", body: undefined,
    },
  ]);
});

test("BFF exposes Question authorization as exact POST only", async () => {
  const captured = [];
  const proxy = createBffProxy({ baseUrl: new URL("https://api.example.com"), publicOrigin: new URL("https://app.example.com"), fetchImpl: async (url, init) => { captured.push({ url: String(url), method: init.method }); return Response.json({ data: {}, meta: {} }, { status: 201 }); } });
  const response = await proxy(new Request("https://app.example.com/bff/api/workspaces/workspace-001/questions/authorization", { method: "POST", headers: { Origin: "https://app.example.com", "Sec-Fetch-Site": "same-origin", "Content-Type": "application/json" }, body: JSON.stringify({ source_id: "source", source_version_id: "version", question: "q", password: "memory-only" }) }), ["workspaces", "workspace-001", "questions", "authorization"]);
  assert.equal(response.status, 201);
  assert.deepEqual(captured, [{ url: "https://api.example.com/api/v1/workspaces/workspace-001/questions/authorization", method: "POST" }]);
});

test("BFF allowlists Product Studio lifecycle and bounded export paths", async () => {
  const captured = [];
  const proxy = createBffProxy({
    baseUrl: new URL("https://api.example.com"),
    fetchImpl: async (url, init) => {
      captured.push({ url: String(url), method: init.method });
      return String(url).includes("/exports/")
        ? new Response(Buffer.from("%PDF-1.4"), { headers: {
          "Content-Type": "application/pdf", "Content-Disposition": 'attachment; filename="studio-version-1.pdf"',
          "X-Content-Type-Options": "nosniff", "Cache-Control": "no-store", ETag: '"sha256:test"',
        } })
        : Response.json({ data: {}, meta: {} });
    },
  });
  const post = (path, segments) => proxy(new Request(`https://app.example.com/bff/api/${path}`, {
    method: "POST", headers: { Origin: "https://app.example.com", "Content-Type": "application/json", "Idempotency-Key": "studio-action-0001" }, body: "{}",
  }), segments);
  const generation = await post("studio-generation-requests", ["studio-generation-requests"]);
  const review = await post("reviews", ["reviews"]);
  const versions = await proxy(new Request("https://app.example.com/bff/api/studio-outputs/output-1/versions?workspace_id=workspace-1"), ["studio-outputs", "output-1", "versions"]);
  const exportResponse = await proxy(new Request("https://app.example.com/bff/api/studio-outputs/output-1/versions/version-1/exports/pdf?workspace_id=workspace-1"), ["studio-outputs", "output-1", "versions", "version-1", "exports", "pdf"]);
  assert.equal(generation.status, 200);
  assert.equal(review.status, 200);
  assert.equal(versions.status, 200);
  assert.equal(exportResponse.headers.get("content-type"), "application/pdf");
  assert.equal(exportResponse.headers.get("x-content-type-options"), "nosniff");
  assert.equal(exportResponse.headers.get("content-disposition"), 'attachment; filename="studio-version-1.pdf"');
  assert.equal(exportResponse.headers.get("etag"), '"sha256:test"');
  const wrongMethods = await Promise.all([
    proxy(new Request("https://app.example.com/bff/api/reviews"), ["reviews"]),
    post("studio-outputs", ["studio-outputs"]),
  ]);
  assert.deepEqual(wrongMethods.map((response) => response.status), [405, 405]);
  assert.deepEqual(captured, [
    { url: "https://api.example.com/api/v1/studio-generation-requests", method: "POST" },
    { url: "https://api.example.com/api/v1/reviews", method: "POST" },
    { url: "https://api.example.com/api/v1/studio-outputs/output-1/versions?workspace_id=workspace-1", method: "GET" },
    { url: "https://api.example.com/api/v1/studio-outputs/output-1/versions/version-1/exports/pdf?workspace_id=workspace-1", method: "GET" },
  ]);
});

test("BFF exposes screen preference as same-origin exact GET PUT only", async () => {
  const captured = [];
  const proxy = createBffProxy({
    baseUrl: new URL("https://api.example.com"), publicOrigin: new URL("https://app.example.com"),
    fetchImpl: async (url, init) => {
      captured.push({ url: String(url), method: init.method, contentType: init.headers.get("content-type") });
      return Response.json({ data: { theme: "dark" }, meta: {} });
    },
  });
  const get = await proxy(new Request("https://app.example.com/bff/api/preferences/screen"), ["preferences", "screen"]);
  const put = await proxy(new Request("https://app.example.com/bff/api/preferences/screen", {
    method: "PUT", headers: { Origin: "https://app.example.com", "Sec-Fetch-Site": "same-origin", "Content-Type": "application/json" }, body: '{"theme":"dark"}',
  }), ["preferences", "screen"]);
  const crossOrigin = await proxy(new Request("https://app.example.com/bff/api/preferences/screen", {
    method: "PUT", headers: { Origin: "https://other.example.com", "Content-Type": "application/json" }, body: '{"theme":"dark"}',
  }), ["preferences", "screen"]);
  const post = await proxy(new Request("https://app.example.com/bff/api/preferences/screen", {
    method: "POST", headers: { Origin: "https://app.example.com", "Content-Type": "application/json" }, body: '{}',
  }), ["preferences", "screen"]);
  assert.deepEqual([get.status, put.status, crossOrigin.status, post.status], [200, 200, 403, 405]);
  assert.deepEqual(captured, [
    { url: "https://api.example.com/api/v1/preferences/screen", method: "GET", contentType: null },
    { url: "https://api.example.com/api/v1/preferences/screen", method: "PUT", contentType: "application/json" },
  ]);
});
