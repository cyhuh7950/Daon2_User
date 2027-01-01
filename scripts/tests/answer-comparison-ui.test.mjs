import assert from "node:assert/strict";
import { mkdtemp, readFile, readdir, rm } from "node:fs/promises";
import path from "node:path";
import test from "node:test";
import { pathToFileURL } from "node:url";

import { createAnswerComparisonApi } from "../../apps/web/lib/answer-comparison-api.js";
import { createBffProxy } from "../../apps/web/lib/bff-api-proxy.js";
import { MinimalEvent, findElements, installMinimalDom } from "./product-studio-dom.mjs";

const root = path.resolve(import.meta.dirname, "../..");
const SET = `acs-${"a".repeat(32)}`;
const RUN = `acr-${"b".repeat(32)}`;
const OLD = `acr-${"c".repeat(32)}`;
const PACKAGE = { project_id: "p1", project_name: "사업", work_package_id: "w1", work_package_name: "약관" };
const MODEL = { connection_id: "conn-hidden", model_id: "solar", display_name: "연결", reasoning_levels: ["low"] };
const aSet = (patch = {}) => ({ set_id: SET, version: 2, name: "세트", package: PACKAGE, case_count: 2, created_at: "2027-01-02T00:00:00+00:00", ...patch });
const aRun = (patch = {}) => ({ run_id: RUN, set_id: SET, set_version: 2, package: PACKAGE, model: { label: "연결 · solar" }, rounds: 1, state: "done", reason: null, calls: 9, call_limit: 40, created_by: "user-hidden",
  created_at: "2027-01-02T01:00:00+00:00", started_at: "2027-01-02T01:00:00+00:00", finished_at: "2027-01-02T01:10:00+00:00", name: "세트", total: 2, done: 2, marked: 0, waiting_for_worker: false, pair_seconds: 300, ...patch });
const round = (status, patch = {}) => ({ round: 1, status, marked: false, reasons: [], retryable: false, ...patch });
const aCase = (id, status, patch) => ({ case_id: id, group: "가능", question: `질문 ${id}`, status, rounds: [round(status, patch)] });
const group = (patch = {}) => ({ group: "가능", cases: 2, improved: 0, worse: 0, both_right: 0, same_short: 0, ungraded: 2, not_comparable: 0, unmeasured: 0, seconds: null, verdict: null, excluded: {}, ...patch });
const summary = (patch = {}) => ({ groups: [group()], cases: [aCase("A1", "ungraded"), aCase("A2", "ungraded")], blind: 0, guessable: 0, unblinded: 0, waiting: 2, retryable: 0, editions: [2], ...patch });
const side = (answer) => ({ answer, cited: [{ title: "약관 본문", page: 3, text: "근거 글", cut: false }] });
const aPair = (caseId, patch = {}) => ({ case_id: caseId, round: 1, group: "가능", question: "물음", answer: "정답 글", condition: "조건 글", sources: ["약관"], status: "comparable", reasons: [], revealed: false,
  marks: null, note: "", marked_by: null, marked_at: null, sides: { 가: side("첫 답"), 나: side("둘째 답") }, ...patch });
const failure = (code, status = 400, details = null) => Object.assign(new Error(code), { code, status, details });

function fake(patch = {}) {
  const calls = [];
  const values = { options: { packages: [PACKAGE], models: [MODEL], default_model: { connection_id: "conn-hidden", model_id: "solar" }, problems: [] }, sets: [aSet()], runs: [aRun()], readRun: { ...aRun(), summary: summary() },
    readSet: { ...aSet(), cases: [{ id: "A1", group: "가능", question: "물음", answer: "", condition: "", sources: [] }] }, createSet: aSet(), updateSet: aSet({ version: 3 }), start: aRun(), stop: aRun(), resume: aRun(), retry: aRun(),
    pair: (_run, id) => aPair(id), mark: (_run, id, _round, marks) => aPair(id, { marks }), ...patch };
  let made = 0;
  const api = { calls, newRequestId: () => `request-000${++made}` };
  for (const name of ["options", "sets", "runs", "readRun", "readSet", "createSet", "updateSet", "deleteSet", "start", "stop", "resume", "retry", "deleteRun", "pair", "mark", "changes", "exportRun"]) {
    api[name] = async (...args) => {
      calls.push([name, ...args]);
      const value = typeof values[name] === "function" ? values[name](...args) : values[name];
      if (value instanceof Error) throw value;
      return value;
    };
  }
  return api;
}

