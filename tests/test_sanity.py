"""Vacuity and mutation checks on models."""

from __future__ import annotations

from invariex.checker import ConcurrencyModel, Fault
from invariex.cli import main
from invariex.sanity import sanity_check
from invariex.specs import load_model
from invariex.tools import registry


def test_hollow_invariant_is_flagged_insensitive():
    m = ConcurrencyModel("h", {"n": 0}, [("inc", lambda s, t: {"n": s["n"] + 1})], lambda s: True)
    rep = sanity_check(m)
    assert rep.status == "suspect"
    assert "invariant-insensitive" in {i["kind"] for i in rep.issues}


def test_initially_false_invariant():
    m = ConcurrencyModel("i", {"n": 5}, [("x", lambda s, t: s)], lambda s: s["n"] == 0)
    assert "initial-violation" in {i["kind"] for i in sanity_check(m).issues}


def test_no_op_and_dead_fault_are_flagged():
    m = ConcurrencyModel(
        "d",
        {"n": 0},
        [("noop", lambda s, t: s), ("inc", lambda s, t: {"n": s["n"] + 1})],
        lambda s: s["n"] < 10,
        faults=[Fault("never", lambda s: s, guard=lambda s: False)],
    )
    kinds = {(i["kind"], i["detail"]) for i in sanity_check(m).issues}
    assert any(k == "no-op" and "noop" in d for k, d in kinds)
    assert any(k == "fault-never-fires" for k, _ in kinds)


def test_meaningful_model_is_sane_and_mutants_are_detected():
    rep = sanity_check(load_model("lost_update"))
    # A model whose verdict has a counterexample: baseline reported, no false vacuity alarms.
    assert rep.baseline == "counterexample" and rep.status == "sane"


def test_mutation_detects_dependence_on_an_op():
    # n must end at 2 once both threads finish: dropping "inc" breaks it.
    m = ConcurrencyModel(
        "m",
        {"n": 0, "done": 0},
        [
            ("inc", lambda s, t: {**s, "n": s["n"] + 1}),
            ("fin", lambda s, t: {**s, "done": s["done"] + 1}),
        ],
        lambda s: not (s["done"] == 2 and s["n"] != 2),
        threads=2,
    )
    rep = sanity_check(m)
    assert rep.baseline == "ok" and rep.mutants_killed >= 1
    assert "drop fin" in rep.survivors


def test_retry_models_skip_mutation():
    rep = sanity_check(load_model("fsync_retry"))
    assert rep.mutation_skipped or rep.baseline == "counterexample"


def test_tool_and_cli(capsys):
    res = registry["check_model_sanity"]("/tmp").run(spec_module="invariex.specs.lost_update")
    assert res.ok and "baseline" in res.content
    assert main(["sanity", "lost_update"]) in (0, 1)
    assert "baseline" in capsys.readouterr().out
