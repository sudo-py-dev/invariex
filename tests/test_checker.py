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


def _brute_force_violates(model, threads):
    """Reference: try every distinct schedule the slow way."""
    import copy
    import itertools

    steps = len(model.ops)
    pool = [t for t in range(threads) for _ in range(steps)]
    for schedule in set(itertools.permutations(pool)):
        state = copy.deepcopy(model.initial)
        pc = [0] * threads
        for tid in schedule:
            state = model.ops[pc[tid]][1](copy.deepcopy(state), tid)
            pc[tid] += 1
            if not model.invariant(state):
                return True
    return False


def test_agrees_with_brute_force_on_builtin_specs():
    from invariex.specs import list_specs, load_model

    for mod in list_specs():
        model = load_model(mod)
        assert (check(model).ok is False) == _brute_force_violates(model, model.threads), mod


def test_agrees_with_brute_force_on_safe_and_unsafe_toy_models():
    def inc(state, tid):
        state["x"] += 1
        return state

    def read(state, tid):
        state[f"r{tid}"] = state["x"]
        return state

    def write(state, tid):
        state["x"] = state[f"r{tid}"] + 1
        return state

    safe = ConcurrencyModel("safe", {"x": 0}, [("inc", inc)], lambda s: s["x"] <= 3, threads=3)
    racy = ConcurrencyModel(
        "racy",
        {"x": 0},
        [("read", read), ("write", write)],
        lambda s: s["x"] <= 1,
        threads=2,
    )
    lost = ConcurrencyModel(
        "lost",
        {"x": 0, "w": 0},
        [("read", read), ("write", lambda s, t: {**write(s, t), "w": s["w"] + 1})],
        lambda s: s["x"] == s["w"] or s["w"] < 2,
        threads=2,
    )
    for m in (safe, racy, lost):
        assert (check(m).ok is False) == _brute_force_violates(m, m.threads), m.name


def test_many_threads_and_ops_finish_quickly():
    # 4 threads x 6 ops is ~1e13 distinct schedules; the old enumerator could not start.
    def inc(state, tid):
        state["x"] += 1
        return state

    model = ConcurrencyModel("big", {"x": 0}, [("inc", inc)] * 6, lambda s: s["x"] <= 24, threads=4)
    res = check(model)
    assert res.ok and res.exhausted
    assert res.explored <= 7**4  # product of thread positions, not factorial


def test_state_budget_reports_not_exhausted():
    def inc(state, tid):
        state["x"] += 1
        return state

    model = ConcurrencyModel("b", {"x": 0}, [("inc", inc)] * 4, lambda s: True, threads=3)
    res = check(model, max_states=10)
    assert res.ok is True
    assert res.exhausted is False
    assert "NOT EXHAUSTED" in res.bound


def test_violation_found_even_when_states_collide():
    # Different schedules reach equal states; the violation must still be reported once.
    def a(state, tid):
        state["n"] += 1
        return state

    model = ConcurrencyModel("c", {"n": 0}, [("a", a), ("a", a)], lambda s: s["n"] < 3, threads=2)
    res = check(model)
    assert res.ok is False
    assert res.trace[-1]["state"]["n"] == 3
