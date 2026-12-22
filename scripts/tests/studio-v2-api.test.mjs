import assert from "node:assert/strict";
import test from "node:test";

import {
  StudioV2Error, cancelStudioOutput, createStudioMemo, createStudioOutput, deleteStudioOutput, downloadStudioExport, getStudioCustomization,
  applyStudioEditTurn, createStudioEditTurn, discardStudioEditTurn, listStudioEditTurns,
  getStudioEvidenceContent, getStudioOutput, listStudioOutputs, listStudioTypes, regenerateStudioOutput, renameStudioOutput, saveStudioCustomization,
  createMemoSource, reflectMemoSource, reviewAuthoringSession, updateAuthoringOutline,
} from "../../packages/ui/src/studio-v2-api.js";

const OID = `sv2-${"a".repeat(32)}`;
const BASE = "/bff/api/workspaces/ws-1/notebooks/nb-1/studio";
const ITEM = { output_id: OID, type_id: "report", format_id: "summary", title: "보고서", status: "queued", error_code: null, source_count: 2, current_revision: 0, created_at: "2026-10-20T00:00:00Z", updated_at: "2026-10-20T00:00:00Z", stale: false };
const reply = (data, init = {}) => new Response(JSON.stringify({ data, meta: { trace_id: "t" } }), { status: 200, headers: { "Content-Type": "application/json", ...(init.headers ?? {}) }, ...init });

function recorder(handler) {
  const calls = [];
  const fetchImpl = async (url, init) => { calls.push({ url, init }); return handler(url, init, calls.length); };
  return { calls, fetchImpl };
}

test("목록·유형 조회는 same-origin GET이며 모양을 검증한다", async () => {
  const { calls, fetchImpl } = recorder((url) => url.endsWith("/types")
    ? reply({ types: [{ type_id: "report", available: true, export_formats: ["docx"], presets: ["summary"] }], limits: { user_concurrency: 2 } })
    : reply({ items: [ITEM], next_cursor: "c2" }, { headers: { ETag: '"e1"' } }));
  const types = await listStudioTypes("ws-1", { notebookId: "nb-1", fetchImpl });
  assert.equal(types[0].type_id, "report");
  assert.equal(types.limits.userConcurrency, 2);
  const page = await listStudioOutputs("ws-1", { notebookId: "nb-1", limit: 10, cursor: "c1", fetchImpl });
  assert.equal(page.nextCursor, "c2");
  assert.equal(page.etag, '"e1"');
  assert.equal(calls[1].url, `${BASE}/outputs?limit=10&cursor=c1`);
  assert.equal(calls[1].init.credentials, "same-origin");
  assert.equal(calls[1].init.cache, "no-store");
  assert.equal(calls[1].init.method, "GET");
  assert.equal(calls[1].init.body, undefined);
});

test("생성·재생성·메모는 Idempotency-Key와 JSON 본문을 보낸다", async () => {
  const { calls, fetchImpl } = recorder((url) => url.endsWith("/memos")
    ? reply({ output_id: OID, status: "completed", replayed: false })
    : reply({ output_id: OID, job_id: "svj-1", status: "queued" }));
  const created = await createStudioOutput("ws-1", { notebookId: "nb-1", typeId: "report", formatId: "briefing", settings: { focus: "핵심" }, sourceVersionIds: ["sv-1"], idempotencyKey: "key-0000000000001", fetchImpl });
  assert.equal(created.job_id, "svj-1");
  assert.deepEqual(JSON.parse(calls[0].init.body), { type_id: "report", format_id: "briefing", settings: { focus: "핵심" }, source_version_ids: ["sv-1"] });
  assert.equal(calls[0].init.headers["Idempotency-Key"], "key-0000000000001");
  await regenerateStudioOutput("ws-1", OID, { notebookId: "nb-1", settings: { focus: "x" }, fetchImpl });
  assert.match(calls[1].init.headers["Idempotency-Key"], /^studio-v2-/u);
  assert.equal(calls[1].url, `${BASE}/outputs/${OID}/regenerate`);
  assert.deepEqual(JSON.parse(calls[1].init.body), { settings: { focus: "x" } });
  await createStudioMemo("ws-1", { notebookId: "nb-1", fromRunResultId: "rr-1", fetchImpl });
  assert.deepEqual(JSON.parse(calls[2].init.body), { from_run_result_id: "rr-1" });
  await createStudioMemo("ws-1", { notebookId: "nb-1", fromOutputId: OID, title: "보고서", fetchImpl });
  assert.deepEqual(JSON.parse(calls[3].init.body), { title: "보고서", from_output_id: OID });
  await cancelStudioOutput("ws-1", OID, { notebookId: "nb-1", fetchImpl: async () => reply({ output_id: OID, cancel_requested: true }) });
  await regenerateStudioOutput("ws-1", OID, { notebookId: "nb-1", settings: { focus: "x" }, formatId: "briefing", fetchImpl });
  assert.deepEqual(JSON.parse(calls.at(-1).init.body), { settings: { focus: "x" }, format_id: "briefing" });
});