async function mount(api) {
  const output = await mkdtemp(path.join(root, ".answer-comparison-ui-"));
  const dom = installMinimalDom();
  const { build } = await import("vite");
  const { createElement, act } = await import("react");
  const { createRoot } = await import("react-dom/client");
  await build({ configFile: false, logLevel: "silent", root, build: { outDir: output, emptyOutDir: false,
    lib: { entry: path.join(root, "packages/ui/src/answer-comparison-pane.jsx"), formats: ["es"], fileName: "comparison" },
    rollupOptions: { external: ["react", "react-dom", "react-dom/client"] } } });
  const entry = (await readdir(output)).find((name) => name.startsWith("comparison") && /\.m?js$/u.test(name));
  const { AnswerComparisonPane } = await import(`${pathToFileURL(path.join(output, entry)).href}?v=${Date.now()}`);
  const container = dom.document.createElement("div");
  dom.document.body.appendChild(container);
  const reactRoot = createRoot(container);
  await act(async () => { reactRoot.render(createElement(AnswerComparisonPane, { api })); await Promise.resolve(); });
  const flush = () => act(async () => { await new Promise((resolve) => setTimeout(resolve, 15)); });
  await flush();
  const props = (node) => node[Object.keys(node).find((key) => key.startsWith("__reactProps$"))];
  const byLabel = (label) => findElements(container, (node) => node.getAttribute?.("aria-label") === label)[0];
  const button = (text) => findElements(container, (node) => node.tagName === "BUTTON" && node.textContent === text).at(-1);
  return { flush, byLabel, button, props, text: () => container.textContent,
    disabled: (node) => Boolean(props(node).disabled),
    click: async (node) => { assert.ok(node, "누를 단추가 있다"); await act(async () => { node.dispatchEvent(new MinimalEvent("click")); }); await flush(); },
    change: async (label, value) => { const input = byLabel(label); assert.ok(input, label); await act(async () => props(input).onChange({ target: { value }, currentTarget: input })); await flush(); },
    file: async (name, body) => { await act(async () => { await props(byLabel("사례 파일")).onChange({ target: { files: [{ name, size: body.length, text: async () => body }], value: name } }); }); await flush(); },
    close: async () => { await act(async () => reactRoot.unmount()); dom.restore(); await rm(output, { recursive: true, force: true }); } };
}

const judge = async (view) => {
  for (const which of ["가", "나"]) for (const item of ["내용", "근거", "조건"]) await view.change(`${which} ${item} ${which === "가" ? "맞음" : "틀림"}`, "on");
};

test("처음 화면: 세트·기본 모델·실행과 요약을 보이고 내부 식별값과 합계는 보이지 않는다", async () => {
  const view = await mount(fake({ runs: [aRun({ reason: "CALL_LIMIT", state: "failed", done: 1 })], readRun: { ...aRun({ reason: "CALL_LIMIT", state: "failed", done: 1 }), summary: summary({ editions: [1, 1] }) } }));
  try {
    for (const words of ["세트 · 2건", "기본(연결 · solar)", "사업 · 약관", "모델 호출 상한에 닿음", "이어 돌리기", "판정 안 됨", "지식 판본이 바뀜"]) assert.ok(view.text().includes(words), words);
    assert.doesNotMatch(view.text(), /conn-hidden|user-hidden|acs-|acr-|합계 /u);
  } finally { await view.close(); }
});

