import json
import sys
import threading
import time

from invariex.agent import Collector
from invariex.linearizability import (
    Operation,
    ReplaySpec,
    Spec,
    check_history,
    format_report,
    hunt,
    record,
    record_all,
    shrink_plan,
)
from invariex.tools import registry

# A single register: write(v) -> None, read() -> v.


def _reg_step(state, op, args):
    if op == "write":
        return args, None
    return state, state


REGISTER = Spec(init=lambda: 0, step=_reg_step)


def _ev(thread, op, args, result, call, ret):
    return {"thread": thread, "op": op, "args": args, "result": result, "call": call, "ret": ret}


def test_sequential_history_is_linearizable():
    h = [_ev(0, "write", 1, None, 0, 1), _ev(1, "read", None, 1, 2, 3)]
    r = check_history(h, REGISTER)
    assert r.ok and r.order == [0, 1]


def test_stale_read_after_write_returned_is_a_violation():
    # write(1) finished before read() began, yet read() saw the old value.
    h = [_ev(0, "write", 1, None, 0, 1), _ev(1, "read", None, 0, 2, 3)]
    r = check_history(h, REGISTER)
    assert r.status == "violation"
    assert r.order == [0]  # the longest valid prefix
    assert r.stuck == [{"thread": 1, "call": "read()", "observed": 0, "expected": 1}]


def test_overlapping_calls_may_go_either_way():
    for seen in (0, 1):
        h = [_ev(0, "write", 1, None, 0, 10), _ev(1, "read", None, seen, 2, 3)]
        assert check_history(h, REGISTER).ok, seen


def test_value_never_written_is_a_violation_even_when_overlapping():
    h = [_ev(0, "write", 1, None, 0, 10), _ev(1, "read", None, 7, 2, 3)]
    assert check_history(h, REGISTER).status == "violation"


def test_equal_timestamps_count_as_overlap():
    # read starts at the instant write returns: not a strict happens-before.
    h = [_ev(0, "write", 1, None, 0, 5), _ev(1, "read", None, 0, 5, 6)]
    assert check_history(h, REGISTER).ok


def test_pending_call_may_or_may_not_have_happened():
    took_effect = [_ev(0, "write", 1, None, 0, None), _ev(1, "read", None, 1, 2, 3)]
    no_effect = [_ev(0, "write", 1, None, 0, None), _ev(1, "read", None, 0, 2, 3)]
    impossible = [_ev(0, "write", 1, None, 0, None), _ev(1, "read", None, 9, 2, 3)]
    assert check_history(took_effect, REGISTER).ok
    assert check_history(no_effect, REGISTER).ok
    assert check_history(impossible, REGISTER).status == "violation"


def test_custom_compare():
    spec = Spec(init=lambda: 0, step=_reg_step, compare=lambda e, o: o in (e, "any"))
    h = [_ev(0, "write", 1, None, 0, 1), _ev(1, "read", None, "any", 2, 3)]
    assert check_history(h, spec).ok


def _kv_step(state, op, args):
    key, *val = args
    if op == "put":
        return {**state, key: val[0]}, None
    return state, state.get(key)


def test_partition_checks_keys_separately_and_reports_the_failing_key():
    spec = Spec(init=dict, step=_kv_step, partition=lambda op, args: args[0])
    h = [
        _ev(0, "put", ["a", 1], None, 0, 1),
        _ev(1, "get", ["a"], 1, 2, 3),
        _ev(0, "put", ["b", 2], None, 4, 5),
        _ev(1, "get", ["b"], None, 6, 7),  # lost: b was written and returned before
    ]
    r = check_history(h, spec)
    assert r.status == "violation" and r.partition == ("v", "b")
    assert sorted(r.ids) == [2, 3]


def test_search_budget_gives_inconclusive_not_ok():
    # Many fully overlapping writes and a read of a value never written: no order
    # exists, but proving that needs more than a handful of states.
    h = [_ev(t, "write", t, None, 0, 100) for t in range(8)]
    h.append(_ev(9, "read", None, 99, 0, 100))
    r = check_history(h, REGISTER, max_states=5)
    assert r.status == "inconclusive"
    assert check_history(h, REGISTER).status == "violation"


def test_operation_label():
    o = Operation(0, 1, "put", ["k", 2], None, 0, 1)
    assert o.label() == "put('k', 2) = None"
    assert Operation(0, 1, "get", None, None, 0, None).label() == "get() = <pending>"


# Recording real code.


class RacyCounter:
    def __init__(self):
        self.v = 0

    def incr(self):
        x = self.v
        time.sleep(0.0005)  # widen the read-modify-write window
        self.v = x + 1
        return self.v


class LockedCounter(RacyCounter):
    def __init__(self):
        super().__init__()
        self.lock = threading.Lock()

    def incr(self):
        with self.lock:
            return super().incr()


def _apply(obj, op, args):
    return getattr(obj, op)(*(args or []))


def _plans(rng):
    return [[["incr", []] for _ in range(2)] for _ in range(3)]