test("이름 변경은 If-Match를, 삭제는 204만 성공으로 본다", async () => {
  const { calls, fetchImpl } = recorder((url, init) => init.method === "DELETE" ? new Response(null, { status: 204 })
    : reply({ output_id: OID, title: "새", updated_at: "2026-10-20T01:00:00Z" }));
  await renameStudioOutput("ws-1", OID, "새", { notebookId: "nb-1", etag: '"studio-v2:x:y"', fetchImpl });
  assert.equal(calls[0].init.headers["If-Match"], '"studio-v2:x:y"');
  await deleteStudioOutput("ws-1", OID, { notebookId: "nb-1", fetchImpl });
  assert.equal(calls[1].init.method, "DELETE");
  await assert.rejects(deleteStudioOutput("ws-1", OID, { notebookId: "nb-1", fetchImpl: async () => new Response("{}", { status: 200 }) }), StudioV2Error);
});

test("오류는 안전한 코드만 노출하고 모양이 다르면 거부한다", async () => {
  const conflict = async () => new Response(JSON.stringify({ error: { code: "STUDIO_NO_READY_SOURCE", message: "secret detail" } }), { status: 409 });
  await assert.rejects(createStudioOutput("ws-1", { notebookId: "nb-1", typeId: "report", fetchImpl: conflict }), (e) => e.code === "STUDIO_NO_READY_SOURCE" && e.status === 409 && !e.message.includes("secret"));
  const weird = async () => new Response("not json", { status: 500 });
  await assert.rejects(listStudioOutputs("ws-1", { notebookId: "nb-1", fetchImpl: weird }), (e) => e.code === "STUDIO_REQUEST_FAILED");
  const paused = async () => reply({ items: [{ ...ITEM, status: "completed", progress: null, authoring_paused: true }], next_cursor: null });
  assert.equal((await listStudioOutputs("ws-1", { notebookId: "nb-1", fetchImpl: paused })).items[0].authoring_paused, true);
  const pausedBad = async () => reply({ items: [{ ...ITEM, authoring_paused: "yes" }], next_cursor: null });
  await assert.rejects(listStudioOutputs("ws-1", { notebookId: "nb-1", fetchImpl: pausedBad }), (e) => e.code === "STUDIO_RESPONSE_INVALID");
  const extra = async () => reply({ items: [{ ...ITEM, surprise: 1 }], next_cursor: null });
  await assert.rejects(listStudioOutputs("ws-1", { notebookId: "nb-1", fetchImpl: extra }), (e) => e.code === "STUDIO_RESPONSE_INVALID");
  const bad = async () => reply({ items: [{ ...ITEM, status: "weird" }], next_cursor: null });
  await assert.rejects(listStudioOutputs("ws-1", { notebookId: "nb-1", fetchImpl: bad }), (e) => e.code === "STUDIO_RESPONSE_INVALID");
  await assert.rejects(getStudioOutput("ws-1", "not-an-id", { notebookId: "nb-1", fetchImpl: bad }), (e) => e.code === "STUDIO_INPUT_INVALID");
  await assert.rejects(listStudioTypes("bad id", { notebookId: "nb-1", fetchImpl: bad }), StudioV2Error);
});

test("내보내기는 바이트와 헤더를 돌려주고 상한을 지킨다", async () => {
  const ok = async () => new Response(new Uint8Array([1, 2, 3]), { headers: { "Content-Type": "application/pdf", "Content-Disposition": 'attachment; filename="a.pdf"' } });
  const result = await downloadStudioExport("ws-1", OID, "pdf", { notebookId: "nb-1", fetchImpl: ok });
  assert.deepEqual([...result.bytes], [1, 2, 3]);
  assert.equal(result.contentType, "application/pdf");
  await assert.rejects(downloadStudioExport("ws-1", OID, "pdf", { notebookId: "nb-1", fetchImpl: async () => new Response(new Uint8Array(0)) }), (e) => e.code === "STUDIO_RESPONSE_INVALID");
});

