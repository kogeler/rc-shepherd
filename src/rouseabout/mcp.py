# Copyright (c) 2026 kogeler
# SPDX-License-Identifier: MIT
"""A minimal MCP server (streamable HTTP, JSON responses) on 127.0.0.1 for the hub's sessions.

Only the standard library: one JSON-RPC message per POST, answered with one JSON object.
Every request must carry the bearer token that the supervisor gave the hub server, and
come for 127.0.0.1 or localhost (no other Host or Origin: DNS rebinding).
"""

from __future__ import annotations

import hmac
import json
import threading
from collections.abc import Callable
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any

from rouseabout import __version__

PROTOCOL_VERSIONS = ("2025-11-25", "2025-06-18", "2025-03-26", "2024-11-05")
MAX_BODY = 64 * 1024
PATH = "/mcp"
READ_TIMEOUT = 30.0  # seconds a connection may stay silent (any local process can connect)
MAX_CONNECTIONS = 64  # open at once: hub sessions keep theirs open; more are closed at once


class ToolError(Exception):
    """A tool call that failed: reported to the model with isError, not as a protocol error."""


class Tool:
    def __init__(self, name: str, description: str, properties: dict[str, Any], required: tuple[str, ...],
                 run: Callable[[dict[str, Any]], Any]):
        self.name, self.description, self.run = name, description, run
        self.schema = {"type": "object", "properties": properties, "required": list(required),
                       "additionalProperties": False}

    def describe(self) -> dict[str, Any]:
        return {"name": self.name, "description": self.description, "inputSchema": self.schema}

    def check(self, arguments: Any) -> dict[str, Any]:
        if not isinstance(arguments, dict):
            raise ToolError("arguments must be an object")
        unknown = set(arguments) - set(self.schema["properties"])
        missing = [k for k in self.schema["required"] if k not in arguments]
        if unknown or missing:
            raise ToolError(f"unknown arguments: {sorted(unknown)}" if unknown else f"missing arguments: {missing}")
        for key, value in arguments.items():
            kind = self.schema["properties"][key]["type"]
            if not isinstance(value, {"string": str, "boolean": bool}[kind]):
                raise ToolError(f"{key} must be a {kind}")
        return arguments


def _error(request_id: Any, code: int, message: str) -> dict[str, Any]:
    return {"jsonrpc": "2.0", "id": request_id, "error": {"code": code, "message": message}}


def handle(message: Any, tools: dict[str, Tool], instructions: str = "") -> dict[str, Any] | None:
    """The response to one JSON-RPC message, or None for a notification."""
    if not isinstance(message, dict) or message.get("jsonrpc") != "2.0" or not isinstance(message.get("method"), str):
        return _error(None, -32600, "invalid request")
    method, request_id = message["method"], message.get("id")
    if "id" not in message:
        return None  # notifications (initialized, cancelled...) need no answer
    params = message.get("params")
    params = {} if params is None else params
    if not isinstance(params, dict):
        return _error(request_id, -32602, "params must be an object")
    if method == "initialize":
        asked = params.get("protocolVersion")
        result: dict[str, Any] = {
            "protocolVersion": asked if asked in PROTOCOL_VERSIONS else PROTOCOL_VERSIONS[0],
            "capabilities": {"tools": {"listChanged": False}},
            "serverInfo": {"name": "rouseabout", "version": __version__},
        }
        if instructions:
            result["instructions"] = instructions
    elif method == "ping":
        result = {}
    elif method == "tools/list":
        result = {"tools": [tool.describe() for tool in tools.values()]}
    elif method == "tools/call":
        tool = tools.get(params.get("name"))  # type: ignore[arg-type]
        if tool is None:
            return _error(request_id, -32602, f"unknown tool: {params.get('name')}")
        try:
            arguments = params.get("arguments")
            value, failed = tool.run(tool.check({} if arguments is None else arguments)), False
        except ToolError as exc:
            value, failed = {"error": str(exc)}, True
        result = {"content": [{"type": "text", "text": json.dumps(value, indent=2)}], "isError": failed}
    else:
        return _error(request_id, -32601, f"method not found: {method}")
    return {"jsonrpc": "2.0", "id": request_id, "result": result}


