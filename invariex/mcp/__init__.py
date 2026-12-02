"""MCP (Model Context Protocol) server exposing invariex's tools to agent clients."""

from __future__ import annotations

from .handlers import TOOLS, dispatch
from .server import handle_message, serve_stdio

__all__ = ["TOOLS", "dispatch", "handle_message", "serve_stdio"]