def test_record_produces_timed_events_for_every_call():
    h = record(LockedCounter, _apply, _plans(None), seed=0)
    assert len(h) == 6
    assert all(e["ret"] >= e["call"] for e in h)
    assert sorted(e["result"] for e in h) == [1, 2, 3, 4, 5, 6]


def test_record_captures_exceptions_as_results():
    class Boom:
        def go(self):
            raise KeyError("x")

    h = record(Boom, _apply, [[["go", []]]], seed=0)
    assert h[0]["result"] == {"raised": "KeyError"}


def test_hunt_finds_lost_update_with_the_code_as_its_own_spec():
    rep = hunt(
        ReplaySpec(RacyCounter, _apply),
        _plans,
        record_all(RacyCounter, _apply),
        rounds=50,
        seed=1,
    )
    assert rep.status == "violation", format_report(rep)
    d = rep.to_dict()
    assert d["ok"] is False and d["trace"] and "not linearizable" in d["violated"]
    assert any("run sequentially it returns" in line for line in d["explanation"])
    json.dumps(d, default=repr)


def test_hunt_passes_a_locked_counter():
    rep = hunt(
        ReplaySpec(LockedCounter, _apply),
        _plans,
        record_all(LockedCounter, _apply),
        rounds=30,
        seed=1,
    )
    assert rep.status == "linearizable", format_report(rep)
    assert rep.checked == 30 and "30 recorded histories" in rep.bound


def test_hunt_recording_failure_is_unvalidated():
    def broken(_plans):
        raise OSError("no")

    rep = hunt(REGISTER, lambda rng: [[["read", None]]], broken, rounds=3)
    assert rep.status == "unvalidated" and "OSError" in rep.error


# The agent tool.

_HARNESS = """
import time, threading

class Counter:
    def __init__(self):
        self.v = 0
    def incr(self):
        x = self.v
        time.sleep(0.0005)
        self.v = x + 1
        return self.v

def make():
    return Counter()

def apply(obj, op, args):
    return getattr(obj, op)()

def generate(rng):
    return [[["incr", None]] * 2 for _ in range(3)]
"""


def test_tool_reports_violation_as_a_lead(tmp_path):
    (tmp_path / "lin_counter.py").write_text(_HARNESS)
    res = registry["run_linearizability"](str(tmp_path)).run(module="lin_counter", rounds=50)
    assert res.ok and res.data["status"] == "violation", res.content
    assert "NOT LINEARIZABLE" in res.content
    json.dumps(res.data)
    col = Collector()
    col.observe("run_linearizability", {}, True, res.data)
    assert len(col.leads) == 1 and col.leads[0].counterexample["bound"]


_STALE_REAL = r"""
import json, sys
plans = json.load(sys.stdin)
out = []
for plan in plans:
    # Thread 0 writes 1 and returns; thread 1 then reads the stale 0.
    out.append([
        {"thread": 0, "op": "write", "args": 1, "result": None, "call": 0, "ret": 1},
        {"thread": 1, "op": "read", "args": None, "result": 0, "call": 2, "ret": 3},
    ])
print(json.dumps(out))
"""

_SPEC_ONLY = """
def init():
    return 0

def step(state, op, args):
    if op == "write":
        return args, None
    return state, state

def generate(rng):
    return [[["write", 1]], [["read", None]]]
"""


def test_tool_with_external_command(tmp_path):
    (tmp_path / "real.py").write_text(_STALE_REAL)
    (tmp_path / "lin_reg.py").write_text(_SPEC_ONLY)
    res = registry["run_linearizability"](str(tmp_path)).run(
        module="lin_reg", real_command=f"{sys.executable} real.py", rounds=3
    )
    assert res.data["status"] == "violation", res.content
    assert "T1:read() returned 0, but run sequentially it returns 1" in res.content


def test_tool_spec_only_harness_needs_real_code(tmp_path):
    (tmp_path / "lin_reg.py").write_text(_SPEC_ONLY)
    res = registry["run_linearizability"](str(tmp_path)).run(module="lin_reg", rounds=2)
    assert not res.ok and "no real code" in res.content


def test_tool_missing_harness(tmp_path):
    res = registry["run_linearizability"](str(tmp_path)).run(module="nope_not_here")
    assert not res.ok


# Shrinking a failing plan.


def test_shrink_plan_drops_threads_calls_and_simplifies_args():
    # Fails whenever some thread calls "bad" with an arg above 3.
    def fails(plan):
        return any(op == "bad" and a is not None and a > 3 for t in plan for op, a in t)

    plan = [[["ok", 1], ["bad", 90], ["ok", 2]], [["ok", 5]], [["bad", 7], ["ok", 0]]]
    minimal, stats = shrink_plan(plan, fails)
    assert minimal == [[["bad", 4]]]
    assert stats["status"] == "minimal" and stats["candidates"] > 0


