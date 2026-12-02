"""run_tlc and run_z3: optional heavyweight checkers for agent-written specs."""

from __future__ import annotations

from ..backends import run_tlc, run_z3, tlc_available, z3_available
from ..sandbox import SandboxUnavailable
from .base import Tool, ToolResult, register
from .fs import _resolve


def _rel(tool: Tool, path: str) -> str | None:
    try:
        p = _resolve(tool.workdir, path)
    except ValueError:
        return None
    return p.relative_to(_resolve(tool.workdir, ".")).as_posix()


@register
class RunTlc(Tool):
    name = "run_tlc"
    description = (
        "Model-check a TLA+ spec with TLC (optional: only when `tlc`, or java plus "
        "TLA2TOOLS_JAR, is installed). Give repo-relative paths to the .tla and .cfg you wrote. "
        "Exhaustive over the cfg's constants, not an unbounded proof. A counterexample is a lead, "
        "not a bug: it still needs a failing reproduction test."
    )
    input_schema = {
        "type": "object",
        "properties": {
            "tla_path": {"type": "string", "description": "Repo-relative .tla file."},
            "cfg_path": {"type": "string", "description": "Repo-relative .cfg file."},
            "timeout": {"type": "integer", "description": "Seconds (default 300)."},
        },
        "required": ["tla_path", "cfg_path"],
    }

    def run(self, tla_path: str, cfg_path: str, timeout: int = 300) -> ToolResult:
        if not tlc_available():
            return ToolResult(
                False,
                "TLC is not installed (no `tlc`, and no java + TLA2TOOLS_JAR). Use run_check.",
                {"backend": "tlc", "verdict": "unavailable"},
            )
        tla, cfg = _rel(self, tla_path), _rel(self, cfg_path)
        if tla is None or cfg is None:
            return ToolResult(False, "path escapes the repo")
        try:
            data = run_tlc(tla, cfg, self.workdir, self.policy, timeout)
        except SandboxUnavailable as e:
            return ToolResult(False, f"refusing to run untrusted spec: {e}")
        return _result(data)


@register
class RunZ3(Tool):
    name = "run_z3"
    description = (
        "Run an SMT-LIB 2 query with Z3 (optional: only when `z3` is installed). Encode the "
        "NEGATION of the property: `sat` means a violation exists (the model is the lead), "
        "`unsat` means none within the encoding. Include (get-model) after (check-sat)."
    )
    input_schema = {
        "type": "object",
        "properties": {
            "smt_path": {"type": "string", "description": "Repo-relative .smt2 file."},
            "timeout": {"type": "integer", "description": "Seconds (default 60)."},
        },
        "required": ["smt_path"],
    }

    def run(self, smt_path: str, timeout: int = 60) -> ToolResult:
        if not z3_available():
            return ToolResult(
                False,
                "Z3 is not installed. Use run_check.",
                {"backend": "z3", "verdict": "unavailable"},
            )
        smt = _rel(self, smt_path)
        if smt is None:
            return ToolResult(False, "path escapes the repo")
        try:
            data = run_z3(smt, self.workdir, self.policy, timeout)
        except SandboxUnavailable as e:
            return ToolResult(False, f"refusing to run untrusted query: {e}")
        return _result(data)


def _result(data: dict) -> ToolResult:
    v = data["verdict"]
    if v == "error":
        return ToolResult(False, f"{data['backend']} failed: {data.get('error', '')}", data)
    if v == "counterexample":
        steps = " -> ".join(f"{s['op']}" for s in data["trace"])
        return ToolResult(
            True, f"COUNTEREXAMPLE ({data['violated']}) within {data['bound']}:\n{steps}", data
        )
    if v == "sat":
        return ToolResult(True, f"SAT: a violation exists.\n{data['model']}", data)
    if v == "ok" or v == "unsat":
        return ToolResult(True, f"OK ({v}): {data['bound']}", data)
    return ToolResult(True, f"{v.upper()}: {data.get('bound', 'no verdict')}", data)
