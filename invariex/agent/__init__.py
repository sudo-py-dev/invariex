"""The LLM agent: a compiler-in-the-loop tool-use agent backed by Claude.

The agent reads code, writes a formal model, drives the checker, and — on a
counterexample — writes a reproduction test and a fix. Two implementations
share one protocol:

* :class:`~invariex.agent.claude.ClaudeAgent` drives the real Anthropic tool-use loop.
* :class:`~invariex.agent.dryrun.DryRunAgent` is a deterministic, offline stand-in so
  the whole pipeline (store, checker, report) runs with no network or API key.

:func:`build_agent` picks the real agent when an API key and SDK are present,
and the dry-run agent otherwise.
"""

from __future__ import annotations

from .base import Agent, InvestigationResult, PatchSpec, ReproSpec
from .claude import ClaudeAgent
from .dryrun import DryRunAgent
from .prompts import SYSTEM_PROMPT


def build_agent(
    workdir: str,
    model: str,
    *,
    spec_module: str | None = None,
    api_key: str | None = None,
) -> Agent:
    """Return the Claude agent when usable, else the offline dry-run agent."""
    if api_key:
        try:
            return ClaudeAgent(workdir, model, api_key=api_key)
        except RuntimeError:
            pass
    return DryRunAgent(workdir, spec_module=spec_module)


__all__ = [
    "SYSTEM_PROMPT",
    "Agent",
    "ClaudeAgent",
    "DryRunAgent",
    "InvestigationResult",
    "PatchSpec",
    "ReproSpec",
    "build_agent",
]
