"""Each default invariant template has a failing and a passing example spec."""

import importlib

import pytest

from invariex.checker import check
from invariex.sanity import sanity_check
from invariex.specs.invariants import TEMPLATES

NAMES = sorted(TEMPLATES)


@pytest.mark.parametrize("name", NAMES)
def test_failing_example_has_a_counterexample(name):
    m = importlib.import_module(TEMPLATES[name]["module"])
    res = check(m.MODEL)
    assert res.ok is False and res.trace and res.bound


@pytest.mark.parametrize("name", NAMES)
def test_passing_example_is_clean_within_its_bound(name):
    m = importlib.import_module(TEMPLATES[name]["module"])
    res = check(m.FIXED)
    assert res.ok is True and res.exhausted and res.bound


@pytest.mark.parametrize("name", NAMES)
def test_examples_are_not_vacuous(name):
    m = importlib.import_module(TEMPLATES[name]["module"])
    rep = sanity_check(m.MODEL)
    assert rep.baseline == "violation" or not rep.issues, rep.issues


def test_template_semantics():
    from invariex.specs import invariants as inv

    assert inv.conservation(["a", "b"], 3)({"a": 1, "b": 2})
    assert not inv.conservation(["a", "b"], 3)({"a": 1, "b": 1})
    assert inv.monotonic("h")({"h": [1, 1, 2]}) and not inv.monotonic("h")({"h": [2, 1]})
    assert not inv.unique_ids("i")({"i": [1, 1]}) and inv.unique_ids("i")({"i": [1, 2]})
    assert inv.at_most_once("n")({"n": 1}) and not inv.at_most_once("n")({"n": 2})
    assert inv.no_stale_act("s")({"s": 0}) and not inv.no_stale_act("s")({"s": 1})
    assert inv.no_lost_write("d", "a")({"d": [1, 2], "a": [1]})
    assert not inv.no_lost_write("d", "a")({"d": [2], "a": [1]})
