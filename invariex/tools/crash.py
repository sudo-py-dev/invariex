"""run_crash_points: replay every crash state of a file-system workload through recovery."""

from __future__ import annotations

from typing import Any

from ..runner import RunnerError, sandbox_crash
from ..sandbox import SandboxUnavailable, ensure_available
from .base import Tool, ToolResult, register


@register
class RunCrashPoints(Tool):
    name = "run_crash_points"
    description = (
        "Crash-point enumeration (ALICE / CrashMonkey style) for code that writes files. "
        "`workload` is a Python script that does the writes (e.g. `save.py`), `recovery` is "
        "a command that exits 0 only when the on-disk state is valid (it runs in a copy of "
        "the repo per crash state). The workload is recorded (write, rename, unlink, mkdir, "
        "truncate, fsync of files and directories), then every crash prefix is rebuilt with "
        "unsynced operations dropped (none, all, each one dropped, each one kept), and the "
        "recovery runs on each. VIOLATION: recovery fails in a reachable state, shown with "
        "which ops did not persist (the classic one: write temp then rename without fsync). "
        "OK means every state within the stated bounds passed, nothing more: no torn writes, "
        "Python-level file calls only, one run. INCONCLUSIVE: nothing recorded, state cap "
        "hit, or recovery fails even with no crash. Both run in the sandbox. A violation is "
        "a lead: write a failing test."
    )
    input_schema = {
        "type": "object",
        "properties": {
            "workload": {"type": "string", "description": "`script.py [args]`, run in workdir."},
            "recovery": {"type": "string", "description": "Command; exit 0 = state is valid."},
            "max_states": {"type": "integer", "description": "State cap (default 400)."},
            "timeout": {"type": "number", "description": "Seconds per run (default 30)."},
            "workdir": {"type": "string", "description": "Repo-relative cwd (default '.')."},
        },
        "required": ["workload", "recovery"],
    }

    def run(
        self,
        workload: str,
        recovery: str,
        max_states: int = 400,
        timeout: float = 30.0,
        workdir: str = ".",
    ) -> ToolResult:
        from .fs import _resolve

        try:
            cwd = str(_resolve(self.workdir, workdir))
        except (ValueError, TypeError) as e:
            return ToolResult(False, f"bad request: {e}")
        try:
            ensure_available(self.policy)  # refuse first, like the other code-running tools
        except SandboxUnavailable as e:
            return ToolResult(False, f"refusing to run the command: {e}")
        cfg: dict[str, Any] = {
            "workload": workload,
            "recovery": recovery,
            "max_states": max_states,
            "timeout": timeout,
        }
        try:
            rep = sandbox_crash(cfg, cwd, self.policy)
        except SandboxUnavailable as e:
            return ToolResult(False, f"refusing to run the command: {e}")
        except RunnerError as e:
            return ToolResult(False, f"cannot enumerate crash points: {e}")
        verdict = rep.get("verdict")
        bound = rep.get("bound", "")
        data = {"crash_points": True, "verdict": verdict, "bound": bound, **rep}
        if verdict == "violation":
            return ToolResult(
                True,
                f"RECOVERY BROKEN ({bound}): {rep['detail']}.\nRecovery said: "
                f"{rep.get('recovery_output', '')}\nThis is a lead: write a test that "
                "reproduces this crash state and asserts recovery. No test, no finding.",
                {
                    **data,
                    "ok": False,
                    "violated": rep["detail"],
                    "schedule": rep.get("state", ""),
                    # One step per recorded op up to the crash, so the lead has a trace.
                    "trace": [
                        {"thread": 0, "op": op, "kind": "op"}
                        for op in rep.get("op_list", [])[: rep.get("prefix", 0)]
                    ]
                    or [{"thread": 0, "op": rep.get("state", "crash at start"), "kind": "op"}],
                },
            )
        label = {"ok": "RECOVERED", "inconclusive": "INCONCLUSIVE"}.get(verdict, str(verdict))
        extra = " Only the enumerated states were tried." if verdict == "ok" else ""
        return ToolResult(
            True, f"{label} ({bound}): {rep.get('detail')}.{extra}", {**data, "ok": True}
        )
