"""Deterministic, offline agent used when no LLM is available.

It exercises the real tools against a provided spec module so the end-to-end
pipeline (write model -> check -> prove -> report) runs with no network. This
is also what the test suite and CI use.
"""

from __future__ import annotations

from ..tools import registry
from .base import InvestigationResult


class DryRunAgent:
    def __init__(self, workdir: str, spec_module: str | None = None) -> None:
        self.workdir = workdir
        self.spec_module = spec_module

    def investigate(self, target: str, hint: str) -> InvestigationResult:
        result = InvestigationResult()
        if not self.spec_module:
            result.transcript.append({"note": "no spec module; nothing to check"})
            return result
        run_check = registry["run_check"](self.workdir)
        res = run_check.run(spec_module=self.spec_module)
        result.transcript.append({"tool": "run_check", "result": res.content})
        if res.data and res.data.get("ok") is False:
            result.counterexample = res.data
        return result
