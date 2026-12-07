"""Daikon-style invariant mining: trace real runs, propose likely invariants.

Run the repo's own tests (or a script) with a profiler attached. On every return from a
method of a class defined under the repo root, snapshot the object's scalar fields. From
those snapshots, propose candidate invariants:

    nonneg     field >= 0
    constant   field never changes
    oneof      field takes at most 4 distinct values
    order      a <= b, a < b, a == b between two numeric fields
    conserved  a + b is the same in every snapshot
    monotonic  per object, a field never decreases (or never increases) across calls

These are CANDIDATES. They hold in the runs that were traced and nothing more: the tests
may never have driven the object into a bad state, which is exactly the state a bug lives
in. Each candidate carries its support count. The useful step is the next one:
:func:`check_candidates` feeds the state-only candidates to the bounded checker against a
model, and a candidate the model violates is either a wrong guess or a bug, to be decided
by a reproduction test. Nothing here is a finding.
"""

from __future__ import annotations

import ast
import itertools
import json
import math
import operator
import os
import sys
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any

MAX_SAMPLES = 20000
MIN_SUPPORT = 5
_SCALARS = (int, float, str, bool)


@dataclass
class Candidate:
    id: str
    kind: str
    owner: str  # class qualname
    expr: str  # Python predicate over a state dict `s`; empty for history candidates
    support: int
    stateful: bool = True  # False: needs more than one state (monotonic)
    detail: str = ""

    def to_dict(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "kind": self.kind,
            "owner": self.owner,
            "expr": self.expr,
            "support": self.support,
            "state_only": self.stateful,
            "detail": self.detail,
        }


@dataclass
class Samples:
    # class -> list of (object id, snapshot dict)
    by_class: dict[str, list[tuple[int, dict[str, Any]]]] = field(default_factory=dict)
    dropped: int = 0
    total: int = 0

    def add(self, owner: str, oid: int, snap: dict[str, Any]) -> None:
        if self.total >= MAX_SAMPLES:
            self.dropped += 1
            return
        self.total += 1
        self.by_class.setdefault(owner, []).append((oid, snap))


def _snapshot(obj: Any) -> dict[str, Any]:
    try:
        attrs = vars(obj)
    except TypeError:
        return {}
    return {
        k: v
        for k, v in attrs.items()
        if (not k.startswith("__") and isinstance(v, _SCALARS) and not isinstance(v, str))
        or (isinstance(v, str) and len(v) <= 24 and not k.startswith("__"))
    }


class Tracer:
    """Profile hook recording post-call snapshots of ``self`` for code under ``root``."""

    def __init__(self, root: str):
        self.root = os.path.realpath(root)
        self.samples = Samples()
        self._ok: dict[str, bool] = {}

    def _traced(self, filename: str) -> bool:
        hit = self._ok.get(filename)
        if hit is None:
            real = os.path.realpath(filename)
            base = os.path.basename(real)
            hit = (
                real.startswith(self.root + os.sep)
                and not base.startswith(("test_", "conftest"))
                and base != "__main__.py"
                and "site-packages" not in real
                and "/tests/" not in real
            )
            self._ok[filename] = hit
        return hit

    def __call__(self, frame, event, arg):
        if event != "return":
            return
        code = frame.f_code
        name = code.co_name
        if name.startswith("_") and name != "__init__":
            return
        slf = frame.f_locals.get("self")
        if slf is None or not self._traced(code.co_filename):
            return
        snap = _snapshot(slf)
        if snap:
            self.samples.add(type(slf).__qualname__, id(slf), snap)

    def start(self) -> None:
        sys.setprofile(self)

    def stop(self) -> None:
        sys.setprofile(None)


def _num(v: Any) -> bool:
    return isinstance(v, (int, float)) and not isinstance(v, bool)


def _finite(v: Any) -> bool:
    """False for NaN and +-inf: they have no Python literal and NaN equals nothing."""
    return not isinstance(v, float) or math.isfinite(v)


