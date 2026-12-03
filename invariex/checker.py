"""Bounded model checking over an interleaving state machine.

The design doc is explicit that "proof for all interleavings" is oversold:
this is exhaustive *within a size limit*, not an unbounded proof. The checker
enumerates every interleaving of a few threads over a few operations and
reports the first one that violates an invariant, as a concrete trace, the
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
    guards:    an op may carry a third element, ``guard(state, tid) -> bool``; the thread
               waits (cannot take that step) while the guard is false. A reachable state
               where unfinished threads exist and none can move is a DEADLOCK verdict.
    retries:   an op may return `(state, goto)` to jump to op index `goto`, which
               expresses retry loops and early exits; loops end because a repeated
               (positions, state) point is explored once

This is intentionally dependency-free so the core loop runs anywhere; Lean +
bounded `decide` / SMT is the production path.
"""

from __future__ import annotations

import copy
import dis
import random
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from typing import Any

State = dict
Op = Callable[[State, int], Any]  # (state, thread_id) -> new state | (new state, goto)
Invariant = Callable[[State], bool]
Guard = Callable[[State, int], bool]  # (state, thread_id) -> may this thread take its step now


def _entry(entry: Sequence[Any]) -> tuple[str, Op, Guard | None]:
    """A program step is ``(name, op)`` or ``(name, op, guard)``."""
    if len(entry) == 3:
        return entry[0], entry[1], entry[2]
    return entry[0], entry[1], None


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
    ops: Sequence[tuple]  # default program every thread runs: (name, op) or (name, op, guard)
    invariant: Invariant
    threads: int = 2
    invariant_desc: str = ""
    programs: Sequence[Sequence[tuple]] | None = None  # per-thread override
    faults: Sequence[Fault] = ()
    max_crashes: int = 0
    recovery: Sequence[tuple] | None = None
    on_crash: Callable[[State, int], State] | None = None

    def program(self, tid: int) -> Sequence[tuple]:
        if self.programs is not None and tid < len(self.programs):
            return self.programs[tid]
        return self.ops


@dataclass
class CheckResult:
    ok: bool
    bound: str
    trace: list[dict] = field(default_factory=list)  # [{thread, op, kind, state}, ...]
    violated: str = ""
    verdict: str = ""  # ok | violation | deadlock | inconclusive
    explored: int = 0  # distinct (positions, faults, state) points visited
    exhausted: bool = True  # False when the state budget ran out before the space did
    transitions: int = 0  # steps taken (a step into an already seen point counts)
    reduction: str = "none"  # what pruned the search: none | symmetry | sleep-sets
    sampled: int = 0  # PCT schedules sampled after the budget ran out


def format_schedule(trace: Sequence[dict]) -> str:
    """Human-readable schedule: `T0:read -> !leader_change -> T1:write`."""
    parts = []
    for step in trace:
        kind = step.get("kind", "op")
        if kind == "op":
            parts.append(f"T{step['thread']}:{step['op']}")
        elif kind == "crash":
            parts.append(f"!crash(T{step['thread']})")
        elif kind == "deadlock":
            who = ", ".join(f"T{b['thread']} waits at {b['op']}" for b in step.get("blocked", []))
            parts.append(f"!DEADLOCK({who})")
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


def _reads_arg(fn: Any, idx: int) -> bool:
    """Might ``fn`` read its positional argument ``idx`` (the thread id)? Conservative.

    True unless the function is plain Python with that parameter and no load of it
    anywhere in its bytecode or in the code of functions nested inside it.
    """
    code = getattr(fn, "__code__", None)
    if code is None or code.co_flags & 0x04:  # not plain Python, or takes *args
        return True
    if code.co_argcount <= idx:
        return False
    name = code.co_varnames[idx]

    def scan(c) -> bool:
        for ins in dis.get_instructions(c):
            if not ins.opname.startswith("LOAD"):
                continue
            v = ins.argval
            if v == name or (isinstance(v, tuple) and name in v):
                return True
        return any(scan(k) for k in c.co_consts if hasattr(k, "co_code"))

    return scan(code)


def _unpack(result, pc: int) -> tuple[State, int]:
    """An op returns a state, or (state, goto) to jump within its program."""
    if isinstance(result, tuple) and len(result) == 2 and isinstance(result[1], int):
        return result[0], result[1]
    return result, pc + 1


