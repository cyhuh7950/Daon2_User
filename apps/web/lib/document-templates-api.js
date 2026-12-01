"use client";

// 문서 템플릿 BFF 클라이언트(WO-N11 ③-0). 직접 fetch 금지: fetchImpl 기본 인자, same-origin 쿠키.
// 오류는 안전한 코드만 노출한다. 올리기 본문과 내려받기 응답은 파일 바이트다.

const TEMPLATE_ID = /^dt-[0-9a-f]{32}$/u;
const WORKSPACE_ID = /^[A-Za-z0-9][A-Za-z0-9._:-]{0,127}$/u;
const ERROR_CODE = /^[A-Z][A-Z0-9_]{2,63}$/u;
const MAX_UPLOAD_BYTES = 25 * 1024 * 1024;
const FORMATS = new Set(["pptx", "docx"]);
const SCOPES = new Set(["org", "workspace"]);
const ORIGINS = new Set(["upload", "generated"]);
export const TEMPLATE_CONTENT_TYPES = Object.freeze({
  pptx: "application/vnd.openxmlformats-officedocument.presentationml.presentation",
  potx: "application/vnd.openxmlformats-officedocument.presentationml.template",
  docx: "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
  dotx: "application/vnd.openxmlformats-officedocument.wordprocessingml.template",
});

const isObject = (value) => value !== null && typeof value === "object" && !Array.isArray(value);

export class DocumentTemplateError extends Error {
  constructor(code, status) {
    super(code);
    this.code = code;
    this.status = status;
  }
}

async function failure(response) {
  let code = "DOCUMENT_TEMPLATE_REQUEST_FAILED";
  try {
    const payload = await response.json();
    if (typeof payload?.error?.code === "string" && ERROR_CODE.test(payload.error.code)) code = payload.error.code;
  } catch {
    // 본문이 없으면 일반 코드를 쓴다.
  }
  return new DocumentTemplateError(code, response.status);
}

async function send(method, url, { body, headers = {}, signal, fetchImpl = fetch } = {}) {
  const init = { method, credentials: "same-origin", cache: "no-store", signal, headers: { ...headers } };
  if (body instanceof Uint8Array || body instanceof ArrayBuffer || (typeof Blob !== "undefined" && body instanceof Blob)) {
    init.body = body;
  } else if (body !== undefined) {
    init.headers["Content-Type"] = "application/json";
    init.body = JSON.stringify(body);
  } else if (method !== "GET") {
    init.headers["Content-Type"] = "application/json";
    init.body = "{}";
  }
  const response = await fetchImpl(url, init);
  if (!response.ok) throw await failure(response);
  return response;
}

async function data(response) {
  let payload;
  try {
    payload = await response.json();
  } catch {
    throw new DocumentTemplateError("DOCUMENT_TEMPLATE_RESPONSE_INVALID", response.status);
  }
  if (!isObject(payload) || !isObject(payload.data)) throw new DocumentTemplateError("DOCUMENT_TEMPLATE_RESPONSE_INVALID", response.status);
  return payload.data;
}

const validTemplate = (item) => isObject(item) && TEMPLATE_ID.test(item.template_id ?? "") && SCOPES.has(item.scope)
  && FORMATS.has(item.format) && typeof item.name === "string" && item.name.length > 0 && ORIGINS.has(item.origin)
  && typeof item.is_org_default === "boolean";

function templates(payload, status) {
  if (!Array.isArray(payload.templates) || !payload.templates.every(validTemplate)) throw new DocumentTemplateError("DOCUMENT_TEMPLATE_RESPONSE_INVALID", status);
  return payload.templates;
}

function one(payload, status) {
  if (!validTemplate(payload)) throw new DocumentTemplateError("DOCUMENT_TEMPLATE_RESPONSE_INVALID", status);
  return payload;
}

const checkId = (templateId) => { if (!TEMPLATE_ID.test(templateId ?? "")) throw new DocumentTemplateError("DOCUMENT_TEMPLATE_INPUT_INVALID", 0); };
const checkWorkspace = (workspaceId) => { if (!WORKSPACE_ID.test(workspaceId ?? "")) throw new DocumentTemplateError("DOCUMENT_TEMPLATE_INPUT_INVALID", 0); };

export async function listOrgDocumentTemplates({ signal, fetchImpl } = {}) {
  const response = await send("GET", "/bff/api/admin/document-templates", { signal, fetchImpl });
  return templates(await data(response), response.status);
}

