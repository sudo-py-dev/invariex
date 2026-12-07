"""Reproduction + fix tools: write_test, run_test, write_patch.

The prove-it gate is Invariex's core trust mechanism: no finding reaches the report
without a real test that *fails on the buggy code and passes once fixed*. For
Rust targets the production path is Shuttle (random + PCT) / Loom (exhaustive,
small). Here we drive whatever test command the job configures, so the loop is
real even before a language-specific harness is wired in.
"""

from __future__ import annotations

import os
import re
import shutil
import subprocess
from dataclasses import dataclass, field, replace
from pathlib import Path

from ..gitsafe import git_argv, git_env
from ..harness import PLACEHOLDER_MARKER
from ..sandbox import (
    SandboxPolicy,
    SandboxUnavailable,
    copy_tree,
    run_sandboxed,
    setup_error,
    shell_argv,
    split_command,
)
from .base import Tool, ToolResult, register
from .fs import _resolve
from .repro_link import failure_problem, link_to_repo


def runner_available(prog: str, workdir: str) -> bool:
    """Is the command's program there? A path is looked up in the repo, a name on PATH."""
    if not prog:
        return False
    if "/" in prog or os.sep in prog:
        p = Path(prog) if os.path.isabs(prog) else Path(workdir) / prog
        return p.is_file() and os.access(p, os.X_OK)
    return shutil.which(prog) is not None


def _programs(prog: str) -> tuple[str, ...]:
    """The runtime to mount for a command: its program when that is a bare name."""
    return (prog,) if prog and "/" not in prog and os.sep not in prog else ()


_ENV_HINT = (
    "Nothing about the code was learned. Fix the environment, then run again: a runtime "
    "on the host PATH is mounted automatically, node_modules is mounted read-only into "
    "/work, and anything else can be added with INVARIEX_SANDBOX_RO_BINDS (read-only, "
    "never the home directory itself)."
)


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
        if prog and not runner_available(prog, self.workdir):
            return ToolResult(
                False,
                f"test runner '{prog}' not installed; cannot execute '{command}'.",
                {"runner_available": False, "command": command},
            )
        policy = replace(self.policy, timeout=timeout)
        try:
            proc = run_sandboxed(
                shell_argv(command, policy), self.workdir, policy, programs=_programs(prog)
            )
        except SandboxUnavailable as e:
            return ToolResult(False, f"refusing to run tests: {e}", {"sandbox_unavailable": True})
        if proc.timed_out:
            return ToolResult(False, f"test timed out after {timeout}s", {"timeout": True})
        if why := proc.resource_killed:
            return ToolResult(
                False,
                f"test was killed: it {why}. That is not a reproduction; make the test smaller.",
                {"resource_killed": why},
            )
        passed = proc.returncode == 0
        tail = proc.output[-4000:]
        if why := setup_error(proc.returncode, proc.output):
            return ToolResult(
                False,
                f"ENV_ERROR (exit {proc.returncode}): the sandbox could not run the test "
                f"({why}). This is not a reproduction. {_ENV_HINT}\n{tail}",
                {"passed": False, "returncode": proc.returncode, "env_error": why},
            )
        return ToolResult(
            True,
            f"{'PASS' if passed else 'FAIL'} (exit {proc.returncode})\n{tail}",
            {"passed": passed, "returncode": proc.returncode},
        )


@register
class WritePatch(Tool):
    name = "write_patch"
    description = (
        "Write a proposed fix as a unified diff. The orchestrator applies it to a "
        "throwaway copy of the repo and re-runs the repro test (must now pass) and, "
        "if fixed_spec_module is given, the model check (must now pass). It must not "
        "edit the reproduction test."
    )
    input_schema = {
        "type": "object",
        "properties": {
            "path": {"type": "string", "description": "Path to save the .patch file."},
            "diff": {"type": "string", "description": "Unified diff (git apply compatible)."},
            "fixed_spec_module": {
                "type": "string",
                "description": "Optional import path of the model with the fix applied.",
            },
        },
        "required": ["path", "diff"],
    }

    def run(self, path: str, diff: str, fixed_spec_module: str = "") -> ToolResult:
        try:
            p = _resolve(self.workdir, path)
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_text(diff, encoding="utf-8")
        except (OSError, ValueError) as e:
            return ToolResult(False, f"cannot write patch {path}: {e}")
        return ToolResult(
            True,
            f"wrote patch {path}",
            {"path": path, "fixed_spec_module": fixed_spec_module},
        )


