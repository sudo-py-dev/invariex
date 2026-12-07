import sys
from pathlib import Path

from conftest import failing_repro

from invariex.agent import InvestigationResult, PatchSpec, ReproSpec
from invariex.models import ImpactClass, Severity
from invariex.orchestrator import Orchestrator, classify_impact
from invariex.report import to_markdown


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


def _ce():
    return {
        "ok": False,
        "bound": "N<=2 threads, K<=2 ops/thread",
        "violated": "double charge",
        "trace": [{"thread": 0, "op": "a", "state": {}}, {"thread": 1, "op": "b", "state": {}}],
    }


class _FakeAgent:
    def __init__(self, repro=None, validation=None, patch=None):
        self._repro = repro
        self._validation = validation
        self._patch = patch

    def investigate(self, target, hint):
        return InvestigationResult(
            counterexample=_ce(),
            repro=self._repro,
            validation=self._validation,
            patch=self._patch,
        )


def _repo(store):
    return str(Path(store.config.path).parent)


def test_model_only_counterexample_is_a_lead_not_a_finding(store, settings):
    orch = Orchestrator(store=store, settings=settings)
    job = orch.create_job(repo_path=_repo(store), hint="double charge")
    orch.run(job, spec_module="invariex.specs.lease_double_charge")

    assert job.status == "done"
    assert job.findings == [], "a trace replay is not a proof"
    cand = job.candidates[0]
    assert cand.proven is False
    assert "no reproduction test" in cand.proof_note
    assert Path(cand.lead_trace_path).exists()
    assert "Unproven leads" in to_markdown(job)


def test_verified_repro_becomes_a_finding(store, settings):
    orch = Orchestrator(store=store, settings=settings)
    job = orch.create_job(repo_path=_repo(store), hint="double charge")
    cmd = failing_repro(_repo(store), "charged twice")
    orch.run(job, agent=_FakeAgent(ReproSpec(cmd, "tests/test_repro.py")))

    assert len(job.findings) == 1
    f = job.findings[0]
    assert f.impact is ImpactClass.DOUBLE_CHARGE
    assert f.repro_command == cmd
    assert f.repro_runs == settings.repro_runs
    assert job.candidates[0].reachable_from_public_api is False


def test_agent_claim_of_failing_test_is_not_trusted(store, settings):
    orch = Orchestrator(store=store, settings=settings)
    job = orch.create_job(repo_path=_repo(store), hint="x")
    # The agent says it fails; it passes. It does use repo code, so only the run decides.
    (Path(_repo(store)) / "target_mod.py").write_text("def balance():\n    return 1\n")
    (Path(_repo(store)) / "ok_check.py").write_text(
        "import target_mod\nassert target_mod.balance() == 1\n"
    )
    cmd = f"{sys.executable} ok_check.py"
    orch.run(job, agent=_FakeAgent(ReproSpec(cmd)))

    assert job.findings == []
    assert "passed" in job.candidates[0].proof_note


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
    assert len(reloaded.candidates) == len(job.candidates) == 1
    assert reloaded.candidates[0].lead_trace_path == job.candidates[0].lead_trace_path


def test_create_job_uses_settings_model(store, settings):
    orch = Orchestrator(store=store, settings=settings)
    job = orch.create_job(repo_path=str(Path(store.config.path).parent))
    assert job.model_version == "test-model"


def test_finding_records_model_validation(store, settings):
    orch = Orchestrator(store=store, settings=settings)
    job = orch.create_job(repo_path=_repo(store), hint="double charge")
    cmd = failing_repro(_repo(store))
    val = {"status": "validated", "total": 500, "seed": 4, "mismatch_count": 0}
    orch.run(job, agent=_FakeAgent(ReproSpec(cmd), val))
    assert job.findings[0].model_validation == val
    assert "validated, 0 mismatches on 500 cases" in to_markdown(job)


def test_finding_without_validation_says_unvalidated(store, settings):
    orch = Orchestrator(store=store, settings=settings)
    job = orch.create_job(repo_path=_repo(store), hint="double charge")
    cmd = failing_repro(_repo(store))
    orch.run(job, agent=_FakeAgent(ReproSpec(cmd)))
    assert job.findings[0].model_validation["status"] == "unvalidated"
    assert "unvalidated" in to_markdown(job)


def test_mismatch_is_flagged_in_report(store, settings):
    orch = Orchestrator(store=store, settings=settings)
    job = orch.create_job(repo_path=_repo(store), hint="double charge")
    cmd = failing_repro(_repo(store))
    val = {"status": "mismatch", "total": 100, "mismatch_count": 4, "seed": 0}
    orch.run(job, agent=_FakeAgent(ReproSpec(cmd), val))
    assert "modelling artefact" in to_markdown(job)
    reloaded = store.load(job.id)
    assert reloaded.findings[0].model_validation["mismatch_count"] == 4


_CALC_FIX = """--- a/calc.py
+++ b/calc.py
@@ -1,2 +1,2 @@
 def add(a, b):
-    return a - b
+    return a + b
"""


def _calc_repo(store):
    repo = Path(_repo(store)) / "proj"
    repo.mkdir(exist_ok=True)
    (repo / "calc.py").write_text("def add(a, b):\n    return a - b\n")
    (repo / "check.py").write_text(
        'from calc import add\nassert add(1, 2) == 3, "AssertionError: wrong"\n'
    )
    return repo


def test_verified_fix_is_attached_to_the_finding(store, settings):
    repo = _calc_repo(store)
    (repo / "fix.patch").write_text(_CALC_FIX)
    orch = Orchestrator(store=store, settings=settings)
    job = orch.create_job(repo_path=str(repo), hint="x")
    cmd = f"{sys.executable} check.py"
    orch.run(job, agent=_FakeAgent(ReproSpec(cmd, "check.py"), patch=PatchSpec("fix.patch")))

    f = job.findings[0]
    assert f.fix_verification["status"] == "verified"
    assert f.patch_path == "fix.patch"
    assert "verified on a clean copy" in to_markdown(job)
    assert "a - b" in (repo / "calc.py").read_text()  # the original tree is not patched


def test_unverified_fix_is_not_attached(store, settings):
    repo = _calc_repo(store)
    (repo / "fix.patch").write_text(_CALC_FIX.replace("a + b", "b - a"))
    orch = Orchestrator(store=store, settings=settings)
    job = orch.create_job(repo_path=str(repo), hint="x")
    cmd = f"{sys.executable} check.py"
    orch.run(job, agent=_FakeAgent(ReproSpec(cmd, "check.py"), patch=PatchSpec("fix.patch")))

    f = job.findings[0]
    assert f.fix_verification["status"] == "failed"
    assert f.patch_path is None
    assert "NOT verified" in to_markdown(job)


def test_finding_without_a_fix_says_so(store, settings):
    repo = _calc_repo(store)
    orch = Orchestrator(store=store, settings=settings)
    job = orch.create_job(repo_path=str(repo), hint="x")
    orch.run(job, agent=_FakeAgent(ReproSpec(f"{sys.executable} check.py", "check.py")))
    assert job.findings[0].fix_verification["status"] == "none"
    assert "not proposed" in to_markdown(job)
    assert store.load(job.id).findings[0].fix_verification["status"] == "none"
