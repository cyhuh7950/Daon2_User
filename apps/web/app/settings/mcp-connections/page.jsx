"use client";

import { McpConnectionsPane } from "@daon2-user/ui/mcp-connections";

import { checkMcpConnection, connectMcp, disconnectMcp, listMcpConnections, replaceMcpKey, setMcpTools } from "../../../lib/mcp-connections-api.js";

const api = { list: listMcpConnections, connect: connectMcp, check: checkMcpConnection, replaceKey: replaceMcpKey, setTools: setMcpTools, disconnect: disconnectMcp };

export default function McpConnectionsPage() {
  return <main className="knowledge-connectors-page">
    <nav className="organization-settings-navigation"><a href="/notebooks">Notebook으로</a> · <a href="/settings/model-connections">모델 연결</a></nav>
    <McpConnectionsPane api={api} />
  </main>;
}