def infer(samples: Samples, min_support: int = MIN_SUPPORT) -> list[Candidate]:
    """Propose candidates from snapshots. Needs ``min_support`` snapshots per class."""
    out: list[Candidate] = []
    for owner, rows in sorted(samples.by_class.items()):
        snaps = [s for _, s in rows]
        n = len(snaps)
        if n < min_support:
            continue
        # A field that ever held NaN or inf gets no candidate: no literal can state it and
        # NaN compares unequal to itself, so any guess about it would be noise.
        fields = sorted(
            f
            for f in set.intersection(*(set(s) for s in snaps))
            if all(_finite(s[f]) for s in snaps)
        )
        nums = [f for f in fields if all(_num(s[f]) for s in snaps)]

        def add(
            kind: str,
            expr: str,
            detail: str = "",
            stateful: bool = True,
            sup: int = n,
            owner: str = owner,
        ):
            out.append(
                Candidate(f"{owner}.{kind}#{len(out)}", kind, owner, expr, sup, stateful, detail)
            )

        for f in fields:
            vals = [s[f] for s in snaps]
            distinct = {repr(v) for v in vals}
            if len(distinct) == 1:
                add("constant", f"s[{f!r}] == {vals[0]!r}", f"{f} was always {vals[0]!r}")
                continue
            if len(distinct) <= 4:
                add(
                    "oneof",
                    f"s[{f!r}] in {sorted(set(vals), key=repr)!r}",
                    f"{f} took {len(distinct)} values",
                )
            if f in nums and min(vals) >= 0:
                add("nonneg", f"s[{f!r}] >= 0", f"{f} ranged {min(vals)}..{max(vals)}")
        for i, a in enumerate(nums):
            for b in nums[i + 1 :]:
                av = [s[a] for s in snaps]
                bv = [s[b] for s in snaps]
                if len({repr(x) for x in av}) == 1 or len({repr(x) for x in bv}) == 1:
                    continue
                if all(x == y for x, y in zip(av, bv, strict=True)):
                    add("order", f"s[{a!r}] == s[{b!r}]", f"{a} == {b} in every snapshot")
                elif all(x <= y for x, y in zip(av, bv, strict=True)):
                    add("order", f"s[{a!r}] <= s[{b!r}]", f"{a} <= {b} in every snapshot")
                elif all(x >= y for x, y in zip(av, bv, strict=True)):
                    add("order", f"s[{a!r}] >= s[{b!r}]", f"{a} >= {b} in every snapshot")
                sums = {x + y for x, y in zip(av, bv, strict=True)}
                if len(sums) == 1 and all(isinstance(x, int) for x in av + bv):
                    total = next(iter(sums))
                    add("conserved", f"s[{a!r}] + s[{b!r}] == {total!r}", f"{a}+{b} stayed {total}")
        # Monotonic: per object, consecutive snapshots in call order.
        series: dict[int, list[dict[str, Any]]] = {}
        for oid, s in rows:
            series.setdefault(oid, []).append(s)
        for f in nums:
            pairs = [(x[f], y[f]) for ss in series.values() for x, y in itertools.pairwise(ss)]
            if len(pairs) < min_support:
                continue
            if all(y >= x for x, y in pairs) and any(y > x for x, y in pairs):
                add(
                    "monotonic",
                    "",
                    f"{f} never decreased across {len(pairs)} steps",
                    False,
                    len(pairs),
                )
            elif all(y <= x for x, y in pairs) and any(y < x for x, y in pairs):
                add(
                    "monotonic",
                    "",
                    f"{f} never increased across {len(pairs)} steps",
                    False,
                    len(pairs),
                )
    return out


_CMP: dict[type, Callable[[Any, Any], bool]] = {
    ast.Eq: operator.eq,
    ast.NotEq: operator.ne,
    ast.Lt: operator.lt,
    ast.LtE: operator.le,
    ast.Gt: operator.gt,
    ast.GtE: operator.ge,
    ast.In: lambda a, b: a in b,
}


def _term(node: ast.AST) -> Callable[[dict], Any]:
    """One side of a candidate: ``s['f']``, ``s['a'] + s['b']`` or a literal."""
    if (
        isinstance(node, ast.Subscript)
        and isinstance(node.value, ast.Name)
        and node.value.id == "s"
        and isinstance(node.slice, ast.Constant)
        and isinstance(node.slice.value, str)
    ):
        key = node.slice.value
        return lambda st: st[key]
    if isinstance(node, ast.BinOp) and isinstance(node.op, ast.Add):
        left, right = _term(node.left), _term(node.right)
        return lambda st: left(st) + right(st)
    try:
        value = ast.literal_eval(node)
    except (ValueError, TypeError, SyntaxError) as e:
        raise ValueError(f"unsupported term in candidate: {ast.dump(node)[:80]}") from e
    return lambda st: value


