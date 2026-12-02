"""Agent protocol and the shared result type."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Protocol, runtime_checkable


@dataclass
class InvestigationResult:
    """What an agent returns after investigating one target.

    ``counterexample`` is the checker's structured output when the model
    diverges from intent (``{"ok": False, "bound": ..., "trace": [...]}``),
    or ``None`` when nothing was found.
    """

    counterexample: dict[str, Any] | None = None
    transcript: list[dict[str, Any]] = field(default_factory=list)


@runtime_checkable
class Agent(Protocol):
    """Anything that can investigate a target and return a result."""

    def investigate(self, target: str, hint: str) -> InvestigationResult: ...