test("판정 창: 여섯 칸을 모두 골라야 저장되고, 저장하고 다음은 아직 판정하지 않은 다음 쌍을 연다", async () => {
  let done = false;
  const api = fake({ readRun: () => ({ ...aRun({ marked: done ? 1 : 0 }), summary: done ? summary({ waiting: 1, cases: [aCase("A1", "improved", { marked: true }), aCase("A2", "ungraded")] }) : summary() }),
    mark: (_run, id, _round, marks) => { done = true; return aPair(id, { marks }); } });
  const view = await mount(api);
  try {
    await view.click(view.button("판정하기"));
    for (const words of ["첫 답", "둘째 답", "정답 글", "조건 글", "약관 본문 · 3쪽"]) assert.ok(view.text().includes(words), words);
    assert.ok(!view.text().includes("끝난 방식"), "가린 동안 갈래 기록이 없다");
    assert.equal(view.disabled(view.button("저장하고 다음")), true);
    await judge(view);
    assert.equal(view.disabled(view.button("저장하고 다음")), false);
    await view.click(view.button("저장하고 다음"));
    const marked = api.calls.find(([name]) => name === "mark");
    assert.deepEqual(marked.slice(1, 4), [RUN, "A1", 1]);
    assert.deepEqual(marked[4], { 가: { content: "right", basis: "right", condition: "right" }, 나: { content: "wrong", basis: "wrong", condition: "wrong" } });
    assert.ok(view.byLabel("판정 A2"));
    assert.equal(view.disabled(view.button("저장")), true, "앞 쌍에서 고른 것이 남지 않는다");
  } finally { await view.close(); }
});

test("판정을 저장하면 서버가 밝힌 갈래를 보이고, 저장에 실패하면 고른 것을 지우지 않는다", async () => {
  let fail = true;
  const arm = (outcome) => ({ outcome, answer: "", cited: [], seconds: 12.4, error: null, calls: [{ reported: "solar-1" }], tools: [{ tool: "answerability_check", ok: true }] });
  const view = await mount(fake({ mark: (_run, id, _round, marks) => (fail ? failure("COMPARISON_STATE_INVALID", 409)
    : aPair(id, { marks, revealed: true, side_arms: { 가: "ontology", 나: "documents" }, arms: { ontology: arm("asked"), documents: arm("answered") }, guessable: true, unblinded: false, result: "improved" })) }));
  try {
    await view.click(view.button("판정하기"));
    await judge(view);
    await view.click(view.button("저장"));
    assert.ok(view.text().includes("지금 상태에서는 할 수 없습니다."));
    assert.equal(view.disabled(view.button("저장")), false);
    fail = false;
    await view.click(view.button("저장"));
    for (const words of ["가온톨로지 포함", "나문서만", "되물음", "12초", "1회 · solar-1", "갈래를 짐작할 수 있던 쌍", "나아짐"]) assert.ok(view.text().includes(words), words);
  } finally { await view.close(); }
});

test("시작은 예상 시간과 호출 상한을 보이고 한 번 더 확인받는다. 실패해 다시 눌러도 같은 요청이다", async () => {
  let fail = true;
  const api = fake({ start: () => { if (fail) { fail = false; return failure("COMPARISON_BUSY", 409); } return aRun(); } });
  const view = await mount(api);
  try {
    await view.change("반복", "2");
    await view.click(view.button("비교 시작"));
    assert.ok(!api.calls.some(([name]) => name === "start"));
    assert.ok(view.text().includes("약 20분"), view.text());        // 지난 실행: 쌍마다 5분 → 4쌍에 20분
    assert.equal(view.byLabel("모델 호출 상한").value, "80");
    await view.change("모델 호출 상한", "60");
    await view.click(view.button("시작"));
    assert.ok(view.text().includes("다른 비교가 돌고 있습니다"));
    await view.click(view.button("시작"));
    const starts = api.calls.filter(([name]) => name === "start");
    assert.deepEqual(starts, [1, 2].map(() => ["start", { set_id: SET, rounds: 2, call_limit: 60, model: null }, "request-0001"]));
  } finally { await view.close(); }
});

