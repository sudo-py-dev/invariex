"""mine_invariants: trace the repo's tests and propose likely invariants (Daikon style)."""

from __future__ import annotations

from ..runner import RunnerError, sandbox_mine
from ..sandbox import SandboxUnavailable, ensure_available
from .base import Tool, ToolResult, register


@register
class MineInvariants(Tool):
    name = "mine_invariants"
    description = (
        "Daikon-style invariant mining. Runs `command` (`pytest [args]` or `script.py`) in the "
        "sandbox with a tracer on methods of classes defined in the repo, snapshots each "
        "object's scalar fields after every call, and proposes CANDIDATE invariants: nonneg, "
        "constant, oneof (<=4 values), order between numeric fields (a<=b, a==b), conserved "
        "sums (a+b constant) and per-object monotonic fields. Each has its support count and, "
        "when it is about one state, a Python predicate `expr` over a state dict `s`. These "
        "hold only in the traced runs: the tests may never have reached the bad state. Use "
        "them as the invariant of a ConcurrencyModel (invariex.invmine.check_candidates) or "
        "as the spec of a linearizability harness; a candidate a schedule violates is a lead "
        "to prove with a test, never a finding. Needs pytest in the sandbox python for pytest "
        "commands; samples are capped at 20000."
    )
    input_schema = {
        "type": "object",
        "properties": {
            "command": {"type": "string", "description": "e.g. `pytest tests/test_bank.py -q`."},
            "workdir": {"type": "string", "description": "Repo-relative cwd (default '.')."},
            "min_support": {"type": "integer", "description": "Min snapshots per class (5)."},
        },
        "required": ["command"],
    }

    def run(self, command: str, workdir: str = ".", min_support: int = 5) -> ToolResult:
        from .fs import _resolve

        try:
            cwd = str(_resolve(self.workdir, workdir))
        except (ValueError, TypeError) as e:
            return ToolResult(False, f"bad request: {e}")
        try:
            ensure_available(self.policy)
        except SandboxUnavailable as e:
            return ToolResult(False, f"refusing to run the command: {e}")
        try:
            rep = sandbox_mine({"command": command, "min_support": min_support}, cwd, self.policy)
        except SandboxUnavailable as e:
            return ToolResult(False, f"refusing to run the command: {e}")
        except RunnerError as e:
            return ToolResult(False, f"cannot mine invariants: {e}")
        cands = rep.get("candidates", [])
        head = (
            f"{len(cands)} candidate invariants from {rep.get('samples', 0)} snapshots "
            f"(command exit {rep.get('exit')}; dropped {rep.get('dropped', 0)} over the cap)."
        )
        if not cands:
            return ToolResult(
                True,
                head + " INCONCLUSIVE: nothing proposed (no traced classes with enough calls).",
                {"verdict": "inconclusive", **rep},
            )
        lines = [f"- [{c['kind']}] {c['owner']}: {c['detail']} (n={c['support']})" for c in cands]
        return ToolResult(
            True,
            head + " They hold in the traced runs only, not proven. Feed state-only ones to the "
            "checker as the invariant; a violating schedule is a lead.\n" + "\n".join(lines[:60]),
            {"verdict": "candidates", **rep},
        )
