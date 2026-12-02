import json

from invariex.checker import ConcurrencyModel, Fault, check, format_schedule
from invariex.models import ImpactClass
from invariex.sanity import sanity_check
from invariex.specs import list_specs, load_model
from invariex.tools import registry


def _lock(name, order):
    def free(state, tid):
        return state[name] is None

    def take(state, tid):
        state[name] = tid
        return state

    return (f"lock_{name}", take, free)


def _unlock(name):
    def rel(state, tid):
        if state[name] == tid:
            state[name] = None
        return state

    return (f"unlock_{name}", rel)


def _two_lock_model(second_order):
    return ConcurrencyModel(
        "locks",
        {"A": None, "B": None},
        [],
        programs=[
            [_lock("A", 0), _lock("B", 0), _unlock("B"), _unlock("A")],
            [*second_order],
        ],
        invariant=lambda s: True,
        threads=2,
    )


def test_ab_ba_lock_order_reports_deadlock_with_schedule():
    res = check(load_model("lock_order_deadlock"))
    assert res.ok is False and res.verdict == "deadlock"
    assert res.violated.startswith("deadlock:")
    last = res.trace[-1]
    assert last["kind"] == "deadlock"
    assert sorted(b["thread"] for b in last["blocked"]) == [0, 1]
    ops = [(s["thread"], s["op"]) for s in res.trace[:-1]]
    assert ops == [(0, "lock_A"), (1, "lock_B")] or ops == [(1, "lock_B"), (0, "lock_A")]
    sched = format_schedule(res.trace)
    assert "!DEADLOCK(" in sched and "waits at" in sched
    json.dumps(res.trace, default=list)


def test_consistent_lock_order_has_no_deadlock():
    model = _two_lock_model([_lock("A", 1), _lock("B", 1), _unlock("B"), _unlock("A")])
    res = check(model)
    assert res.ok is True and res.verdict == "ok" and res.exhausted


def test_guard_blocks_until_true_and_finishes():
    # T1 waits for T0's flag; it must not be reported as stuck.
    def setflag(state, tid):
        state["flag"] = True
        return state

    def done(state, tid):
        state["done"] = True
        return state

    model = ConcurrencyModel(
        "wait",
        {"flag": False, "done": False},
        [],
        programs=[[("set", setflag)], [("wait_done", done, lambda s, t: s["flag"])]],
        invariant=lambda s: True,
        threads=2,
    )
    assert check(model).ok is True


def test_wait_that_can_never_be_satisfied_is_a_deadlock():
    model = ConcurrencyModel(
        "never",
        {"flag": False},
        [("noop", lambda s, t: s)],
        programs=[[("wait", lambda s, t: s, lambda s, t: s["flag"])]],
        invariant=lambda s: True,
        threads=1,
    )
    res = check(model)
    assert res.verdict == "deadlock" and res.trace[-1]["blocked"] == [{"thread": 0, "op": "wait"}]


def test_a_fault_that_can_still_fire_means_not_deadlocked_yet():
    def flip(state):
        state["flag"] = True
        return state

    model = ConcurrencyModel(
        "faultfree",
        {"flag": False},
        [],
        programs=[[("wait", lambda s, t: s, lambda s, t: s["flag"])]],
        faults=[Fault("wake", flip)],
        invariant=lambda s: True,
        threads=1,
    )
    assert check(model).ok is True


def test_invariant_violation_still_reported_as_violation():
    model = ConcurrencyModel(
        "inv", {"x": 0}, [("inc", lambda s, t: {**s, "x": s["x"] + 1})], lambda s: s["x"] < 1
    )
    res = check(model)
    assert res.ok is False and res.verdict == "violation"


def test_existing_specs_are_unchanged():
    expected = {
        "lost_update",
        "lease_double_charge",
        "toctou",
        "bank_overdraft",
        "fsync_retry",
        "stale_leader_revoke",
        "crash_recovery_lock",
    }
    for name in expected:
        res = check(load_model(name))
        assert res.ok is False and res.verdict == "violation", name
        assert all(s["kind"] != "deadlock" for s in res.trace), name
    assert "invariex.specs.lock_order_deadlock" in list_specs()


def test_sanity_handles_guards():
    rep = sanity_check(load_model("lock_order_deadlock"))
    assert rep.baseline == "counterexample"
    model = _two_lock_model([_lock("A", 1), _lock("B", 1), _unlock("B"), _unlock("A")])
    rep2 = sanity_check(model)
    assert rep2.baseline == "ok" and rep2.mutants_total > 0


def test_tool_reports_deadlock_as_a_lead():
    from invariex.agent import Collector

    res = registry["run_check"]("/tmp").run(spec_module="invariex.specs.lock_order_deadlock")
    assert res.ok and res.content.startswith("DEADLOCK"), res.content
    assert res.data["verdict"] == "deadlock" and res.data["ok"] is False
    col = Collector()
    col.observe("run_check", {}, True, res.data)
    assert len(col.leads) == 1


def test_orchestrator_maps_deadlock_to_impact():
    from invariex.orchestrator import classify_impact

    # the text rule alone would also work, but the checker verdict is used when present
    assert classify_impact("deadlock: no thread can move", "") == ImpactClass.DEADLOCK
