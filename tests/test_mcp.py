# Copyright (c) 2026 kogeler
# SPDX-License-Identifier: MIT
import http.client
import json
import socket
import time

import pytest

from rouseabout import mcp


def echo(arguments):
    if arguments.get("text") == "fail":
        raise mcp.ToolError("asked to fail")
    if arguments.get("text") == "bug":
        raise RuntimeError("bug")
    return {"echo": arguments}


TOOLS = [mcp.Tool("echo", "Echo.", {"text": {"type": "string"}, "loud": {"type": "boolean"}}, ("text",), echo)]


@pytest.fixture
def server():
    logged = []
    srv = mcp.McpServer(0, "secret", TOOLS, instructions="Be brief.",
                        log=lambda message, level="info": logged.append((level, message)))
    srv.start()
    srv.logged = logged
    yield srv
    srv.stop()


def post(server, body, token="secret", host=None, origin=None, method="POST", path="/mcp", raw=None, headers=None):
    conn = http.client.HTTPConnection("127.0.0.1", server.port, timeout=5)
    sent = {"Host": host or f"127.0.0.1:{server.port}", "Content-Type": "application/json"}
    if token is not None:
        sent["Authorization"] = f"Bearer {token}"
    if origin:
        sent["Origin"] = origin
    sent.update(headers or {})
    data = raw if raw is not None else (json.dumps(body).encode() if body is not None else None)
    conn.request(method, path, body=data, headers=sent)
    response = conn.getresponse()
    text = response.read()
    conn.close()
    return response.status, json.loads(text) if text else None


def call(server, method, params=None, request_id=1):
    status, body = post(server, {"jsonrpc": "2.0", "id": request_id, "method": method, "params": params or {}})
    assert status == 200
    return body


def test_listens_on_localhost_only(server):
    assert server.server_address[0] == "127.0.0.1" and server.url == f"http://127.0.0.1:{server.port}/mcp"


def test_initialize_list_and_call(server):
    init = call(server, "initialize", {"protocolVersion": "2025-06-18", "capabilities": {},
                                       "clientInfo": {"name": "t", "version": "1"}})["result"]
    assert init["protocolVersion"] == "2025-06-18" and init["capabilities"] == {"tools": {"listChanged": False}}
    assert init["serverInfo"]["name"] == "rouseabout" and init["instructions"] == "Be brief."
    assert call(server, "initialize", {"protocolVersion": "1999-01-01"})["result"]["protocolVersion"] == \
        mcp.PROTOCOL_VERSIONS[0]
    assert post(server, {"jsonrpc": "2.0", "method": "notifications/initialized"}) == (202, None)
    assert call(server, "ping")["result"] == {}
    tools = call(server, "tools/list")["result"]["tools"]
    assert tools == [{"name": "echo", "description": "Echo.", "inputSchema": {
        "type": "object", "properties": {"text": {"type": "string"}, "loud": {"type": "boolean"}},
        "required": ["text"], "additionalProperties": False}}]
    result = call(server, "tools/call", {"name": "echo", "arguments": {"text": "hi", "loud": True}})["result"]
    assert result["isError"] is False and json.loads(result["content"][0]["text"]) == {
        "echo": {"text": "hi", "loud": True}}


@pytest.mark.parametrize("arguments, error", [
    ({"text": "fail"}, "asked to fail"),
    ({}, "missing arguments: ['text']"),
    ({"text": "a", "path": "/etc"}, "unknown arguments: ['path']"),
    ({"text": 3}, "text must be a string"),
    ({"text": "a", "loud": "yes"}, "loud must be a boolean"),
    ([], "arguments must be an object"),
])
def test_tool_errors(server, arguments, error):
    result = call(server, "tools/call", {"name": "echo", "arguments": arguments})["result"]
    assert result["isError"] is True and json.loads(result["content"][0]["text"]) == {"error": error}


def test_protocol_errors(server):
    assert call(server, "tools/call", {"name": "nope"})["error"]["code"] == -32602
    assert call(server, "resources/list")["error"] == {"code": -32601, "message": "method not found: resources/list"}
    assert call(server, "tools/list", params=None)["result"]["tools"]
    assert post(server, {"jsonrpc": "2.0", "id": 1, "method": "ping", "params": []})[1]["error"]["code"] == -32602
    assert post(server, [{"jsonrpc": "2.0", "id": 1, "method": "ping"}])[1]["error"]["code"] == -32600
    assert post(server, {"id": 1, "method": "ping"})[1]["error"]["code"] == -32600
    assert post(server, None, raw=b"{nope")[0] == 400
    status, body = post(server, {"jsonrpc": "2.0", "id": 7, "method": "tools/call",
                                 "params": {"name": "echo", "arguments": {"text": "bug"}}})
    assert (status, body["error"]) == (200, {"code": -32603, "message": "internal error"}) and body["id"] == 7
    assert server.logged == [("error", "MCP request failed: RuntimeError('bug')")]
    server.log = None
    assert post(server, None, raw=b'{"jsonrpc": "2.0", "id": 8, "method": "tools/call", '
                b'"params": {"name": "echo", "arguments": {"text": "bug"}}}')[1]["error"]["code"] == -32603
    assert len(server.logged) == 1


