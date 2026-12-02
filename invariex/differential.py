"""Differential testing: does the model do what the real code does?

A bounded check is only as trustworthy as the model it explores. If the model
misrepresents the implementation, a clean result proves nothing and a
counterexample may be a modelling artefact. This module runs the model and the
real code side by side on generated inputs and reports every disagreement.

Inputs are plain JSON-able values. For a stateful target, a case is simply a
call sequence (a list), and ``model`` / the real side both replay it from a
fresh state and return the observable outputs.

The real side is either a Python callable or :class:`SubprocessReal`, which
speaks a tiny JSON protocol so the code under test can be Rust, Node, Go, etc.:
the command reads a JSON list of cases on stdin and prints a JSON list of
outputs (same length, same order) on stdout.

Generation is seeded, so a mismatch can be replayed. Boundary cases the caller
supplies run first. A zero-mismatch run is evidence, not proof: it only covers
the inputs that were generated.
"""

from __future__ import annotations

import json
import random
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field, replace
from typing import Any

from .sandbox import SandboxPolicy, SandboxUnavailable, run_sandboxed, split_command

Case = Any
Compare = Callable[[Any, Any], bool]

MAX_MISMATCHES_KEPT = 10


@dataclass
class DiffReport:
    total: int
    seed: int
    mismatches: list[dict[str, Any]] = field(default_factory=list)
    mismatch_count: int = 0
    error: str = ""  # the real side could not be run at all

    @property
    def status(self) -> str:
        """validated | mismatch | unvalidated (never silently 'ok')."""
        if self.error or self.total == 0:
            return "unvalidated"
        return "mismatch" if self.mismatch_count else "validated"

    def to_dict(self) -> dict[str, Any]:
        return {
            "status": self.status,
            "total": self.total,
            "seed": self.seed,
            "mismatch_count": self.mismatch_count,
            "mismatches": self.mismatches,
            "error": self.error,
        }


class RealError(RuntimeError):
    """The real implementation could not be evaluated."""


class SubprocessReal:
    """Run cases through an external command using the JSON-list protocol."""

    def __init__(
        self, command: str, workdir: str, timeout: int = 300, policy: SandboxPolicy | None = None
    ) -> None:
        self.argv = split_command(command)
        self.workdir = workdir
        self.timeout = timeout
        self.policy = replace(policy or SandboxPolicy.from_env(), timeout=timeout)
        if not self.argv:
            raise RealError("empty real command")

    def __call__(self, cases: Sequence[Case]) -> list[Any]:
        try:
            proc = run_sandboxed(
                self.argv, self.workdir, self.policy, stdin=json.dumps(list(cases))
            )
        except SandboxUnavailable as e:
            raise RealError(f"sandbox unavailable: {e}") from e
        if proc.timed_out:
            raise RealError(f"real command timed out after {self.timeout}s")
        if proc.returncode == 127:
            raise RealError(f"real command not found: {proc.stderr.strip()[-200:]}")
        if proc.returncode != 0:
            raise RealError(f"real command exited {proc.returncode}: {proc.stderr[-500:]}")
        try:
            outputs = json.loads(proc.stdout)
        except json.JSONDecodeError as e:
            raise RealError(f"real command did not print a JSON list: {e}") from e
        if not isinstance(outputs, list) or len(outputs) != len(cases):
            raise RealError("real command must print a JSON list with one output per case")
        return outputs


def _call_each(fn: Callable[[Case], Any], cases: Sequence[Case]) -> list[Any]:
    return [fn(c) for c in cases]


def run_differential(
    model: Callable[[Case], Any],
    real: Callable[[Case], Any] | SubprocessReal,
    generate: Callable[[random.Random], Case],
    *,
    n: int = 1000,
    seed: int = 0,
    boundary: Sequence[Case] = (),
    compare: Compare | None = None,
) -> DiffReport:
    """Compare ``model`` and ``real`` on boundary cases plus ``n`` seeded random cases."""
    rng = random.Random(seed)
    cases = [*boundary, *(generate(rng) for _ in range(n))]
    report = DiffReport(total=len(cases), seed=seed)
    eq = compare or (lambda a, b: a == b)
    try:
        model_out = _call_each(model, cases)
    except Exception as e:  # a crashing model is itself a validation failure
        report.error = f"model raised {type(e).__name__}: {e}"
        return report
    try:
        real_out = real(cases) if isinstance(real, SubprocessReal) else _call_each(real, cases)
    except RealError as e:
        report.error = str(e)
        return report
    except Exception as e:
        report.error = f"real implementation raised {type(e).__name__}: {e}"
        return report
    for case, m, r in zip(cases, model_out, real_out, strict=True):
        if not eq(m, r):
            report.mismatch_count += 1
            if len(report.mismatches) < MAX_MISMATCHES_KEPT:
                report.mismatches.append({"case": case, "model": m, "real": r})
    return report
