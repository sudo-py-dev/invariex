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
    reachable: named predicates that must hold in *some* reachable state (Antithesis
               "sometimes" assertions). One that never holds makes a clean run VACUOUS:
               the model never got where the bug would be.

Ideas taken from other checkers, each kept honest about its bound:

* **Minimal counterexamples** (CHESS, TLC): a found violation is re-searched for the
  schedule with the fewest preemptive context switches, then the fewest steps, so the
  reported trace is the easiest one to read and to turn into a test.
* **Preemption bounding** (CHESS iterative context bounding): when the state budget runs
  out, every schedule with at most ``preemption_bound`` preemptions is still checked
  exhaustively, which gives a real, stateable bound instead of only random sampling.
* **Livelock under weak fairness** (TLC fairness, SPIN non-progress cycles, Lincheck's
  "active lock"): when ops loop (a backward ``goto``), the state graph is searched for a
  cycle a fair scheduler could repeat forever; one is reported as a LIVELOCK lasso.

This is intentionally dependency-free so the core loop runs anywhere; Lean +
bounded `decide` / SMT is the production path.
"""

from __future__ import annotations

import copy
import dis
import heapq
import random
from collections import deque
from collections.abc import Callable, Mapping, Sequence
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
    # "sometimes" properties: name -> predicate that must hold in at least one state
    reachable: Mapping[str, Callable[[State], bool]] = field(default_factory=dict)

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
    # ok | violation | deadlock | livelock | inconclusive | vacuous (ok, but a `reachable`
    # property never held, so the clean run says little)
    verdict: str = ""
    explored: int = 0  # distinct (positions, faults, state) points visited
    exhausted: bool = True  # False when the state budget ran out before the space did
    transitions: int = 0  # steps taken (a step into an already seen point counts)
    reduction: str = "none"  # what pruned the search: none | symmetry
    sampled: int = 0  # PCT schedules sampled after the budget ran out
    preemptions: int | None = None  # preemptive context switches in `trace`
    minimized: bool = False  # `trace` has the fewest preemptions, then the fewest steps
    preemption_bound: int | None = None  # every schedule with <= this many was checked
    unreached: list[str] = field(default_factory=list)  # `reachable` names never seen
    liveness: str = ""  # "" (no loops) | checked | skipped: <why>


def verdict_label(verdict: str) -> str:
    """The headline word for a verdict, shared by the CLI, MCP and tools."""
    return {
        "deadlock": "DEADLOCK",
        "livelock": "LIVELOCK",
        "inconclusive": "INCONCLUSIVE",
        "vacuous": "VACUOUS",
        "ok": "OK",
    }.get(verdict, "COUNTEREXAMPLE")


def _step_label(step: dict) -> str:
    kind = step.get("kind", "op")
    if kind == "op":
        return f"T{step['thread']}:{step['op']}"
    if kind == "crash":
        return f"!crash(T{step['thread']})"
    if kind == "deadlock":
        who = ", ".join(f"T{b['thread']} waits at {b['op']}" for b in step.get("blocked", []))
        return f"!DEADLOCK({who})"
    if kind == "livelock":
        who = ", ".join(f"T{t}" for t in step.get("spinning", []))
        return f"!LIVELOCK({who} loop forever)"
    if kind == "cycle":
        return "-- the steps below repeat forever --"
    return f"!{step['op']}"


def format_schedule(trace: Sequence[dict]) -> str:
    """Human-readable schedule: `T0:read -> !leader_change -> T1:write`.

    A livelock lasso is written ``prefix -> (cycle)* -> !LIVELOCK(...)``.
    """
    parts: list[str] = []
    cycle_at: int | None = None
    for step in trace:
        kind = step.get("kind", "op")
        if kind == "cycle":
            cycle_at = len(parts)
            continue
        if kind == "livelock" and cycle_at is not None:
            loop = parts[cycle_at:]
            parts = [*parts[:cycle_at], "(" + " -> ".join(loop) + ")*"]
            cycle_at = None
        parts.append(_step_label(step))
    return " -> ".join(parts)


def _short(value: Any, limit: int = 60) -> str:
    text = repr(value)
    return text if len(text) <= limit else text[: limit - 3] + "..."


def _diff(before: Any, after: Any) -> str:
    if isinstance(before, dict) and isinstance(after, dict):
        out = []
        for k in after:
            if k not in before:
                out.append(f"{k}=+{_short(after[k])}")
            elif after[k] != before[k]:
                out.append(f"{k}: {_short(before[k])} -> {_short(after[k])}")
        out += [f"{k}=(removed)" for k in before if k not in after]
        return "; ".join(out)
    return "" if before == after else f"{_short(before)} -> {_short(after)}"


def format_trace(trace: Sequence[dict], initial: State) -> str:
    """One numbered line per step with only the state that step changed (TLC-style diffs)."""
    lines, prev = [], initial
    for n, step in enumerate(trace, 1):
        state = step.get("state")
        change = _diff(prev, state) if state is not None and step.get("kind") != "cycle" else ""
        lines.append(f"{n:>3}. {_step_label(step)}" + (f"   {change}" if change else ""))
        if state is not None:
            prev = state
    return "\n".join(lines)


# Safety net for models whose state space is too large to finish. Hitting it is
# reported as "not exhausted", never as a clean result.
DEFAULT_MAX_STATES = 1_000_000
# CHESS found most bugs within two preemptions; the budget fallback checks all of those.
DEFAULT_PREEMPTION_BOUND = 2
# Cap on the extra search that turns a found trace into a minimal one.
MINIMIZE_MAX_STATES = 200_000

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
    minimize: bool = True,
    preemption_bound: int | None = DEFAULT_PREEMPTION_BOUND,
    liveness: bool = True,
    preemption_max_states: int | None = None,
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

    Minimal traces (``minimize=True``): a violation or deadlock is searched again,
    cheapest first, for the schedule with the fewest preemptions and then the fewest
    steps (``minimized=True``, ``preemptions`` set). If that search runs out of budget the
    first trace found is kept.

    Preemption bounding (``preemption_bound``, default 2): when the budget runs out, every
    schedule with at most that many preemptions is checked exhaustively before sampling.
    A clean result is reported as exactly that bound, and the verdict stays inconclusive.
    That search has its own state budget, ``preemption_max_states`` (default ``max_states``).

    PCT fallback: then ``pct_samples`` random schedules are run with PCT priorities
    (random thread priorities, random priority change points) and a violation found
    that way is returned as a real trace. A clean sample proves nothing and the verdict
    stays inconclusive. Partial-order reduction is not done.

    Liveness (``liveness=True``): after a clean exhaustive run of a model whose ops jump
    backwards, the state graph is searched for a cycle that a weakly fair scheduler could
    repeat forever (every thread enabled all along the cycle takes a step in it). One is
    a LIVELOCK, reported as a prefix plus the cycle. ``liveness`` on the result says
    whether this ran.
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
    loops = [False]  # did any op jump backwards (a retry loop that may cycle)?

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
            if goto <= pcs[tid]:
                loops[0] = True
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

    def deadlock_step(node) -> dict:
        return {
            "thread": -1,
            "op": "deadlock",
            "kind": "deadlock",
            "blocked": stuck(node),
            "state": copy.deepcopy(node[0]),
        }

    def deadlock_violated(step: dict) -> str:
        who = ", ".join(f"T{b['thread']} blocked at {b['op']}" for b in step["blocked"])
        return f"deadlock: no thread can move ({who})"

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
    red = "symmetry" if sym else "none"

    def raw_key(node):
        state, pcs, modes, used, crashes = node
        return (pcs, modes, used, crashes, _freeze(state))

    def key_of(node):
        if sym:
            state, pcs, modes, used, crashes = node
            pm = tuple(sorted(zip(pcs, modes, strict=True)))
            return (pm, used, crashes, _freeze(state))
        return raw_key(node)

    root = (
        copy.deepcopy(model.initial),
        (0,) * threads,
        (_MAIN,) * threads,
        (0,) * len(model.faults),
        0,
    )
    pending = dict(model.reachable)  # "sometimes" properties not yet seen to hold

    def note_reached(state) -> None:
        for name in [n for n, pred in pending.items() if pred(state)]:
            del pending[name]

    def unreached() -> list[str]:
        return sorted(pending)

    def finish(res: CheckResult, target: str) -> CheckResult:
        """Replace a found trace by the fewest-preemptions, shortest one, if affordable."""
        if minimize:
            found = _fewest_preemptions(
                root,
                moves,
                raw_key,
                stuck,
                model.invariant,
                target,
                None,
                min(max_states, MINIMIZE_MAX_STATES),
            )
            if found.trace is not None:
                trace = found.trace
                if target == "deadlock":
                    trace = [*trace, deadlock_step(found.node)]
                    res.violated = deadlock_violated(trace[-1])
                res.trace, res.preemptions, res.minimized = trace, found.preemptions, True
                return res
        res.preemptions = _count_preemptions(root, moves, res.trace)
        return res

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
            reduction=red,
            preemptions=0,
            minimized=True,
        )
    note_reached(root[0])
    if stuck(root):
        step = deadlock_step(root)
        return CheckResult(
            ok=False,
            bound=bound,
            trace=[step],
            violated=deadlock_violated(step),
            verdict="deadlock",
            explored=1,
            reduction=red,
            preemptions=0,
            minimized=True,
        )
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
            res = CheckResult(
                ok=False,
                bound=bound,
                trace=list(trace),
                violated=model.invariant_desc or "invariant violated",
                verdict="violation",
                explored=len(seen),
                transitions=transitions,
                reduction=red,
            )
            return finish(res, "violation")
        key = key_of(node)
        if key in seen:
            trace.pop()
            continue
        if len(seen) >= max_states:
            out_of_budget = True
            trace.pop()
            continue
        seen.add(key)
        note_reached(state)
        if stuck(node):
            dl = deadlock_step(node)
            res = CheckResult(
                ok=False,
                bound=bound,
                trace=[*trace, dl],
                violated=deadlock_violated(dl),
                verdict="deadlock",
                explored=len(seen),
                transitions=transitions,
                reduction=red,
            )
            return finish(res, "deadlock")
        stack.append(moves(node))
    if out_of_budget:
        return _budget_fallback(
            model,
            bound=f"{bound}; NOT EXHAUSTED: stopped after {max_states} states",
            root=root,
            moves=moves,
            raw_key=raw_key,
            stuck=stuck,
            threads=threads,
            explored=len(seen),
            transitions=transitions,
            reduction=red,
            max_states=preemption_max_states or max_states,
            preemption_bound=preemption_bound,
            pct_samples=pct_samples,
            seed=seed,
            unreached=unreached(),
            deadlock_step=deadlock_step,
            deadlock_violated=deadlock_violated,
        )
    res = CheckResult(
        ok=True,
        bound=bound,
        verdict="ok",
        explored=len(seen),
        transitions=transitions,
        reduction=red,
        unreached=unreached(),
    )
    if loops[0]:
        if not liveness:
            res.liveness = "skipped: disabled"
        else:
            lasso = _find_livelock(root, moves, raw_key, max_states)
            if isinstance(lasso, str):
                res.liveness = f"skipped: {lasso}"
                res.bound += f"; liveness not checked ({lasso})"
            elif lasso is None:
                res.liveness = "checked"
                res.bound += "; liveness checked (weak fairness)"
            else:
                spinning = lasso[-1]["spinning"]
                who = ", ".join(f"T{t}" for t in spinning)
                return CheckResult(
                    ok=False,
                    bound=f"{bound}; liveness checked (weak fairness)",
                    trace=lasso,
                    violated=(
                        f"livelock: {who} can loop forever under a fair scheduler without finishing"
                    ),
                    verdict="livelock",
                    explored=len(seen),
                    transitions=transitions,
                    reduction=red,
                    liveness="checked",
                    preemptions=_count_preemptions(root, moves, lasso),
                )
    if res.unreached:
        res.verdict = "vacuous"
        res.bound += "; never reached: " + ", ".join(res.unreached)
    return res


def _budget_fallback(
    model: ConcurrencyModel,
    *,
    bound: str,
    root,
    moves,
    raw_key,
    stuck,
    threads: int,
    explored: int,
    transitions: int,
    reduction: str,
    max_states: int,
    preemption_bound: int | None,
    pct_samples: int,
    seed: int,
    unreached: list[str],
    deadlock_step,
    deadlock_violated,
) -> CheckResult:
    """The full search ran out of budget: preemption-bounded search, then PCT sampling."""
    common = {
        "explored": explored,
        "transitions": transitions,
        "reduction": reduction,
        "exhausted": False,
    }
    pb_note = ""
    if preemption_bound is not None and preemption_bound >= 0:
        for target in ("violation", "deadlock"):
            found = _fewest_preemptions(
                root, moves, raw_key, stuck, model.invariant, target, preemption_bound, max_states
            )
            if found.trace is not None:
                trace, violated = found.trace, model.invariant_desc or "invariant violated"
                if target == "deadlock":
                    trace = [*trace, deadlock_step(found.node)]
                    violated = deadlock_violated(trace[-1])
                return CheckResult(
                    ok=False,
                    bound=f"{bound}; found by preemption-bounded search (<= {preemption_bound})",
                    trace=trace,
                    violated=violated,
                    verdict=target,
                    preemptions=found.preemptions,
                    minimized=True,
                    preemption_bound=preemption_bound,
                    **common,
                )
            if not found.exhausted:
                pb_note = f"; preemption-bounded search (<= {preemption_bound}) also ran out"
                break
        else:
            pb_note = (
                f"; every schedule with <= {preemption_bound} preemptions checked: no violation"
            )
    checked_pb = preemption_bound if pb_note.startswith("; every") else None
    hit = _pct(root, moves, model, threads, pct_samples, seed)
    if hit is not None:
        return CheckResult(
            ok=False,
            bound=f"{bound}{pb_note}; violation found by PCT sampling (seed {seed})",
            trace=hit,
            violated=model.invariant_desc or "invariant violated",
            verdict="violation",
            sampled=pct_samples,
            preemptions=_count_preemptions(root, moves, hit),
            preemption_bound=checked_pb,
            **common,
        )
    return CheckResult(
        ok=True,
        bound=f"{bound}{pb_note}; {pct_samples} PCT samples found nothing (not a proof)",
        verdict="inconclusive",
        sampled=pct_samples,
        preemption_bound=checked_pb,
        unreached=unreached,
        **common,
    )


@dataclass
class _Found:
    trace: list[dict] | None
    node: Any = None
    preemptions: int | None = None
    exhausted: bool = True


def _cost(ev: dict, last: int | None, op_threads: set[int]) -> int:
    """1 if this step preempts ``last`` (which could still have moved), else 0."""
    if ev["kind"] != "op" or last is None or ev["thread"] == last:
        return 0
    return 1 if last in op_threads else 0


def _next_last(ev: dict, last: int | None) -> int | None:
    return ev["thread"] if ev["kind"] == "op" else last  # faults and crashes keep the context


def _fewest_preemptions(
    root,
    moves,
    raw_key,
    stuck,
    invariant: Invariant,
    target: str,
    max_preemptions: int | None,
    max_states: int,
) -> _Found:
    """Cheapest-first search for a ``target`` (violation | deadlock) schedule.

    Cost is (preemptions, steps), so the first target popped has the fewest preemptions
    and, among those, the fewest steps (CHESS context bounding + TLC's shortest trace).
    With ``max_preemptions`` set, schedules over that bound are not explored; ``exhausted``
    then says whether every schedule within the bound was covered.
    """
    start = (raw_key(root), None)
    best: dict = {start: (0, 0)}
    parent: dict = {start: None}  # key -> (parent key, step)
    heap: list = [(0, 0, 0, start, root)]
    closed: set = set()
    tick = 1
    while heap:
        p, d, _, key, node = heapq.heappop(heap)
        if key in closed:
            continue
        closed.add(key)
        hit = (target == "violation" and not invariant(node[0])) or (
            target == "deadlock" and bool(stuck(node))
        )
        if hit:
            trace, k = [], key
            while parent[k] is not None:
                k, step = parent[k]
                trace.append(step)
            trace.reverse()
            return _Found(trace, node, p)
        if len(closed) >= max_states:
            return _Found(None, exhausted=False)
        options = list(moves(node))
        op_threads = {ev["thread"] for ev, _, _ in options if ev["kind"] == "op"}
        last = key[1]
        for ev, state, child in options:
            c = p + _cost(ev, last, op_threads)
            if max_preemptions is not None and c > max_preemptions:
                continue
            ck = (raw_key(child), _next_last(ev, last))
            if ck in closed or best.get(ck, (c + 1, 0)) <= (c, d + 1):
                continue
            best[ck] = (c, d + 1)
            parent[ck] = (key, {**ev, "state": copy.deepcopy(state)})
            heapq.heappush(heap, (c, d + 1, tick, ck, child))
            tick += 1
    return _Found(None)


def _count_preemptions(root, moves, trace: Sequence[dict]) -> int | None:
    """Preemptions in a concrete trace, by replaying it; None if it does not replay."""
    node, last, total = root, None, 0
    for step in trace:
        if step.get("kind") in ("deadlock", "livelock", "cycle"):
            continue
        options = list(moves(node))
        op_threads = {ev["thread"] for ev, _, _ in options if ev["kind"] == "op"}
        match = next(
            (
                o
                for o in options
                if (o[0]["kind"], o[0]["thread"], o[0]["op"])
                == (step.get("kind", "op"), step.get("thread"), step.get("op"))
            ),
            None,
        )
        if match is None:
            return None
        total += _cost(match[0], last, op_threads)
        last = _next_last(match[0], last)
        node = match[2]
    return total


def _find_livelock(root, moves, raw_key, max_states: int):
    """A weakly fair cycle in the state graph, as a lasso trace; None if there is none.

    Returns a string (the reason) when the graph is larger than ``max_states``.

    A cycle is a livelock when a fair scheduler could repeat it forever: every thread that
    is enabled in *every* state of the cycle takes a step in it (weak fairness, as in TLC's
    WF). Inside one strongly connected component (SCC) the best cycle uses all its edges, so
    an SCC holds such a cycle exactly when the threads enabled in all of its states are a
    subset of the threads that step inside it. Faults and crashes are counted in the node,
    so they never lie on a cycle.
    """
    ids = {raw_key(root): 0}
    nodes, edges, enabled = [root], [[]], [set()]
    parent: list = [None]
    queue = deque([0])
    while queue:
        i = queue.popleft()
        options = list(moves(nodes[i]))
        enabled[i] = {ev["thread"] for ev, _, _ in options if ev["kind"] == "op"}
        for ev, _, child in options:
            k = raw_key(child)
            j = ids.get(k)
            if j is None:
                if len(nodes) >= max_states:
                    return f"state graph larger than {max_states}"
                j = len(nodes)
                ids[k] = j
                nodes.append(child)
                edges.append([])
                enabled.append(set())
                parent.append((i, ev))
                queue.append(j)
            edges[i].append((ev, j))

    for scc in _sccs(edges):
        inside = set(scc)
        internal = [(i, ev, j) for i in scc for ev, j in edges[i] if j in inside]
        if not internal:
            continue  # a single node with no self-loop
        stepping = {ev["thread"] for _, ev, _ in internal if ev["kind"] == "op"}
        always = set.intersection(*(enabled[i] for i in scc))
        if not stepping or not always <= stepping:
            continue  # some thread is enabled throughout and starved: not fair
        sometimes_off = set().union(*(enabled[i] for i in scc)) - stepping
        return _lasso(nodes, edges, enabled, parent, inside, min(scc), stepping, sometimes_off)
    return None


def _lasso(nodes, edges, enabled, parent, inside, start, stepping, sometimes_off) -> list[dict]:
    def step(ev, j) -> dict:
        return {**ev, "state": copy.deepcopy(nodes[j][0])}

    def path(src: int, goal) -> list[tuple[dict, int]]:
        prev = {src: None}
        todo = deque([src])
        while todo:
            u = todo.popleft()
            for ev, v in edges[u]:
                if v not in inside:
                    continue
                if goal(ev, v):
                    return [*_walk(prev, u), (ev, v)]
                if v not in prev:
                    prev[v] = (u, ev)
                    todo.append(v)
        raise AssertionError("SCC is strongly connected")  # pragma: no cover

    prefix, j = [], start
    while parent[j] is not None:
        i, ev = parent[j]
        prefix.append(step(ev, j))
        j = i
    prefix.reverse()

    cycle: list[tuple[dict, int]] = []
    cur = start
    for t in sorted(stepping):
        seg = path(cur, lambda ev, v, t=t: ev["kind"] == "op" and ev["thread"] == t)
        cycle += seg
        cur = seg[-1][1]
    for t in sorted(sometimes_off):
        if t in enabled[cur]:
            seg = path(cur, lambda ev, v, t=t: t not in enabled[v])
            cycle += seg
            cur = seg[-1][1]
    if cur != start or not cycle:
        cycle += path(cur, lambda ev, v: v == start)
    marker = {"thread": -1, "op": "cycle", "kind": "cycle", "state": copy.deepcopy(nodes[start][0])}
    end = {
        "thread": -1,
        "op": "livelock",
        "kind": "livelock",
        "spinning": sorted(stepping),
        "state": copy.deepcopy(nodes[start][0]),
    }
    return [*prefix, marker, *(step(ev, v) for ev, v in cycle), end]


def _walk(prev: dict, u: int) -> list[tuple[dict, int]]:
    """The BFS edges from the source to ``u`` as (event, node) pairs."""
    out = []
    while prev[u] is not None:
        w, ev = prev[u]
        out.append((ev, u))
        u = w
    out.reverse()
    return out


def _sccs(edges: list[list[tuple[dict, int]]]) -> list[list[int]]:
    """Tarjan's strongly connected components, iterative."""
    index: dict[int, int] = {}
    low: dict[int, int] = {}
    on_stack: set[int] = set()
    stack: list[int] = []
    out: list[list[int]] = []
    counter = 0
    for root in range(len(edges)):
        if root in index:
            continue
        work = [(root, 0)]
        while work:
            v, pos = work.pop()
            if pos == 0:
                index[v] = low[v] = counter
                counter += 1
                stack.append(v)
                on_stack.add(v)
            recurse = False
            for k in range(pos, len(edges[v])):
                w = edges[v][k][1]
                if w not in index:
                    work.append((v, k + 1))
                    work.append((w, 0))
                    recurse = True
                    break
                if w in on_stack:
                    low[v] = min(low[v], index[w])
            if recurse:
                continue
            if low[v] == index[v]:
                comp = []
                while True:
                    w = stack.pop()
                    on_stack.discard(w)
                    comp.append(w)
                    if w == v:
                        break
                out.append(comp)
            if work:
                u = work[-1][0]
                low[u] = min(low[u], low[v])
    return out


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