class McpServer(ThreadingHTTPServer):
    daemon_threads = True

    def __init__(self, port: int, token: str, tools: list[Tool], instructions: str = "", log=None):
        super().__init__(("127.0.0.1", port), _Handler)
        self.slots = threading.BoundedSemaphore(MAX_CONNECTIONS)
        self.token = token
        self.tools = {tool.name: tool for tool in tools}
        self.instructions = instructions
        self.log = log
        self.hosts = {f"127.0.0.1:{self.port}", f"localhost:{self.port}"}
        self.thread: threading.Thread | None = None

    @property
    def port(self) -> int:
        return self.server_address[1]

    @property
    def url(self) -> str:
        return f"http://127.0.0.1:{self.port}{PATH}"

    def process_request(self, request, client_address):
        if not self.slots.acquire(blocking=False):  # too many open: this one is closed unanswered
            self.shutdown_request(request)
            return
        try:
            super().process_request(request, client_address)
        except BaseException:
            self.slots.release()
            raise

    def process_request_thread(self, request, client_address):
        try:
            super().process_request_thread(request, client_address)
        finally:
            self.slots.release()

    def start(self) -> None:
        self.thread = threading.Thread(target=self.serve_forever, args=(0.1,), name="mcp", daemon=True)
        self.thread.start()

    def stop(self) -> None:
        self.shutdown()
        self.server_close()


class _Handler(BaseHTTPRequestHandler):
    server: McpServer
    protocol_version = "HTTP/1.1"
    timeout = READ_TIMEOUT

    def log_message(self, format, *args):
        pass  # the journal gets the supervisor's own lines only

    def _send(self, status: int, body: dict[str, Any] | None = None) -> None:
        data = json.dumps(body).encode() if body is not None else b""
        # Refused before its body was read: the rest of the connection cannot be trusted to be a request.
        close = status >= 400
        if close:
            self.close_connection = True
        try:
            self.send_response(status)
            if body is not None:
                self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(data)))
            if close:
                self.send_header("Connection", "close")
            self.end_headers()
            self.wfile.write(data)
        except OSError:  # the client went away (it may close while still sending a refused body)
            self.close_connection = True

    def _allowed(self) -> bool:
        if self.path != PATH:
            self._send(HTTPStatus.NOT_FOUND)
            return False
        origin = self.headers.get("Origin")
        if self.headers.get("Host") not in self.server.hosts or (
                origin is not None and origin.removeprefix("http://") not in self.server.hosts):
            self._send(HTTPStatus.FORBIDDEN)
            return False
        given = self.headers.get("Authorization", "")
        if not hmac.compare_digest(given.encode(), f"Bearer {self.server.token}".encode()):
            self._send(HTTPStatus.UNAUTHORIZED)
            return False
        return True

    def do_GET(self):  # no server-sent event stream
        if self._allowed():
            self._send(HTTPStatus.METHOD_NOT_ALLOWED)

    do_DELETE = do_GET

    def do_POST(self):
        if not self._allowed():
            return
        try:
            length = int(self.headers.get("Content-Length", ""))
        except ValueError:
            return self._send(HTTPStatus.LENGTH_REQUIRED)
        if not 0 <= length <= MAX_BODY:
            return self._send(HTTPStatus.REQUEST_ENTITY_TOO_LARGE)
        try:
            message = json.loads(self.rfile.read(length))
        except ValueError:
            return self._send(HTTPStatus.BAD_REQUEST, _error(None, -32700, "parse error"))
        except OSError:  # silent for READ_TIMEOUT, or gone
            self.close_connection = True
            return None
        try:
            response = handle(message, self.server.tools, self.server.instructions)
        except Exception as exc:  # a bug must not kill the thread silently: report it to the caller
            if self.server.log:
                self.server.log(f"MCP request failed: {exc!r}", level="error")
            response = _error(message.get("id") if isinstance(message, dict) else None, -32603, "internal error")
        if response is None:
            return self._send(HTTPStatus.ACCEPTED)
        return self._send(HTTPStatus.OK, response)
