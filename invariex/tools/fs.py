"""Filesystem inspection tools: read_file, grep, write_file.

All paths are resolved inside the job workdir; attempts to escape it are
refused. In production these run inside the per-job sandbox (see sandbox.py).
"""

from __future__ import annotations

import re
from pathlib import Path

from ..untrusted import scan, wrap
from .base import Tool, ToolResult, register


def _resolve(workdir: str | Path, rel: str | Path) -> Path:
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
        warnings = scan(numbered, path)
        return ToolResult(
            True,
            wrap(numbered, path),
            {"path": path, "lines": len(chunk), "injection": warnings},
        )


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
            rel = f.relative_to(base)
            if ".git" in rel.parts:
                continue
            try:
                target = _resolve(base, rel)
                if ".git" in target.relative_to(base).parts or not target.is_file():
                    continue
                for n, line in enumerate(target.read_text("utf-8", "replace").splitlines(), 1):
                    if rx.search(line):
                        hits.append(f"{rel.as_posix()}:{n}: {line.strip()}")
                        if len(hits) >= max_results:
                            return self._done(hits, {"truncated": True})
            except (OSError, ValueError, RuntimeError):
                continue
        return self._done(hits, {"count": len(hits)})

    @staticmethod
    def _done(hits: list[str], data: dict) -> ToolResult:
        body = "\n".join(hits)
        if not hits:
            return ToolResult(True, "(no matches)", data)
        return ToolResult(True, wrap(body, "grep"), {**data, "injection": scan(body, "grep")})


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
