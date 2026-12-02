"""run_isolation: find transaction isolation anomalies in a recorded history."""

from __future__ import annotations

import json

from ..isolation import find_anomalies
from ..runner import RunnerError, sandbox_isolation
from ..sandbox import SandboxUnavailable, ensure_available
from .base import Tool, ToolResult, register


@register
class RunIsolation(Tool):
    name = "run_isolation"
    description = (
        "Elle-style isolation check. Give `history`: transactions in commit order, each "
        '{"id", "ops": [["r", key, value], ["w", key, value]], "committed"}; values written '
        "to a key must be distinct (use the writer's id), None reads the initial state. It "
        "builds ww/wr/rw dependency edges, finds cycles and names the anomaly: G0, G1a, G1c, "
        "G-single (read skew), G2 (write skew), and lost_update. Or give "
        "`scenario`='sqlite_rmw' to record a real SQLite read-modify-write on a temp "
        "database inside the sandbox (immediate=true wraps it in BEGIN IMMEDIATE) and check that. "
        "An anomaly is a "
        "lead with the cycle as the counterexample. No anomaly means only that THIS history "
        "has none: it is not a proof of isolation. List order is taken as commit order."
    )
    input_schema = {
        "type": "object",
        "properties": {
            "history": {"type": "array", "items": {"type": "object"}},
            "scenario": {"type": "string", "enum": ["sqlite_rmw"]},
            "immediate": {"type": "boolean", "description": "sqlite_rmw: use BEGIN IMMEDIATE."},
            "version_order": {"type": "object", "description": "Optional {key: [values]}."},
            "workers": {"type": "integer"},
            "rounds": {"type": "integer"},
        },
    }

    def run(
        self,
        history: list[dict] | None = None,
        scenario: str = "",
        immediate: bool = False,
        version_order: dict | None = None,
        workers: int = 4,
        rounds: int = 3,
    ) -> ToolResult:
        try:
            if scenario == "sqlite_rmw":
                if not 2 <= workers <= 16 or not 1 <= rounds <= 20:
                    return ToolResult(False, "workers must be 2..16 and rounds 1..20")
                try:
                    ensure_available(self.policy)  # refuse first, like the other runners
                    cfg = {"immediate": immediate, "workers": workers, "rounds": rounds}
                    rep = sandbox_isolation(cfg, self.workdir, self.policy)
                except SandboxUnavailable as e:
                    return ToolResult(False, f"refusing to record transactions: {e}")
                except RunnerError as e:
                    return ToolResult(False, f"cannot record the scenario: {e}")
            elif scenario:
                return ToolResult(False, f"unknown scenario {scenario!r}")
            elif not history:
                return ToolResult(False, "give a history or a scenario")
            else:
                rep = find_anomalies(history, version_order)
        except (ValueError, TypeError) as e:
            return ToolResult(False, f"bad history: {e}")
        rep["isolation"] = True
        if scenario:
            rep["bound"] += (
                f"; real SQLite in the sandbox, {workers} workers x {rounds} rounds, one run"
            )
        json.dumps(rep, default=repr)
        if rep["ok"]:
            return ToolResult(
                True,
                f"NO ANOMALY FOUND ({rep['bound']}). This history has none; that is evidence "
                "only, not proof of isolation.",
                rep,
            )
        return ToolResult(
            True,
            f"ANOMALY ({rep['bound']}): {', '.join(rep['kinds'])}. {rep['violated']}.\n"
            "This is a lead: write a reproduction that shows the lost or skewed write. "
            "No test, no finding.",
            rep,
        )