test("시작할 수 없는 이유가 있거나 다른 비교가 돌면 시작 단추가 잠긴다", async () => {
  const blocked = await mount(fake({ options: { packages: [PACKAGE], models: [MODEL], default_model: null, problems: ["COMPARISON_ONTOLOGY_UNAVAILABLE"] } }));
  try {
    assert.equal(blocked.disabled(blocked.button("비교 시작")), true);
    assert.ok(blocked.text().includes("온톨로지 지식 연결을 쓸 수 없습니다."));
  } finally { await blocked.close(); }
  const api = fake({ runs: [aRun({ state: "queued", done: 0, waiting_for_worker: true })], readRun: { ...aRun({ state: "queued", done: 0, waiting_for_worker: true }), summary: summary({ waiting: 0, cases: [] }) } });
  const view = await mount(api);
  try {
    assert.equal(view.disabled(view.button("비교 시작")), true);
    assert.ok(view.text().includes("작업자가 아직 잡지 않음"));
    assert.equal(view.button("실행 지우기"), undefined);
    await view.click(view.button("멈추기"));
    assert.ok(!api.calls.some(([name]) => name === "stop"));
    await view.click(view.button("멈추기"));
    assert.ok(api.calls.some(([name, id]) => name === "stop" && id === RUN));
  } finally { await view.close(); }
});

test("사례 파일은 확인 창을 거쳐 저장하고, 틀린 사례를 짚어 연다", async () => {
  let fail = true;
  const api = fake({ createSet: () => { if (fail) { fail = false; return failure("COMPARISON_CASES_INVALID", 400, { case: 2, field: "question" }); } return aSet(); } });
  const view = await mount(api);
  try {
    await view.file("x.json", "그냥 글");
    assert.ok(view.text().includes("JSON 파일이 아닙니다."));
    await view.file("x.json", "{}");
    assert.ok(view.text().includes("파일에서 사례를 찾지 못했습니다."));
    await view.file("세트.json", JSON.stringify({ name: "새 세트", cases: [{ id: "A1", group: "가능", question: "하나" }, { id: "A2", group: "가능", question: "" }] }));
    assert.equal(view.disabled(view.button("저장")), true, "업무 패키지를 골라야 한다");
    await view.change("업무 패키지", JSON.stringify(["p1", "w1"]));
    await view.click(view.button("저장"));
    assert.ok(view.text().includes("2번째 사례의 「질문」 값을 확인해 주세요."));
    assert.equal(view.byLabel("번호").value, "A2");
    await view.change("질문", "둘");
    await view.click(view.button("저장"));
    const [, body, requestId] = api.calls.filter(([name]) => name === "createSet").at(-1);
    assert.deepEqual(body, { name: "새 세트", package: { project_id: "p1", work_package_id: "w1" }, cases: [{ id: "A1", group: "가능", question: "하나" }, { id: "A2", group: "가능", question: "둘" }] });
    assert.equal(requestId, "request-0002", "내용을 고쳐 보냈으므로 새 요청이다");
  } finally { await view.close(); }
});

test("사례를 고치면 읽은 판으로 저장하고, 앞 실행과 견주면 바뀐 사례는 견주지 않는다", async () => {
  const before = aRun({ run_id: OLD, created_at: "2027-01-01T00:00:00+00:00" });
  const api = fake({ runs: [aRun(), before], changes: { rows: [{ case_id: "A1", before: "worse", after: "improved", changed_case: false }, { case_id: "A2", before: "worse", after: "worse", changed_case: true }], same_model: false, added: ["A3"], removed: [] } });
  const view = await mount(api);
  try {
    await view.click(view.button("사례 고치기"));
    await view.click(view.button("사례 더하기"));
    await view.change("번호", "A9");
    await view.click(view.button("저장"));
    const update = api.calls.find(([name]) => name === "updateSet");
    assert.deepEqual([update[1], update[2], update[3].cases.map((row) => row.id)], [SET, 2, ["A1", "A9"]]);
    await view.change("견줄 앞 실행", OLD);
    for (const words of ["모델이나 설정이 다른 실행입니다.", "A1나빠짐나아짐", "질문이나 정답이 바뀌어 견주지 않음", "더한 사례 A3"]) assert.ok(view.text().includes(words), words);
  } finally { await view.close(); }
});

test("견줄 수 없는 회차는 다른 회차를 판정하기 전에 이유만 보인다", async () => {
  const view = await mount(fake({ pair: (_run, id) => { const { sides: _sides, ...rest } = aPair(id); return { ...rest, status: "not_comparable", reasons: ["모델이 다름"] }; } }));
  try {
    await view.click(view.button("판정하기"));
    assert.ok(view.text().includes("비교 불가: 모델이 다름. 답은 다른 회차를 판정한 뒤 보임"));
    assert.equal(view.byLabel("문서만"), undefined);
  } finally { await view.close(); }
});