test("근거 보기는 JSON 발췌와 PDF 바이너리를 구분한다", async () => {
  const excerpt = async () => new Response(JSON.stringify({ filename: "a.txt", text: "본문", locator: { kind: "page", value: "1" } }), { headers: { "Content-Type": "application/json" } });
  assert.equal((await getStudioEvidenceContent("ws-1", OID, "S1", { notebookId: "nb-1", fetchImpl: excerpt })).kind, "excerpt");
  const pdf = async () => new Response(new Uint8Array([37, 80]), { headers: { "Content-Type": "application/pdf", "x-citation-page": "3" } });
  const binary = await getStudioEvidenceContent("ws-1", OID, "S1", { notebookId: "nb-1", revision: 2, fetchImpl: pdf });
  assert.equal(binary.kind, "binary");
  assert.equal(binary.page, "3");
});

test("맞춤설정은 ETag로 저장한다", async () => {
  const { calls, fetchImpl } = recorder((url, init) => reply({ instruction: init.method === "PUT" ? "존댓말" : "", version: init.method === "PUT" ? 1 : 0 },
    { headers: { ETag: '"studio-v2-customization:nb-1:0"' } }));
  const current = await getStudioCustomization("ws-1", { notebookId: "nb-1", fetchImpl });
  const saved = await saveStudioCustomization("ws-1", "존댓말", { notebookId: "nb-1", etag: current.etag, fetchImpl });
  assert.equal(calls[1].init.headers["If-Match"], '"studio-v2-customization:nb-1:0"');
  assert.equal(saved.version, 1);
});

const TURN = `svt-${"b".repeat(32)}`;
const EDIT_OID = `sv2-${"a".repeat(32)}`;
const EDIT_BASE = `/bff/api/workspaces/ws-1/notebooks/nb-1/studio/outputs/${EDIT_OID}/edit-turns`;
const editTurn = (over = {}) => ({ turn_id: TURN, output_id: EDIT_OID, base_revision: 3, instruction: "고쳐", state: "ready", reply: "됨",
  changes: [{ op: "replace", id: "s1.b1", before_text: "가", after_text: "나", reason: "요청", anchor_text: "" }], error_code: null, applied_revision: null, created_at: "2026-11-10T00:00:00+00:00", preview_html: null, ...over });
const envelope = (data, status = 200) => Response.json({ data, meta: { trace_id: "t" } }, { status });

test("대화 수정 API는 경로·Idempotency-Key·응답 모양을 지킨다", async () => {
  const calls = [];
  const fetchImpl = async (url, init) => { calls.push({ url, init }); return envelope({ turn_id: TURN, job_id: "sve-1", state: "queued" }, 202); };
  const created = await createStudioEditTurn("ws-1", EDIT_OID, { notebookId: "nb-1", instruction: "고쳐", fetchImpl });
  assert.equal(created.turn_id, TURN);
  assert.equal(calls[0].url, EDIT_BASE);
  assert.match(calls[0].init.headers["Idempotency-Key"], /^studio-v2-/u);
  assert.deepEqual(JSON.parse(calls[0].init.body), { instruction: "고쳐" });

  const turns = await listStudioEditTurns("ws-1", EDIT_OID, { notebookId: "nb-1", fetchImpl: async () => envelope({ turns: [editTurn()] }) });
  assert.equal(turns[0].changes[0].after_text, "나");
  // WO-N8: 서버는 모든 고친 안에 preview_html(웹 페이지 ready면 문자열, 그 밖에는 null)을 싣는다.
  const page = await listStudioEditTurns("ws-1", EDIT_OID, { notebookId: "nb-1", fetchImpl: async () => envelope({ turns: [editTurn({ preview_html: "<!DOCTYPE html><p>a</p>" })] }) });
  assert.equal(page[0].preview_html, "<!DOCTYPE html><p>a</p>");

  const applied = await applyStudioEditTurn("ws-1", EDIT_OID, TURN, { notebookId: "nb-1", fetchImpl: async (url) => { assert.equal(url, `${EDIT_BASE}/${TURN}/apply`); return envelope({ output_id: EDIT_OID, turn_id: TURN, revision_no: 4 }, 201); } });
  assert.equal(applied.revision_no, 4);

  await discardStudioEditTurn("ws-1", EDIT_OID, TURN, { notebookId: "nb-1", fetchImpl: async (url) => { assert.equal(url, `${EDIT_BASE}/${TURN}/discard`); return new Response(null, { status: 204 }); } });
});

