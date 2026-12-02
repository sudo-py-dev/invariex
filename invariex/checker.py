"""Bounded model checking over an interleaving state machine.

The design doc is explicit that "proof for all interleavings" is oversold:
this is exhaustive *within a size limit*, not an unbounded proof. The checker
enumerates every interleaving of a few threads over a few operations and
reports the first one that violates an invariant, as a concrete trace — the
"lead" the agent must then turn into a real failing test.

A concurrency model is expressed as a small state machine:

    state: an arbitrary hashable/serializable dict-like object
    ops:   a list of named transitions, each a pure function state -> state
    threads: how many concurrent actors, each running the op sequence
    invariant: a predicate over state that must always hold

This is intentionally dependency-free so the core loop runs anywhere; Lean +
bounded `decide` / SMT is the production path.
"""

from __future__ import annotations

import copy
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field

State = dict
Op = Callable[[State, int], State]  # (state, thread_id) -> new state
Invariant = Callable[[State], bool]


@dataclass
class ConcurrencyModel:
    name: str
    initial: State
    ops: Sequence[tuple[str, Op]]  # ordered program each thread runs
    invariant: Invariant
    threads: int = 2
    invariant_desc: str = ""


@dataclass
class CheckResult:
    ok: bool
    bound: str
    trace: list[dict] = field(default_factory=list)  # [{thread, op, state}, ...]
    violated: str = ""
    explored: int = 0  # distinct (program counters, state) points visited
    exhausted: bool = True  # False when the state budget ran out before the space did


# Safety net for models whose state space is too large to finish. Hitting it is
# reported as "not exhausted", never as a clean result.
DEFAULT_MAX_STATES = 1_000_000


def _freeze(value):
    """A hashable, order-insensitive fingerprint of a state (dicts, lists, sets, scalars)."""
    if isinstance(value, dict):
        return ("d", tuple(sorted(((repr(k), _freeze(v)) for k, v in value.items()))))
    if isinstance(value, (list, tuple)):
        return ("l", tuple(_freeze(v) for v in value))
    if isinstance(value, (set, frozenset)):
        return ("s", tuple(sorted(repr(v) for v in value)))
    try:
        hash(value)
    except TypeError:
        return ("r", repr(value))
    return ("v", value)


def check(
    model: ConcurrencyModel,
    max_threads: int | None = None,
    max_states: int = DEFAULT_MAX_STATES,
) -> CheckResult:
    """Exhaustively check every interleaving up to the bound.

    Depth-first search over (per-thread program counters, state). Ops are pure
    functions of (state, thread), so two schedules that reach the same point
    have identical futures and the second is skipped. That visits each distinct
    point once instead of every ordering: the space is the product of the
    threads' positions, not the factorial number of schedules.

    Returns the first invariant-violating schedule as a trace, or ok=True. If
    ``max_states`` distinct points are visited first, the result is ok=True
    with ``exhausted=False`` and the bound says so; callers must not treat that
    as a clean run.
    """
    threads = min(model.threads, max_threads) if max_threads else model.threads
    steps = len(model.ops)
    bound = f"N<={threads} threads, K<={steps} ops/thread"

    seen: set = set()
    trace: list[dict] = []
    out_of_budget = False

    def dfs(state, pcs: tuple[int, ...]) -> bool:
        """Return True when a violation was found (trace holds the path)."""
        nonlocal out_of_budget
        key = (pcs, _freeze(state))
        if key in seen:
            return False
        if len(seen) >= max_states:
            out_of_budget = True
            return False
        seen.add(key)
        for tid in range(threads):
            if pcs[tid] >= steps:
                continue
            op_name, op = model.ops[pcs[tid]]
            nxt = op(copy.deepcopy(state), tid)
            trace.append({"thread": tid, "op": op_name, "state": copy.deepcopy(nxt)})
            if not model.invariant(nxt):
                return True
            if dfs(nxt, (*pcs[:tid], pcs[tid] + 1, *pcs[tid + 1 :])):
                return True
            trace.pop()
        return False

    found = dfs(copy.deepcopy(model.initial), (0,) * threads)
    if found:
        return CheckResult(
            ok=False,
            bound=bound,
            trace=list(trace),
            violated=model.invariant_desc or "invariant violated",
            explored=len(seen),
        )
    if out_of_budget:
        return CheckResult(
            ok=True,
            bound=f"{bound}; NOT EXHAUSTED: stopped after {max_states} states",
            explored=len(seen),
            exhausted=False,
        )
    return CheckResult(ok=True, bound=bound, explored=len(seen))
