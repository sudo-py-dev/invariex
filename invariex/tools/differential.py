"""run_differential: check that the model matches the real code."""

from __future__ import annotations

from types import SimpleNamespace

from ..differential import RealError, SubprocessReal
from ..runner import RunnerError, sandbox_cases, sandbox_diff
from ..sandbox import SandboxUnavailable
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
        # The harness is agent-written code and so is the real command: both run in
        # the sandbox, never in this process. With a real command the phases are
        # (1) the harness generates cases, (2) the command answers them in a second
        # sandbox, (3) the harness compares, with those answers fed back in.
        try:
            if real_command:
                real = SubprocessReal(real_command, cwd, policy=self.policy)
                cases = sandbox_cases(module, self.workdir, n, seed, self.policy)
                outputs = real(cases)
                rep = sandbox_diff(module, self.workdir, n, seed, self.policy, outputs)
            else:
                rep = sandbox_diff(module, self.workdir, n, seed, self.policy)
        except SandboxUnavailable as e:
            return ToolResult(False, f"refusing to run untrusted harness code: {e}")
        except RealError as e:
            rep = {
                "status": "unvalidated",
                "total": 0,
                "seed": seed,
                "mismatch_count": 0,
                "mismatches": [],
                "error": str(e),
            }
        except RunnerError as e:
            return ToolResult(False, f"cannot run harness {module}: {e}")
        report = SimpleNamespace(**rep)
        data = {"differential": True, **rep}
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
