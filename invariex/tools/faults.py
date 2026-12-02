"""run_with_faults: make syscalls fail on a schedule while a command runs."""

from __future__ import annotations

import json
from typing import Any

from ..faults import ERRNOS, SYSCALLS, availability, validate_faults
from ..runner import RunnerError, sandbox_faults
from ..sandbox import SandboxUnavailable, ensure_available
from .base import Tool, ToolResult, register


@register
class RunWithFaults(Tool):
    name = "run_with_faults"
    description = (
        "Fault injection: run the repo's tests or a repro command while chosen syscalls FAIL "
        "on a schedule, through seccomp user-notify, and record which faults fired. Faults: "
        "fsync/fdatasync/write/pwrite64/writev -> EIO or ENOSPC (file fds only), "
        "connect/sendto/sendmsg -> ECONNRESET, clock_gettime plus offset_seconds (only code "
        "that makes the real syscall; glibc and CPython use the vDSO, so for them the jump "
        "does not fire and the run is INCONCLUSIVE). Each fault takes `after` (matching calls "
        "to skip), `times` (how many to fail, null for all) and optionally `path_contains`. "
        "The command runs once clean and once faulted, both in the sandbox. VIOLATION: it "
        "exits 0 after a fault fired, so the error was ignored (set expect_failure false if "
        "success is legitimate and read the output yourself). INCONCLUSIVE: no fault fired, "
        "the clean run already fails, or it hung. Linux only: elsewhere the result says "
        "UNAVAILABLE and nothing was injected. A violation is a lead: write a failing test."
    )
    input_schema = {
        "type": "object",
        "properties": {
            "command": {
                "type": "string",
                "description": "Command to run (no shell; split like a shell would), in workdir.",
            },
            "faults": {
                "type": "array",
                "items": {
                    "type": "object",
                    "properties": {
                        "syscall": {"type": "string", "enum": sorted(SYSCALLS["x86_64"])},
                        "errno": {"type": "string", "enum": sorted(ERRNOS)},
                        "offset_seconds": {"type": "number"},
                        "after": {"type": "integer"},
                        "times": {"type": ["integer", "null"]},
                        "path_contains": {"type": "string"},
                    },
                    "required": ["syscall"],
                },
            },
            "expect_failure": {
                "type": "boolean",
                "description": "A faulted run that exits 0 is a violation (default true).",
            },
            "timeout": {"type": "number", "description": "Seconds per run (default 120)."},
            "workdir": {"type": "string", "description": "Repo-relative cwd (default '.')."},
        },
        "required": ["command", "faults"],
    }

    def run(
        self,
        command: str,
        faults: list[dict[str, Any]],
        expect_failure: bool = True,
        timeout: float = 120.0,
        workdir: str = ".",
    ) -> ToolResult:
        from .fs import _resolve

        try:
            validate_faults(faults)
            cwd = str(_resolve(self.workdir, workdir))
        except (ValueError, TypeError) as e:
            return ToolResult(False, f"bad request: {e}")
        try:
            ensure_available(self.policy)  # refuse first, exactly like the other code-running tools
        except SandboxUnavailable as e:
            return ToolResult(False, f"refusing to run the command: {e}")
        reason = availability()
        if reason:
            return self._unavailable(reason)
        cfg = {
            "command": command,
            "faults": faults,
            "expect_failure": expect_failure,
            "timeout": timeout,
        }
        try:
            rep = sandbox_faults(cfg, cwd, self.policy)
        except SandboxUnavailable as e:
            return ToolResult(False, f"refusing to run the command: {e}")
        except RunnerError as e:
            return ToolResult(False, f"cannot run with faults: {e}")
        verdict = rep.get("verdict")
        if verdict == "unavailable":
            return self._unavailable(rep.get("detail", ""))
        bound = (
            f"1 clean run + 1 faulted run via seccomp user-notify; faults: "
            f"{'; '.join(rep.get('faults', []))}; fired {rep.get('fired_total', 0)}"
        )
        base = {"fault_injection": True, "verdict": verdict, "bound": bound}
        base["fired"] = rep.get("fired", [])
        base["calls_seen"] = rep.get("calls_seen", {})
        if verdict == "violation":
            trace = [
                {
                    "thread": f["pid"],
                    "op": f"{f['syscall']} -> {f['effect']} (injected)"
                    + (f" on {f['path']}" if f.get("path") else ""),
                    "kind": "fault",
                }
                for f in rep.get("fired", [])[:20]
            ]
            trace.append(
                {
                    "thread": trace[0]["thread"] if trace else 0,
                    "op": f"exit {rep['faulted']['returncode']}",
                    "kind": "op",
                }
            )
            data = {
                **base,
                "ok": False,
                "violated": rep["detail"],
                "trace": trace,
                "schedule": " -> ".join(t["op"] for t in trace),
                "faulted_output": (
                    rep["faulted"].get("stdout", "") + rep["faulted"].get("stderr", "")
                )[-1500:],
            }
            json.dumps(data, default=repr)
            return ToolResult(
                True,
                f"FAULT IGNORED ({bound}): {rep['detail']}.\n"
                "This is a lead: write a reproduction test that fails the same call and "
                "asserts the program reports it. No test, no finding.",
                data,
            )
        label = {"ok": "HANDLED", "inconclusive": "INCONCLUSIVE"}.get(verdict, str(verdict))
        extra = (
            " Handled in this one run only; other faults, counts and schedules were not tried."
            if verdict == "ok"
            else ""
        )
        return ToolResult(
            True, f"{label} ({bound}): {rep.get('detail')}.{extra}", {**base, "ok": True}
        )

    @staticmethod
    def _unavailable(reason: str) -> ToolResult:
        return ToolResult(
            True,
            f"UNAVAILABLE: {reason}. Nothing was injected and no result should be inferred.",
            {"fault_injection": True, "verdict": "unavailable", "reason": reason},
        )
