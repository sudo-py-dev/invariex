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
import itertools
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
    explored: int = 0


def _interleavings(threads: int, steps_per_thread: int):
    """All orderings of thread ids where each id appears `steps_per_thread` times.

    Each such sequence is a schedule: at step i, the given thread advances to
    its next op. This enumerates the full interleaving space for the bound.
    """
    pool = []
    for t in range(threads):
        pool.extend([t] * steps_per_thread)
    # distinct_permutations without a dependency: dedupe permutations
    seen: set[tuple[int, ...]] = set()
    for perm in itertools.permutations(pool):
        if perm not in seen:
            seen.add(perm)
            yield perm


def check(model: ConcurrencyModel, max_threads: int | None = None) -> CheckResult:
    """Exhaustively check every interleaving up to the bound.

    Returns the first invariant-violating schedule as a trace, or ok=True.
    """
    threads = min(model.threads, max_threads) if max_threads else model.threads
    steps = len(model.ops)
    bound = f"N<={threads} threads, K<={steps} ops/thread"

    explored = 0
    for schedule in _interleavings(threads, steps):
        state = copy.deepcopy(model.initial)
        pc = [0] * threads  # per-thread program counter
        trace: list[dict] = []
        for tid in schedule:
            op_name, op = model.ops[pc[tid]]
            pc[tid] += 1
            state = op(copy.deepcopy(state), tid)
            trace.append({"thread": tid, "op": op_name, "state": copy.deepcopy(state)})
            if not model.invariant(state):
                return CheckResult(
                    ok=False,
                    bound=bound,
                    trace=trace,
                    violated=model.invariant_desc or "invariant violated",
                    explored=explored + 1,
                )
        explored += 1
    return CheckResult(ok=True, bound=bound, explored=explored)
