// 사용자 그림 설정(스튜디오 삽화)을 같은 출처 BFF로만 읽고 쓴다.
export const STUDIO_IMAGE_ON_FAILURE = Object.freeze(["skip", "stop"]);
export const STUDIO_IMAGE_EXPRESSIONS = Object.freeze(["basic", "editable"]);
const PUBLIC_ERRORS = new Set(["STUDIO_IMAGE_LIMIT_EXCEEDED", "STUDIO_IMAGE_MODEL_INVALID"]);

function failure(code) {
  const error = new Error(code);
  error.code = code;
  return error;
}

const keysOf = (value) => (value && typeof value === "object" && !Array.isArray(value) ? Object.keys(value).sort().join(",") : "");
const filled = (value) => typeof value === "string" && value.length > 0;
const isModel = (value) => keysOf(value) === "connection_id,model_id" && filled(value.connection_id) && filled(value.model_id);
const isModelChoice = (value) => keysOf(value) === "connection_id,label,model_id" && filled(value.connection_id) && filled(value.model_id) && filled(value.label);

// image_model은 저장한 그림 모델(없으면 null = Workspace 기본 모델), image_models는 지금 고를 수 있는 모델이다. 연결이 끊긴 저장 모델은 목록에 없을 수 있다.
function exactPreference(payload) {
  const value = payload?.data;
  if (keysOf(value) !== "expression,image_model,image_models,inspect,max_images,on_failure,org_max"
    || !STUDIO_IMAGE_ON_FAILURE.includes(value.on_failure) || typeof value.inspect !== "boolean"
    || !Number.isInteger(value.max_images) || !Number.isInteger(value.org_max)
    || !STUDIO_IMAGE_EXPRESSIONS.includes(value.expression) || (value.image_model !== null && !isModel(value.image_model))
    || !Array.isArray(value.image_models) || !value.image_models.every(isModelChoice)) {
    throw failure("STUDIO_IMAGE_PREFERENCE_RESPONSE_INVALID");
  }
  return { on_failure: value.on_failure, inspect: value.inspect, max_images: value.max_images, org_max: value.org_max,
    expression: value.expression, image_model: value.image_model, image_models: value.image_models };
}

async function request(method, input) {
  const options = { method, credentials: "same-origin", headers: {} };
  if (method === "PUT") {
    options.headers["Content-Type"] = "application/json";
    const body = { on_failure: input.on_failure, inspect: input.inspect, max_images: input.max_images };
    // 표현·그림 모델은 바꿀 때만 보낸다. 빠진 키는 서버가 이전 값을 지킨다(연결이 끊긴 저장 모델을 다시 보내면 거절된다).
    if (Object.hasOwn(input, "expression")) body.expression = input.expression;
    if (Object.hasOwn(input, "image_model")) body.image_model = input.image_model && { connection_id: input.image_model.connection_id, model_id: input.image_model.model_id };
    options.body = JSON.stringify(body);
  }
  let response;
  try { response = await fetch("/bff/api/preferences/studio-image", options); }
  catch { throw failure("STUDIO_IMAGE_PREFERENCE_UNAVAILABLE"); }
  if (!response.ok) {
    const body = await response.json().catch(() => null);
    throw failure(PUBLIC_ERRORS.has(body?.error?.code) ? body.error.code : "STUDIO_IMAGE_PREFERENCE_UNAVAILABLE");
  }
  try { return exactPreference(await response.json()); }
  catch (error) { if (error?.code) throw error; throw failure("STUDIO_IMAGE_PREFERENCE_RESPONSE_INVALID"); }
}

export const getStudioImagePreference = () => request("GET");
export const saveStudioImagePreference = (value) => request("PUT", value);
