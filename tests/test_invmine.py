import sys

import pytest

from invariex.checker import ConcurrencyModel
from invariex.invmine import Samples, Tracer, check_candidates, infer, mine_run, predicate


class Account:
    def __init__(self):
        self.balance = 0
        self.limit = 100
        self.ops = 0
        self.free = 100

    def deposit(self, n):
        self.balance += n
        self.free -= n
        self.ops += 1


def _drive():
    a = Account()
    for n in (5, 10, 1, 7, 3, 2, 9):
        a.deposit(n)


def test_tracer_mines_expected_candidates(tmp_path):
    t = Tracer(__file__.rsplit("/", 1)[0])
    # test files are skipped by the tracer, so feed samples by hand through the same path
    s = Samples()
    a = Account()
    for n in (5, 10, 1, 7, 3, 2, 9):
        a.deposit(n)
        s.add(
            "Account", id(a), {"balance": a.balance, "limit": a.limit, "ops": a.ops, "free": a.free}
        )
    kinds = {(c.kind, c.expr) for c in infer(s)}
    assert ("constant", "s['limit'] == 100") in kinds
    assert ("nonneg", "s['balance'] >= 0") in kinds
    assert ("conserved", "s['balance'] + s['free'] == 100") in kinds
    assert any(c.kind == "monotonic" and "balance" in c.detail for c in infer(s))
    assert t.samples.total == 0


def test_too_few_samples_propose_nothing():
    s = Samples()
    for i in range(3):
        s.add("X", 1, {"a": i})
    assert infer(s) == []


def test_check_candidates_reports_violation_and_hold():
    def dep(state, tid):
        state["balance"] += 1
        return state

    m = ConcurrencyModel("m", {"balance": 0}, [("dep", dep)], lambda s: True, threads=2)
    s = Samples()
    for i in range(1, 8):
        s.add("A", 1, {"balance": i, "cap": 3 + i})
    cands = [c for c in infer(s) if c.stateful]
    rows = check_candidates(m, cands)
    assert rows and all(r["verdict"] in ("ok", "violation") for r in rows)
    assert predicate(next(c for c in cands if c.kind == "nonneg"))({"balance": 2})


def test_mine_run_traces_a_script(tmp_path):
    (tmp_path / "acct.py").write_text(
        "class Acct:\n    def __init__(self):\n        self.bal = 0\n        self.cap = 50\n"
        "    def add(self, n):\n        self.bal += n\n"
        "a = Acct()\nfor n in (1, 2, 3, 4, 5, 6):\n    a.add(n)\n"
    )
    out = mine_run({"command": f"{sys.executable} acct.py", "root": str(tmp_path)})
    assert out["samples"] >= 6, out
    kinds = {(c["kind"], c["expr"]) for c in out["candidates"]}
    assert ("constant", "s['cap'] == 50") in kinds
    assert ("nonneg", "s['bal'] >= 0") in kinds


def test_every_generated_expr_compiles_without_eval():
    s = Samples()
    a = Account()
    for n in (5, 10, 1, 7, 3, 2, 9):
        a.deposit(n)
        snap = {"balance": a.balance, "limit": a.limit, "ops": a.ops, "free": a.free}
        s.add("Account", id(a), {**snap, "mode": "open" if n % 2 else "busy"})
    state = {"balance": 5, "limit": 100, "ops": 1, "free": 95, "mode": "open"}
    for c in infer(s):
        if c.stateful and c.expr:
            assert isinstance(predicate(c)(state), bool), c.expr


def test_non_finite_values_propose_nothing_and_do_not_crash():
    s = Samples()
    for i in range(6):
        s.add("M", 1, {"nan": float("nan"), "inf": float("inf"), "n": i})
    cands = infer(s)
    assert not any("nan" in c.expr or "inf" in c.expr for c in cands)
    for c in cands:
        if c.stateful and c.expr:
            predicate(c)({"n": 1})


@pytest.mark.parametrize(
    "expr",
    [
        "__import__('os').system('true')",
        "s['a'].__class__ == 1",
        "().__class__.__bases__[0] == 1",
        "s['a'] == 1 and s['b'] == 2",
        "len(s) == 0",
        "s[0] == 1",
        "s['a'] == x",
    ],
)
def test_untrusted_expr_is_rejected_not_executed(expr):
    from invariex.invmine import Candidate

    with pytest.raises(ValueError):
        predicate(Candidate("x", "constant", "X", expr, 5))


def test_compile_expr_shapes():
    from invariex.invmine import compile_expr

    st = {"a": 2, "b": 3}
    assert compile_expr("s['a'] + s['b'] == 5")(st)
    assert compile_expr("s['a'] in [1, 2]")(st)
    assert compile_expr("s['a'] <= s['b']")(st)
    assert not compile_expr("s['a'] >= s['b']")(st)
    assert compile_expr("s['a'] == -2")({"a": -2})
