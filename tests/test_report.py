import json

from invariex.models import Finding, ImpactClass, Job, Severity
from invariex.report import to_markdown, to_sarif, write_reports


def _job_with_finding():
    job = Job(repo_path="/r", hint="double charge")
    job.findings.append(
        Finding(
            candidate_id="cand_1",
            target="lease",
            description="double charge",
            severity=Severity.CRITICAL,
            impact=ImpactClass.DOUBLE_CHARGE,
            repro_test_path="/r/.invariex/repro/cand_1.json",
            patch_path=None,
            bound="N<=2 threads",
            source_file="lease.rs",
            source_line=12,
        )
    )
    return job


def test_sarif_empty_job_has_no_results():
    sarif = to_sarif(Job(repo_path="/r"))
    assert sarif["version"] == "2.1.0"
    assert sarif["runs"][0]["results"] == []


def test_sarif_maps_severity_to_level():
    sarif = to_sarif(_job_with_finding())
    result = sarif["runs"][0]["results"][0]
    assert result["level"] == "error"
    assert result["ruleId"] == "invariex/double_charge"
    assert result["locations"][0]["physicalLocation"]["region"]["startLine"] == 12
    assert sarif["runs"][0]["tool"]["driver"]["rules"]  # rule registered


def test_markdown_without_findings_is_explicit():
    md = to_markdown(Job(repo_path="/r"))
    assert "No proven bugs" in md


def test_markdown_with_finding_states_bound_and_repro():
    md = to_markdown(_job_with_finding())
    assert "[CRITICAL]" in md
    assert "N<=2 threads" in md
    assert "cand_1.json" in md


def test_write_reports_emits_both_files(tmp_path):
    paths = write_reports(_job_with_finding(), tmp_path / "out")
    sarif = json.loads(open(paths["sarif"]).read())
    assert sarif["runs"][0]["results"]
    assert "invariex report" in open(paths["markdown"]).read()


def _traced_job():
    job = _job_with_finding()
    f = job.findings[0]
    f.trace = [
        {"thread": 0, "op": "read", "kind": "op"},
        {"thread": -1, "op": "leader_change", "kind": "fault"},
        {"thread": 1, "op": "write", "kind": "op"},
    ]
    f.schedule = "T0:read -> !leader_change -> T1:write"
    f.repro_command = "cargo test --test repro"
    f.fix_verification = {"status": "verified", "repro_runs_passing": 3}
    f.patch_path = ".invariex/fix.patch"
    job.calls_used = 4
    return job


def test_markdown_has_summary_schedule_and_reproduce():
    md = to_markdown(_traced_job())
    assert "## Summary" in md and "Fixes verified (fail -> pass) | 1/1" in md
    assert "1. thread 0: `read`" in md and "environment: `leader_change`" in md
    assert "```sh\ncargo test --test repro\n```" in md
    assert "git apply .invariex/fix.patch" in md


def test_sarif_has_fingerprint_code_flow_and_statuses():
    sarif = to_sarif(_traced_job())
    run = sarif["runs"][0]
    r = run["results"][0]
    assert len(r["partialFingerprints"]["invariex/v1"]) == 32
    assert len(r["codeFlows"][0]["threadFlows"][0]["locations"]) == 3
    assert r["properties"]["fix_verification"] == "verified"
    assert run["invocations"][0]["executionSuccessful"] is False  # job.status is "created"
    assert (
        to_sarif(_traced_job())["runs"][0]["results"][0]["partialFingerprints"]
        == r["partialFingerprints"]
    )


def test_finding_roundtrips_schedule():
    from invariex.serialize import job_from_dict, job_to_dict

    job = job_from_dict(job_to_dict(_traced_job()))
    assert job.findings[0].schedule.startswith("T0:read") and len(job.findings[0].trace) == 3


def test_codehawk_export_shape_and_unproven_leads(tmp_path):
    from invariex.models import Candidate
    from invariex.report import to_codehawk

    job = _traced_job()
    lead = Candidate(target="other.rs", counterexample={"ok": False}, description="maybe")
    lead.proof_note = "reproduction timed out"
    job.status = "failed"
    job.candidates.append(lead)
    out = to_codehawk(job)
    f = out["findings"][0]
    assert f["id"] == "INV-001" and f["category"] == "concurrency" and f["confidence"] == "high"
    assert f["severity"] == "critical" and f["scoreDeduction"] == 25
    assert f["file"] == "lease.rs" and f["line"] == 12 and f["candidates"] == []
    assert "T0:read -> !leader_change -> T1:write" in f["description"]
    assert "cargo test --test repro" in f["description"] and "git apply" in f["fix"]
    assert "exploit" not in f  # quality-track shape
    assert any("other.rs" in n for n in out["notes"])  # leads are notes, not findings
    assert any("reproduction timed out" in n for n in out["notes"])
    assert any("failed" in n and "incomplete" in n for n in out["notes"])
    assert len(out["findings"]) == 1


def test_write_reports_emits_codehawk_file(tmp_path):
    import json

    paths = write_reports(_traced_job(), tmp_path)
    assert json.loads(open(paths["codehawk"]).read())["findings"]
