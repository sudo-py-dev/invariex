import dataclasses
from pathlib import Path

from conftest import failing_repro

from invariex.agent import Collector, InvestigationResult, Lead, ReproSpec
from invariex.models import Phase
from invariex.orchestrator import Orchestrator
from invariex.report import to_markdown


def _ce(*ops):
    trace = [{"thread": t, "op": o, "kind": "op", "state": {}} for t, o in ops]
    return {"ok": False, "bound": "N<=2", "violated": f"v:{ops[0][1]}", "trace": trace}


def test_collector_keeps_every_distinct_counterexample():
    col = Collector()
    col.observe("run_check", {}, True, _ce((0, "a"), (1, "b")))
    col.observe("run_check", {}, True, _ce((0, "a"), (1, "c")))
    col.observe("run_check", {}, True, _ce((0, "a"), (1, "b")))  # duplicate schedule
    assert len(col.leads) == 2
    assert col.current is col.leads[0]


def test_collector_caps_leads():
    col = Collector(max_leads=2)
    for i in range(5):
        col.observe("run_check", {}, True, _ce((0, f"op{i}")))
    assert len(col.leads) == 2


def test_distinct_initial_violations_survive_an_empty_schedule():
    col = Collector(max_leads=2)
    for invariant in ("balance", "ownership", "capacity"):
        col.observe("run_check", {}, True, {"ok": False, "trace": [], "violated": invariant})
    assert [lead.counterexample["violated"] for lead in col.leads] == ["balance", "ownership"]
    assert col.current is None


def test_repro_and_patch_attach_to_the_latest_lead():
    col = Collector()
    col.observe("run_check", {}, True, _ce((0, "a")))
    col.observe("run_check", {}, True, _ce((0, "b")))
    col.observe("write_test", {"path": "t.py"}, True, {"path": "t.py"})
    col.observe("run_test", {"command": "pytest t.py"}, True, {"passed": False})
    col.observe("write_patch", {}, True, {"path": "f.patch", "fixed_spec_module": "m"})
    first, second = col.leads
    assert first.repro is None and first.patch is None
    assert second.repro.command == "pytest t.py" and second.repro.test_path == "t.py"
    assert second.patch.path == "f.patch" and second.patch.fixed_spec_module == "m"


def test_passing_test_is_not_a_repro_claim():
    col = Collector()
    col.observe("run_check", {}, True, _ce((0, "a")))
    col.observe("run_test", {"command": "pytest"}, True, {"passed": True})
    assert col.leads[0].repro is None


def test_validation_snapshot_and_update():
    col = Collector()
    col.observe("run_differential", {}, True, {"status": "validated", "total": 9})
    col.observe("run_check", {}, True, _ce((0, "a")))
    assert col.leads[0].validation["status"] == "validated"
    col.observe("run_differential", {}, True, {"status": "mismatch", "total": 9})
    assert col.leads[0].validation["status"] == "mismatch"


def test_revision_budget_is_enforced():
    col = Collector(max_revisions=2)
    assert col.log_revision("misread lock")[0]
    assert col.log_revision("wrong initial state")[0]
    allowed, msg = col.log_revision("again")
    assert not allowed and "budget exhausted" in msg
    assert len(col.revisions) == 2 and col.revision_budget_left() == 0


def test_result_folds_back_to_single_lead_shape():
    col = Collector()
    col.observe("run_check", {}, True, _ce((0, "a")))
    res = col.result()
    assert res.counterexample == col.leads[0].counterexample
    assert len(res.all_leads()) == 1


def test_legacy_single_counterexample_still_yields_a_lead():
    res = InvestigationResult(counterexample=_ce((0, "a")))
    assert len(res.all_leads()) == 1
    assert InvestigationResult().all_leads() == []


class _MultiAgent:
    def __init__(self, leads, revisions=()):
        self._leads, self._revisions = leads, list(revisions)

    def investigate(self, target, hint):
        return InvestigationResult(leads=self._leads, revisions=self._revisions)


def _fail_cmd(store):
    return failing_repro(Path(store.config.path).parent)


def test_each_counterexample_is_triaged_independently(store, settings):
    orch = Orchestrator(store=store, settings=settings)
    job = orch.create_job(repo_path=str(Path(store.config.path).parent), hint="x")
    leads = [
        Lead(_ce((0, "a"), (1, "b")), repro=ReproSpec(_fail_cmd(store))),
        Lead(_ce((0, "c"), (1, "d"))),  # no repro: stays a lead
    ]
    orch.run(job, agent=_MultiAgent(leads, [{"reason": "misread"}]))
    assert len(job.candidates) == 2
    assert [c.proven for c in job.candidates] == [True, False]
    assert len(job.findings) == 1
    assert job.candidates[0].phase is Phase.DONE
    assert job.candidates[1].phase is Phase.TRIAGE
    assert job.findings[0].model_revisions == 1
    assert job.candidates[0].revision_log == [{"reason": "misread"}]
    assert "Model revisions:** 1" in to_markdown(job)


def test_revisions_spend_the_job_budget(store, settings):
    orch = Orchestrator(store=store, settings=settings)
    job = orch.create_job(repo_path=str(Path(store.config.path).parent), hint="x", budget_calls=10)
    orch.run(job, agent=_MultiAgent([Lead(_ce((0, "a")))], [{"reason": "r"}] * 3))
    assert job.calls_used == 1 + 3


def test_lead_cap_is_applied_and_noted(store, settings):
    settings = dataclasses.replace(settings, max_leads=2)
    orch = Orchestrator(store=store, settings=settings)
    job = orch.create_job(repo_path=str(Path(store.config.path).parent), hint="x")
    leads = [Lead(_ce((0, f"op{i}"))) for i in range(4)]
    orch.run(job, agent=_MultiAgent(leads))
    assert len(job.candidates) == 2
    assert "2 more counterexamples not examined" in job.candidates[-1].proof_note


def test_no_leads_records_a_clean_candidate_with_revisions(store, settings):
    orch = Orchestrator(store=store, settings=settings)
    job = orch.create_job(repo_path=str(Path(store.config.path).parent), hint="x")
    orch.run(job, agent=_MultiAgent([], [{"reason": "r"}]))
    assert job.candidates[0].phase is Phase.DONE
    assert job.candidates[0].model_revisions == 1
    assert job.findings == []


def test_candidate_state_round_trips_through_the_store(store, settings):
    orch = Orchestrator(store=store, settings=settings)
    job = orch.create_job(repo_path=str(Path(store.config.path).parent), hint="x")
    orch.run(
        job,
        agent=_MultiAgent(
            [Lead(_ce((0, "a")), repro=ReproSpec(_fail_cmd(store)))], [{"reason": "r"}]
        ),
    )
    again = store.load(job.id)
    assert again.candidates[0].revision_log == [{"reason": "r"}]
    assert again.findings[0].model_revisions == 1
