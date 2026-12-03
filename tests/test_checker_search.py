"""Minimal traces, preemption bounding, livelock detection and `reachable` properties."""

from invariex.checker import (
    ConcurrencyModel,
    check,
    format_schedule,
    format_trace,
    verdict_label,
)
from invariex.specs import load_model


def _lost_update(threads: int = 2) -> ConcurrencyModel:
    def read(s, tid):
        s["tmp"][tid] = s["x"]
        return s

    def write(s, tid):
        s["x"] = s["tmp"][tid] + 1
        s["done"] += 1
        return s

    return ConcurrencyModel(
        "lost update",
        {"x": 0, "done": 0, "tmp": [0] * threads},
        [("read", read), ("write", write)],
        lambda s: s["x"] == s["done"],
        threads=threads,
        invariant_desc="no lost update",
    )


# --- minimal counterexamples -------------------------------------------------------------


def test_crash_trace_is_minimized_to_fewest_steps():
    res = check(load_model("crash_recovery_lock"))
    assert res.verdict == "violation"
    assert res.minimized is True
    assert format_schedule(res.trace) == "T0:acquire -> !crash(T0) -> T0:recover"
    assert res.preemptions == 0


def test_minimized_trace_has_fewest_preemptions():
    res = check(_lost_update())
    assert res.verdict == "violation"
    assert res.minimized and res.preemptions == 1
    assert len(res.trace) == 4  # read, read, write, write: nothing shorter loses an update


def test_minimize_off_keeps_the_dfs_trace_and_still_counts_preemptions():
    res = check(load_model("crash_recovery_lock"), minimize=False)
    assert res.minimized is False
    assert len(res.trace) == 7
    assert res.preemptions is not None


def test_minimized_deadlock_keeps_its_deadlock_step():
    res = check(load_model("lock_order_deadlock"))
    assert res.verdict == "deadlock"
    assert res.trace[-1]["kind"] == "deadlock"
    assert res.minimized and res.preemptions == 1


# --- preemption bounding when the budget runs out ----------------------------------------


def test_budget_fallback_finds_bug_with_preemption_bounding():
    res = check(
        _lost_update(threads=4),
        max_states=6,
        pct_samples=0,
        preemption_bound=1,
        preemption_max_states=100_000,
    )
    assert res.ok is False and res.exhausted is False
    assert res.preemption_bound == 1
    assert "preemption-bounded" in res.bound
    assert res.preemptions is not None and res.preemptions <= 1


def test_budget_fallback_states_a_clean_preemption_bound():
    def inc(s, tid):
        s["x"] += 1
        return s

    model = ConcurrencyModel(
        "atomic", {"x": 0}, [("inc", inc), ("inc2", inc)], lambda s: s["x"] >= 0, threads=4
    )
    res = check(
        model,
        max_states=5,
        pct_samples=0,
        preemption_bound=0,
        preemption_max_states=100_000,
    )
    assert res.ok is True and res.verdict == "inconclusive"
    assert res.preemption_bound == 0
    assert "every schedule with <= 0 preemptions checked" in res.bound


# --- livelock under weak fairness --------------------------------------------------------


def _polite_threads() -> ConcurrencyModel:
    """Each thread raises its flag, backs off if the other's flag is up, and retries."""

    def raise_flag(s, tid):
        s["want"][tid] = True
        return s

    def check_other(s, tid):
        if s["want"][1 - tid]:
            s["want"][tid] = False
            return s, 0  # back off and retry
        return s

    def enter(s, tid):
        s["entered"] += 1
        s["want"][tid] = False
        return s

    return ConcurrencyModel(
        "after you",
        {"want": [False, False], "entered": 0},
        [("raise", raise_flag), ("check", check_other), ("enter", enter)],
        lambda s: s["entered"] <= 2,
        threads=2,
    )


def test_livelock_is_reported_as_a_fair_lasso():
    res = check(_polite_threads())
    assert res.verdict == "livelock" and res.ok is False
    assert res.liveness == "checked"
    kinds = [s["kind"] for s in res.trace]
    assert "cycle" in kinds and kinds[-1] == "livelock"
    assert res.trace[-1]["spinning"] == [0, 1]
    cycle = res.trace[kinds.index("cycle") + 1 : -1]
    assert {s["thread"] for s in cycle if s["kind"] == "op"} == {0, 1}
    assert ")*" in format_schedule(res.trace)
    assert verdict_label(res.verdict) == "LIVELOCK"


def test_spin_wait_on_a_fair_partner_is_not_a_livelock():
    def spin(s, tid):
        if tid == 0:
            return s if s["flag"] else (s, 0)  # wait for the flag
        s["flag"] = True
        return s

    model = ConcurrencyModel("spin", {"flag": False}, [("step", spin)], lambda s: True, threads=2)
    res = check(model)
    assert res.verdict == "ok"
    assert res.liveness == "checked"


def test_liveness_can_be_turned_off():
    res = check(_polite_threads(), liveness=False)
    assert res.verdict == "ok" and res.liveness == "skipped: disabled"


def test_models_without_loops_skip_liveness():
    res = check(_lost_update())
    assert res.liveness == ""


# --- reachable ("sometimes") properties --------------------------------------------------


def test_unreached_property_makes_a_clean_run_vacuous():
    def inc(s, tid):
        s["x"] += 1
        return s

    model = ConcurrencyModel(
        "atomic",
        {"x": 0},
        [("inc", inc)],
        lambda s: s["x"] >= 0,
        threads=2,
        reachable={"both incremented": lambda s: s["x"] == 2, "impossible": lambda s: s["x"] == 9},
    )
    res = check(model)
    assert res.ok is True
    assert res.verdict == "vacuous"
    assert res.unreached == ["impossible"]
    assert "never reached: impossible" in res.bound


def test_reached_properties_leave_the_verdict_ok():
    def inc(s, tid):
        s["x"] += 1
        return s

    model = ConcurrencyModel(
        "atomic", {"x": 0}, [("inc", inc)], lambda s: True, reachable={"two": lambda s: s["x"] == 2}
    )
    res = check(model)
    assert res.verdict == "ok" and res.unreached == []


# --- trace rendering ---------------------------------------------------------------------


def test_format_trace_shows_only_changed_state():
    model = _lost_update()
    res = check(model)
    text = format_trace(res.trace, model.initial)
    lines = text.splitlines()
    assert len(lines) == len(res.trace)
    assert lines[0].strip().startswith("1. T")
    assert "x: 0 -> 1" in text
    assert "done" in lines[-1]


# --- wiring: sanity, CLI, MCP ------------------------------------------------------------


def test_sanity_flags_an_unreached_property():
    from invariex.sanity import sanity_check

    def inc(s, tid):
        s["x"] += 1
        return s

    model = ConcurrencyModel(
        "atomic", {"x": 0}, [("inc", inc)], lambda s: True, reachable={"never": lambda s: False}
    )
    rep = sanity_check(model)
    assert any(i["kind"] == "unreached-property" for i in rep.issues)


def test_cli_check_prints_preemptions_and_state_trace(capsys):
    from invariex.cli import main

    code = main(["check", "crash_recovery_lock", "--trace"])
    out = capsys.readouterr().out
    assert code == 1
    assert "preemptions: 0, steps: 3 (minimal" in out
    assert "  1. T0:acquire" in out


def test_mcp_check_reports_minimal_trace():
    from invariex.mcp.handlers import _tool_check

    out = _tool_check({"spec": "lost_update"})
    sc = out["structuredContent"]
    assert sc["verdict"] == "violation"
    assert sc["minimized"] is True and sc["preemptions"] == 1
    assert "T0:" in sc["trace"]
