"""Filesystem inspection tools: read_file, grep, write_file.

All paths are resolved inside the job workdir; attempts to escape it are
refused. In production these run inside the per-job sandbox (see sandbox.py).
"""

from __future__ import annotations

import re
from pathlib import Path

from .base import Tool, ToolResult, register


def _resolve(workdir: str, rel: str) -> Path:
    base = Path(workdir).resolve()
    target = (base / rel).resolve()
    if base != target and base not in target.parents:
        raise ValueError(f"path escapes workdir: {rel}")
    return target


@register
class ReadFile(Tool):
    name = "read_file"
    description = "Read a UTF-8 text file from the target repo, relative to its root."
    input_schema = {
        "type": "object",
        "properties": {
            "path": {"type": "string", "description": "Repo-relative file path."},
            "start": {"type": "integer", "description": "1-based start line (optional)."},
            "end": {"type": "integer", "description": "1-based end line (optional)."},
        },
        "required": ["path"],
    }

    def run(self, path: str, start: int | None = None, end: int | None = None) -> ToolResult:
        try:
            p = _resolve(self.workdir, path)
            lines = p.read_text(encoding="utf-8", errors="replace").splitlines()
        except (OSError, ValueError) as e:
            return ToolResult(False, f"cannot read {path}: {e}")
        lo = (start - 1) if start else 0
        hi = end if end else len(lines)
        chunk = lines[lo:hi]
        numbered = "\n".join(f"{lo + i + 1}\t{ln}" for i, ln in enumerate(chunk))
        return ToolResult(True, numbered, {"path": path, "lines": len(chunk)})


@register
class Grep(Tool):
    name = "grep"
    description = "Search the target repo for a regex. Returns matching lines with their paths."
    input_schema = {
        "type": "object",
        "properties": {
            "pattern": {"type": "string", "description": "Python regular expression."},
            "glob": {"type": "string", "description": "Filename glob, e.g. '*.rs'. Default '*'."},
            "max_results": {"type": "integer", "description": "Cap on matches (default 100)."},
        },
        "required": ["pattern"],
    }

    def run(self, pattern: str, glob: str = "*", max_results: int = 100) -> ToolResult:
        try:
            rx = re.compile(pattern)
        except re.error as e:
            return ToolResult(False, f"bad regex: {e}")
        base = Path(self.workdir).resolve()
        hits: list[str] = []
        for f in base.rglob(glob):
            if not f.is_file() or ".git" in f.parts:
                continue
            try:
                for n, line in enumerate(f.read_text("utf-8", "replace").splitlines(), 1):
                    if rx.search(line):
                        hits.append(f"{f.relative_to(base)}:{n}: {line.strip()}")
                        if len(hits) >= max_results:
                            return ToolResult(True, "\n".join(hits), {"truncated": True})
            except OSError:
                continue
        return ToolResult(True, "\n".join(hits) or "(no matches)", {"count": len(hits)})


@register
class WriteFile(Tool):
    name = "write_file"
    description = "Write a text file into the job scratch area (models, tests, patches)."
    input_schema = {
        "type": "object",
        "properties": {
            "path": {"type": "string", "description": "Repo-relative path to write."},
            "content": {"type": "string", "description": "Full file contents."},
        },
        "required": ["path", "content"],
    }

    def run(self, path: str, content: str) -> ToolResult:
        try:
            p = _resolve(self.workdir, path)
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_text(content, encoding="utf-8")
        except (OSError, ValueError) as e:
            return ToolResult(False, f"cannot write {path}: {e}")
        return ToolResult(True, f"wrote {path} ({len(content)} bytes)", {"path": path})