/** file: { name, bytes(Uint8Array|ArrayBuffer|Blob) }. 형식·Content-Type은 확장자로 정한다. */
export async function uploadOrgDocumentTemplate(file, { signal, fetchImpl } = {}) {
  const name = typeof file?.name === "string" ? file.name.trim() : "";
  const extension = /\.([A-Za-z]+)$/u.exec(name)?.[1]?.toLowerCase();
  const contentType = TEMPLATE_CONTENT_TYPES[extension];
  const size = file?.bytes?.byteLength ?? file?.bytes?.size ?? 0;
  if (!contentType || !name || size <= 0) throw new DocumentTemplateError("UNSUPPORTED_FORMAT", 0);
  if (size > MAX_UPLOAD_BYTES) throw new DocumentTemplateError("REQUEST_TOO_LARGE", 0);
  const response = await send("POST", "/bff/api/admin/document-templates", {
    body: file.bytes, headers: { "Content-Type": contentType, "X-Template-Filename": `UTF-8''${encodeURIComponent(name)}` }, signal, fetchImpl });
  return one(await data(response), response.status);
}

export async function setOrgDefaultDocumentTemplate(templateId, { signal, fetchImpl } = {}) {
  checkId(templateId);
  const response = await send("POST", `/bff/api/admin/document-templates/${templateId}/default`, { signal, fetchImpl });
  return one(await data(response), response.status);
}

export async function deleteOrgDocumentTemplate(templateId, { signal, fetchImpl } = {}) {
  checkId(templateId);
  await send("DELETE", `/bff/api/admin/document-templates/${templateId}`, { signal, fetchImpl });
}

export async function listWorkspaceDocumentTemplates(workspaceId, { signal, fetchImpl } = {}) {
  checkWorkspace(workspaceId);
  const response = await send("GET", `/bff/api/workspaces/${encodeURIComponent(workspaceId)}/document-templates`, { signal, fetchImpl });
  return templates(await data(response), response.status);
}

/** { bytes: Uint8Array, filename, contentType }. 파일 이름은 응답 Content-Disposition(UTF-8 이름 우선). */
export async function downloadDocumentTemplate(workspaceId, templateId, { signal, fetchImpl } = {}) {
  checkWorkspace(workspaceId);
  checkId(templateId);
  const response = await send("GET", `/bff/api/workspaces/${encodeURIComponent(workspaceId)}/document-templates/${templateId}/content`, { signal, fetchImpl });
  const disposition = response.headers.get("content-disposition") ?? "";
  let filename = "template";
  const encoded = /filename\*=UTF-8''([^;]+)/iu.exec(disposition)?.[1];
  const plain = /filename="([^"]+)"/iu.exec(disposition)?.[1];
  try {
    filename = encoded ? decodeURIComponent(encoded) : (plain ?? filename);
  } catch {
    filename = plain ?? filename;
  }
  return { bytes: new Uint8Array(await response.arrayBuffer()), filename, contentType: response.headers.get("content-type") ?? "application/octet-stream" };
}

export async function renameDocumentTemplate(workspaceId, templateId, name, { signal, fetchImpl } = {}) {
  checkWorkspace(workspaceId);
  checkId(templateId);
  const clean = typeof name === "string" ? name.trim() : "";
  if (clean.length < 1 || clean.length > 80) throw new DocumentTemplateError("DOCUMENT_TEMPLATE_INVALID", 0);
  const response = await send("PATCH", `/bff/api/workspaces/${encodeURIComponent(workspaceId)}/document-templates/${templateId}`, { body: { name: clean }, signal, fetchImpl });
  return one(await data(response), response.status);
}

export async function deleteWorkspaceDocumentTemplate(workspaceId, templateId, { signal, fetchImpl } = {}) {
  checkWorkspace(workspaceId);
  checkId(templateId);
  await send("DELETE", `/bff/api/workspaces/${encodeURIComponent(workspaceId)}/document-templates/${templateId}`, { signal, fetchImpl });
}

export async function promoteDocumentTemplate(workspaceId, templateId, { signal, fetchImpl } = {}) {
  checkWorkspace(workspaceId);
  checkId(templateId);
  const response = await send("POST", `/bff/api/workspaces/${encodeURIComponent(workspaceId)}/document-templates/${templateId}/promote`, { signal, fetchImpl });
  return one(await data(response), response.status);
}
