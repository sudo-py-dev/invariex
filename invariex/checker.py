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

Beyond identical threads running one straight-line program, a model can add:

    programs:  one op list per thread, for actors that do different things
    faults:    environment events that may fire between any two steps (a message
               dropped, a disk error, a leader change), each at most `limit` times
    crashes:   up to `max_crashes` threads may halt at any point; with `recovery`
               the crashed thread then runs the recovery program, and `on_crash`
               applies what the crash does to shared state (locks stay held,
               volatile state is lost)
    retries:   an op may return `(state, goto)` to jump to op index `goto`, which
               expresses retry loops and early exits; loops end because a repeated
               (positions, state) point is explored once

This is intentionally dependency-free so the core loop runs anywhere; Lean +
bounded `decide` / SMT is the production path.
"""

from __future__ import annotations

import copy
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from typing import Any

State = dict
Op = Callable[[State, int], Any]  # (state, thread_id) -> new state | (new state, goto)
Invariant = Callable[[State], bool]


@dataclass
class Fault:
    """An environment event that can happen between any two steps."""

    name: str
    apply: Callable[[State], State]
    limit: int = 1  # max times it may fire in one schedule
    guard: Callable[[State], bool] | None = None  # only enabled while this holds


@dataclass
class ConcurrencyModel:
    name: str
    initial: State
    ops: Sequence[tuple[str, Op]]  # default program every thread runs
    invariant: Invariant
    threads: int = 2
    invariant_desc: str = ""
    programs: Sequence[Sequence[tuple[str, Op]]] | None = None  # per-thread override
    faults: Sequence[Fault] = ()
    max_crashes: int = 0
    recovery: Sequence[tuple[str, Op]] | None = None
    on_crash: Callable[[State, int], State] | None = None

    def program(self, tid: int) -> Sequence[tuple[str, Op]]:
        if self.programs is not None and tid < len(self.programs):
            return self.programs[tid]
        return self.ops


@dataclass
class CheckResult:
    ok: bool
    bound: str
    trace: list[dict] = field(default_factory=list)  # [{thread, op, kind, state}, ...]
    violated: str = ""
    explored: int = 0  # distinct (positions, faults, state) points visited
    exhausted: bool = True  # False when the state budget ran out before the space did


def format_schedule(trace: Sequence[dict]) -> str:
    """Human-readable schedule: `T0:read -> !leader_change -> T1:write`."""
    parts = []
    for step in trace:
        kind = step.get("kind", "op")
        if kind == "op":
            parts.append(f"T{step['thread']}:{step['op']}")
        elif kind == "crash":
            parts.append(f"!crash(T{step['thread']})")
        else:
            parts.append(f"!{step['op']}")
    return " -> ".join(parts)


# Safety net for models whose state space is too large to finish. Hitting it is
# reported as "not exhausted", never as a clean result.
DEFAULT_MAX_STATES = 1_000_000

_MAIN, _RECOVERY, _HALTED = 0, 1, 2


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


def _unpack(result, pc: int) -> tuple[State, int]:
    """An op returns a state, or (state, goto) to jump within its program."""
    if isinstance(result, tuple) and len(result) == 2 and isinstance(result[1], int):
        return result[0], result[1]
    return result, pc + 1


def check(
    model: ConcurrencyModel,
    max_threads: int | None = None,
    max_states: int = DEFAULT_MAX_STATES,
) -> CheckResult:
    """Exhaustively check every interleaving up to the bound.

    Depth-first search over (per-thread positions, faults used, state). Ops are
    pure functions of (state, thread), so schedules that reach the same point
    have the same future and the second is skipped. That visits each distinct
    point once instead of every ordering: the space is the product of the
    threads' positions, not the factorial number of schedules.

    Returns the first invariant-violating schedule as a trace, or ok=True. If
    ``max_states`` distinct points are visited first, the result is ok=True
    with ``exhausted=False`` and the bound says so; callers must not treat that
    as a clean run.
    """
    threads = min(model.threads, max_threads) if max_threads else model.threads
    steps = max((len(model.program(t)) for t in range(threads)), default=0)
    bound = f"N<={threads} threads, K<={steps} ops/thread"
    extras = []
    if model.faults:
        extras.append("faults: " + ", ".join(f"{f.name}x{f.limit}" for f in model.faults))
    if model.max_crashes:
        extras.append(f"crashes<={model.max_crashes}")
    if extras:
        bound += "; " + "; ".join(extras)

    def program_of(tid: int, mode: int):
        return model.recovery if mode == _RECOVERY else model.program(tid)

    # A node is (state, pcs, modes, faults_used, crashes).
    def moves(node):
        state, pcs, modes, used, crashes = node
        for tid in range(threads):
            if modes[tid] == _HALTED:
                continue
            prog = program_of(tid, modes[tid]) or ()
            if pcs[tid] >= len(prog):
                continue
            op_name, op = prog[pcs[tid]]
            nxt_state, goto = _unpack(op(copy.deepcopy(state), tid), pcs[tid])
            new_pcs = (*pcs[:tid], goto, *pcs[tid + 1 :])
            ev = {"thread": tid, "op": op_name, "kind": "op"}
            yield ev, nxt_state, (nxt_state, new_pcs, modes, used, crashes)
        for fi, fault in enumerate(model.faults):
            if used[fi] >= fault.limit or (fault.guard and not fault.guard(state)):
                continue
            nxt_state = fault.apply(copy.deepcopy(state))
            new_used = (*used[:fi], used[fi] + 1, *used[fi + 1 :])
            ev = {"thread": -1, "op": fault.name, "kind": "fault"}
            yield ev, nxt_state, (nxt_state, pcs, modes, new_used, crashes)
        if crashes < model.max_crashes:
            for tid in range(threads):
                prog = program_of(tid, modes[tid]) or ()
                if modes[tid] == _HALTED or pcs[tid] >= len(prog):
                    continue  # only a thread still running can crash
                nxt_state = state
                if model.on_crash:
                    nxt_state = model.on_crash(copy.deepcopy(state), tid)
                if model.recovery is not None and modes[tid] == _MAIN:
                    new_modes = (*modes[:tid], _RECOVERY, *modes[tid + 1 :])
                    new_pcs = (*pcs[:tid], 0, *pcs[tid + 1 :])
                else:
                    new_modes = (*modes[:tid], _HALTED, *modes[tid + 1 :])
                    new_pcs = pcs
                ev = {"thread": tid, "op": "crash", "kind": "crash"}
                yield ev, nxt_state, (nxt_state, new_pcs, new_modes, used, crashes + 1)

    def key_of(node):
        state, pcs, modes, used, crashes = node
        return (pcs, modes, used, crashes, _freeze(state))

    root = (
        copy.deepcopy(model.initial),
        (0,) * threads,
        (_MAIN,) * threads,
        (0,) * len(model.faults),
        0,
    )
    seen: set = {key_of(root)}
    trace: list[dict] = []
    stack = [moves(root)]
    out_of_budget = False
    while stack:
        try:
            ev, state, node = next(stack[-1])
        except StopIteration:
            stack.pop()
            if trace:
                trace.pop()
            continue
        step = {**ev, "state": copy.deepcopy(state)}
        trace.append(step)
        if not model.invariant(state):
            return CheckResult(
                ok=False,
                bound=bound,
                trace=list(trace),
                violated=model.invariant_desc or "invariant violated",
                explored=len(seen),
            )
        key = key_of(node)
        if key in seen:
            trace.pop()
            continue
        if len(seen) >= max_states:
            out_of_budget = True
            trace.pop()
            continue
        seen.add(key)
        stack.append(moves(node))
    if out_of_budget:
        return CheckResult(
            ok=True,
            bound=f"{bound}; NOT EXHAUSTED: stopped after {max_states} states",
            explored=len(seen),
            exhausted=False,
        )
    return CheckResult(ok=True, bound=bound, explored=len(seen))
