from invariex.tools import ANTHROPIC_TOOL_SCHEMAS, Grep, ReadFile, WriteFile, registry
from invariex.tools.lean import LeanBuild, RunCheck
from invariex.tools.repro import RunTest


def test_registry_has_all_tools():
    assert set(registry) == {
        "read_file",
        "grep",
        "write_file",
        "write_lean",
        "lean_build",
        "run_check",
        "run_differential",
        "run_linearizability",
        "run_http_race",
        "run_with_faults",
        "mine_invariants",
        "run_stress",
        "run_simulation",
        "run_crash_points",
        "run_isolation",
        "write_test",
        "run_test",
        "write_patch",
        "find_targets",
        "find_variants",
        "mine_history",
        "run_tlc",
        "run_z3",
        "scaffold_repro",
        "check_model_sanity",
    }


def test_schemas_refresh_matches_registry():
    schemas = ANTHROPIC_TOOL_SCHEMAS.refresh()
    names = {s["name"] for s in schemas}
    assert names == set(registry)
    for s in schemas:
        assert "input_schema" in s and "description" in s


def test_read_write_grep_roundtrip(tmp_path):
    (tmp_path / "a.txt").write_text("alpha\nbeta\ngamma\n")
    rf = ReadFile(str(tmp_path))
    res = rf.run(path="a.txt", start=2, end=2)
    assert "beta" in res.content and res.ok

    wf = WriteFile(str(tmp_path))
    assert wf.run(path="sub/b.txt", content="hi").ok
    assert (tmp_path / "sub" / "b.txt").read_text() == "hi"

    g = Grep(str(tmp_path))
    hit = g.run(pattern=r"gam+a")
    assert "a.txt" in hit.content


def test_path_escape_is_refused(tmp_path):
    rf = ReadFile(str(tmp_path))
    res = rf.run(path="../../etc/passwd")
    assert res.ok is False
    assert "escape" in res.content or "cannot read" in res.content


def test_grep_bad_regex(tmp_path):
    g = Grep(str(tmp_path))
    assert g.run(pattern="(").ok is False


def test_run_check_finds_counterexample(tmp_path):
    rc = RunCheck(str(tmp_path))
    res = rc.run(spec_module="invariex.specs.lost_update")
    assert res.ok is True  # the tool ran
    assert res.data["ok"] is False  # the model has a counterexample
    assert "trace" in res.data


def test_run_check_bad_module(tmp_path):
    rc = RunCheck(str(tmp_path))
    assert rc.run(spec_module="invariex.specs.nope").ok is False


def test_lean_build_without_toolchain_degrades(tmp_path):
    res = LeanBuild(str(tmp_path)).run()
    # Lean is not installed in CI; the tool must say so, not crash.
    if res.data is not None and res.data.get("lean_available") is False:
        assert "not installed" in res.content


def test_lean_build_reports_skipped_when_missing(tmp_path, monkeypatch):
    monkeypatch.setattr("invariex.tools.lean.lean_available", lambda: False)
    res = LeanBuild(str(tmp_path)).run()
    assert res.ok is False
    assert res.content.startswith("SKIPPED:")
    assert res.data["skipped"] is True
    assert res.data["reason"] == "lean not installed"
    assert res.data["fallback"] == "python checker"


def test_run_test_missing_runner(tmp_path):
    res = RunTest(str(tmp_path)).run(command="definitely-not-a-real-binary-xyz --go")
    assert res.ok is False
    assert res.data.get("runner_available") is False
