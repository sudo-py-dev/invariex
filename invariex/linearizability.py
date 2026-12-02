"""Linearizability checking: find concurrency bugs nobody wrote an invariant for.

The bounded checker needs a model and an invariant, so it only finds the bugs
someone thought to state. This module needs neither. It runs operations on the
*real* object from several threads at once, records each call's invocation and
response time and its result (the *history*), and asks one question: is there a
single one-at-a-time order of those calls that

* respects real time (a call that returned before another started stays first), and
* gives every call the result it actually returned, under the sequential spec?

If no such order exists, the object is not linearizable: some interleaving made it
return something no sequential execution could, which covers lost updates, torn or
stale reads, double effects and broken check-then-act sequences without anyone
saying which of those to look for.

The sequential spec is either written by hand (``init`` + ``step``) or, by default,
**the real code itself run one call at a time** (:class:`ReplaySpec`), so the code's
own single-threaded behaviour is the reference.

The search is the Wing & Gong algorithm with Lowe's memoisation: depth-first over
"which calls are linearized so far" plus the spec state, visiting each
(set, state) point once. An optional ``partition`` splits a history by key and
checks each part on its own (P-compositionality), which keeps maps and key-value
stores tractable.

When a plan fails it is shrunk (see :func:`shrink_plan`): threads, calls and
arguments are dropped one at a time, each candidate re-recorded several times, and
the smallest plan that still fails is reported next to the original.

A history that is linearizable is evidence, not proof: it covers only the
schedules that actually happened in the recorded runs. A violation is a lead the
agent must still turn into a failing reproduction test.
"""

from __future__ import annotations

import random
import sys
import threading
import time
from collections.abc import Callable, Hashable, Sequence
from dataclasses import dataclass, field
from typing import Any

from .checker import _freeze

Plan = list  # per-thread list of [op, args]
History = list  # list of event dicts (see Operation)

DEFAULT_MAX_STATES = 200_000
SHRINK_ATTEMPTS = 20  # recordings per candidate plan: a race is rare, one clean run proves nothing
SHRINK_MAX_CANDIDATES = 200  # hard cap on candidate plans tried
SHRINK_MAX_SECONDS = 60.0
_INF = float("inf")


@dataclass
class Operation:
    """One completed (or still pending) call in a recorded history."""

    id: int
    thread: int
    op: str
    args: Any
    result: Any
    call: float
    ret: float | None  # None: the call never returned (hung, killed); may or may not have happened

    @classmethod
    def from_dict(cls, i: int, d: dict[str, Any]) -> Operation:
        ret = d.get("ret")
        return cls(
            id=i,
            thread=int(d.get("thread", 0)),
            op=str(d["op"]),
            args=d.get("args"),
            result=d.get("result"),
            call=float(d["call"]),
            ret=None if ret is None else float(ret),
        )

    def to_dict(self) -> dict[str, Any]:
        return {
            "thread": self.thread,
            "op": self.op,
            "args": self.args,
            "result": self.result,
            "call": self.call,
            "ret": self.ret,
        }

    def label(self, result: Any = None, with_result: bool = True) -> str:
        args = self.args
        if isinstance(args, (list, tuple)):
            inner = ", ".join(_short(a) for a in args)
        elif args is None:
            inner = ""
        else:
            inner = _short(args)
        s = f"{self.op}({inner})"
        if with_result:
            s += " = " + ("<pending>" if self.ret is None else _short(self.result))
        return s


def _short(v: Any, limit: int = 40) -> str:
    s = repr(v)
    return s if len(s) <= limit else s[: limit - 3] + "..."


@dataclass
class Spec:
    """A sequential specification: what the object does one call at a time.

    ``step(state, op, args)`` returns ``(new_state, result)`` and must not mutate
    ``state``. ``compare(expected, observed)`` defaults to ``==``. ``partition(op,
    args)`` returns a key; calls with different keys must not affect each other.
    """

    init: Callable[[], Any]
    step: Callable[[Any, str, Any], tuple[Any, Any]]
    compare: Callable[[Any, Any], bool] | None = None
    partition: Callable[[str, Any], Hashable] | None = None


def capture(fn: Callable[[], Any]) -> Any:
    """Call ``fn``; an exception becomes the result ``{"raised": "TypeName"}``.

    Used on both sides so a call that raises is compared like any other result.
    """
    try:
        return fn()
    except Exception as e:
        return {"raised": type(e).__name__}


