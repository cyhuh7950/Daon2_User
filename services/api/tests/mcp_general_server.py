"""바깥 MCP 서버를 흉내 낸다(시험 전용). 이벤트 스트림 응답, 글 형식 결과, 이전 규격, 세션, 여러 인증 방식을 켜고 끈다."""
from __future__ import annotations

import json
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

TOOLS = [
    {"name": "search_docs", "description": "문서를 찾는다", "inputSchema": {"type": "object", "properties": {"query": {"type": "string"}}, "required": ["query"]}},
    {"name": "create_issue", "description": "이슈를 만든다", "inputSchema": {"type": "object", "properties": {"title": {"type": "string"}}}},
]


class GeneralMcpServer:
    def __init__(self, *, sse=True, protocol="2025-03-26", token=None, header=None, query=None, tools=None, result=None, hold_open=False, status=None, drip=0.0):
        self.requests: list[dict] = []
        outer = self

        class Handler(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def log_message(self, *args):
                pass

            def _plain(self, code, body=b""):
                self.send_response(code)
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def do_POST(self):
                body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
                outer.requests.append({"body": body, "headers": {k.lower(): v for k, v in self.headers.items()}, "path": self.path})
                if status:
                    return self._plain(status)
                if token and self.headers.get("Authorization") != f"Bearer {token}":
                    return self._plain(401)
                if header and self.headers.get(header[0]) != header[1]:
                    return self._plain(401)
                if query and query not in self.path:
                    return self._plain(401)
                if "text/event-stream" not in self.headers.get("Accept", ""):
                    return self._plain(406)
                method = body["method"]
                if method.startswith("notifications/"):
                    return self._plain(202)
                if method == "initialize":
                    answer = {"result": {"protocolVersion": protocol, "capabilities": {"tools": {}}, "serverInfo": {"name": "general", "version": "1"}}}
                elif self.headers.get("Mcp-Session-Id") != "s-1":
                    return self._plain(400)
                elif method == "tools/list":
                    listed = TOOLS if tools is None else tools
                    cursor = int(body.get("params", {}).get("cursor", "0"))
                    page = {"tools": listed[cursor:cursor + 20]}
                    if cursor + 20 < len(listed):
                        page["nextCursor"] = str(cursor + 20)
                    answer = {"result": page}
                elif method == "tools/call":
                    answer = {"result": result or {"content": [{"type": "text", "text": f"찾은 글: {body['params']['arguments'].get('query')}"}]}}
                else:
                    answer = {"error": {"code": -32601, "message": "no"}}
                message = json.dumps({"jsonrpc": "2.0", "id": body["id"], **answer}, ensure_ascii=False)
                if not sse:
                    raw, kind = message.encode(), "application/json"
                    self.send_response(200)
                    self.send_header("Content-Length", str(len(raw)))
                else:
                    note = json.dumps({"jsonrpc": "2.0", "method": "notifications/message", "params": {}})
                    raw, kind = f": hi\r\nevent: message\r\ndata: {note}\r\n\r\nevent: message\r\ndata: {message}\r\n\r\n".encode(), "text/event-stream"
                    self.send_response(200)
                    self.send_header("Connection", "close")
                    self.close_connection = True
                self.send_header("Content-Type", kind)
                if method == "initialize":
                    self.send_header("Mcp-Session-Id", "s-1")
                self.end_headers()
                if drip and method == "tools/call":
                    try:
                        for n in range(len(raw)):
                            self.wfile.write(raw[n:n + 1])
                            self.wfile.flush()
                            time.sleep(drip)
                    except OSError:
                        self.close_connection = True
                    return
                self.wfile.write(raw)
                self.wfile.flush()
                if hold_open and sse:
                    outer.release.wait(10)

        self.release = threading.Event()
        self.httpd = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.httpd.daemon_threads = True
        self.url = f"http://127.0.0.1:{self.httpd.server_address[1]}/mcp"

    def __enter__(self):
        threading.Thread(target=self.httpd.serve_forever, daemon=True).start()
        return self

    def __exit__(self, *exc):
        self.release.set()
        self.httpd.shutdown()
        self.httpd.server_close()