test("판정은 저장됐는데 목록을 못 읽으면 저장됐다고 보이고, 다음 쌍에서도 창은 그대로다", async () => {
  let down = false;
  const api = fake({ readRun: () => (down ? failure("X", 503) : { ...aRun(), summary: summary() }) });
  const view = await mount(api);
  try {
    await view.click(view.button("판정하기"));
    await judge(view);
    down = true;
    await view.click(view.button("저장하고 다음"));
    assert.ok(view.text().includes("저장됨. 목록을 다시 읽지 못했습니다."));
    assert.ok(!view.text().includes("요청을 처리하지 못했습니다"));
    down = false;
    const before = view.byLabel("판정 A1");
    await view.click(view.button("저장하고 다음"));
    assert.equal(view.byLabel("판정 A2"), before, "같은 창이라 포커스가 밖으로 나가지 않는다");
    assert.equal(view.disabled(view.button("저장")), true);
  } finally { await view.close(); }
});

test("닫기 확인은 다음 쌍으로 넘어가지 않는다", async () => {
  const view = await mount(fake());
  try {
    const right = async () => { for (const side of ["가", "나"]) for (const item of ["내용", "근거", "조건"]) await view.change(`${side} ${item} 맞음`, "on"); };
    await view.click(view.button("판정하기"));
    await right();
    await view.click(view.button("닫기"));
    assert.ok(view.button("버리고 닫기"));
    await view.click(view.button("저장하고 다음"));
    assert.ok(view.byLabel("판정 A2"));
    await right();
    assert.ok(!view.text().includes("저장하지 않은 내용이 있습니다."));
    await view.click(view.button("닫기"));
    assert.ok(view.byLabel("판정 A2") && view.button("버리고 닫기"));
  } finally { await view.close(); }
});

test("저장하지 않고 닫으면 한 번 알리고, 다시 누르면 닫는다", async () => {
  const view = await mount(fake());
  try {
    await view.click(view.button("판정하기"));
    await view.click(view.button("닫기"));
    assert.equal(view.byLabel("판정 A1"), undefined, "고친 것이 없으면 바로 닫힌다");
    await view.click(view.button("판정하기"));
    await view.change("메모", "쓰던 글");
    await view.click(view.button("닫기"));
    assert.ok(view.text().includes("저장하지 않은 내용이 있습니다."));
    await view.change("메모", "더 쓴 글");
    assert.ok(!view.text().includes("저장하지 않은 내용이 있습니다."), "이어 쓰면 처음부터 다시 묻는다");
    await view.click(view.button("닫기"));
    await view.click(view.button("버리고 닫기"));
    assert.equal(view.byLabel("판정 A1"), undefined);
    await view.click(view.button("사례 고치기"));
    await view.change("질문", "고치던 글");
    await view.click(view.button("취소"));
    assert.ok(view.byLabel("사례 고치기") && view.button("버리고 닫기"));
  } finally { await view.close(); }
});

test("내용을 고쳐 다시 보내면 새 요청이고, 시작한 뒤 목록을 못 읽어도 시작은 성공이다", async () => {
  let tries = 0;
  let down = false;
  const api = fake({ start: () => { tries += 1; if (tries < 3) return failure("COMPARISON_UNAVAILABLE", 503); down = true; return aRun({ run_id: OLD, state: "queued", done: 0 }); }, runs: () => (down ? failure("X", 503) : [aRun()]),
    readRun: (id) => ({ ...aRun(id === OLD ? { run_id: OLD, state: "queued", done: 0 } : {}), summary: summary({ waiting: 0, cases: [] }) }) });
  const view = await mount(api);
  try {
    await view.click(view.button("비교 시작"));
    await view.click(view.button("시작"));
    await view.click(view.button("시작"));
    await view.change("모델 호출 상한", "30");
    await view.click(view.button("시작"));
    assert.deepEqual(api.calls.filter(([name]) => name === "start").map((call) => call[2]), ["request-0001", "request-0001", "request-0002"]);
    assert.ok(view.text().includes("처리했습니다. 목록을 다시 읽지 못했습니다."));
    assert.ok(view.text().includes("차례 기다림"), "돌아온 실행이 목록에 먼저 들어간다");
    assert.equal(view.byLabel("비교 시작 확인"), undefined);
  } finally { await view.close(); }
});