@dataclass
class ReproVerdict:
    """Outcome of the prove-it gate for one reproduction command."""

    ok: bool
    reason: str
    runs: list[dict] = field(default_factory=list)  # [{returncode, signature}]
    # Does the test use repo code? True yes, False no, None not checked (not strict, or
    # a language the gate cannot read). It never turns a False into a pass.
    linked: bool | None = None


_FAIL_LINE = re.compile(r"assert|error|fail|panic|exception|traceback", re.I)


def _signature(returncode: int, output: str) -> str:
    """A stable fingerprint of a failure: exit code + the most telling output line.

    Digits and hex are normalised so addresses, timings and counters do not make
    two identical failures look different.
    """
    lines = [ln.strip() for ln in output.splitlines() if ln.strip()]
    pick = next((ln for ln in reversed(lines) if _FAIL_LINE.search(ln)), lines[-1] if lines else "")
    pick = re.sub(r"0x[0-9a-fA-F]+|\d+", "#", pick)
    return f"{returncode}:{pick}"


def _is_syntax(output: str) -> bool:
    """A syntax or indentation error is never a reproduction, strict or not."""
    return bool(re.search(r"SyntaxError|IndentationError|TabError", output))


def verify_repro(
    workdir: str,
    command: str,
    runs: int = 3,
    timeout: int = 300,
    policy: SandboxPolicy | None = None,
    *,
    test_path: str = "",
    strict: bool = False,
) -> ReproVerdict:
    """The prove-it gate: the command must fail, identically, on every run.

    With `strict=True` (what the scan uses) it also requires the failure to be a test
    failure, not a syntax or collection error or a bare exit code, and the test to
    import or name repo code (see `tools/repro_link.py`).

    A reproduction counts only if it fails on the current (unmodified) code, the
    runner exists, it does not time out, and the failure is the same each time.
    A command that passes once, or fails differently across runs, is flaky or
    unrelated and is rejected.
    """
    try:
        argv = split_command(command)
    except ValueError as e:
        return ReproVerdict(False, f"unparseable command: {e}")
    if not argv:
        return ReproVerdict(False, "empty reproduction command")
    if not runner_available(argv[0], workdir):
        return ReproVerdict(False, f"test runner '{argv[0]}' is not installed")
    linked: bool | None = None
    if strict:
        linked, why = link_to_repo(workdir, argv, test_path)
        if linked is False:
            return ReproVerdict(False, f"reproduction is not tied to the repo: {why}", [], False)
    policy = replace(policy or SandboxPolicy.from_env(), timeout=timeout)
    results: list[dict] = []
    for i in range(runs):
        try:
            # A fresh throwaway copy per run: nothing one run writes can affect the next.
            proc = run_sandboxed(argv, workdir, policy, programs=_programs(argv[0]))
        except SandboxUnavailable as e:
            return ReproVerdict(False, f"refusing to run untrusted code: {e}", results, linked)
        if proc.timed_out:
            return ReproVerdict(False, f"run {i + 1} timed out after {timeout}s", results, linked)
        if why := proc.resource_killed:
            # The sandbox killed it, not the bug: a budget overrun proves nothing.
            return ReproVerdict(False, f"run {i + 1} {why}", results, linked)
        if PLACEHOLDER_MARKER in proc.output:
            return ReproVerdict(
                False,
                "the test still contains the unfinished scaffold placeholder",
                results,
                linked,
            )
        if proc.returncode == 0:
            return ReproVerdict(
                False, f"run {i + 1} passed: it does not fail on the current code", results, linked
            )
        if why := setup_error(proc.returncode, proc.output):
            # The sandbox could not run it (missing runtime or dependency): no evidence.
            return ReproVerdict(
                False,
                f"run {i + 1}: environment error, not a reproduction ({why})",
                results,
                linked,
            )
        if bad := failure_problem(proc.output) if strict or _is_syntax(proc.output) else "":
            return ReproVerdict(False, f"run {i + 1}: {bad}", results, linked)
        sig = _signature(proc.returncode, proc.output)
        results.append({"returncode": proc.returncode, "signature": sig})
    if len({r["signature"] for r in results}) != 1:
        return ReproVerdict(
            False, "failure differs between runs (non-deterministic)", results, linked
        )
    note = "" if linked is not None or not strict else " (use of repo code not checked)"
    return ReproVerdict(True, f"failed identically on {runs} runs{note}", results, linked)


def copy_workspace(src: str) -> str:
    """Copy a repo into a fresh temp dir so fixes are tried without touching the original."""
    return copy_tree(src)


