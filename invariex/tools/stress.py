"""run_stress: run the repo's tests under a race detector or a perturbed scheduler."""

from __future__ import annotations

import json
import shutil
from dataclasses import replace
from pathlib import Path

from ..sandbox import SandboxUnavailable, run_sandboxed, shell_argv
from ..stress import LANGUAGES, MAX_RUNS, Plan, build_plan, find_free_threaded_python, judge
from .base import Tool, ToolResult, register

_TOOLCHAIN = {"go": "go", "c": "cc", "cpp": "c++", "rust": "cargo", "python": "python3"}


@register
class RunStress(Tool):
    name = "run_stress"
    description = (
        "Stress and race-detector runner. Runs the repo's existing tests in the sandbox: Go "
        "under `go test -race -count=N`; C, C++ and Rust under ThreadSanitizer; Python with a "
        "1 microsecond switch interval and random yields between lines of project code. "
        "Verdicts: RACE (a detector fired: a real finding, a lead), FLAKY (failed in some "
        "runs and passed in others: a lead), FAILING (every run failed: not a stress finding), "
        "TIMEOUT, CLEAN "
        "(no failure in N runs: evidence only, never proof), UNAVAILABLE (toolchain missing: "
        "nothing ran, infer nothing). A lead carries the exact failing command as the repro "
        "and the seed. c/cpp need `sources`; Rust needs a nightly toolchain. Python with "
        "`free_threaded`: runs on a free-threaded CPython (3.13t+) with the GIL forced off, so "
        "threads truly run in parallel; the baseline is the same interpreter with the GIL on, "
        "so passing with the GIL and failing without it is a lead. Set INVARIEX_FT_PYTHON to "
        "a free-threaded venv python that has the test dependencies."
    )
    input_schema = {
        "type": "object",
        "properties": {
            "language": {"type": "string", "enum": list(LANGUAGES)},
            "runs": {"type": "integer", "description": f"Runs, 1 to {MAX_RUNS} (default 10)."},
            "command": {
                "type": "string",
                "description": (
                    "python: the args after `python`, e.g. '-m pytest tests/test_x.py' or "
                    "'script.py'. c/cpp: the binary to run (default ./stress_bin). rust: the "
                    "cargo command. go: ignored (use packages and test_filter)."
                ),
            },
            "sources": {"type": "array", "items": {"type": "string"}},
            "packages": {"type": "string", "description": "go packages (default ./...)."},
            "test_filter": {"type": "string", "description": "go -run regexp."},
            "timeout": {"type": "integer", "description": "Seconds per invocation (default 120)."},
            "free_threaded": {
                "type": "boolean",
                "description": "python only: run on a free-threaded CPython, GIL off.",
            },
        },
        "required": ["language"],
    }

    def run(
        self,
        language: str,
        runs: int = 10,
        command: str = "",
        sources: list[str] | None = None,
        packages: str = "./...",
        test_filter: str = "",
        timeout: int = 120,
        free_threaded: bool = False,
    ) -> ToolResult:
        interpreter = None
        if free_threaded and str(language).lower() == "python":
            interpreter, how = find_free_threaded_python()
            if interpreter is None:
                return ToolResult(
                    True,
                    f"UNAVAILABLE: {how}. Nothing ran and no result should be inferred.",
                    {"stress": True, "verdict": "unavailable", "reason": how},
                )
        try:
            plan = build_plan(
                language,
                runs,
                command,
                sources,
                packages,
                test_filter,
                free_threaded=bool(free_threaded),
                interpreter=interpreter,
            )
        except ValueError as e:
            return ToolResult(False, f"bad request: {e}")
        tool = interpreter or _TOOLCHAIN[plan.language]
        if shutil.which(tool) is None:
            reason = f"toolchain '{tool}' is not installed"
            return ToolResult(
                True,
                f"UNAVAILABLE: {reason}. Nothing ran and no result should be inferred.",
                {"stress": True, "verdict": "unavailable", "reason": reason},
            )
        # Sanitizer runtimes reserve terabytes of address space, so the address-space rlimit
        # is lifted for them; the timeout, CPU, file-size and output limits and the bwrap
        # or cgroup isolation still apply.
        mem = self.policy.memory_mb if plan.language == "python" else 0
        policy = replace(self.policy, timeout=timeout, memory_mb=mem)
        if interpreter:
            # The free-threaded interpreter usually lives under $HOME (uv, pyenv) or in a venv,
            # neither of which the sandbox mounts: expose both, read-only.
            exe = Path(interpreter)
            extra = {str(exe.parent.parent), str(exe.resolve().parent.parent)}
            binds = tuple(sorted({*policy.extra_ro_binds, *extra}))
            policy = replace(policy, extra_ro_binds=binds)
        invocations = 1 if plan.in_process_count else plan.runs
        results = []
        try:
            for i in range(invocations):
                seed = i + 1
                env = {**plan.env, "INVARIEX_STRESS_SEED": str(seed)}
                proc = run_sandboxed(shell_argv(plan.shell, policy), self.workdir, policy, env=env)
                results.append(
                    {
                        "returncode": proc.returncode,
                        "output": proc.output[-6000:],
                        "timed_out": bool(proc.timed_out),
                        "seed": seed,
                    }
                )
                if proc.timed_out or proc.resource_killed:
                    break
        except SandboxUnavailable as e:
            return ToolResult(False, f"refusing to run tests: {e}", {"sandbox_unavailable": True})
        if plan.baseline and all(r["returncode"] != 0 for r in results) and results:
            try:
                base = run_sandboxed(shell_argv(plan.baseline, policy), self.workdir, policy)
            except SandboxUnavailable as e:
                return ToolResult(False, f"refusing to run tests: {e}")
            if base.returncode == 0 and not base.timed_out:
                for r in results:
                    r["baseline_passed"] = True
        return self._report(plan, results)

    @staticmethod
    def _report(plan: Plan, results: list[dict]) -> ToolResult:
        v = judge(results)
        bound = (
            f"{plan.language}: {plan.detector}; {plan.runs} run(s) requested, "
            f"{len(results)} invocation(s) executed; schedules not enumerated"
        )
        if plan.note and plan.language == "python":
            bound += f"; {plan.note}"
        data = {"stress": True, "verdict": v["verdict"], "bound": bound, "runs": v["runs"]}
        ex = v.get("example")
        if v["verdict"] in ("race", "flaky"):
            repro = plan.shell
            if plan.language == "python":
                repro = f"INVARIEX_STRESS_SEED={ex['seed']} {plan.shell}"
            data.update(
                {
                    "ok": False,
                    "violated": v["detail"],
                    "repro_command": repro,
                    "seed": ex["seed"],
                    "trace": [
                        {"thread": 0, "op": f"run {repro}", "kind": "op"},
                        {"thread": 0, "op": f"exit {ex['returncode']}", "kind": "op"},
                    ],
                    "evidence": v.get("evidence", []),
                    "output_tail": ex["output"][-1500:],
                }
            )
            json.dumps(data, default=repr)
            label = "RACE DETECTED" if v["verdict"] == "race" else "FLAKY"
            return ToolResult(
                True,
                f"{label} ({bound}): {v['detail']}.\nRepro: {repro}\n"
                "This is a lead: write a failing test that shows the bad behavior. "
                "No test, no finding.",
                data,
            )
        data["ok"] = True
        label = {
            "clean": "CLEAN",
            "failing": "FAILING",
            "timeout": "TIMEOUT",
        }[v["verdict"]]
        extra = (
            " Evidence only: a clean stress run does not show the code is race free."
            if v["verdict"] == "clean"
            else ""
        )
        tail = ex["output"][-800:] if ex else ""
        return ToolResult(True, f"{label} ({bound}): {v['detail']}.{extra}\n{tail}".rstrip(), data)