test("대화 수정 API는 잘못된 응답과 잘못된 번호를 거부한다", async () => {
  for (const bad of [{ turns: [editTurn({ extra: 1 })] }, { turns: [editTurn({ preview_html: 1 })] }, { turns: [editTurn({ state: "unknown" })] }, { turns: [editTurn({ changes: [{ op: "move", id: "x", before_text: "", after_text: "", reason: "" }] })] }, { turns: "x" }]) {
    await assert.rejects(listStudioEditTurns("ws-1", EDIT_OID, { notebookId: "nb-1", fetchImpl: async () => envelope(bad) }), { code: "STUDIO_RESPONSE_INVALID" });
  }
  await assert.rejects(applyStudioEditTurn("ws-1", EDIT_OID, "../x", { notebookId: "nb-1", fetchImpl: async () => { throw new Error("MUST_NOT_SEND"); } }), { code: "STUDIO_INPUT_INVALID" });
});

test("메모를 소스로: 만들기·반영 경로와 응답 모양을 지킨다", async () => {
  const { calls, fetchImpl } = recorder((url) => url.endsWith("/source/reflect")
    ? reply({ source_id: "src-memo", source_version_id: "sv-memo-2" })
    : new Response(JSON.stringify({ data: { source_id: "src-memo", source_version_id: "sv-memo-1", state: "processing" }, meta: { trace_id: "t" } }), { status: 201, headers: { "Content-Type": "application/json" } }));
  const created = await createMemoSource("ws-1", OID, { notebookId: "nb-1", fetchImpl });
  assert.deepEqual(created, { source_id: "src-memo", source_version_id: "sv-memo-1", state: "processing" });
  assert.equal(calls[0].url, `${BASE}/outputs/${OID}/source`);
  assert.equal(calls[0].init.method, "POST");
  assert.equal(calls[0].init.body, "{}");
  assert.equal(calls[0].init.credentials, "same-origin");
  const reflected = await reflectMemoSource("ws-1", OID, { notebookId: "nb-1", fetchImpl });
  assert.deepEqual(reflected, { source_id: "src-memo", source_version_id: "sv-memo-2" });
  assert.equal(calls[1].url, `${BASE}/outputs/${OID}/source/reflect`);
});

test("메모를 소스로: 오류 코드와 잘못된 응답·번호를 다룬다", async () => {
  for (const code of ["MEMO_SOURCE_EXISTS", "MEMO_EMPTY", "MEMO_SOURCE_UNCHANGED", "MEMO_SOURCE_NOT_LINKED", "FORBIDDEN"]) {
    const fetchImpl = async () => new Response(JSON.stringify({ error: { code } }), { status: 409, headers: { "Content-Type": "application/json" } });
    await assert.rejects(createMemoSource("ws-1", OID, { notebookId: "nb-1", fetchImpl }), { code });
  }
  for (const bad of [{ source_id: "src", source_version_id: "sv" }, { source_id: "src", source_version_id: "sv", state: "processing", extra: 1 },
    { source_id: "../x", source_version_id: "sv", state: "processing" }]) {
    await assert.rejects(createMemoSource("ws-1", OID, { notebookId: "nb-1", fetchImpl: async () => reply(bad) }), { code: "STUDIO_RESPONSE_INVALID" });
  }
  await assert.rejects(reflectMemoSource("ws-1", OID, { notebookId: "nb-1", fetchImpl: async () => reply({ source_id: "src", source_version_id: "sv", state: "x" }) }),
    { code: "STUDIO_RESPONSE_INVALID" });
  await assert.rejects(createMemoSource("ws-1", "not-an-output", { notebookId: "nb-1", fetchImpl: async () => { throw new Error("MUST_NOT_SEND"); } }),
    { code: "STUDIO_INPUT_INVALID" });
});

