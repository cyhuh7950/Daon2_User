// 사용자 그림 설정(스튜디오 삽화)을 같은 출처 BFF로만 읽고 쓴다.
export const STUDIO_IMAGE_ON_FAILURE = Object.freeze(["skip", "stop"]);

function failure(code) {
  const error = new Error(code);
  error.code = code;
  return error;
}

function exactPreference(payload) {
  const value = payload?.data;
  const keys = value && !Array.isArray(value) ? Object.keys(value).sort().join(",") : "";
  if (keys !== "inspect,max_images,on_failure,org_max"
    || !STUDIO_IMAGE_ON_FAILURE.includes(value.on_failure) || typeof value.inspect !== "boolean"
    || !Number.isInteger(value.max_images) || !Number.isInteger(value.org_max)) {
    throw failure("STUDIO_IMAGE_PREFERENCE_RESPONSE_INVALID");
  }
  return { on_failure: value.on_failure, inspect: value.inspect, max_images: value.max_images, org_max: value.org_max };
}

async function request(method, input) {
  const options = { method, credentials: "same-origin", headers: {} };
  if (method === "PUT") {
    options.headers["Content-Type"] = "application/json";
    options.body = JSON.stringify({ on_failure: input.on_failure, inspect: input.inspect, max_images: input.max_images });
  }
  let response;
  try { response = await fetch("/bff/api/preferences/studio-image", options); }
  catch { throw failure("STUDIO_IMAGE_PREFERENCE_UNAVAILABLE"); }
  if (!response.ok) {
    const body = await response.json().catch(() => null);
    throw failure(body?.error?.code === "STUDIO_IMAGE_LIMIT_EXCEEDED" ? "STUDIO_IMAGE_LIMIT_EXCEEDED" : "STUDIO_IMAGE_PREFERENCE_UNAVAILABLE");
  }
  try { return exactPreference(await response.json()); }
  catch (error) { if (error?.code) throw error; throw failure("STUDIO_IMAGE_PREFERENCE_RESPONSE_INVALID"); }
}

export const getStudioImagePreference = () => request("GET");
export const saveStudioImagePreference = (value) => request("PUT", value);
