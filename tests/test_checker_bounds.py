from invariex.checker import ConcurrencyModel, check
from invariex.specs import list_specs, load_model


def _inc(state, tid):
    state["x"] += 1
    return state


def test_symmetry_same_verdict_fewer_states_on_identical_threads():
    for limit, expect_ok in ((100, True), (5, False)):
        m = ConcurrencyModel(
            "sym", {"x": 0}, [("inc", _inc)] * 4, lambda s, lim=limit: s["x"] <= lim
        )
        m.threads = 4
        full = check(m, symmetry=False)
        red = check(m)
        assert full.ok is red.ok is expect_ok
        assert full.verdict == red.verdict
        assert red.reduction == "symmetry"
        if expect_ok:
            assert red.explored < full.explored
            assert red.transitions < full.transitions


def test_symmetry_never_changes_verdict_on_builtin_specs():
    for mod in list_specs():
        model = load_model(mod)
        a, b = check(model, symmetry=False), check(model)
        assert (a.verdict, a.ok) == (b.verdict, b.ok), mod
        assert b.explored <= a.explored, mod


def test_symmetry_skipped_when_op_reads_thread_id():
    def mark(state, tid):
        state[f"t{tid}"] = 1
        return state

    m = ConcurrencyModel("tid", {"x": 0}, [("m", mark)] * 2, lambda s: True, threads=3)
    assert check(m).reduction == "none"


def test_symmetry_skipped_for_different_programs():
    m = ConcurrencyModel(
        "diff",
        {"x": 0},
        [("i", _inc)],
        lambda s: True,
        threads=2,
        programs=[[("i", _inc)], [("i", _inc), ("i", _inc)]],
    )
    assert check(m).reduction == "none"


def test_symmetric_counterexample_is_a_concrete_schedule():
    m = ConcurrencyModel("c", {"x": 0}, [("inc", _inc)] * 3, lambda s: s["x"] <= 4, threads=2)
    res = check(m)
    assert not res.ok and res.trace[-1]["state"]["x"] == 5


def test_pct_fallback_finds_violation_when_budget_runs_out():
    def read(state, tid):
        state[f"r{tid}"] = state["x"]
        return state

    def write(state, tid):
        state["x"] = state[f"r{tid}"] + 1
        return state

    m = ConcurrencyModel(
        "lost",
        {"x": 0, "pad": 0},
        [("read", read), ("write", write)] * 3,
        lambda s: s["x"] <= 2 or s["pad"] > 0,
        threads=3,
    )
    res = check(m, max_states=5, pct_samples=300, seed=1)
    assert res.verdict == "violation" and not res.exhausted and res.sampled == 300
    assert "PCT" in res.bound
    assert not m.invariant(res.trace[-1]["state"])


def test_pct_clean_sample_stays_inconclusive():
    m = ConcurrencyModel("ok", {"x": 0}, [("inc", _inc)] * 4, lambda s: True, threads=3)
    res = check(m, max_states=5, pct_samples=20)
    assert res.verdict == "inconclusive" and not res.exhausted
    assert "not a proof" in res.bound