class ReplaySpec(Spec):
    """The real code, run sequentially, used as its own spec.

    The spec state is the tuple of calls applied so far; a step builds a fresh
    object with ``make()``, replays them, then makes the new call. That costs
    O(n) per step and only merges search states with the same call order, so keep
    histories small (a few threads, a handful of calls each) or write a ``Spec``.
    The code must be deterministic when run on one thread.
    """

    def __init__(
        self,
        make: Callable[[], Any],
        apply: Callable[[Any, str, Any], Any],
        compare: Callable[[Any, Any], bool] | None = None,
        partition: Callable[[str, Any], Hashable] | None = None,
    ) -> None:
        def step(state: tuple, op: str, args: Any) -> tuple[tuple, Any]:
            obj = make()
            for o, a in state:
                capture(lambda o=o, a=a: apply(obj, o, a))
            result = capture(lambda: apply(obj, op, args))
            return (*state, (op, args)), result

        super().__init__(init=tuple, step=step, compare=compare, partition=partition)


@dataclass
class LinResult:
    """Verdict for one history (or one partition of it)."""

    status: str  # linearizable | violation | inconclusive
    explored: int = 0
    order: list[int] = field(default_factory=list)  # a valid order (ok) or the longest prefix found
    stuck: list[dict[str, Any]] = field(default_factory=list)  # why each next call cannot go next
    partition: Any = None
    ids: list[int] = field(default_factory=list)  # the calls this verdict covers

    @property
    def ok(self) -> bool:
        return self.status == "linearizable"


def _check_ops(ops: list[Operation], spec: Spec, max_states: int) -> LinResult:
    """Wing & Gong search with Lowe's memo over (linearized-set, state)."""
    eq = spec.compare or (lambda a, b: a == b)
    n = len(ops)
    if n == 0:
        return LinResult("linearizable")
    ops = sorted(ops, key=lambda o: o.call)
    rets = [_INF if o.ret is None else o.ret for o in ops]
    complete_mask = 0
    for i, o in enumerate(ops):
        if o.ret is not None:
            complete_mask |= 1 << i

    def candidates(mask: int) -> list[int]:
        # A call may go next only if no other remaining call returned before it began.
        # Equal timestamps are treated as overlapping, so ties never make a false bug.
        min_ret = min((rets[i] for i in range(n) if not mask >> i & 1), default=_INF)
        return [i for i in range(n) if not mask >> i & 1 and ops[i].call <= min_ret]

    seen: set = set()
    explored = 0
    best: list[int] | None = None
    best_state: Any = None
    init = spec.init()
    # Stack of (mask, state, path, iterator over next candidates).
    stack: list[tuple[int, Any, list[int], Any]] = [(0, init, [], None)]
    while stack:
        mask, state, path, it = stack[-1]
        if it is None:
            if mask & complete_mask == complete_mask:
                return LinResult("linearizable", explored, [ops[i].id for i in path])
            key = (mask, _freeze(state))
            if key in seen:
                stack.pop()
                continue
            seen.add(key)
            explored += 1
            if explored > max_states:
                return LinResult("inconclusive", explored, [ops[i].id for i in best or []])
            if best is None or len(path) > len(best):
                best, best_state = path, state
            it = iter(candidates(mask))
            stack[-1] = (mask, state, path, it)
        nxt = next(it, None)
        if nxt is None:
            stack.pop()
            continue
        o = ops[nxt]
        new_state, expected = spec.step(state, o.op, o.args)
        if o.ret is not None and not eq(expected, o.result):
            continue  # this call cannot be next: it would have returned something else
        stack.append((mask | 1 << nxt, new_state, [*path, nxt], None))

    # No order exists. Explain the frontier of the longest valid prefix.
    best = best or []
    done = 0
    for i in best:
        done |= 1 << i
    stuck = []
    for i in candidates(done):
        o = ops[i]
        _, expected = spec.step(best_state, o.op, o.args)
        stuck.append(
            {
                "thread": o.thread,
                "call": o.label(with_result=False),
                "observed": o.result,
                "expected": expected,
            }
        )
    return LinResult(
        "violation", explored, [ops[i].id for i in best], stuck, ids=[o.id for o in ops]
    )