def check(
    model: ConcurrencyModel,
    max_threads: int | None = None,
    max_states: int = DEFAULT_MAX_STATES,
    symmetry: bool = True,
    pct_samples: int = 200,
    seed: int = 0,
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

    Symmetry reduction (``symmetry=True``): when every thread runs the same program and
    no op, guard, ``on_crash`` or recovery step reads the thread id, permuting the
    threads cannot change the future, so points that differ only by which thread is
    where are one point. Traces stay concrete schedules. Skipped otherwise.

    PCT fallback: when the budget runs out, ``pct_samples`` random schedules are run
    with PCT priorities (random thread priorities, random priority change points) and
    a violation found that way is returned as a real trace. A clean sample proves
    nothing and the verdict stays inconclusive. Partial-order reduction is not done.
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
            op_name, op, guard = _entry(prog[pcs[tid]])
            if guard is not None and not guard(state, tid):
                continue  # waiting: this thread cannot move until the guard holds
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

    def stuck(node) -> list[dict]:
        """Unfinished threads when nobody can move (a deadlock), else an empty list."""
        state, pcs, modes, used, _ = node
        waiting = []
        for tid in range(threads):
            if modes[tid] == _HALTED:
                continue
            prog = program_of(tid, modes[tid]) or ()
            if pcs[tid] >= len(prog):
                continue
            op_name, _, guard = _entry(prog[pcs[tid]])
            if guard is None or guard(state, tid):
                return []  # someone can still move
            waiting.append({"thread": tid, "op": op_name})
        if not waiting:
            return []
        for fi, fault in enumerate(model.faults):
            if used[fi] < fault.limit and not (fault.guard and not fault.guard(state)):
                return []  # an environment event may still unblock them
        return waiting

    def deadlock_result(node, state) -> CheckResult | None:
        waiting = stuck(node)
        if not waiting:
            return None
        who = ", ".join(f"T{b['thread']} blocked at {b['op']}" for b in waiting)
        ev = {
            "thread": -1,
            "op": "deadlock",
            "kind": "deadlock",
            "blocked": waiting,
            "state": copy.deepcopy(state),
        }
        return CheckResult(
            ok=False,
            bound=bound,
            trace=[*trace, ev],
            violated=f"deadlock: no thread can move ({who})",
            verdict="deadlock",
            explored=len(seen),
        )

    def symmetric() -> bool:
        if not symmetry or threads < 2:
            return False
        first = model.program(0)
        if any(
            model.program(t) is not first and list(model.program(t)) != list(first)
            for t in range(1, threads)
        ):
            return False
        fns = []
        for prog in (first, model.recovery or ()):
            for e in prog:
                _, op, guard = _entry(e)
                fns += [op] + ([guard] if guard else [])
        if any(_reads_arg(f, 1) for f in fns):
            return False
        return not (model.on_crash and _reads_arg(model.on_crash, 1))

    sym = symmetric()
    if sym:
        bound += "; symmetry-reduced"

    def key_of(node):
        state, pcs, modes, used, crashes = node
        if sym:
            pm = tuple(sorted(zip(pcs, modes, strict=True)))
            return (pm, used, crashes, _freeze(state))
        return (pcs, modes, used, crashes, _freeze(state))

    root = (
        copy.deepcopy(model.initial),
        (0,) * threads,
        (_MAIN,) * threads,
        (0,) * len(model.faults),
        0,
    )
    seen: set = {key_of(root)}
    transitions = 0
    trace: list[dict] = []
    if not model.invariant(root[0]):
        return CheckResult(
            ok=False,
            bound=bound,
            violated=model.invariant_desc or "invariant violated in the initial state",
            verdict="violation",
            explored=1,
            reduction="symmetry" if sym else "none",
        )
    if (dl := deadlock_result(root, root[0])) is not None:
        return dl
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
        transitions += 1
        step = {**ev, "state": copy.deepcopy(state)}
        trace.append(step)
        if not model.invariant(state):
            return CheckResult(
                ok=False,
                bound=bound,
                trace=list(trace),
                violated=model.invariant_desc or "invariant violated",
                verdict="violation",
                explored=len(seen),
                transitions=transitions,
                reduction="symmetry" if sym else "none",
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
        if (dl := deadlock_result(node, state)) is not None:
            return dl
        stack.append(moves(node))
    red = "symmetry" if sym else "none"
    if out_of_budget:
        base = f"{bound}; NOT EXHAUSTED: stopped after {max_states} states"
        hit = _pct(root, moves, model, threads, pct_samples, seed)
        if hit is not None:
            return CheckResult(
                ok=False,
                bound=f"{base}; violation found by PCT sampling (seed {seed})",
                trace=hit,
                violated=model.invariant_desc or "invariant violated",
                verdict="violation",
                explored=len(seen),
                transitions=transitions,
                reduction=red,
                exhausted=False,
                sampled=pct_samples,
            )
        return CheckResult(
            ok=True,
            bound=f"{base}; {pct_samples} PCT samples found nothing (not a proof)",
            verdict="inconclusive",
            explored=len(seen),
            exhausted=False,
            transitions=transitions,
            reduction=red,
            sampled=pct_samples,
        )
    return CheckResult(
        ok=True,
        bound=bound,
        verdict="ok",
        explored=len(seen),
        transitions=transitions,
        reduction=red,
    )


def _pct(root, moves, model, threads: int, samples: int, seed: int, depth: int = 3):
    """PCT sampling: random thread priorities with ``depth-1`` random priority drops.

    Returns a violating trace or None. Random and bounded, so None proves nothing.
    """
    rng = random.Random(seed)
    limit = 400
    for _ in range(max(0, samples)):
        prio = list(range(threads))
        rng.shuffle(prio)
        drops = {rng.randrange(1, 60) for _ in range(depth - 1)}
        node, trace = root, []
        for step_no in range(limit):
            options = list(moves(node))
            if not options:
                break
            ops = [o for o in options if o[0]["kind"] == "op"]
            others = [o for o in options if o[0]["kind"] != "op"]
            if others and (not ops or rng.random() < 0.1):
                pick = rng.choice(others)
            else:
                pick = max(ops, key=lambda o: prio[o[0]["thread"]])
                if step_no in drops:
                    prio[pick[0]["thread"]] = -step_no - 1
            ev, state, node = pick
            trace.append({**ev, "state": copy.deepcopy(state)})
            if not model.invariant(state):
                return trace
    return None
