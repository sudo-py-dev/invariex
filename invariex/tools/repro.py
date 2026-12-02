"""Reproduction + fix tools: write_test, run_test, write_patch.

The prove-it gate is Invariex's core trust mechanism: no finding reaches the report
without a real test that *fails on the buggy code and passes once fixed*. For
Rust targets the production path is Shuttle (random + PCT) / Loom (exhaustive,
small). Here we drive whatever test command the job configures, so the loop is
real even before a language-specific harness is wired in.
"""

from __future__ import annotations

import re
import shlex
import shutil
import subprocess
from dataclasses import dataclass, field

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


@dataclass
class ReproVerdict:
    """Outcome of the prove-it gate for one reproduction command."""

    ok: bool
    reason: str
    runs: list[dict] = field(default_factory=list)  # [{returncode, signature}]


_FAIL_LINE = re.compile(r"assert|error|fail|panic|exception|traceback", re.I)
# Exit codes that mean "the runner itself could not run", not "the test failed".
_RUNNER_ERRORS = {126, 127}


def _signature(returncode: int, output: str) -> str:
    """A stable fingerprint of a failure: exit code + the most telling output line.

    Digits and hex are normalised so addresses, timings and counters do not make
    two identical failures look different.
    """
    lines = [ln.strip() for ln in output.splitlines() if ln.strip()]
    pick = next((ln for ln in reversed(lines) if _FAIL_LINE.search(ln)), lines[-1] if lines else "")
    pick = re.sub(r"0x[0-9a-fA-F]+|\d+", "#", pick)
    return f"{returncode}:{pick}"


def verify_repro(workdir: str, command: str, runs: int = 3, timeout: int = 300) -> ReproVerdict:
    """The prove-it gate: the command must fail, identically, on every run.

    A reproduction counts only if it fails on the current (unmodified) code, the
    runner exists, it does not time out, and the failure is the same each time.
    A command that passes once, or fails differently across runs, is flaky or
    unrelated and is rejected.
    """
    try:
        argv = shlex.split(command)
    except ValueError as e:
        return ReproVerdict(False, f"unparseable command: {e}")
    if not argv:
        return ReproVerdict(False, "empty reproduction command")
    if shutil.which(argv[0]) is None:
        return ReproVerdict(False, f"test runner '{argv[0]}' is not installed")
    results: list[dict] = []
    for i in range(runs):
        try:
            proc = subprocess.run(
                argv, cwd=workdir, capture_output=True, text=True, timeout=timeout, check=False
            )
        except subprocess.TimeoutExpired:
            return ReproVerdict(False, f"run {i + 1} timed out after {timeout}s", results)
        except OSError as e:
            return ReproVerdict(False, f"cannot run reproduction: {e}", results)
        if proc.returncode == 0:
            return ReproVerdict(
                False, f"run {i + 1} passed: it does not fail on the current code", results
            )
        if proc.returncode in _RUNNER_ERRORS:
            return ReproVerdict(
                False, f"run {i + 1}: runner error (exit {proc.returncode})", results
            )
        sig = _signature(proc.returncode, proc.stdout + proc.stderr)
        results.append({"returncode": proc.returncode, "signature": sig})
    if len({r["signature"] for r in results}) != 1:
        return ReproVerdict(False, "failure differs between runs (non-deterministic)", results)
    return ReproVerdict(True, f"failed identically on {runs} runs", results)