test("메모 조회 응답의 source_link는 없거나 null이거나 정확한 모양이어야 한다", async () => {
  const detail = { output_id: OID, type_id: "memo", evidence: [], assets: [] };
  const link = { source_id: "src-memo", reflected_revision_no: 3, outdated: true };
  assert.deepEqual((await getStudioOutput("ws-1", OID, { notebookId: "nb-1", fetchImpl: async () => reply({ ...detail, source_link: link }) })).source_link, link);
  assert.equal((await getStudioOutput("ws-1", OID, { notebookId: "nb-1", fetchImpl: async () => reply({ ...detail, source_link: null }) })).source_link, null);
  assert.equal((await getStudioOutput("ws-1", OID, { notebookId: "nb-1", fetchImpl: async () => reply(detail) })).source_link, undefined);
  for (const bad of [{ ...link, outdated: "yes" }, { ...link, extra: 1 }, { source_id: "src-memo", reflected_revision_no: 0, outdated: false }]) {
    await assert.rejects(getStudioOutput("ws-1", OID, { notebookId: "nb-1", fetchImpl: async () => reply({ ...detail, source_link: bad }) }),
      { code: "STUDIO_RESPONSE_INVALID" });
  }
});

test("노트북 어댑터는 메모를 소스로 함수를 노트북 범위로 묶는다", async () => {
  const { createStudioV2Adapter } = await import("../../packages/ui/src/studio-v2-adapter.js");
  const { calls, fetchImpl } = recorder((url) => url.endsWith("/reflect")
    ? reply({ source_id: "src-memo", source_version_id: "sv-memo-2" })
    : reply({ source_id: "src-memo", source_version_id: "sv-memo-1", state: "processing" }));
  const adapter = createStudioV2Adapter("ws-1", "nb-1", { fetchImpl });
  assert.equal((await adapter.createMemoSource(OID)).state, "processing");
  assert.equal((await adapter.reflectMemoSource(OID)).source_version_id, "sv-memo-2");
  assert.deepEqual(calls.map((c) => c.url), [`${BASE}/outputs/${OID}/source`, `${BASE}/outputs/${OID}/source/reflect`]);
});

test("노트북 어댑터는 질문 도구 조회·저장을 노트북 범위로 묶는다(NB2-U1)", async () => {
  const { createStudioV2Adapter } = await import("../../packages/ui/src/studio-v2-adapter.js");
  const tools = { tools: [{ id: "approved_knowledge", kind: "approved_knowledge", label: "승인 지식", available: true, enabled: true }] };
  const { calls, fetchImpl } = recorder(() => reply(tools));
  const adapter = createStudioV2Adapter("ws-1", "nb-1", { fetchImpl });
  assert.equal((await adapter.getQuestionTools()).tools[0].id, "approved_knowledge");
  assert.equal((await adapter.saveQuestionTools({ approved_knowledge: false })).tools.length, 1);
  assert.ok(calls.every((c) => c.url.endsWith("/notebooks/nb-1/question-tools")));
  assert.deepEqual(calls.map((c) => c.init?.method ?? c.method), ["GET", "PUT"]);
});

test("작성 확인 요청은 출력 형식 하나와 틀 학습 문서를 보낸다", async () => {
  const { calls, fetchImpl } = recorder(() => reply({ output_id: OID, revision_no: 4, state: "generating", queued: true }));
  await reviewAuthoringSession("ws-1", OID, { notebookId: "nb-1", expectedRevision: 3, outputFormats: ["pptx"], styleSourceVersionId: "sv-p2", confirm: true, fetchImpl });
  assert.equal(calls[0].init.method, "PUT");
  assert.ok(calls[0].url.endsWith(`/authoring/sessions/${OID}/review`));
  assert.deepEqual(JSON.parse(calls[0].init.body), { expected_revision: 3, confirm: true, output_formats: ["pptx"], style_source_version_id: "sv-p2" });
  await reviewAuthoringSession("ws-1", OID, { notebookId: "nb-1", expectedRevision: 3, outputFormats: ["docx"], fetchImpl });
  assert.equal("style_source_version_id" in JSON.parse(calls[1].init.body), false);
});