def check_history(
    history: Sequence[dict[str, Any]] | Sequence[Operation],
    spec: Spec,
    max_states: int = DEFAULT_MAX_STATES,
) -> LinResult:
    """Is ``history`` linearizable under ``spec``? Splits by ``spec.partition`` first."""
    ops = [
        h if isinstance(h, Operation) else Operation.from_dict(i, h) for i, h in enumerate(history)
    ]
    if spec.partition is None:
        return _check_ops(ops, spec, max_states)
    parts: dict[Any, list[Operation]] = {}
    for o in ops:
        parts.setdefault(_freeze(spec.partition(o.op, o.args)), []).append(o)
    explored = 0
    inconclusive: LinResult | None = None
    for key, part in parts.items():
        r = _check_ops(part, spec, max_states)
        explored += r.explored
        if r.status == "violation":
            r.partition, r.explored = key, explored
            return r
        if r.status == "inconclusive" and inconclusive is None:
            inconclusive = r
    if inconclusive is not None:
        inconclusive.explored = explored
        return inconclusive
    return LinResult("linearizable", explored)


class Coverage:
    """Which ordered pairs of calls were seen, in which order, across recorded histories.

    A pair ``(a, b)`` is covered when some history has a call to ``a`` that returned
    before a call to ``b`` from another thread started. Both orders of a pair of ops must
    be seen before a race between them can be ruled out by experiment. The universe is
    every ordered pair of op names in the plans (or those ``conflicts(a, b)`` accepts),
    so ``covered / total`` is a measure of how much of the order space the runs touched,
    not a proof about it: same-name pairs and argument-dependent conflicts are lumped.
    """

    def __init__(
        self, ops: Sequence[str] = (), conflicts: Callable[[str, str], bool] | None = None
    ):
        self.names: set[str] = set(ops)
        self.conflicts = conflicts
        self.seen: set[tuple[str, str]] = set()

    def note_plans(self, plans: Sequence[Sequence[Sequence[Sequence[Any]]]]) -> None:
        for plan in plans:
            for thread in plan:
                self.names.update(str(c[0]) for c in thread)

    def universe(self) -> set[tuple[str, str]]:
        ok = self.conflicts or (lambda a, b: True)
        return {(a, b) for a in self.names for b in self.names if ok(a, b)}

    def add(self, history: History) -> int:
        """Add one history. Returns how many new ordered pairs it covered."""
        done = [e for e in history if e.get("ret") is not None]
        before = len(self.seen)
        for x in done:
            for y in history:
                if x["thread"] != y["thread"] and x["ret"] < y["call"]:
                    self.seen.add((str(x["op"]), str(y["op"])))
        return len(self.seen) - before

    def uncovered(self) -> list[tuple[str, str]]:
        return sorted(self.universe() - self.seen)

    def bias(self, rng: random.Random, delay: float = 0.002) -> dict[str, float]:
        """Delays that push the next run toward an uncovered order: hold ``b`` back so
        that ``a`` can finish first. Empty when everything reachable is covered."""
        todo = [(a, b) for a, b in self.uncovered() if a != b]
        if not todo:
            return {}
        _a, b = rng.choice(todo)
        return {b: delay * (0.5 + rng.random())}

    def report(self) -> dict[str, Any]:
        uni = self.universe()
        covered = len(self.seen & uni)
        return {
            "covered": covered,
            "total": len(uni),
            "uncovered": [f"{a} before {b}" for a, b in self.uncovered()][:20],
        }


