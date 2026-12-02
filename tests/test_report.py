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
