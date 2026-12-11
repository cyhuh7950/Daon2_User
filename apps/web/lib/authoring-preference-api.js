// 사용자 「자료 작성」 설정(근거 없을 때 계속/멈춤)을 같은 출처 BFF로만 읽고 쓴다.
export const AUTHORING_ON_MISSING_EVIDENCE = Object.freeze(["continue", "stop"]);

function failure(code) {
  const error = new Error(code);
  error.code = code;
  return error;
}

function exactPreference(payload) {
  const value = payload?.data;
  const keys = value && !Array.isArray(value) ? Object.keys(value).sort().join(",") : "";
  if (keys !== "on_missing_evidence" || !AUTHORING_ON_MISSING_EVIDENCE.includes(value.on_missing_evidence)) {
    throw failure("AUTHORING_PREFERENCE_RESPONSE_INVALID");
  }
  return { on_missing_evidence: value.on_missing_evidence };
}

async function request(method, input) {
  const options = { method, credentials: "same-origin", headers: {} };
  if (method === "PUT") {
    options.headers["Content-Type"] = "application/json";
    options.body = JSON.stringify({ on_missing_evidence: input.on_missing_evidence });
  }
  let response;
  try { response = await fetch("/bff/api/preferences/authoring", options); }
  catch { throw failure("AUTHORING_PREFERENCE_UNAVAILABLE"); }
  if (!response.ok) throw failure("AUTHORING_PREFERENCE_UNAVAILABLE");
  try { return exactPreference(await response.json()); }
  catch (error) { if (error?.code) throw error; throw failure("AUTHORING_PREFERENCE_RESPONSE_INVALID"); }
}

export const getAuthoringPreference = () => request("GET");
export const saveAuthoringPreference = (value) => request("PUT", value);
