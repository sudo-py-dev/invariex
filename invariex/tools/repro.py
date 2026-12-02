"""Reproduction + fix tools: write_test, run_test, write_patch.

The prove-it gate is Invariex's core trust mechanism: no finding reaches the report
without a real test that *fails on the buggy code and passes once fixed*. For
Rust targets the production path is Shuttle (random + PCT) / Loom (exhaustive,
small). Here we drive whatever test command the job configures, so the loop is
real even before a language-specific harness is wired in.
"""

from __future__ import annotations

import shutil
import subprocess

from .base import Tool, ToolResult, register
from .fs import _resolve


@register
class WriteTest(Tool):
    name = "write_test"
    description = (
        "Write a deterministic reproduction test derived from a counterexample trace "
        "(e.g. a Shuttle schedule for Rust). Must fail on the current code."
    )
    input_schema = {
        "type": "object",
        "properties": {
            "path": {"type": "string", "description": "Repo-relative path for the test file."},
            "content": {"type": "string", "description": "Full test source."},
        },
        "required": ["path", "content"],
    }

    def run(self, path: str, content: str) -> ToolResult:
        try:
            p = _resolve(self.workdir, path)
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_text(content, encoding="utf-8")
        except (OSError, ValueError) as e:
            return ToolResult(False, f"cannot write test {path}: {e}")
        return ToolResult(True, f"wrote repro test {path}", {"path": path})


@register
class RunTest(Tool):
    name = "run_test"
    description = (
        "Run a test command in the repo and report pass/fail. The prove-it gate "
        "expects it to FAIL before a fix and PASS after."
    )
    input_schema = {
        "type": "object",
        "properties": {
            "command": {
                "type": "string",
                "description": "Shell test command, e.g. 'cargo test --test repro_lease'.",
            },
            "timeout": {"type": "integer", "description": "Seconds (default 300)."},
        },
        "required": ["command"],
    }

    def run(self, command: str, timeout: int = 300) -> ToolResult:
        prog = command.split()[0] if command.split() else ""
        if prog and shutil.which(prog) is None:
            return ToolResult(
                False,
                f"test runner '{prog}' not installed; cannot execute '{command}'.",
                {"runner_available": False, "command": command},
            )
        try:
            proc = subprocess.run(
                command,
                shell=True,
                cwd=self.workdir,
                capture_output=True,
                text=True,
                timeout=timeout,
            )
        except subprocess.TimeoutExpired:
            return ToolResult(False, f"test timed out after {timeout}s", {"timeout": True})
        except OSError as e:
            return ToolResult(False, f"cannot run tests: {e}")
        passed = proc.returncode == 0
        tail = (proc.stdout + proc.stderr)[-4000:]
        return ToolResult(
            True,
            f"{'PASS' if passed else 'FAIL'} (exit {proc.returncode})\n{tail}",
            {"passed": passed, "returncode": proc.returncode},
        )


@register
class WritePatch(Tool):
    name = "write_patch"
    description = (
        "Write a proposed fix as a unified diff. The loop re-runs the model check "
        "and the repro test after applying it."
    )
    input_schema = {
        "type": "object",
        "properties": {
            "path": {"type": "string", "description": "Path to save the .patch file."},
            "diff": {"type": "string", "description": "Unified diff (git apply compatible)."},
        },
        "required": ["path", "diff"],
    }

    def run(self, path: str, diff: str) -> ToolResult:
        try:
            p = _resolve(self.workdir, path)
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_text(diff, encoding="utf-8")
        except (OSError, ValueError) as e:
            return ToolResult(False, f"cannot write patch {path}: {e}")
        return ToolResult(True, f"wrote patch {path}", {"path": path})
