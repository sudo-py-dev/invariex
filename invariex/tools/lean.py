"""Lean model tools: write_lean, lean_build, run_check.

The production path lowers Rust into Lean (Charon + Aeneas / hax) and checks
properties with bounded `decide` / SMT. Those toolchains are heavy and
optional, so these tools:

  * always let the agent write Lean source (write_lean);
  * shell out to `lake build` when Lean is installed (lean_build);
  * fall back to the dependency-free Python interleaving checker (run_check)
    when a model is expressed as a ConcurrencyModel spec instead of Lean.

This keeps the whole loop runnable on a laptop with no Lean install, while the
interface is the one the real checker will implement.
"""

from __future__ import annotations

import shutil
from dataclasses import replace

from ..sandbox import SandboxUnavailable, run_sandboxed
from .base import Tool, ToolResult, register
from .fs import _resolve


def lean_available() -> bool:
    return shutil.which("lake") is not None or shutil.which("lean") is not None


@register
class WriteLean(Tool):
    name = "write_lean"
    description = (
        "Write a Lean 4 source file encoding intended behavior (Spec.lean), the "
        "code abstraction (Model.lean), or the bounded check (Check.lean)."
    )
    input_schema = {
        "type": "object",
        "properties": {
            "path": {"type": "string", "description": "Path under the model dir, e.g. Spec.lean."},
            "content": {"type": "string", "description": "Full Lean source."},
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
        return ToolResult(True, f"wrote Lean file {path}", {"path": path})


@register
class LeanBuild(Tool):
    name = "lean_build"
    description = "Compile the Lean model with `lake build`. Returns compiler errors, if any."
    input_schema = {
        "type": "object",
        "properties": {
            "project_dir": {"type": "string", "description": "Dir with the lakefile."},
        },
    }

    def run(self, project_dir: str = "model") -> ToolResult:
        if not lean_available():
            return ToolResult(
                False,
                "SKIPPED: Lean toolchain not installed (`lake`/`lean` not found). "
                "Nothing was built. Model will be checked via the Python interleaving "
                "checker instead (run_check).",
                {
                    "lean_available": False,
                    "skipped": True,
                    "reason": "lean not installed",
                    "fallback": "python checker",
                },
            )
        try:
            d = _resolve(self.workdir, project_dir)
            # A lakefile can run arbitrary code at build time: sandbox it like any test.
            proc = run_sandboxed(["lake", "build"], d, replace(self.policy, timeout=600))
        except (OSError, ValueError, SandboxUnavailable) as e:
            return ToolResult(False, f"lake build refused or failed to run: {e}")
        if proc.timed_out:
            return ToolResult(False, "lake build timed out", {"timeout": True})
        ok = proc.returncode == 0
        out = proc.output.strip() or "(no output)"
        return ToolResult(ok, out, {"returncode": proc.returncode})


@register
class RunCheck(Tool):
    name = "run_check"
    description = (
        "Bounded model check: look for an interleaving where the model violates an "
        "invariant, and return the counterexample trace. Exhaustive within the bound, "
        "not an unbounded proof."
    )
    input_schema = {
        "type": "object",
        "properties": {
            "spec_module": {
                "type": "string",
                "description": (
                    "Python import path to a module exposing `MODEL: ConcurrencyModel`, "
                    "e.g. 'invariex.specs.counter'. Used by the fallback checker."
                ),
            },
            "max_threads": {"type": "integer", "description": "Thread bound."},
        },
        "required": ["spec_module"],
    }

    def run(self, spec_module: str, max_threads: int | None = None) -> ToolResult:
        from ..runner import RunnerError, check_module, is_builtin
        from ..sandbox import SandboxUnavailable

        if is_builtin(spec_module):
            # Ships with invariex: trusted, checked in-process.
            from ..checker import check, format_schedule
            from ..specs import load_model

            try:
                res = check(load_model(spec_module), max_threads=max_threads)
            except (ImportError, ValueError) as e:
                return ToolResult(False, f"cannot load ConcurrencyModel from {spec_module}: {e}")
            result = {
                "ok": res.ok,
                "exhausted": res.exhausted,
                "bound": res.bound,
                "explored": res.explored,
                "violated": getattr(res, "violated", None),
                "verdict": res.verdict,
                "trace": res.trace,
                "schedule": "" if res.ok else format_schedule(res.trace),
                "preemptions": res.preemptions,
                "minimized": res.minimized,
                "preemption_bound": res.preemption_bound,
                "unreached": res.unreached,
                "liveness": res.liveness,
            }
        else:
            # A model the agent wrote: untrusted code, so it runs in the sandbox.
            try:
                result = check_module(spec_module, self.workdir, max_threads, self.policy)
            except SandboxUnavailable as e:
                return ToolResult(False, f"refusing to run untrusted model code: {e}")
            except RunnerError as e:
                return ToolResult(False, f"cannot check {spec_module}: {e}")
        from ..checker import verdict_label

        unreached = result.get("unreached") or []
        if result["ok"]:
            verdict = "OK" if result["exhausted"] else "INCONCLUSIVE (search did not finish)"
            text = (
                f"{verdict}: no invariant violation in {result['explored']} states "
                f"(bound: {result['bound']})."
            )
            if unreached and result["exhausted"]:
                text = (
                    f"VACUOUS: {text} These `reachable` properties never held: "
                    f"{', '.join(unreached)}. The model never reached the situation the bug "
                    "needs; revise the model before treating this as clean."
                )
            return ToolResult(
                True,
                text,
                {
                    "ok": True,
                    "bound": result["bound"],
                    "explored": result["explored"],
                    "exhausted": result["exhausted"],
                    "verdict": result.get("verdict") or "ok",
                    "unreached": unreached,
                    "preemption_bound": result.get("preemption_bound"),
                    "liveness": result.get("liveness", ""),
                },
            )
        steps = result["schedule"]
        label = verdict_label(result.get("verdict") or "violation")
        pre = result.get("preemptions")
        note = ""
        if pre is not None:
            how = "fewest possible" if result.get("minimized") else "as found"
            note = f"\n(preemptions: {pre}, {how})"
        return ToolResult(
            True,  # the tool ran fine; the *model* has a counterexample
            f"{label} ({result['violated']}) within {result['bound']}:\n{steps}{note}",
            {
                "ok": False,
                "bound": result["bound"],
                "violated": result["violated"],
                "verdict": result.get("verdict") or "violation",
                "trace": result["trace"],
                "preemptions": pre,
                "minimized": bool(result.get("minimized")),
            },
        )
