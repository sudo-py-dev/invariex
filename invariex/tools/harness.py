"""scaffold_repro: a language-specific reproduction test skeleton from a counterexample."""

from __future__ import annotations

from ..harness import SUPPORTED, render
from .base import Tool, ToolResult, register


@register
class ScaffoldRepro(Tool):
    name = "scaffold_repro"
    description = (
        "Render a reproduction-test skeleton for a counterexample: a deterministic turnstile "
        "for python / javascript / go that forces the model's interleaving, or a Shuttle / Loom "
        "test for Rust. Returns the source, the suggested path and the run command. You must "
        "still replace every TODO with real calls and an assertion, then write it with "
        "write_test. An unfinished scaffold is rejected by the prove-it gate."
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
        },
        "required": ["language", "name", "trace"],
    }

    def run(self, language: str, name: str, trace: list) -> ToolResult:
        try:
            sc = render(language, name, trace)
        except ValueError as e:
            return ToolResult(False, str(e))
        msg = f"Suggested path: {sc.path}\nRun with: {sc.command}\nNote: {sc.notes}\n\n{sc.source}"
        return ToolResult(True, msg, sc.to_dict())
