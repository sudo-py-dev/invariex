"""Collector: how host tool calls become leads the prove-it gate re-runs."""

from invariex.agent.base import Collector

TEST = '''"""Reproduction: two workers both charge the same order.

Long explanation.
"""
def test_x():
    assert False
'''


def test_a_failing_test_with_no_model_becomes_a_lead():
    c = Collector()
    c.observe("write_test", {"path": "repro/test_x.py", "content": TEST}, True, {})
    c.observe("run_test", {"command": "pytest repro/test_x.py"}, True, {"passed": False})
    leads = c.result().all_leads()
    assert len(leads) == 1
    lead = leads[0]
    assert lead.counterexample["source"] == "agent_repro"
    assert lead.counterexample["violated"].startswith("two workers both charge the same order.")
    assert lead.repro.command == "pytest repro/test_x.py"
    assert lead.repro.test_path == "repro/test_x.py"


def test_rerunning_the_same_test_does_not_duplicate_the_lead():
    c = Collector()
    c.observe("write_test", {"path": "repro/test_x.py", "content": TEST}, True, {})
    for _ in range(3):
        c.observe("run_test", {"command": "pytest repro/test_x.py"}, True, {"passed": False})
    assert len(c.result().all_leads()) == 1


def test_a_passing_test_is_not_a_lead():
    c = Collector()
    c.observe("write_test", {"path": "repro/test_x.py", "content": TEST}, True, {})
    c.observe("run_test", {"command": "pytest repro/test_x.py"}, True, {"passed": True})
    assert c.result().all_leads() == []


def test_a_failing_test_attaches_to_the_model_counterexample_when_there_is_one():
    c = Collector()
    ce = {"ok": False, "violated": "double charge", "trace": [{"thread": 0, "op": "charge"}]}
    c.observe("run_check", {"spec_module": "m"}, True, ce)
    c.observe("write_test", {"path": "repro/test_x.py", "content": TEST}, True, {})
    c.observe("run_test", {"command": "pytest repro/test_x.py"}, True, {"passed": False})
    leads = c.result().all_leads()
    assert len(leads) == 1 and leads[0].counterexample["violated"] == "double charge"
    assert leads[0].repro.test_path == "repro/test_x.py"