test("작성 확인 요청은 고친 목차와 목표 분량을 보내고 범위를 검사한다(WO-N12)", async () => {
  const { calls, fetchImpl } = recorder(() => reply({ output_id: OID, revision_no: 4, state: "review", queued: false }));
  const outline = [{ key: "o1", level: 1, title: "사업 이해", pages: null }, { level: 2, title: "추진 배경", pages: 3 }];
  await reviewAuthoringSession("ws-1", OID, { notebookId: "nb-1", expectedRevision: 3, outline, targetPages: 120, fetchImpl });
  assert.deepEqual(JSON.parse(calls[0].init.body), { expected_revision: 3, confirm: false, outline, target_pages: 120 });
  await reviewAuthoringSession("ws-1", OID, { notebookId: "nb-1", expectedRevision: 3, fetchImpl });
  const plain = JSON.parse(calls[1].init.body);
  assert.equal("outline" in plain || "target_pages" in plain, false);
  for (const bad of [{ targetPages: 0 }, { targetPages: 301 }, { targetPages: 2.5 }, { outline: "o1" }, { outline: Array.from({ length: 401 }, () => ({ level: 1, title: "장" })) }]) {
    await assert.rejects(reviewAuthoringSession("ws-1", OID, { notebookId: "nb-1", expectedRevision: 3, ...bad, fetchImpl }), (e) => e.code === "STUDIO_INPUT_INVALID");
  }
  assert.equal(calls.length, 2);
});

test("멈춘 상태 목차 바꾸기는 units와 outline 중 하나만 보낸다(WO-N12 작업 10)", async () => {
  const { calls, fetchImpl } = recorder(() => reply({ output_id: OID, affected: ["o3__u401"], applied: false }));
  const outline = [{ key: "o1", level: 1, title: "사업 이해", pages: null }, { level: 2, title: "추진 배경", pages: 3 }];
  await updateAuthoringOutline("ws-1", OID, { notebookId: "nb-1", expectedRevision: 5, outline, fetchImpl });
  assert.equal(calls[0].init.method, "PUT");
  assert.ok(calls[0].url.endsWith(`/authoring/sessions/${OID}/outline`));
  assert.deepEqual(JSON.parse(calls[0].init.body), { expected_revision: 5, outline, confirm: false });
  await updateAuthoringOutline("ws-1", OID, { notebookId: "nb-1", expectedRevision: 5, units: [{ key: "s1__u1", title: "새 제목" }], confirm: true, fetchImpl });
  assert.deepEqual(JSON.parse(calls[1].init.body), { expected_revision: 5, units: [{ key: "s1__u1", title: "새 제목" }], confirm: true });
  for (const bad of [{}, { units: [{ key: "s1__u1" }], outline }, { outline: "o1" }, { outline: Array.from({ length: 401 }, () => ({ level: 1, title: "장" })) }]) {
    await assert.rejects(updateAuthoringOutline("ws-1", OID, { notebookId: "nb-1", expectedRevision: 5, ...bad, fetchImpl }), (e) => e.code === "STUDIO_INPUT_INVALID");
  }
  assert.equal(calls.length, 2);
});

test("목차 바꾸기 응답의 removed_locked(잃는 잠긴 단위)를 돌려주고 모양을 검사한다(WO-N12 작업 10)", async () => {
  const outline = [{ key: "o1", level: 1, title: "사업 이해", pages: null }];
  const good = recorder(() => reply({ output_id: OID, affected: ["o3__u501"], removed_locked: ["o3__u401"], applied: false }));
  const data = await updateAuthoringOutline("ws-1", OID, { notebookId: "nb-1", expectedRevision: 5, outline, fetchImpl: good.fetchImpl });
  assert.deepEqual(data.removed_locked, ["o3__u401"]);
  for (const bad of [{ removed_locked: "o3__u401" }, { affected: [1] }]) {
    const { fetchImpl } = recorder(() => reply({ output_id: OID, applied: false, ...bad }));
    await assert.rejects(updateAuthoringOutline("ws-1", OID, { notebookId: "nb-1", expectedRevision: 5, outline, fetchImpl }), (e) => e.code === "STUDIO_RESPONSE_INVALID");
  }
});

test("작성 확인 요청은 바꾼 쓸 템플릿 선택지를 template_id로 보낸다(WO-N11 ③-0)", async () => {
  const { calls, fetchImpl } = recorder(() => reply({ output_id: OID, revision_no: 4, state: "generating", queued: true }));
  await reviewAuthoringSession("ws-1", OID, { notebookId: "nb-1", expectedRevision: 3, outputFormats: ["pptx"], templateId: "notebook:sv-tpl", confirm: true, fetchImpl });
  assert.deepEqual(JSON.parse(calls[0].init.body), { expected_revision: 3, confirm: true, output_formats: ["pptx"], template_id: "notebook:sv-tpl" });
  await reviewAuthoringSession("ws-1", OID, { notebookId: "nb-1", expectedRevision: 3, outputFormats: ["pptx"], fetchImpl });
  assert.equal("template_id" in JSON.parse(calls[1].init.body), false);
});

