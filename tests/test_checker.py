from invariex.checker import ConcurrencyModel, check


def test_bound_is_reported():
    def inc(state, tid):
        state["x"] += 1
        return state

    model = ConcurrencyModel("m", {"x": 0}, [("inc", inc)], lambda s: s["x"] >= 0, threads=2)
    res = check(model)
    assert "threads" in res.bound and "ops" in res.bound


def test_safe_model_passes_and_counts():
    def inc(state, tid):
        state["x"] += 1
        return state

    model = ConcurrencyModel("atomic", {"x": 0}, [("inc", inc)], lambda s: s["x"] >= 0, threads=3)
    res = check(model)
    assert res.ok is True
    assert res.explored > 0
    assert res.trace == []


def test_counterexample_trace_is_concrete():
    # A single shared slot two threads both overwrite; invariant wants both writes.
    def w(state, tid):
        state["last"] = tid
        state["writes"] += 1
        return state

    model = ConcurrencyModel(
        "overwrite",
        {"last": None, "writes": 0},
        [("w", w)],
        lambda s: s["writes"] <= 1,  # deliberately violated once two writes land
        threads=2,
        invariant_desc="too many writes",
    )
    res = check(model)
    assert res.ok is False
    assert [step["op"] for step in res.trace]  # every step named
    assert all("thread" in step and "state" in step for step in res.trace)


def test_max_threads_override_lowers_bound():
    def inc(state, tid):
        state["x"] += 1
        return state

    model = ConcurrencyModel("m", {"x": 0}, [("inc", inc)], lambda s: True, threads=4)
    res = check(model, max_threads=2)
    assert "N<=2" in res.bound