def test_initialize_without_instructions():
    result = mcp.handle({"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {}}, {})["result"]
    assert "instructions" not in result


def test_access_is_refused(server):
    body = {"jsonrpc": "2.0", "id": 1, "method": "ping"}
    assert post(server, body, token=None) == (401, None)
    assert post(server, body, token="wrong") == (401, None)
    assert post(server, body, host="evil.example") == (403, None)  # DNS rebinding
    assert post(server, body, origin="http://evil.example") == (403, None)
    assert post(server, body, origin=f"http://localhost:{server.port}", host=f"localhost:{server.port}")[0] == 200
    assert post(server, body, path="/other") == (404, None)
    assert post(server, None, method="GET") == (405, None)
    assert post(server, None, method="DELETE") == (405, None)
    assert post(server, None, method="GET", token=None) == (401, None)
    assert post(server, None, raw=b"x" * (mcp.MAX_BODY + 1))[0] == 413
    assert post(server, None, raw=b"", headers={"Content-Length": "abc"})[0] == 411


def raw_connection(server):
    sock = socket.create_connection(("127.0.0.1", server.port), timeout=5)
    return sock


def read_all(sock):
    data = b""
    while chunk := sock.recv(65536):
        data += chunk
    return data


def test_a_refused_request_closes_its_connection(server):
    """What follows a refused request on the same connection is never read as another request."""
    sock = raw_connection(server)
    smuggled = b'{"jsonrpc": "2.0", "id": 9, "method": "ping"}'
    hidden = (b"POST /mcp HTTP/1.1\r\nHost: 127.0.0.1:%d\r\nAuthorization: Bearer secret\r\n"
              b"Content-Length: %d\r\n\r\n" % (server.port, len(smuggled))) + smuggled
    sock.sendall(b"POST /mcp HTTP/1.1\r\nHost: 127.0.0.1:%d\r\nContent-Length: %d\r\n\r\n"
                 % (server.port, len(hidden)) + hidden)
    reply = read_all(sock)  # the server closed it
    sock.close()
    assert reply.startswith(b"HTTP/1.1 401") and b"Connection: close" in reply and reply.count(b"HTTP/1.1") == 1


def test_a_silent_connection_is_dropped(server, monkeypatch):
    monkeypatch.setattr(mcp._Handler, "timeout", 0.2)
    sock = raw_connection(server)
    sock.sendall(b"POST /mcp HTTP/1.1\r\nHost: 127.0.0.1:%d\r\nAuthorization: Bearer secret\r\n"
                 b"Content-Length: 100\r\n\r\n{" % server.port)  # and never the rest
    started = time.monotonic()
    assert read_all(sock) == b"" and time.monotonic() - started < 3
    sock.close()


def test_a_client_gone_before_the_answer(server):
    sock = raw_connection(server)
    sock.setsockopt(socket.SOL_SOCKET, socket.SO_LINGER, b"\x01\x00\x00\x00\x00\x00\x00\x00")
    sock.sendall(b"POST /other HTTP/1.1\r\nHost: x\r\n\r\n")
    sock.close()  # reset: the answer cannot be written
    time.sleep(0.2)
    assert post(server, {"jsonrpc": "2.0", "id": 1, "method": "ping"})[0] == 200  # still serving


def test_connections_are_bounded(server):
    import threading
    server.slots = threading.BoundedSemaphore(2)
    held = [raw_connection(server) for _ in range(2)]
    try:
        for sock in held:
            sock.sendall(b"POST /mcp HTTP/1.1\r\n")  # open, waiting for the rest
        time.sleep(0.2)
        extra = raw_connection(server)
        assert read_all(extra) == b""  # closed at once, unanswered
        extra.close()
    finally:
        for sock in held:
            sock.close()
    time.sleep(0.2)
    assert post(server, {"jsonrpc": "2.0", "id": 1, "method": "ping"})[0] == 200  # slots given back


def test_a_request_that_cannot_be_handed_to_a_thread(server, monkeypatch):
    import socketserver

    def fail(self, request, client_address):
        raise RuntimeError("no thread")

    monkeypatch.setattr(socketserver.ThreadingMixIn, "process_request", fail)
    with pytest.raises(RuntimeError):
        mcp.McpServer.process_request(server, None, None)
    assert server.slots.acquire(blocking=False)  # its slot was given back
    server.slots.release()
