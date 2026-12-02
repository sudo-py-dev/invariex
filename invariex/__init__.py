"""Invariex: a neurosymbolic bug hunter.

Invariex infers the intended behavior of code, writes it as a small formal
model with invariants, bounded-checks that model for an interleaving that
breaks an invariant, and then proves every surviving finding with a real
failing test before it reaches the report. No test, no finding.

The engine is language-agnostic: it reasons over an abstract interleaving
model, not over source text. Optional external toolchains (formal provers and
per-language repro harnesses) are invoked behind clean interfaces and degrade
gracefully when they are not installed.
"""

__version__ = "0.2.0"
