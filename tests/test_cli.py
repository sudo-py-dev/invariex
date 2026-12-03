import pytest

from invariex.cli import main


def test_check_returns_1_on_counterexample(capsys):
    rc = main(["check", "toctou"])
    assert rc == 1
    assert "COUNTEREXAMPLE" in capsys.readouterr().out


def test_check_bad_spec_returns_2(capsys):
    assert main(["check", "invariex.specs.nope"]) == 2


def test_specs_lists_builtins(capsys):
    assert main(["specs"]) == 0
    out = capsys.readouterr().out
    assert "toctou" in out and "lost_update" in out


def test_scan_without_key_or_spec_refuses(tmp_path, capsys, monkeypatch):
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    rc = main(
        [
            "--db",
            str(tmp_path / "state.db"),
            "scan",
            str(tmp_path),
            "--out",
            str(tmp_path / "out"),
        ]
    )
    assert rc == 2
    err = capsys.readouterr().err
    assert "ANTHROPIC_API_KEY" in err
    assert "--spec" in err
    assert "Refusing" in err


def test_scan_dry_run_report_names_no_model(tmp_path, capsys, monkeypatch):
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    db = tmp_path / "state.db"
    rc = main(
        [
            "--db",
            str(db),
            "scan",
            str(tmp_path),
            "--hint",
            "double charge",
            "--spec",
            "invariex.specs.lease_double_charge",
            "--out",
            str(tmp_path / "out"),
        ]
    )
    assert rc == 0
    md = (tmp_path / "out" / "invariex-report.md").read_text()
    assert "none (offline dry-run agent)" in md
    assert "claude-opus" not in md


def test_scan_dry_run_reports_lead_not_finding(tmp_path, capsys):
    db = tmp_path / "state.db"
    rc = main(
        [
            "--db",
            str(db),
            "scan",
            str(tmp_path),
            "--hint",
            "double charge",
            "--spec",
            "invariex.specs.lease_double_charge",
            "--out",
            str(tmp_path / "out"),
        ]
    )
    assert rc == 0  # a model-only lead is not a finding, so no failure exit
    out = capsys.readouterr().out
    assert "proven findings: 0" in out
    assert "unproven leads: 1" in out
    assert (tmp_path / "out" / "invariex.sarif").exists()


def test_jobs_lists_after_scan(tmp_path, capsys):
    db = tmp_path / "state.db"
    main(["--db", str(db), "scan", str(tmp_path), "--spec", "invariex.specs.lost_update"])
    capsys.readouterr()
    assert main(["--db", str(db), "jobs"]) == 0
    assert capsys.readouterr().out.strip()


def test_report_unknown_job(tmp_path, capsys):
    db = tmp_path / "state.db"
    assert main(["--db", str(db), "report", "job_missing"]) == 2


def test_no_subcommand_errors():
    with pytest.raises(SystemExit):
        main([])