def compile_expr(expr: str) -> Callable[[dict], bool]:
    """Compile a candidate ``expr`` without ``eval``.

    Only the shapes :func:`infer` emits are accepted: one comparison whose sides are a
    state field ``s['f']``, a sum of fields, or a Python literal. Anything else raises
    ValueError, so an ``expr`` that came back from a sandboxed run (untrusted text) can
    never execute code in this process.
    """
    try:
        tree = ast.parse(expr, mode="eval").body
    except SyntaxError as e:
        raise ValueError(f"candidate expr does not parse: {expr!r}") from e
    if not (isinstance(tree, ast.Compare) and len(tree.ops) == 1):
        raise ValueError(f"candidate expr must be one comparison: {expr!r}")
    op = _CMP.get(type(tree.ops[0]))
    if op is None:
        raise ValueError(f"unsupported comparison in candidate: {expr!r}")
    left, right = _term(tree.left), _term(tree.comparators[0])
    return lambda st: op(left(st), right(st))


def predicate(cand: Candidate):
    """A state -> bool function for a state-only candidate (no ``eval``: see compile_expr)."""
    if not cand.stateful or not cand.expr:
        raise ValueError("candidate needs history, not a single state")
    test = compile_expr(cand.expr)

    def pred(state: dict) -> bool:
        try:
            return bool(test(state))
        except (KeyError, TypeError):
            return True  # a field this model does not have says nothing

    return pred


def check_candidates(model: Any, cands: list[Candidate], max_states: int = 200_000) -> list[dict]:
    """Run each state-only candidate as the invariant of ``model`` in the bounded checker.

    holds: no violating schedule within the stated bound (not a proof). violated: a
    schedule breaks it, shown as a trace; that is a wrong guess or a bug, not yet a finding.
    """
    import copy
    from dataclasses import replace

    from .checker import check, format_schedule

    rows = []
    for c in cands:
        if not c.stateful or not c.expr:
            continue
        m = replace(copy.copy(model), invariant=predicate(c), invariant_desc=c.detail or c.expr)
        res = check(m, max_states=max_states)
        row = {"candidate": c.id, "expr": c.expr, "verdict": res.verdict, "bound": res.bound}
        if res.verdict in ("violation", "deadlock", "livelock"):
            row["schedule"] = format_schedule(res.trace)
            row["trace"] = res.trace
        rows.append(row)
    return rows


def mine_run(cfg: dict[str, Any]) -> dict[str, Any]:
    """Run ``cfg['command']`` under the tracer in this process and report candidates.

    Meant for the sandbox child. ``command`` is ``pytest [args]`` or ``script.py [args]``.
    """
    import runpy
    import shlex

    root = os.path.realpath(cfg.get("root") or os.getcwd())
    argv = [w.strip("\"'") for w in shlex.split(cfg["command"], posix=os.name != "nt")]
    if not argv:
        return {"error": "empty command"}
    sys.path.insert(0, root)
    tracer = Tracer(root)
    status = 0
    note = ""
    tracer.start()
    real_out = sys.stdout
    sys.stdout = sys.stderr  # the child's last stdout line must be the JSON report
    try:
        if argv[0] in ("pytest", "py.test") or (argv[1:3] == ["-m", "pytest"]):
            try:
                import pytest
            except ImportError:
                return {"error": "pytest is not installed in the sandbox python"}
            args = argv[1:] if argv[0] in ("pytest", "py.test") else argv[3:]
            os.chdir(root)
            status = int(pytest.main(["-p", "no:cacheprovider", *args]))
        else:
            py = os.path.basename(argv[0]).startswith("python") and len(argv) > 1
            script = os.path.join(root, argv[1] if py else argv[0])
            sys.argv = [script, *argv[2:]]
            runpy.run_path(script, run_name="__main__")
    except SystemExit as e:
        status = e.code if isinstance(e.code, int) else 1
    except Exception as e:  # the traced code failed; samples so far still count
        status = 1
        note = f"{type(e).__name__}: {e}"
    finally:
        tracer.stop()
        sys.stdout = real_out
    cands = infer(tracer.samples, int(cfg.get("min_support") or MIN_SUPPORT))
    return {
        "candidates": [c.to_dict() for c in cands],
        "samples": tracer.samples.total,
        "dropped": tracer.samples.dropped,
        "classes": {k: len(v) for k, v in tracer.samples.by_class.items()},
        "exit": status,
        "note": note,
    }


if __name__ == "__main__":  # pragma: no cover
    print(json.dumps(mine_run(json.load(sys.stdin))))
