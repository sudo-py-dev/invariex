from invariex.models import Candidate, Finding, ImpactClass, Job, Phase, Severity
from invariex.serialize import job_from_dict, job_to_dict


def _rich_job():
    job = Job(repo_path="/r", repo_sha="abc", hint="h", target_modules=["m"], budget_calls=10)
    job.calls_used = 3
    job.iteration = 2
    job.candidates.append(
        Candidate(
            target="m",
            phase=Phase.DONE,
            description="race",
            counterexample={"ok": False, "trace": [{"thread": 0, "op": "w", "state": {}}]},
            proven=True,
            repro_test_path="/r/.invariex/repro/x.json",
            impact=ImpactClass.DATA_LOSS,
            reachable_from_public_api=True,
        )
    )
    job.findings.append(
        Finding(
            candidate_id=job.candidates[0].id,
            target="m",
            description="race",
            severity=Severity.CRITICAL,
            impact=ImpactClass.DATA_LOSS,
            repro_test_path="/r/.invariex/repro/x.json",
            patch_path=None,
            bound="N<=2",
            source_file="m",
            source_line=5,
        )
    )
    return job


def test_job_roundtrip_is_lossless():
    job = _rich_job()
    clone = job_from_dict(job_to_dict(job))
    assert clone.id == job.id
    assert clone.calls_used == 3 and clone.iteration == 2
    assert len(clone.candidates) == 1 and len(clone.findings) == 1
    c = clone.candidates[0]
    assert c.phase is Phase.DONE
    assert c.impact is ImpactClass.DATA_LOSS
    assert c.proven is True
    assert c.counterexample["trace"][0]["op"] == "w"
    f = clone.findings[0]
    assert f.severity is Severity.CRITICAL
    assert f.source_line == 5


def test_candidate_severity_is_derived_not_stored():
    c = Candidate(impact=ImpactClass.DATA_LOSS, reachable_from_public_api=True)
    assert c.severity is Severity.CRITICAL
    assert c.to_dict()["severity"] == "critical"
