"""A minimal, dependency-free MCP server over stdio.

Implements just enough of the Model Context Protocol (JSON-RPC 2.0, one JSON
object per line on stdin/stdout) to expose invariex's tools to MCP clients such as
Claude Code, Claude Desktop, Cursor, and other agent runtimes — with no
third-party packages, so `uvx` / `pipx` can run it anywhere.

Methods: ``initialize``, ``notifications/initialized``, ``tools/list``,
``tools/call``, ``ping``.

Run it with ``invariex mcp`` or ``python -m invariex.mcp``.
"""

from __future__ import annotations

import json
import sys
from typing import Any, TextIO

from .. import __version__
from .handlers import TOOLS, dispatch

PROTOCOL_VERSION = "2024-11-05"
SERVER_INFO = {"name": "invariex", "version": __version__}


def _result(msg_id: Any, result: dict[str, Any]) -> dict[str, Any]:
    return {"jsonrpc": "2.0", "id": msg_id, "result": result}


def _error(msg_id: Any, code: int, message: str) -> dict[str, Any]:
    return {"jsonrpc": "2.0", "id": msg_id, "error": {"code": code, "message": message}}


def handle_message(msg: dict[str, Any]) -> dict[str, Any] | None:
    """Handle one JSON-RPC message. Returns a response, or None for notifications."""
    method = msg.get("method")
    msg_id = msg.get("id")
    params = msg.get("params") or {}

    # Notifications (no id) get no response.
    if method == "notifications/initialized" or (method and msg_id is None):
        return None

    if method == "initialize":
        return _result(
            msg_id,
            {
                "protocolVersion": PROTOCOL_VERSION,
                "capabilities": {"tools": {"listChanged": False}},
                "serverInfo": SERVER_INFO,
            },
        )
    if method == "ping":
        return _result(msg_id, {})
    if method == "tools/list":
        return _result(msg_id, {"tools": TOOLS})
    if method == "tools/call":
        name = params.get("name", "")
        arguments = params.get("arguments") or {}
        return _result(msg_id, dispatch(name, arguments))

    return _error(msg_id, -32601, f"method not found: {method}")


def serve_stdio(stdin: TextIO | None = None, stdout: TextIO | None = None) -> None:
    """Read newline-delimited JSON-RPC from stdin, write responses to stdout."""
    stdin = stdin or sys.stdin
    stdout = stdout or sys.stdout
    for line in stdin:
        line = line.strip()
        if not line:
            continue
        try:
            msg = json.loads(line)
        except json.JSONDecodeError:
            stdout.write(json.dumps(_error(None, -32700, "parse error")) + "\n")
            stdout.flush()
            continue
        response = handle_message(msg)
        if response is not None:
            stdout.write(json.dumps(response) + "\n")
            stdout.flush()


def main() -> int:
    serve_stdio()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
