"""run_differential: check that the model matches the real code."""

from __future__ import annotations

import importlib
import sys
from typing import Any

from ..differential import RealError, SubprocessReal, run_differential
from .base import Tool, ToolResult, register
from .fs import _resolve


@register
class RunDifferential(Tool):
    name = "run_differential"
    description = (
        "Run the model and the real code side by side on seeded random inputs plus "
        "boundary cases, and report every disagreement. Run this before trusting a "
        "model-check result: a model that does not match the code proves nothing. "
        "The module exposes model(case), generate(rng), optional BOUNDARY (list), "
        "optional compare(a, b) and optional real(case). The real code is either "
        "real(case) in that module (Python) or `real_command`, which reads a JSON "
        "list of cases on stdin and prints a JSON list of outputs on stdout."
    )
    input_schema = {
        "type": "object",
        "properties": {
            "module": {"type": "string", "description": "Import path of the harness module."},
            "real_command": {
                "type": "string",
                "description": "Command for non-Python code (JSON list in, JSON list out).",
            },
            "n": {"type": "integer", "description": "Random cases (default 1000)."},
            "seed": {"type": "integer", "description": "RNG seed (default 0), for replay."},
            "workdir": {"type": "string", "description": "Repo-relative cwd for real_command."},
        },
        "required": ["module"],
    }

    def run(
        self,
        module: str,
        real_command: str | None = None,
        n: int = 1000,
        seed: int = 0,
        workdir: str = ".",
    ) -> ToolResult:
        try:
            cwd = str(_resolve(self.workdir, workdir))
        except ValueError as e:
            return ToolResult(False, f"bad workdir: {e}")
        added = cwd not in sys.path
        if added:
            sys.path.insert(0, cwd)
        try:
            mod = importlib.import_module(module)
            model, generate = mod.model, mod.generate
        except (ImportError, AttributeError) as e:
            return ToolResult(False, f"cannot load harness {module}: {e}")
        finally:
            if added and cwd in sys.path:
                sys.path.remove(cwd)
        try:
            real: Any = SubprocessReal(real_command, cwd) if real_command else mod.real
        except (RealError, AttributeError) as e:
            return ToolResult(False, f"no usable real side: {e}")
        report = run_differential(
            model,
            real,
            generate,
            n=n,
            seed=seed,
            boundary=getattr(mod, "BOUNDARY", ()),
            compare=getattr(mod, "compare", None),
        )
        data = {"differential": True, **report.to_dict()}
        if report.status == "validated":
            msg = f"VALIDATED: model matched the real code on {report.total} cases (seed {seed})."
        elif report.status == "mismatch":
            first = report.mismatches[0]
            msg = (
                f"MISMATCH on {report.mismatch_count}/{report.total} cases (seed {seed}). "
                f"First: case={first['case']!r} model={first['model']!r} real={first['real']!r}. "
                "Fix the model before trusting any check result."
            )
        else:
            msg = f"UNVALIDATED: {report.error or 'no cases ran'}"
        return ToolResult(True, msg, data)