def test_shrink_plan_keeps_what_the_failure_needs():
    # Needs two threads: shrinking must not collapse to one.
    def fails(plan):
        return len(plan) >= 2 and all(t for t in plan)

    minimal, _ = shrink_plan([[["a", None]] * 3] * 4, fails)
    assert [len(t) for t in minimal] == [1, 1]


def test_shrink_plan_budget_returns_best_so_far():
    minimal, stats = shrink_plan([[["a", None]] * 10] * 5, lambda p: True, max_candidates=3)
    assert "budget" in stats["status"] and stats["candidates"] == 3
    assert len(minimal) < 5 or any(len(t) < 10 for t in minimal)


def test_hunt_reports_original_and_minimal_plan_for_racy_counter():
    rep = hunt(
        ReplaySpec(RacyCounter, _apply),
        _plans,
        record_all(RacyCounter, _apply),
        rounds=50,
        seed=1,
    )
    assert rep.status == "violation", format_report(rep)
    assert [len(t) for t in rep.original_plan] == [2, 2, 2]
    assert [len(t) for t in rep.minimal_plan] == [1, 1]  # 2 threads x 1 call
    d = rep.to_dict()
    assert d["minimal_plan"] == rep.minimal_plan and d["original_plan"] == rep.original_plan
    assert len(d["history"]) == 2 and len(d["trace"]) == 2  # the minimal history
    assert any(line.startswith("minimal plan:  2 threads x 1 call") for line in d["explanation"])
    assert any(line.startswith("original plan: 3 threads x 2 calls") for line in d["explanation"])
    json.dumps(d, default=repr)


def test_hunt_shrink_can_be_turned_off():
    rep = hunt(
        ReplaySpec(RacyCounter, _apply),
        _plans,
        record_all(RacyCounter, _apply),
        rounds=50,
        seed=1,
        shrink=False,
    )
    assert rep.status == "violation" and rep.original_plan is None
    assert "minimal_plan" not in rep.to_dict()


def test_tool_reports_minimal_plan(tmp_path):
    (tmp_path / "lin_counter.py").write_text(_HARNESS)
    res = registry["run_linearizability"](str(tmp_path)).run(module="lin_counter", rounds=50)
    assert res.data["status"] == "violation", res.content
    assert res.data["minimal_plan"] == [[["incr", None]], [["incr", None]]]
    assert "minimal plan:  2 threads x 1 call" in res.content


def test_external_histories_are_not_shrunk(tmp_path):
    (tmp_path / "real.py").write_text(_STALE_REAL)
    (tmp_path / "lin_reg.py").write_text(_SPEC_ONLY)
    res = registry["run_linearizability"](str(tmp_path)).run(
        module="lin_reg", real_command=f"{sys.executable} real.py", rounds=3
    )
    assert res.data["status"] == "violation" and "minimal_plan" not in res.data


class _Reg:
    def __init__(self):
        self.v = 0
        self._lock = threading.Lock()

    def write(self, x):
        with self._lock:
            self.v = x

    def read(self):
        with self._lock:
            return self.v


def test_coverage_tracks_ordered_pairs_and_reports_gaps():
    from invariex.linearizability import Coverage

    cov = Coverage(["write", "read"])
    h = [
        {"thread": 0, "op": "write", "call": 1, "ret": 2},
        {"thread": 1, "op": "read", "call": 3, "ret": 4},
    ]
    assert cov.add(h) == 1 and ("write", "read") in cov.seen
    assert cov.add(h) == 0  # nothing new the second time
    rep = cov.report()
    assert rep["covered"] == 1 and rep["total"] == 4
    assert "read before write" in rep["uncovered"]
    # Overlapping calls cover nothing: neither order was observed.
    over = [
        {"thread": 0, "op": "write", "call": 1, "ret": 5},
        {"thread": 1, "op": "read", "call": 2, "ret": 6},
    ]
    assert Coverage(["write", "read"]).add(over) == 0


def test_bias_holds_back_the_second_call_of_an_uncovered_pair():
    import random

    from invariex.linearizability import Coverage

    cov = Coverage(["write", "read"])
    cov.seen = {("write", "write"), ("read", "read"), ("write", "read")}
    for seed in range(5):
        assert set(cov.bias(random.Random(seed))) == {"write"}  # (read, write) is missing
    cov.seen = cov.universe()
    assert cov.bias(random.Random(0)) == {}


def test_guided_recording_covers_both_orders_and_the_report_says_so():
    def plans(rng):
        return [[["write", [1]], ["read", []]], [["write", [2]], ["read", []]]]

    def apply(obj, op, args):
        return getattr(obj, op)(*args)

    rep = hunt(ReplaySpec(_Reg, apply), plans, record_all(_Reg, apply, seed=3), rounds=60, seed=3)
    assert rep.status == "linearizable"
    assert rep.coverage["total"] == 4
    missing = rep.coverage["uncovered"]
    assert "write before read" not in missing and "read before write" not in missing
    assert rep.to_dict()["coverage"] == rep.coverage