def record(
    make: Callable[[], Any],
    apply: Callable[[Any, str, Any], Any],
    plans: Sequence[Sequence[Sequence[Any]]],
    *,
    seed: int = 0,
    perturb: bool = True,
    timeout: float = 10.0,
    bias: dict[str, float] | None = None,
) -> History:
    """Run ``plans`` (one list of ``[op, args]`` per thread) on one fresh object.

    All threads start together at a barrier. With ``perturb`` the interpreter
    switches threads far more often than usual and calls are preceded by random
    yields, which makes rare interleavings common. A call still running after
    ``timeout`` is recorded as pending (``ret`` is None).
    """
    obj = make()
    rng = random.Random(seed)
    delays = [[rng.random() < 0.3 for _ in plan] for plan in plans]
    events: list[dict[str, Any] | None] = [None] * sum(len(p) for p in plans)
    offsets, total = [], 0
    for p in plans:
        offsets.append(total)
        total += len(p)
    barrier = threading.Barrier(len(plans))

    def worker(tid: int) -> None:
        try:
            barrier.wait()
        except threading.BrokenBarrierError:
            return
        for j, (op, args) in enumerate(plans[tid]):
            if perturb and delays[tid][j]:
                time.sleep(0)
            if bias and op in bias:
                time.sleep(bias[op])  # coverage guidance: let the other call go first
            idx = offsets[tid] + j
            call = time.monotonic_ns()
            events[idx] = {"thread": tid, "op": op, "args": args, "call": call, "ret": None}
            result = capture(lambda op=op, args=args: apply(obj, op, args))
            ret = time.monotonic_ns()
            events[idx].update(result=result, ret=ret)

    old = sys.getswitchinterval()
    if perturb:
        sys.setswitchinterval(1e-6)
    try:
        threads = [
            threading.Thread(target=worker, args=(t,), daemon=True) for t in range(len(plans))
        ]
        for t in threads:
            t.start()
        deadline = time.monotonic() + timeout
        for t in threads:
            t.join(max(0.0, deadline - time.monotonic()))
    finally:
        sys.setswitchinterval(old)
    return [dict(e) for e in events if e is not None]


@dataclass
class LinReport:
    """Outcome of checking many recorded histories."""

    rounds: int
    seed: int
    status: str = "linearizable"  # linearizable | violation | inconclusive | unvalidated
    checked: int = 0
    inconclusive: int = 0
    explored: int = 0
    threads: int = 0
    max_ops: int = 0
    error: str = ""
    round: int | None = None
    history: list[dict[str, Any]] = field(default_factory=list)
    result: LinResult | None = None
    original_plan: list[Any] | None = None  # the plan that first failed
    minimal_plan: list[Any] | None = None  # smallest plan found that still fails
    shrink: dict[str, Any] = field(default_factory=dict)  # candidates, attempts, status, note
    coverage: dict[str, Any] = field(default_factory=dict)  # Coverage.report()

    @property
    def bound(self) -> str:
        return (
            f"{self.checked} recorded histories, <= {self.threads} threads x "
            f"{self.max_ops} calls/thread (seed {self.seed})"
        )

    def to_dict(self) -> dict[str, Any]:
        out: dict[str, Any] = {
            "linearizability": True,
            "status": self.status,
            "rounds": self.rounds,
            "checked": self.checked,
            "inconclusive": self.inconclusive,
            "explored": self.explored,
            "seed": self.seed,
            "bound": self.bound,
            "error": self.error,
        }
        if self.coverage:
            out["coverage"] = self.coverage
        if self.status == "violation" and self.result is not None:
            out.update(_counterexample(self))
            if self.original_plan is not None:
                out["original_plan"] = self.original_plan
                out["minimal_plan"] = self.minimal_plan
                out["shrink"] = self.shrink
        return out


def _counterexample(rep: LinReport) -> dict[str, Any]:
    """The lead, in the same shape as a checker counterexample (ok/trace/bound/violated)."""
    ops = [Operation.from_dict(i, h) for i, h in enumerate(rep.history)]
    if rep.result is not None and rep.result.ids:
        keep = set(rep.result.ids)  # with a partition, only the calls on the failing key
        ops = [o for o in ops if o.id in keep]
    by_call = sorted(ops, key=lambda o: o.call)
    trace = [{"thread": o.thread, "op": o.label(), "kind": "op"} for o in by_call]
    r = rep.result
    prefix = [next(o for o in ops if o.id == i) for i in r.order] if r else []
    lines = []
    if prefix:
        lines.append(
            "longest valid order: " + " -> ".join(f"T{o.thread}:{o.label()}" for o in prefix)
        )
    for s in r.stuck if r else []:
        lines.append(
            f"T{s['thread']}:{s['call']} returned {_short(s['observed'])}, "
            f"but run sequentially it returns {_short(s['expected'])}"
        )
    if rep.original_plan is not None:
        lines.append(f"original plan: {_plan_label(rep.original_plan)}")
        lines.append(f"minimal plan:  {_plan_label(rep.minimal_plan or [])}  ({_shrink_note(rep)})")
    violated = "not linearizable: no sequential order of these calls explains their results" + (
        f" (partition {_short(r.partition)})" if r and r.partition is not None else ""
    )
    schedule = " -> ".join(f"T{t['thread']}:{t['op']}" for t in trace)
    return {
        "ok": False,
        "violated": violated,
        "explanation": lines,
        "trace": trace,
        "schedule": schedule,
        "history": rep.history,
        "round": rep.round,
    }