test("이어 돌리기는 쓴 수와 상한을 보이고 고른 상한을 보낸다. 모두 썼으면 막는다", async () => {
  const part = aRun({ state: "failed", reason: "CALL_LIMIT", done: 1, calls: 40 });
  const api = fake({ runs: [part], readRun: { ...part, summary: summary() } });
  const view = await mount(api);
  try {
    await view.click(view.button("이어 돌리기"));
    assert.ok(view.text().includes("돌릴 쌍1쌍") && view.text().includes("쓴 호출40회"));
    assert.equal(view.byLabel("모델 호출 상한").value, "60");
    await view.change("모델 호출 상한", "40");
    assert.equal(view.disabled(view.button("이어 돌리기")), true, "쓴 수보다 커야 한다");
    await view.change("모델 호출 상한", "55");
    await view.click(view.button("이어 돌리기"));
    assert.deepEqual(api.calls.find(([name]) => name === "resume"), ["resume", RUN, 55]);
  } finally { await view.close(); }
  const full = aRun({ state: "done", done: 2, calls: 5000, call_limit: 5000 });
  const other = await mount(fake({ runs: [full], readRun: { ...full, summary: summary({ retryable: 1 }) } }));
  try {
    await other.click(other.button("재지 못한 것만 다시"));
    assert.ok(other.text().includes("5000회를 모두 썼습니다"));
    assert.equal(other.disabled(other.button("다시 돌리기")), true);
  } finally { await other.close(); }
});

test("지난 실행을 보고 있어도 도는 실행을 다시 읽고, 못 읽은 것은 다시 시도할 수 있다", async () => {
  const real = globalThis.setInterval;
  const ticks = [];
  let down = true;
  const api = fake({ runs: [aRun(), aRun({ run_id: OLD, state: "running", done: 1 })], options: () => (down ? failure("REQUEST_TIMEOUT", 504) : { packages: [PACKAGE], models: [MODEL], default_model: MODEL, problems: [] }),
    readRun: (id) => (id === RUN && down ? failure("X", 503) : { ...aRun({ run_id: id }), summary: summary() }) });
  globalThis.setInterval = (run, wait) => { if (wait !== 10_000) return real(run, wait); ticks.push(run); return 0; };
  const view = await mount(api);
  try {
    assert.ok(view.text().includes("응답이 늦어 끊었습니다."));
    assert.ok(view.text().includes("요청을 처리하지 못했습니다."));
    assert.equal(view.disabled(view.button("비교 시작")), true);
    down = false;
    await view.click(view.button("다시 시도"));             // 실행
    assert.ok(view.text().includes("유형별 결과"));
    await view.click(view.button("다시 시도"));             // 모델과 업무 패키지
    ticks.at(-1)();
    await view.flush();
    assert.ok(api.calls.some(([name, id]) => name === "readRun" && id === OLD));
    assert.equal(view.disabled(view.button("비교 시작")), false, "도는 실행이 끝난 것을 알아 시작이 풀린다");
  } finally { globalThis.setInterval = real; await view.close(); }
});

test("권한 없음·꺼짐·실패·빈 상태를 짧게 보인다", async () => {
  for (const [patch, words] of [[{ sets: failure("FORBIDDEN", 403) }, "관리자만 쓸 수 있습니다."], [{ sets: failure("NOT_FOUND", 404) }, "꺼져 있는 기능입니다."], [{ runs: failure("X", 503) }, "다시 시도"], [{ sets: [], runs: [] }, "결과 없음"]]) {
    const view = await mount(fake(patch));
    try { assert.ok(view.text().includes(words), words); } finally { await view.close(); }
  }
});

