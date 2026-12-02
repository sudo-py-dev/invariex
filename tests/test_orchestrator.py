from pathlib import Path

from invariex.models import ImpactClass, Severity
from invariex.orchestrator import Orchestrator, classify_impact


def test_severity_formula():
    assert Severity.score(ImpactClass.DATA_LOSS, True) == Severity.CRITICAL
    assert Severity.score(ImpactClass.PERF, False) == Severity.LOW
    assert Severity.score(ImpactClass.CRASH, True) in (Severity.HIGH, Severity.CRITICAL)


def test_classify_impact_keywords():
    assert classify_impact("could double charge", "") is ImpactClass.DOUBLE_CHARGE
    assert classify_impact("data corrupted", "") is ImpactClass.DATA_LOSS
    assert classify_impact("thread hang", "") is ImpactClass.DEADLOCK
    assert classify_impact("panic on unwrap", "") is ImpactClass.CRASH
    assert classify_impact("high latency", "") is ImpactClass.PERF
    assert classify_impact("weird thing", "") is ImpactClass.OTHER


def test_end_to_end_dry_run(store, settings):
    orch = Orchestrator(store=store, settings=settings)
    job = orch.create_job(repo_path=str(Path(store.config.path).parent), hint="double charge")
    orch.run(job, spec_module="invariex.specs.lease_double_charge")

    assert job.status == "done"
    assert job.findings, "a bounded counterexample with a trace must yield a finding"
    f = job.findings[0]
    assert f.impact is ImpactClass.DOUBLE_CHARGE
    assert Path(f.repro_test_path).exists()


def test_no_spec_yields_no_findings(store, settings):
    orch = Orchestrator(store=store, settings=settings)
    job = orch.create_job(repo_path=str(Path(store.config.path).parent), hint="nothing")
    orch.run(job, spec_module=None)
    assert job.status == "done"
    assert job.findings == []
    assert job.candidates and job.candidates[0].phase.value == "done"


def test_resume_from_store(store, settings):
    orch = Orchestrator(store=store, settings=settings)
    job = orch.create_job(repo_path=str(Path(store.config.path).parent), hint="lost update")
    orch.run(job, spec_module="invariex.specs.lost_update")
    reloaded = store.load(job.id)
    assert reloaded is not None
    assert reloaded.status == "done"
    assert len(reloaded.findings) == len(job.findings) == 1


def test_create_job_uses_settings_model(store, settings):
    orch = Orchestrator(store=store, settings=settings)
    job = orch.create_job(repo_path=str(Path(store.config.path).parent))
    assert job.model_version == "test-model"
