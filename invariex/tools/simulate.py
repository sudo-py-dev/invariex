"""run_simulation: explore seeds of an asyncio program on virtual time and a fake network."""

from __future__ import annotations

from typing import Any

from ..runner import RunnerError, sandbox_sim
from ..sandbox import SandboxUnavailable, ensure_available
from .base import Tool, ToolResult, register


@register
class RunSimulation(Tool):
    name = "run_simulation"
    description = (
        "Deterministic simulation for Python asyncio code. `module` (import path in the repo) "
        "defines `async def main(net)` (or the `entry` you name) that builds the system on the "
        "fake `net` (net.listen(addr, handler), await net.open_connection(addr); readers and "
        "writers like asyncio streams) and returns a result, and optionally `CHECK(result) -> "
        "bool`. Each seed fixes everything: virtual time (sleep costs nothing), the order of "
        "tasks that are runnable together, and the network (each write is delayed, and with "
        "probability `drop` lost, with `duplicate` sent twice, so messages also reorder). "
        "VIOLATION: the program raised, deadlocked (nothing scheduled), live-locked, or CHECK "
        "was false, for a named seed; the seed is replayed and the event-trace hash compared "
        "(`replays`). OK means only those seeds passed. Real sockets, threads and wall-clock "
        "reads are NOT simulated. Runs in the sandbox. A violation is a lead: write a failing "
        "test that runs that seed."
    )
    input_schema = {
        "type": "object",
        "properties": {
            "module": {"type": "string", "description": "Import path of the module."},
            "entry": {"type": "string", "description": "Coroutine function (default `main`)."},
            "seeds": {"type": "integer", "description": "Seeds to run (default 50, max 500)."},
            "start_seed": {"type": "integer", "description": "First seed (default 0)."},
            "drop": {"type": "number", "description": "Message drop probability (0 to 1)."},
            "duplicate": {"type": "number", "description": "Message duplicate probability."},
            "min_delay": {"type": "number", "description": "Min message delay, virtual s."},
            "max_delay": {"type": "number", "description": "Max message delay, virtual s."},
            "workdir": {"type": "string", "description": "Repo-relative cwd (default '.')."},
        },
        "required": ["module"],
    }

    def run(
        self,
        module: str,
        entry: str = "main",
        seeds: int = 50,
        start_seed: int = 0,
        drop: float = 0.0,
        duplicate: float = 0.0,
        min_delay: float = 0.001,
        max_delay: float = 0.05,
        workdir: str = ".",
    ) -> ToolResult:
        from .fs import _resolve

        try:
            cwd = str(_resolve(self.workdir, workdir))
        except (ValueError, TypeError) as e:
            return ToolResult(False, f"bad request: {e}")
        if not (0 <= drop <= 1 and 0 <= duplicate <= 1 and 0 <= min_delay <= max_delay <= 60):
            return ToolResult(False, "bad request: probabilities in [0,1], 0<=min_delay<=max_delay")
        try:
            ensure_available(self.policy)  # refuse first, like the other code-running tools
        except SandboxUnavailable as e:
            return ToolResult(False, f"refusing to run the module: {e}")
        cfg: dict[str, Any] = {
            "module": module,
            "entry": entry,
            "seeds": max(1, min(int(seeds), 500)),
            "start_seed": int(start_seed),
            "drop": drop,
            "duplicate": duplicate,
            "min_delay": min_delay,
            "max_delay": max_delay,
        }
        try:
            rep = sandbox_sim(cfg, cwd, self.policy)
        except SandboxUnavailable as e:
            return ToolResult(False, f"refusing to run the module: {e}")
        except RunnerError as e:
            return ToolResult(False, f"cannot simulate: {e}")
        bound = rep.get("bound", "")
        data = {"simulation": True, "bound": bound, **rep}
        if rep.get("verdict") == "violation":
            seed = rep["seed"]
            run = rep.get("run", {})
            note = (
                "" if rep.get("replays") else " WARNING: the replay did NOT match (nondeterminism)."
            )
            return ToolResult(
                True,
                f"FAILS ON SEED {seed} ({bound}): {rep['failure']}: {rep['detail']}. "
                f"Virtual {run.get('virtual_seconds')}s, {run.get('steps')} steps, net "
                f"{run.get('net')}. Replays from the seed: {rep.get('replays')}.{note}\n"
                "This is a lead: write a test that runs this seed and fails. No test, no finding.",
                {
                    **data,
                    "ok": False,
                    "violated": rep["detail"],
                    "schedule": f"seed {seed}",
                    "trace": [
                        {
                            "thread": 0,
                            "op": f"seed {seed}: {rep['failure']}: {rep['detail']}"[:200],
                            "kind": "op",
                        }
                    ],
                },
            )
        return ToolResult(
            True,
            f"NO FAILURE ({bound}): {rep.get('detail')}. Only those seeds were tried.",
            {**data, "ok": True},
        )
