"""Agent protocol and the shared result type."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Protocol, runtime_checkable

from ..replay import build_replay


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
class Lead:
    """One model counterexample and whatever the agent attached to it.

    A counterexample is a lead, not a bug. ``repro`` and ``patch`` are claims the
    orchestrator verifies; ``validation`` is the latest model-vs-code result.
    """

    counterexample: dict[str, Any]
    repro: ReproSpec | None = None
    patch: PatchSpec | None = None
    validation: dict[str, Any] | None = None
    # The code pattern the agent says makes the bug ({"snippet", "file", "line"}); a claim
    # that is only used to scan for other copies once this lead is proven.
    variant: dict[str, Any] | None = None


@dataclass
class InvestigationResult:
    """What an agent returns after investigating one target.

    ``leads`` holds every distinct counterexample found. The single-lead fields
    (``counterexample``, ``repro``, ``patch``, ``validation``) are the older
    shape; :meth:`all_leads` folds them into a one-element list so simple agents
    still work. ``revisions`` is the log of model revisions the agent made.
    """

    counterexample: dict[str, Any] | None = None
    repro: ReproSpec | None = None
    patch: PatchSpec | None = None
    validation: dict[str, Any] | None = None  # latest run_differential result
    leads: list[Lead] = field(default_factory=list)
    revisions: list[dict[str, Any]] = field(default_factory=list)
    transcript: list[dict[str, Any]] = field(default_factory=list)
    warnings: list[dict[str, Any]] = field(default_factory=list)  # injection attempts seen

    def all_leads(self) -> list[Lead]:
        if self.leads:
            return self.leads
        if self.counterexample and self.counterexample.get("ok") is False:
            return [Lead(self.counterexample, self.repro, self.patch, self.validation)]
        return []


def _signature(ce: dict[str, Any]) -> tuple:
    """Identity of a counterexample: the schedule (thread, op, kind) it follows."""
    return tuple((s.get("thread"), s.get("op"), s.get("kind", "op")) for s in ce.get("trace", []))


# Bound recorded for a lead that is only an agent-written reproduction (no model).
REPRO_ONLY_BOUND = "the single schedule the reproduction test forces"


def _first_doc_line(source: str) -> str:
    """First line of a test file's module docstring (agent-written text, kept short)."""
    import ast

    try:
        doc = ast.get_docstring(ast.parse(source)) or ""
    except (SyntaxError, ValueError):
        return ""
    line = doc.strip().splitlines()[0].strip() if doc.strip() else ""
    return line.removeprefix("Reproduction:").strip()[:200]


class Collector:
    """Turns an agent's tool calls into leads, a revision log and a budget check.

    Kept separate from the LLM loop so the bookkeeping is testable offline.
    """

    def __init__(self, max_revisions: int = 5, max_leads: int = 5) -> None:
        self.max_revisions = max_revisions
        self.max_leads = max_leads
        self.leads: list[Lead] = []
        self.revisions: list[dict[str, Any]] = []
        self.transcript: list[dict[str, Any]] = []
        self._validation: dict[str, Any] | None = None
        self._last_test_path = ""
        self._last_test_doc = ""
        self._by_signature: dict[tuple, Lead] = {}
        self._current: Lead | None = None
        self.warnings: list[dict[str, Any]] = []

    @property
    def current(self) -> Lead | None:
        return self._current

    def _repro_summary(self) -> str:
        what = (
            self._last_test_doc or f"reproduction test {self._last_test_path or '(command)'} fails"
        )
        return f"{what} (agent-written reproduction, no model counterexample)"

    def revision_budget_left(self) -> int:
        return max(0, self.max_revisions - len(self.revisions))

    def log_revision(self, reason: str, spec_module: str = "") -> tuple[bool, str]:
        """Record a model revision. Returns (allowed, message)."""
        if len(self.revisions) >= self.max_revisions:
            return False, (
                f"revision budget exhausted ({self.max_revisions}): stop revising, "
                "report what you have, and mark the model unvalidated"
            )
        self.revisions.append({"reason": reason, "spec_module": spec_module})
        return True, f"revision {len(self.revisions)}/{self.max_revisions} logged"

    def observe(self, tool: str, tool_input: dict[str, Any], ok: bool, data: dict | None) -> None:
        """Fold one tool result into the state."""
        data = data or {}
        for w in data.get("injection") or []:
            if w not in self.warnings and len(self.warnings) < 50:
                self.warnings.append(w)
        if data.get("ok") is False and "trace" in data:
            sig = (
                tool,
                str(tool_input.get("spec_module", "")),
                str(data.get("violated", "")),
                _signature(data),
            )
            previous = self._current
            self._current = self._by_signature.get(sig)
            if self._current is None and len(self.leads) < self.max_leads:
                replay = build_replay(tool, tool_input, data)
                if replay is not None:
                    data = {**data, "replay": replay}
                self._current = Lead(data, validation=self._validation)
                self.leads.append(self._current)
                self._by_signature[sig] = self._current
            if self._current is not previous:
                self._last_test_path = ""
        if tool == "run_differential" and data:
            self._validation = data
            if self.current is not None:
                self.current.validation = data
        elif tool == "write_test" and ok:
            self._last_test_path = str(tool_input.get("path", ""))
            self._last_test_doc = _first_doc_line(str(tool_input.get("content", "")))
        elif tool == "run_test" and data.get("passed") is False:
            command = str(tool_input.get("command", ""))
            if self.current is None or self.current.counterexample.get("source") == "agent_repro":
                # A failing test with no model counterexample behind it: the host found the
                # bug by reading code. Keep it as a lead (one per test) so the prove-it gate
                # re-runs it, instead of silently dropping a reproduction that may be real.
                key = ("run_test", self._last_test_path or command)
                lead = self._by_signature.get(key)
                if lead is None and len(self.leads) < self.max_leads:
                    lead = Lead(
                        {
                            "ok": False,
                            "source": "agent_repro",
                            "violated": self._repro_summary(),
                            "trace": [],
                            "bound": REPRO_ONLY_BOUND,
                        },
                        validation=self._validation,
                    )
                    self.leads.append(lead)
                    self._by_signature[key] = lead
                if lead is not None:
                    self._current = lead
            if self.current is not None:
                # A claim only: the orchestrator re-runs it before believing it.
                self.current.repro = ReproSpec(command, self._last_test_path)
        elif tool == "find_variants" and self.current is not None:
            self.current.variant = {
                "snippet": str(tool_input.get("snippet", "")),
                "file": str(tool_input.get("file", "")),
                "line": int(tool_input.get("line") or 0),
            }
        elif tool == "write_patch" and ok and data and self.current is not None:
            self.current.patch = PatchSpec(data["path"], data.get("fixed_spec_module", ""))

    def result(self) -> InvestigationResult:
        first = self.leads[0] if self.leads else None
        return InvestigationResult(
            counterexample=first.counterexample if first else None,
            repro=first.repro if first else None,
            patch=first.patch if first else None,
            validation=first.validation if first else self._validation,
            leads=list(self.leads),
            revisions=list(self.revisions),
            transcript=self.transcript,
            warnings=list(self.warnings),
        )


@runtime_checkable
class Agent(Protocol):
    """Anything that can investigate a target and return a result."""

    def investigate(self, target: str, hint: str) -> InvestigationResult: ...
