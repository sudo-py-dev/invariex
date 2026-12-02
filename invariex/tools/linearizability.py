"""run_linearizability: look for results no one-at-a-time order of calls could give."""

from __future__ import annotations

from ..differential import RealError, SubprocessReal
from ..runner import RunnerError, sandbox_lin, sandbox_lin_plans
from ..sandbox import SandboxUnavailable
from .base import Tool, ToolResult, register
from .fs import _resolve


@register
class RunLinearizability(Tool):
    name = "run_linearizability"
    description = (
        "Find concurrency bugs WITHOUT writing an invariant. Calls the real code from several "
        "threads at once, records each call's start, end and result, and checks whether some "
        "one-at-a-time order of those calls (respecting real time) gives exactly those "
        "results. If none does, the code is not linearizable: a lost update, stale or torn "
        "read, double effect or broken check-then-act. Use it on any object, cache, queue, "
        "store or service meant to be safe to call concurrently, including ones nobody wrote "
        "an invariant for. The harness module defines generate(rng) -> one list of [op, args] "
        "per thread, and make() -> a fresh object plus apply(obj, op, args) -> result (the "
        "real code; run one call at a time it is also the default spec). Optionally "
        "init()/step(state, op, args) -> (state, result) for a hand-written spec, "
        "compare(expected, observed), and partition(op, args) -> key for calls on different "
        "keys that never interact. For non-Python code pass `real_command`: it reads a JSON "
        "list of plans on stdin and prints one history per plan, each a list of "
        '{"thread", "op", "args", "result", "call", "ret"} with monotonic call/ret times '
        "(ret null for a call that never returned). A violation is a lead: turn the history "
        "into a failing reproduction test."
    )
    input_schema = {
        "type": "object",
        "properties": {
            "module": {"type": "string", "description": "Import path of the harness module."},
            "real_command": {
                "type": "string",
                "description": "Command for non-Python code (JSON plans in, JSON histories out).",
            },
            "rounds": {"type": "integer", "description": "Histories to record (default 200)."},
            "seed": {"type": "integer", "description": "RNG seed (default 0), for replay."},
            "workdir": {"type": "string", "description": "Repo-relative cwd for real_command."},
        },
        "required": ["module"],
    }

    def run(
        self,
        module: str,
        real_command: str | None = None,
        rounds: int = 200,
        seed: int = 0,
        workdir: str = ".",
    ) -> ToolResult:
        try:
            cwd = str(_resolve(self.workdir, workdir))
        except ValueError as e:
            return ToolResult(False, f"bad workdir: {e}")
        rounds = max(1, min(int(rounds), 10_000))
        # The harness and the real command are untrusted: both run in the sandbox.
        try:
            if real_command:
                real = SubprocessReal(real_command, cwd, policy=self.policy)
                plans = sandbox_lin_plans(module, self.workdir, rounds, seed, self.policy)
                histories = real(plans)
                rep = sandbox_lin(module, self.workdir, rounds, seed, self.policy, histories)
            else:
                rep = sandbox_lin(module, self.workdir, rounds, seed, self.policy)
        except SandboxUnavailable as e:
            return ToolResult(False, f"refusing to run untrusted harness code: {e}")
        except RealError as e:
            return ToolResult(
                True,
                f"UNVALIDATED: {e}",
                {"linearizability": True, "status": "unvalidated", "error": str(e)},
            )
        except RunnerError as e:
            return ToolResult(False, f"cannot run harness {module}: {e}")

        status = rep.get("status")
        if status == "violation":
            msg = "\n".join(
                [
                    f"NOT LINEARIZABLE in history {rep.get('round')} ({rep.get('bound')}).",
                    *("  " + line for line in rep.get("explanation", [])),
                    (
                        "This is a lead: write a reproduction test that drives these calls "
                        "(scaffold_repro with the schedule) and fails on the current code."
                    ),
                ]
            )
        elif status == "linearizable":
            msg = (
                f"LINEARIZABLE in all {rep.get('checked')} histories ({rep.get('bound')}). "
                "Evidence, not proof: only the schedules that happened were checked. Try more "
                "rounds, more threads, or plans that hit the same keys."
            )
        elif status == "inconclusive":
            msg = (
                f"INCONCLUSIVE: {rep.get('inconclusive')} histories exceeded the search budget, "
                "none violated. Use fewer calls per thread, a partition, or an init/step spec."
            )
        else:
            msg = f"UNVALIDATED: {rep.get('error') or 'no histories checked'}"
        cov = rep.get("coverage")
        if cov and cov.get("total"):
            msg += (
                f" Coverage: {cov['covered']}/{cov['total']} ordered call pairs seen"
                + (f" (not seen: {', '.join(cov['uncovered'][:4])})" if cov["uncovered"] else "")
                + "."
            )
        return ToolResult(True, msg, rep)