_DIFF_FILE = re.compile(r"^(?:\+\+\+|---) (?:[ab]/)?(\S+)", re.M)


def patch_touches(diff: str) -> set[str]:
    """File paths a unified diff reads or writes (without a/ b/ prefixes)."""
    return {m for m in _DIFF_FILE.findall(diff) if m != "/dev/null"}


@dataclass
class FixVerdict:
    """Outcome of verifying a patch: status is verified | failed | unverified."""

    status: str
    reason: str
    details: dict = field(default_factory=dict)

    def to_dict(self) -> dict:
        return {"status": self.status, "reason": self.reason, **self.details}


def verify_fix(
    repo: str,
    patch_path: str,
    repro_command: str,
    repro_test_path: str = "",
    *,
    fixed_spec_module: str = "",
    runs: int = 3,
    timeout: int = 300,
    policy: SandboxPolicy | None = None,
) -> FixVerdict:
    """Apply the patch to a throwaway copy and require the repro to flip fail -> pass.

    The caller has already proved the repro fails on the unmodified code. Here the
    patch must apply cleanly, must not edit the reproduction test, the repro must
    pass on every run afterwards, and, when a fixed model is supplied, the bounded
    check must pass too. Anything short of that is `failed`; a patch that cannot be
    tried at all is `unverified`. The original tree is never modified.
    """
    try:
        patch = Path(patch_path)
        if not patch.is_absolute():
            patch = Path(repo) / patch
        patch = patch.resolve()
        if Path(repo).resolve() not in patch.parents:
            return FixVerdict("unverified", "patch file is outside the repository")
        diff = patch.read_text(encoding="utf-8")
    except OSError as e:
        return FixVerdict("unverified", f"cannot read patch: {e}")
    if not diff.strip():
        return FixVerdict("unverified", "empty patch")
    if shutil.which("git") is None:
        return FixVerdict("unverified", "git is not installed, cannot apply the patch")
    touched = patch_touches(diff)
    test_rel = os.path.normpath(repro_test_path) if repro_test_path else ""
    if test_rel and any(t == test_rel or t.endswith("/" + test_rel) for t in touched):
        return FixVerdict("failed", "patch edits the reproduction test, which proves nothing")
    work = copy_workspace(repo)
    try:
        for flag in ("--check", None):
            args = ["apply", "--whitespace=nowarn", str(patch)]
            if flag:
                args.insert(1, flag)
            proc = subprocess.run(
                git_argv(work, *args),
                env=git_env(),
                capture_output=True,
                text=True,
                check=False,
            )
            if proc.returncode != 0:
                return FixVerdict("failed", f"patch does not apply: {proc.stderr.strip()[-300:]}")
        argv = split_command(repro_command)
        if not argv or not runner_available(argv[0], work):
            return FixVerdict("unverified", "reproduction runner is not available")
        policy = replace(policy or SandboxPolicy.from_env(), timeout=timeout)
        for i in range(runs):
            try:
                # `work` is already a disposable copy; run in it directly (copy=False).
                run = run_sandboxed(
                    argv, work, policy, copy=False, programs=_programs(argv[0]), deps_from=repo
                )
            except SandboxUnavailable as e:
                return FixVerdict("unverified", f"refusing to run untrusted code: {e}")
            if run.timed_out:
                return FixVerdict("failed", f"run {i + 1} after the patch timed out")
            if why := run.resource_killed:
                return FixVerdict("failed", f"run {i + 1} after the patch {why}")
            if why := setup_error(run.returncode, run.output):
                return FixVerdict(
                    "unverified", f"run {i + 1} after the patch: environment error ({why})"
                )
            if run.returncode != 0:
                tail = run.output.strip()[-300:]
                return FixVerdict("failed", f"repro still fails after the patch: {tail}")
        details: dict = {"repro_runs_passing": runs}
        if fixed_spec_module:
            from ..runner import RunnerError, check_module

            try:
                result = check_module(fixed_spec_module, work, policy=policy, copy=False)
            except SandboxUnavailable as e:
                return FixVerdict("unverified", f"refusing to run untrusted code: {e}")
            except RunnerError as e:
                return FixVerdict("failed", f"cannot check the fixed model: {e}")
            if not result["ok"]:
                return FixVerdict("failed", "the model check still finds a violation after the fix")
            if not result["exhausted"]:
                return FixVerdict("failed", "model check on the fixed model was inconclusive")
            details["model_check"] = result["bound"]
        return FixVerdict("verified", "repro flips fail to pass on a clean copy", details)
    finally:
        shutil.rmtree(work, ignore_errors=True)