def _plan_label(plan: Sequence[Sequence[Any]]) -> str:
    """``2 threads x 1 call: T0[incr()] T1[incr()]``."""
    calls = [len(t) for t in plan]
    shape = f"{len(plan)} thread{'s' * (len(plan) != 1)}"
    if calls and len(set(calls)) == 1:
        shape += f" x {calls[0]} call{'s' * (calls[0] != 1)}"
    else:
        shape += f", {sum(calls)} calls"
    body = " ".join(
        f"T{i}["
        + ", ".join(
            Operation(0, i, str(c[0]), c[1] if len(c) > 1 else None, None, 0, 0).label(
                with_result=False
            )
            for c in t
        )
        + "]"
        for i, t in enumerate(plan)
    )
    return f"{shape}: {body}"


def _shrink_note(rep: LinReport) -> str:
    sh = rep.shrink
    return (
        f"{sh.get('candidates', 0)} candidates x {sh.get('attempts', 0)} recordings, "
        f"{sh.get('status', 'done')}"
    )


def _size(v: Any) -> int:
    """A rough size so each simplification step is strictly smaller (it terminates)."""
    if v is None:
        return 0
    if isinstance(v, bool):
        return 1
    if isinstance(v, int):
        return 1 + abs(v)
    if isinstance(v, float):
        return 1 + int(abs(v))
    if isinstance(v, (str, bytes)):
        return 1 + len(v)
    if isinstance(v, (list, tuple)):
        return 1 + sum(_size(x) for x in v)
    if isinstance(v, dict):
        return 1 + sum(_size(k) + _size(x) for k, x in v.items())
    return 2


