"use client";

import { secureUuid } from "@daon2-user/ui/secure-uuid";

// 설정 「MCP 연결」 BFF 클라이언트(WO-N14). 직접 fetch 금지: fetchImpl 기본 인자, same-origin 쿠키, 쓰기는 Idempotency-Key.
// 인증키는 요청 본문에만 싣고 응답·화면에는 남기지 않는다(has_credential만 받는다).

const CONNECTION_ID = /^mcp-[0-9a-f]{32}$/u;
const ERROR_CODE = /^[A-Z][A-Z0-9_]{2,63}$/u;
const BASE = "/bff/api/mcp-connections";
const isObject = (value) => value !== null && typeof value === "object" && !Array.isArray(value);

export class McpConnectionError extends Error {
  constructor(code, status) {
    super(code);
    this.code = code;
    this.status = status;
  }
}

const validTool = (tool) => isObject(tool) && typeof tool.name === "string" && typeof tool.enabled === "boolean" && typeof tool.read === "boolean";
const validConnection = (item) => isObject(item) && CONNECTION_ID.test(item.connection_id ?? "") && typeof item.name === "string"
  && typeof item.status === "string" && typeof item.mine === "boolean" && Array.isArray(item.tools) && item.tools.every(validTool);

async function call(method, url, valid, { body, signal, fetchImpl = fetch } = {}) {
  const init = { method, credentials: "same-origin", cache: "no-store", signal, headers: {} };
  if (method !== "GET") init.headers["Idempotency-Key"] = `mcp-connection-${secureUuid()}`;
  if (body !== undefined) {
    init.headers["Content-Type"] = "application/json";
    init.body = JSON.stringify(body);
  }
  const response = await fetchImpl(url, init);
  if (response.ok && response.status === 204) return null;
  const payload = await response.json().catch(() => null);
  if (!response.ok) {
    const code = payload?.error?.code;
    throw new McpConnectionError(typeof code === "string" && ERROR_CODE.test(code) ? code : "MCP_REQUEST_FAILED", response.status);
  }
  if (!isObject(payload?.data) || !valid(payload.data)) throw new McpConnectionError("MCP_RESPONSE_INVALID", response.status);
  return payload.data;
}

function path(connectionId, tail = "") {
  if (!CONNECTION_ID.test(connectionId ?? "")) throw new McpConnectionError("MCP_CONNECTION_NOT_FOUND", 0);
  return `${BASE}/${connectionId}${tail}`;
}

/** {connections, can_share}. can_share가 true면 관리자라 「모두 함께 쓰기」를 켤 수 있다. */
export const listMcpConnections = (options) => call("GET", BASE, (data) => Array.isArray(data.connections) && data.connections.every(validConnection)
  && typeof data.can_share === "boolean", options);
/** input: {preset:"open_law", credential} 또는 {name, endpoint_url, auth_kind, header_name?, credential?}, 공통으로 shared. */
export const connectMcp = (input, options) => call("POST", BASE, validConnection, { ...options, body: input });
export const checkMcpConnection = async (id, options) => call("POST", path(id, "/check"), validConnection, { ...options, body: {} });
export const replaceMcpKey = async (id, credential, options) => call("PUT", path(id, "/credential"), validConnection, { ...options, body: { credential } });
export const setMcpTools = async (id, enabledTools, options) => call("PUT", path(id, "/tools"), validConnection, { ...options, body: { enabled_tools: enabledTools } });
export const disconnectMcp = async (id, options) => call("DELETE", path(id), () => true, options);