test("BFF는 답변 비교 경로만 작업공간을 붙여 넘기고 쓰기는 출처를 확인한다", async () => {
  const seen = [];
  const proxy = createBffProxy({ baseUrl: new URL("https://api.example.com"), publicOrigin: new URL("https://app.example.com"), fetchImpl: async (url, init) => {
    const at = new URL(String(url));
    seen.push([init.method, at.pathname.replace("/api/v1/admin/answer-comparison", "") + at.search, new Headers(init.headers)]);
    return init.method === "DELETE" ? new Response(null, { status: 204 }) : Response.json({ data: { sets: [], runs: [] }, meta: { trace_id: "trace" } });
  } });
  const send = (url, init) => {
    const at = new URL(url, "https://app.example.com");
    const write = init.method !== "GET" ? { origin: "https://app.example.com", referer: "https://app.example.com/settings/answer-comparison" } : {};
    return proxy(new Request(at, { method: init.method, body: init.body, headers: { ...init.headers, ...write, cookie: "__Host-daon_session=opaque-session" } }), at.pathname.replace("/bff/api/", "").split("/").map(decodeURIComponent));
  };
  const api = createAnswerComparisonApi({ fetchImpl: send, getSession: async () => ({ workspace_id: "workspace-1" }) });
  await api.options(); await api.sets(); await api.readSet(SET); await api.deleteSet(SET); await api.runs(); await api.readRun(RUN); await api.stop(RUN); await api.resume(RUN, 60); await api.retry(RUN, 60);
  await api.pair(RUN, "A-1", 3); await api.mark(RUN, "A-1", 1, {}, ""); await api.changes(RUN, OLD); await api.exportRun(RUN); await api.deleteRun(RUN);
  await api.start({ set_id: SET }, "request-id-0000000001");
  await api.createSet({ cases: ["가".repeat(300_000)] }, "request-id-0000000002");
  await api.updateSet(SET, 7, {});
  const q = "?workspace_id=workspace-1";
  assert.deepEqual(seen.map(([method, at]) => `${method} ${at}`), [`GET /options${q}`, `GET /sets${q}`, `GET /sets/${SET}${q}`, `DELETE /sets/${SET}${q}`, `GET /runs${q}`, `GET /runs/${RUN}${q}`,
    ...["stop", "resume", "retry"].map((name) => `POST /runs/${RUN}/${name}${q}`), `GET /runs/${RUN}/cases/A-1/3${q}`, `POST /runs/${RUN}/cases/A-1/1/marks${q}`, `GET /runs/${RUN}/compare${q}&with=${OLD}`,
    `GET /runs/${RUN}/export${q}`, `DELETE /runs/${RUN}${q}`, `POST /runs${q}`, `POST /sets${q}`, `PUT /sets/${SET}${q}`]);
  assert.equal(seen.at(-1)[2].get("if-match"), '"7"');
  assert.equal(seen.at(-2)[2].get("idempotency-key"), "request-id-0000000002");
  const count = seen.length;
  await assert.rejects(api.createSet({ cases: ["가".repeat(500_000)] }, "request-id-0000000003"), (error) => error.status === 413);
  const at = async (method, where, origin = "https://app.example.com") => (await proxy(new Request(`https://app.example.com/bff/api/admin/answer-comparison/${where}`, { method, ...(method === "GET" ? {} : { body: "{}" }),
    headers: { "content-type": "application/json", origin, referer: `${origin}/`, cookie: "__Host-daon_session=opaque-session" } }), ["admin", "answer-comparison", ...where.split("?")[0].split("/")])).status;
  assert.equal(await at("POST", `runs${q}`, "https://evil.example"), 403);
  assert.equal(await at("PUT", `runs/${RUN}${q}`), 405);
  for (const where of [`runs/bad${q}`, `sets/${RUN}${q}`, `runs/${RUN}/other${q}`, `runs/${RUN}/cases/A1/4${q}`]) assert.equal(await at("GET", where), 404, where);
  assert.equal(await at("GET", `runs${q}&other=1`), 400);
  assert.equal(seen.length, count);
});

test("설정의 지식 연결 옆에서 열 수 있다", async () => {
  for (const page of ["knowledge-connectors", "tts-engines"]) assert.match(await readFile(path.join(root, `apps/web/app/settings/${page}/page.jsx`), "utf8"), /href="\/settings\/answer-comparison">답변 비교</u);
});
