"use client";

import { secureUuid } from "@daon2-user/ui/secure-uuid";

import { getCurrentNotebookSession } from "./notebook-api.js";

// 답변 비교 BFF 클라이언트(WO-N18). 모든 요청에 지금 연 작업공간을 붙인다. 응답 오류는 안전한 코드와 틀린 사례의 자리만 쓴다.
const BASE = "/bff/api/admin/answer-comparison";
const ERROR_CODE = /^[A-Z][A-Z0-9_]{2,63}$/u;
const isObject = (value) => value !== null && typeof value === "object" && !Array.isArray(value);

export class AnswerComparisonError extends Error {
  constructor(code, status, details = null) {
    super(code);
    this.code = code;
    this.status = status;
    this.details = details;
  }
}

async function failure(response) {
  let payload = null;
  try { payload = await response.json(); } catch { /* 본문이 없으면 일반 코드를 쓴다. */ }
  const code = payload?.error?.code;
  const details = payload?.error?.details;
  return new AnswerComparisonError(typeof code === "string" && ERROR_CODE.test(code) ? code : "COMPARISON_REQUEST_FAILED", response.status,
    Number.isSafeInteger(details?.case) && typeof details?.field === "string" ? { case: details.case, field: details.field } : null);
}

export function createAnswerComparisonApi({ fetchImpl = (...args) => fetch(...args), getSession = getCurrentNotebookSession } = {}) {
  let workspace = null;
  const call = async (method, path, { body, requestId, version, query = {} } = {}) => {
    if (workspace === null) {
      workspace = getSession().then((session) => session.workspace_id);
      workspace.catch(() => { workspace = null; });
    }
    const search = new URLSearchParams({ workspace_id: await workspace, ...query });
    const headers = {};
    if (requestId) headers["Idempotency-Key"] = requestId;
    if (version !== undefined) headers["If-Match"] = `"${version}"`;
    if (body !== undefined) headers["Content-Type"] = "application/json";
    const response = await fetchImpl(`${BASE}${path}?${search}`, { method, credentials: "same-origin", cache: "no-store", headers, ...(body === undefined ? {} : { body: JSON.stringify(body) }) });
    if (!response.ok) throw await failure(response);
    if (response.status === 204) return null;
    let payload = null;
    try { payload = await response.json(); } catch { /* 아래에서 거른다. */ }
    if (!isObject(payload?.data)) throw new AnswerComparisonError("COMPARISON_RESPONSE_INVALID", response.status);
    return payload.data;
  };
  const list = async (path, name) => {
    const data = await call("GET", path);
    if (!Array.isArray(data[name])) throw new AnswerComparisonError("COMPARISON_RESPONSE_INVALID", 200);
    return data[name];
  };
  const pairPath = (runId, caseId, round) => `/runs/${runId}/cases/${encodeURIComponent(caseId)}/${round}`;
  return {
    // 응답을 못 받아 다시 누를 때 같은 값을 써야 두 번 만들어지지 않는다. 이 값은 화면이 들고 있는다.
    newRequestId: () => `comparison-${secureUuid()}`,
    options: () => call("GET", "/options"),
    sets: () => list("/sets", "sets"),
    readSet: (setId) => call("GET", `/sets/${setId}`),
    createSet: (body, requestId) => call("POST", "/sets", { body, requestId }),
    updateSet: (setId, version, body) => call("PUT", `/sets/${setId}`, { body, version }),
    deleteSet: (setId) => call("DELETE", `/sets/${setId}`),
    runs: () => list("/runs", "runs"),
    readRun: (runId) => call("GET", `/runs/${runId}`),
    start: (body, requestId) => call("POST", "/runs", { body, requestId }),
    stop: (runId) => call("POST", `/runs/${runId}/stop`, { body: {} }),
    resume: (runId, callLimit) => call("POST", `/runs/${runId}/resume`, { body: { call_limit: callLimit } }),
    retry: (runId, callLimit) => call("POST", `/runs/${runId}/retry`, { body: { call_limit: callLimit } }),
    deleteRun: (runId) => call("DELETE", `/runs/${runId}`),
    pair: (runId, caseId, round) => call("GET", pairPath(runId, caseId, round)),
    mark: (runId, caseId, round, marks, note) => call("POST", `${pairPath(runId, caseId, round)}/marks`, { body: { marks, note } }),
    changes: (runId, before) => call("GET", `/runs/${runId}/compare`, { query: { with: before } }),
    exportRun: (runId) => call("GET", `/runs/${runId}/export`),
  };
}
