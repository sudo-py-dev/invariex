"""Agent protocol and the shared result type."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Protocol, runtime_checkable


@dataclass
class ReproSpec:
    """A reproduction the agent claims fails on the current code.

    The orchestrator never trusts this: it re-runs ``command`` itself.
    """

    command: str
    test_path: str = ""


@dataclass
class PatchSpec:
    """A fix the agent proposes. Never trusted: the orchestrator verifies it."""

    path: str
    fixed_spec_module: str = ""


@dataclass
class InvestigationResult:
    """What an agent returns after investigating one target.

    ``counterexample`` is the checker's structured output when the model
    diverges from intent (``{"ok": False, "bound": ..., "trace": [...]}``),
    or ``None`` when nothing was found. ``repro`` is the agent's claimed failing
    test, if it wrote one.
    """

    counterexample: dict[str, Any] | None = None
    repro: ReproSpec | None = None
    patch: PatchSpec | None = None
    validation: dict[str, Any] | None = None  # latest run_differential result
    transcript: list[dict[str, Any]] = field(default_factory=list)


@runtime_checkable
class Agent(Protocol):
    """Anything that can investigate a target and return a result."""

    def investigate(self, target: str, hint: str) -> InvestigationResult: ...