test("슬라이드 화면 그림은 GET으로 받고 PNG만 받아들인다", async () => {
  const { getStudioSlidesPreview } = await import("../../packages/ui/src/studio-v2-api.js");
  const png = new Uint8Array([137, 80, 78, 71, 1, 2, 3]);
  const ok = recorder(() => new Response(png, { status: 200, headers: { "Content-Type": "image/png" } }));
  const result = await getStudioSlidesPreview("ws-1", OID, { notebookId: "nb-1", fetchImpl: ok.fetchImpl });
  assert.equal(ok.calls[0].url, `${BASE}/outputs/${OID}/slides-preview`);
  assert.equal(ok.calls[0].init.method, "GET");
  assert.deepEqual([...result.bytes], [...png]);
  const wrong = recorder(() => new Response("x", { status: 200, headers: { "Content-Type": "text/html" } }));
  await assert.rejects(getStudioSlidesPreview("ws-1", OID, { notebookId: "nb-1", fetchImpl: wrong.fetchImpl }), { code: "STUDIO_RESPONSE_INVALID" });
});

for (const [name, fn, suffix, type] of [["인포그래픽 화면 그림", "getStudioImage", "image", "image/png"], ["동영상 자막", "getStudioCaptions", "captions", "text/vtt"]]) {
  test(`${name}은 내보내기가 아닌 조회 주소로 받고 정한 형식만 받아들인다`, async () => {
    const api = await import("../../packages/ui/src/studio-v2-api.js");
    const ok = recorder(() => new Response(new Uint8Array([1, 2, 3]), { status: 200, headers: { "Content-Type": `${type}; charset=utf-8` } }));
    const result = await api[fn]("ws-1", OID, { notebookId: "nb-1", fetchImpl: ok.fetchImpl });
    assert.equal(ok.calls[0].url, `${BASE}/outputs/${OID}/${suffix}`);
    assert.equal(ok.calls[0].init.method, "GET");
    assert.deepEqual([[...result.bytes], result.contentType], [[1, 2, 3], type]);
    const wrong = recorder(() => new Response("x", { status: 200, headers: { "Content-Type": "text/html" } }));
    await assert.rejects(api[fn]("ws-1", OID, { notebookId: "nb-1", fetchImpl: wrong.fetchImpl }), { code: "STUDIO_RESPONSE_INVALID" });
  });
}

test("유형 조회는 삽화 정보(illustration)를 받고, 없으면 쓸 수 없음 기본값을 붙인다", async () => {
  const types = [{ type_id: "slides", available: true, export_formats: ["pptx"], presets: [] }];
  const withInfo = recorder(() => reply({ types, limits: { user_concurrency: 2 }, illustration: { available: true, inspect_available: false, max_images: 6, expression: "editable" } }));
  const first = await listStudioTypes("ws-1", { notebookId: "nb-1", fetchImpl: withInfo.fetchImpl });
  assert.deepEqual(first.illustration, { available: true, inspectAvailable: false, maxImages: 6, expression: "editable" });
  const without = recorder(() => reply({ types, limits: { user_concurrency: 2 } }));
  assert.deepEqual((await listStudioTypes("ws-1", { notebookId: "nb-1", fetchImpl: without.fetchImpl })).illustration, { available: false, inspectAvailable: false, maxImages: 10, expression: "basic" });
  const full = { available: true, inspect_available: false, max_images: 6 };
  // 표현(expression)이 없거나 모르는 값이면 올바르지 않은 응답으로 본다.
  for (const illustration of [{ available: "yes" }, full, { ...full, expression: "designer" }]) {
    const bad = recorder(() => reply({ types, limits: { user_concurrency: 2 }, illustration }));
    await assert.rejects(listStudioTypes("ws-1", { notebookId: "nb-1", fetchImpl: bad.fetchImpl }), { code: "STUDIO_RESPONSE_INVALID" }, JSON.stringify(illustration));
  }
});
