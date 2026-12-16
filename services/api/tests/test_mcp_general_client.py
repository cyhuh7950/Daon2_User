"""바깥 MCP 서버와 통신한다(WO-N14): 이벤트 스트림, 글 형식 결과, 이전 규격, 헤더 인증, 주소 확인."""
from __future__ import annotations

import time

import pytest
from mcp_general_server import GeneralMcpServer

from daon2_user_api.mcp_client import HttpJsonRpcTransport, McpClient, McpError


def client(server, **options):
    return McpClient(HttpJsonRpcTransport(server.url, timeout_seconds=5, general=True, **options), general=True)


@pytest.mark.parametrize("sse", [True, False])
@pytest.mark.parametrize("protocol", ["2024-11-05", "2025-03-26", "2025-06-18", "2025-11-25"])
def test_connects_lists_and_calls(sse, protocol):
    with GeneralMcpServer(sse=sse, protocol=protocol) as server:
        c = client(server)
        assert c.connect().protocol_version == protocol
        assert [t["name"] for t in c.list_tools()] == ["search_docs", "create_issue"]
        result = c.call_tool("search_docs", {"query": "휴가"})
        assert result.text == "찾은 글: 휴가" and result.structured == {} and not result.is_error


def test_does_not_wait_for_a_stream_that_stays_open():
    with GeneralMcpServer(hold_open=True) as server:
        started = time.monotonic()
        client(server).connect()
        assert time.monotonic() - started < 4


def test_reads_every_page_of_tools():
    tools = [{"name": f"get_{i}", "inputSchema": {"type": "object"}} for i in range(45)]
    with GeneralMcpServer(tools=tools) as server:
        c = client(server)
        c.connect()
        assert len(c.list_tools()) == 45


def test_custom_header_and_rejected_key():
    with GeneralMcpServer(header=("X-API-Key", "k-12345678")) as server:
        assert client(server, extra_headers={"X-API-Key": "k-12345678"}).connect()
        with pytest.raises(McpError) as caught:
            client(server).connect()
        assert caught.value.code == "MCP_UNAUTHENTICATED"


def test_structured_result_is_also_readable_as_text():
    result = {"content": [], "structuredContent": {"title": "규정"}}
    with GeneralMcpServer(result=result) as server:
        c = client(server)
        c.connect()
        assert '"규정"' in c.call_tool("search_docs", {"query": "x"}).text


def test_unknown_schema_words_do_not_break_the_call():
    tools = [{"name": "search_docs", "inputSchema": {"type": "object", "properties": {"query": {"type": "text"}}}, "outputSchema": {"type": "object", "required": ["no"]}}]
    with GeneralMcpServer(tools=tools) as server:
        c = client(server)
        c.connect()
        assert c.call_tool("search_docs", {"query": "x"}).text


def test_address_guard_runs_at_connect_time():
    seen = []

    def guard(address):
        seen.append(address)
        raise McpError("MCP_ADDRESS_DENIED")

    with GeneralMcpServer() as server:
        with pytest.raises(McpError) as caught:
            client(server, address_guard=guard).connect()
        assert caught.value.code == "MCP_ADDRESS_DENIED" and seen == ["127.0.0.1"] and server.requests == []


def test_secret_query_is_not_shown():
    assert "secret" not in repr(HttpJsonRpcTransport("https://mcp.example.com/mcp?key=secret", general=True))


def test_a_server_that_drips_bytes_is_cut_off_at_the_time_limit():
    for sse in (True, False):
        with GeneralMcpServer(sse=sse, drip=0.1) as server:
            slow = McpClient(HttpJsonRpcTransport(server.url, timeout_seconds=1, general=True), general=True)
            slow.connect()
            started = time.monotonic()
            with pytest.raises(McpError) as caught:
                slow.call_tool("search_docs", {"query": "휴가"})
            assert caught.value.code == "MCP_UNAVAILABLE" and time.monotonic() - started < 3
