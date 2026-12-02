"""scaffold_repro: a language-specific reproduction test skeleton from a counterexample."""

from __future__ import annotations

from ..harness import SUPPORTED, render
from ..replay import render_replay
from .base import Tool, ToolResult, register


@register
class ScaffoldRepro(Tool):
    name = "scaffold_repro"
    description = (
        "Render a reproduction-test skeleton for a counterexample: a deterministic turnstile "
        "for python / javascript / go that forces the model's interleaving, or a Shuttle / Loom "
        "test for Rust. Returns the source, the suggested path and the run command. You must "
        "still replace every TODO with real calls and an assertion, then write it with "
        "write_test. An unfinished scaffold is rejected by the prove-it gate. Pass `replay` (the "
        "record on a lead from run_simulation, run_crash_points or run_linearizability) to get a "
        "FINISHED test instead: exact for simulation seeds and crash states, bounded retries for "
        "linearizability (it says so)."
    )
    input_schema = {
        "type": "object",
        "properties": {
            "language": {"type": "string", "description": f"One of: {', '.join(SUPPORTED)}."},
            "name": {"type": "string", "description": "Short name for the test."},
            "trace": {
                "type": "array",
                "items": {"type": "object"},
                "description": "The counterexample trace from run_check ([{thread, op, kind}]).",
            },
            "replay": {
                "type": "object",
                "description": (
                    "The `replay` record of a lead from run_simulation, run_crash_points or "
                    "run_linearizability. Renders a finished test that reruns that exact lead "
                    "(seed, crash state or saved plan); language and trace are not needed."
                ),
            },
        },
        "required": ["name"],
    }

    def run(
        self,
        name: str,
        language: str = "",
        trace: list | None = None,
        replay: dict | None = None,
    ) -> ToolResult:
        try:
            if replay:
                sc = render_replay(replay, name)
            elif language and trace is not None:
                sc = render(language, name, trace)
            else:
                return ToolResult(False, "give either `replay`, or `language` and `trace`")
        except ValueError as e:
            return ToolResult(False, str(e))
        msg = f"Suggested path: {sc.path}\nRun with: {sc.command}\nNote: {sc.notes}\n\n{sc.source}"
        return ToolResult(True, msg, sc.to_dict())
