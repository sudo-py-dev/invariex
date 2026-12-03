from invariex.checker import ConcurrencyModel, Fault, check, format_schedule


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


def test_invariant_is_checked_before_any_operation():
    model = ConcurrencyModel(
        "invalid initial state", {"balance": -1}, [], lambda s: s["balance"] >= 0
    )

    result = check(model)

    assert result.verdict == "violation"
    assert result.explored == 1
    assert result.trace == []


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
        if model.programs or model.faults or model.max_crashes:
            continue  # the brute-force reference only knows identical straight-line threads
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


def test_per_thread_programs_run_their_own_ops():
    def producer(state, tid):
        state["q"].append(1)
        return state

    def consumer(state, tid):
        # buggy: pops without checking the queue is non-empty
        state["popped"] += 1
        state["q"].pop() if state["q"] else None
        return state

    model = ConcurrencyModel(
        "pc",
        {"q": [], "popped": 0},
        [("x", producer)],
        lambda s: not (s["popped"] and not s["q"] and s["popped"] > 1),
        threads=2,
        programs=[[("produce", producer)], [("consume", consumer), ("consume", consumer)]],
    )
    res = check(model)
    ops = {(t["thread"], t["op"]) for t in res.trace} if not res.ok else set()
    assert res.ok is False
    assert ops <= {(0, "produce"), (1, "consume")}


def test_fault_can_fire_between_any_two_steps_and_is_limited():
    def step(state, tid):
        state["n"] += 1
        return state

    def boom(state):
        state["boom"] += 1
        return state

    model = ConcurrencyModel(
        "f",
        {"n": 0, "boom": 0},
        [("s", step), ("s", step)],
        lambda s: s["boom"] <= 1 and not (s["boom"] == 1 and s["n"] == 1),
        threads=1,
        faults=[Fault("boom", boom, limit=2)],
    )
    res = check(model)
    assert res.ok is False
    assert [t["kind"] for t in res.trace].count("fault") >= 1
    assert "!boom" in format_schedule(res.trace)


def test_fault_limit_is_respected():
    def boom(state):
        state["boom"] += 1
        return state

    model = ConcurrencyModel(
        "limit",
        {"boom": 0},
        [("noop", lambda s, t: s)],
        lambda s: s["boom"] <= 2,
        threads=1,
        faults=[Fault("boom", boom, limit=2)],
    )
    assert check(model).ok is True


def test_fault_guard_disables_it():
    model = ConcurrencyModel(
        "guard",
        {"on": False, "hit": False},
        [("noop", lambda s, t: s)],
        lambda s: not s["hit"],
        threads=1,
        faults=[Fault("hit", lambda s: {**s, "hit": True}, guard=lambda s: s["on"])],
    )
    assert check(model).ok is True


def test_crash_halts_thread_and_recovery_runs():
    def a(state, tid):
        state["trail"].append("a")
        return state

    def rec(state, tid):
        state["trail"].append("rec")
        return state

    halting = ConcurrencyModel(
        "halt",
        {"trail": []},
        [("a", a), ("a", a)],
        lambda s: s["trail"] != ["a"],
        threads=1,
        max_crashes=1,
    )
    assert check(halting).ok is False  # crash after the first step leaves ["a"]
    recovering = ConcurrencyModel(
        "rec",
        {"trail": []},
        [("a", a)],
        lambda s: "rec" not in s["trail"],
        threads=1,
        max_crashes=1,
        recovery=[("rec", rec)],
    )
    res = check(recovering)
    assert res.ok is False
    assert res.trace[-1]["op"] == "rec"


def test_crash_budget_limits_crashes():
    model = ConcurrencyModel(
        "cb",
        {"c": 0},
        [("a", lambda s, t: s), ("b", lambda s, t: s)],
        lambda s: True,
        threads=2,
        max_crashes=1,
        on_crash=lambda s, t: {**s, "c": s["c"] + 1},
    )
    assert check(model).ok is True
    strict = ConcurrencyModel(
        "cb2",
        {"c": 0},
        [("a", lambda s, t: s), ("b", lambda s, t: s)],
        lambda s: s["c"] < 2,
        threads=2,
        max_crashes=1,
        on_crash=lambda s, t: {**s, "c": s["c"] + 1},
    )
    assert check(strict).ok is True  # one crash allowed, never two


def test_retry_loop_via_goto_terminates():
    def attempt(state, tid):
        state["tries"] = min(state["tries"] + 1, 3)
        return state, (0 if state["tries"] < 3 else 1)

    model = ConcurrencyModel(
        "retry",
        {"tries": 0},
        [("attempt", attempt), ("done", lambda s, t: s)],
        lambda s: s["tries"] <= 3,
        threads=1,
    )
    res = check(model)
    assert res.ok is True and res.exhausted


def test_goto_expresses_early_exit():
    def guard(state, tid):
        return state, 2  # skip the buggy middle op

    def bad(state, tid):
        state["bad"] = True
        return state

    model = ConcurrencyModel(
        "skip",
        {"bad": False},
        [("guard", guard), ("bad", bad), ("end", lambda s, t: s)],
        lambda s: not s["bad"],
        threads=1,
    )
    assert check(model).ok is True


def test_new_specs_expose_their_bugs_with_fault_in_trace():
    from invariex.specs import load_model

    res = check(load_model("fsync_retry"))
    assert res.ok is False
    assert [t["op"] for t in res.trace if t["kind"] == "fault"] == ["io_error"]
    res = check(load_model("stale_leader_revoke"))
    assert res.ok is False
    assert any(t["op"] == "leadership_change" for t in res.trace)
    res = check(load_model("crash_recovery_lock"))
    assert res.ok is False
    assert any(t["kind"] == "crash" for t in res.trace)


def test_bound_mentions_faults_and_crashes():
    model = ConcurrencyModel(
        "b",
        {},
        [("a", lambda s, t: s)],
        lambda s: True,
        threads=1,
        faults=[Fault("f", lambda s: s, limit=2)],
        max_crashes=1,
    )
    bound = check(model).bound
    assert "fx2" in bound and "crashes<=1" in bound


def test_old_plain_models_unchanged():
    # Backwards compatibility: traces still carry thread/op/state.
    def w(state, tid):
        state["n"] += 1
        return state

    res = check(ConcurrencyModel("c", {"n": 0}, [("w", w)], lambda s: s["n"] < 2, threads=2))
    assert res.ok is False
    assert all({"thread", "op", "state"} <= set(t) for t in res.trace)