def _simpler(v: Any) -> list[Any]:
    """Candidate replacements for an argument, all strictly smaller than ``v``."""
    out: list[Any] = []
    if v is None or isinstance(v, bool):
        return out
    out.append(None)
    if isinstance(v, (int, float)):
        step = 1 if v > 0 else -1
        out += [0, 1, int(v) // 2, v - step]
        if isinstance(v, float):
            out = [None, 0.0, float(int(v) // 2)]
    elif isinstance(v, str):
        out += ["", v[: len(v) // 2], v[:1]]
    elif isinstance(v, (list, tuple)):
        out.append(type(v)())
        if len(v) <= 8:
            for i in range(len(v)):
                out.append(type(v)([*v[:i], *v[i + 1 :]]))
            for i, x in enumerate(v):
                for c in _simpler(x)[:2]:
                    out.append(type(v)([*v[:i], c, *v[i + 1 :]]))
    elif isinstance(v, dict):
        out.append({})
        if len(v) <= 8:
            for k in v:
                out.append({a: b for a, b in v.items() if a != k})
    seen: list[Any] = []
    res = []
    for c in out:
        if c != v and _size(c) < _size(v) and c not in seen:
            seen.append(c)
            res.append(c)
    return res


def shrink_plan(
    plan: Sequence[Sequence[Sequence[Any]]],
    fails: Callable[[list[Any]], bool],
    *,
    max_candidates: int = SHRINK_MAX_CANDIDATES,
    max_seconds: float = SHRINK_MAX_SECONDS,
) -> tuple[list[Any], dict[str, Any]]:
    """Delta-debug ``plan`` down to a smaller plan for which ``fails(plan)`` is still true.

    Greedy passes to a fixpoint: drop a whole thread, drop one call, simplify one
    argument. ``fails`` must be true for ``plan`` itself. The budget (candidates or
    seconds) ends the search early with the best plan so far, never a worse one.
    """
    cur = [[list(c) for c in t] for t in plan]
    stats: dict[str, Any] = {"candidates": 0, "status": "minimal"}
    deadline = time.monotonic() + max_seconds

    def try_(cand: list[Any]) -> bool:
        if stats["candidates"] >= max_candidates or time.monotonic() > deadline:
            raise _Budget
        stats["candidates"] += 1
        return fails(cand)

    try:
        changed = True
        while changed:
            changed = False
            for i in range(len(cur)):  # drop threads
                if len(cur) > 1 and i < len(cur):
                    cand = cur[:i] + cur[i + 1 :]
                    if try_(cand):
                        cur, changed = cand, True
                        break
            if changed:
                continue
            for i, t in enumerate(cur):  # drop calls
                for j in range(len(t)):
                    cand = [*cur[:i], t[:j] + t[j + 1 :], *cur[i + 1 :]]
                    cand = [x for x in cand if x]
                    if cand and try_(cand):
                        cur, changed = cand, True
                        break
                if changed:
                    break
            if changed:
                continue
            for i, t in enumerate(cur):  # simplify arguments
                for j, call in enumerate(t):
                    args = call[1] if len(call) > 1 else None
                    for new in _simpler(args):
                        nc = [call[0], new]
                        cand = [*cur[:i], [*t[:j], nc, *t[j + 1 :]], *cur[i + 1 :]]
                        if try_(cand):
                            cur, changed = cand, True
                            break
                    if changed:
                        break
                if changed:
                    break
    except _Budget:
        stats["status"] = "budget reached, may not be minimal"
    return cur, stats


class _Budget(Exception):
    pass


def _shrink_report(
    rep: LinReport,
    spec: Spec,
    plan: Any,
    histories: Callable[[list[Any]], list[History]],
    max_states: int,
    attempts: int,
) -> None:
    """Replace ``rep``'s history by the one from the smallest plan that still fails."""
    best: dict[str, Any] = {}

    def fails(cand: list[Any]) -> bool:
        try:
            hs = histories([cand] * attempts)
            if len(hs) != attempts:
                return False
            for h in hs:
                r = check_history(h, spec, max_states)
                if r.status == "violation":
                    best.update(history=list(h), result=r, plan=cand)
                    return True
        except Exception:
            return False
        return False

    rep.original_plan = [[list(c) for c in t] for t in plan]
    minimal, stats = shrink_plan(plan, fails)
    stats["attempts"] = attempts
    rep.shrink = stats
    if best and best["plan"] == minimal:
        rep.history, rep.result = best["history"], best["result"]
        rep.minimal_plan = minimal
    elif minimal == rep.original_plan:
        rep.minimal_plan = minimal  # nothing smaller fails; keep the original history
    else:
        # the last failing candidate recorded is the minimal one; fall back to it
        rep.minimal_plan = best.get("plan", rep.original_plan)
        if best:
            rep.history, rep.result = best["history"], best["result"]


def hunt(
    spec: Spec,
    generate: Callable[[random.Random], Sequence[Sequence[Sequence[Any]]]],
    histories: Callable[[list[Any]], list[History]],
    *,
    rounds: int = 200,
    seed: int = 0,
    max_states: int = DEFAULT_MAX_STATES,
    shrink: bool = True,
    shrink_attempts: int = SHRINK_ATTEMPTS,
) -> LinReport:
    """Generate ``rounds`` plans, record a history for each, stop at the first violation.

    ``histories(plans)`` returns one history per plan: :func:`record` on a Python
    object, or the output of an external command for other languages. On a violation
    the plan is shrunk (``shrink``) by re-recording smaller plans through the same
    callback, so the callback must be able to run plans it has not seen before.
    """
    rng = random.Random(seed)
    plans = [generate(rng) for _ in range(rounds)]
    rep = LinReport(rounds=rounds, seed=seed)
    rep.threads = max((len(p) for p in plans), default=0)
    rep.max_ops = max((len(t) for p in plans for t in p), default=0)
    try:
        recorded = histories(plans)
    except Exception as e:
        rep.status, rep.error = "unvalidated", f"recording failed: {type(e).__name__}: {e}"
        return rep
    if len(recorded) != len(plans):
        rep.status, rep.error = "unvalidated", "expected one history per plan"
        return rep
    cov = Coverage()
    cov.note_plans(plans)
    for i, h in enumerate(recorded):
        cov.add(h)
        rep.coverage = cov.report()
        try:
            r = check_history(h, spec, max_states)
        except Exception as e:
            rep.status = "unvalidated"
            rep.error = f"round {i}: spec or history invalid: {type(e).__name__}: {e}"
            return rep
        rep.checked += 1
        rep.explored += r.explored
        if r.status == "violation":
            rep.status, rep.round, rep.history, rep.result = "violation", i, list(h), r
            if shrink:
                _shrink_report(rep, spec, plans[i], histories, max_states, shrink_attempts)
            return rep
        if r.status == "inconclusive":
            rep.inconclusive += 1
    if rep.checked == 0:
        rep.status = "unvalidated"
        rep.error = rep.error or "no histories recorded"
    elif rep.inconclusive:
        rep.status = "inconclusive"
    return rep


def record_all(
    make: Callable[[], Any],
    apply: Callable[[Any, str, Any], Any],
    seed: int = 0,
    guided: bool = True,
    **kw: Any,
) -> Callable[[list[Any]], list[History]]:
    """A ``histories`` callback for :func:`hunt` that records each plan in-process.

    With ``guided`` the first batch is recorded coverage-guided: after each history the
    :class:`Coverage` of ordered call pairs is updated and the next run is delayed toward
    an order not seen yet. Later batches (shrinking) record plainly.
    """
    state = {"first": True}
    rng = random.Random(seed ^ 0x5EED)

    def run(plans: list[Any]) -> list[History]:
        if not (guided and state["first"]):
            return [record(make, apply, p, seed=seed + i, **kw) for i, p in enumerate(plans)]
        state["first"] = False
        cov = Coverage()
        cov.note_plans(plans)
        out: list[History] = []
        for i, p in enumerate(plans):
            h = record(make, apply, p, seed=seed + i, bias=cov.bias(rng), **kw)
            cov.add(h)
            out.append(h)
        return out

    return run


def spec_from_module(mod: Any) -> Spec:
    """The spec a harness module defines: ``init``/``step``, else its own ``make``/``apply``."""
    compare = getattr(mod, "compare", None)
    partition = getattr(mod, "partition", None)
    if hasattr(mod, "init") and hasattr(mod, "step"):
        return Spec(mod.init, mod.step, compare, partition)
    if hasattr(mod, "make") and hasattr(mod, "apply"):
        return ReplaySpec(mod.make, mod.apply, compare, partition)
    raise ValueError("harness defines neither init/step (a spec) nor make/apply (the real code)")


def hunt_module(
    mod: Any,
    *,
    rounds: int = 200,
    seed: int = 0,
    recorded: list[History] | None = None,
    shrink: bool = True,
) -> LinReport:
    """Run :func:`hunt` from a harness module (see the ``run_linearizability`` tool)."""
    spec = spec_from_module(mod)
    if recorded is not None:
        histories: Callable[[list[Any]], list[History]] = lambda _plans: recorded  # noqa: E731
    elif hasattr(mod, "make") and hasattr(mod, "apply"):
        histories = record_all(mod.make, mod.apply, seed=seed)
    else:
        raise ValueError("no real code: define make/apply or pass a real command")
    # Fixed histories cannot be re-recorded for smaller plans, so they are never shrunk.
    return hunt(
        spec, mod.generate, histories, rounds=rounds, seed=seed, shrink=shrink and recorded is None
    )


def plans_from_module(mod: Any, rounds: int, seed: int) -> list[Any]:
    """The plans :func:`hunt_module` will check, for an external command to run."""
    rng = random.Random(seed)
    return [mod.generate(rng) for _ in range(rounds)]


def format_report(rep: LinReport) -> str:
    if rep.status == "violation":
        d = _counterexample(rep)
        return "\n".join(
            [
                f"NOT LINEARIZABLE (history {rep.round}, seed {rep.seed}; {rep.bound})",
                *("  " + line for line in d["explanation"]),
            ]
        )
    if rep.status == "linearizable":
        return f"LINEARIZABLE in all {rep.checked} histories ({rep.bound}). Evidence, not proof."
    if rep.status == "inconclusive":
        return (
            f"INCONCLUSIVE: {rep.inconclusive}/{rep.checked} histories exceeded the search "
            f"budget, none violated ({rep.bound})."
        )
    return f"UNVALIDATED: {rep.error}"


__all__ = [
    "LinReport",
    "LinResult",
    "Operation",
    "ReplaySpec",
    "Spec",
    "capture",
    "check_history",
    "format_report",
    "hunt",
    "hunt_module",
    "plans_from_module",
    "record",
    "record_all",
    "shrink_plan",
    "spec_from_module",
]
