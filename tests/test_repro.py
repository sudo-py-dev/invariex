import sys

from invariex.tools.repro import verify_repro


def _py(code: str) -> str:
    return f'{sys.executable} -c "{code}"'


def test_consistent_failure_is_accepted(tmp_path):
    v = verify_repro(str(tmp_path), _py("raise SystemExit('AssertionError: boom')"), runs=3)
    assert v.ok
    assert len(v.runs) == 3


def test_passing_command_is_rejected(tmp_path):
    v = verify_repro(str(tmp_path), _py("pass"))
    assert not v.ok
    assert "passed" in v.reason


def test_flaky_failure_is_rejected(tmp_path):
    state = tmp_path / "n"
    code = (
        "import pathlib,sys;"
        f"p=pathlib.Path(r'{state}');"
        "n=int(p.read_text()) if p.exists() else 0;"
        "p.write_text(str(n+1));"
        "sys.exit('AssertionError: first' if n==0 else 'AssertionError: other')"
    )
    v = verify_repro(str(tmp_path), _py(code), runs=3)
    assert not v.ok
    assert "differs" in v.reason or "non-deterministic" in v.reason


def test_failure_that_only_changes_digits_is_still_deterministic(tmp_path):
    state = tmp_path / "n"
    code = (
        "import pathlib,sys;"
        f"p=pathlib.Path(r'{state}');"
        "n=int(p.read_text()) if p.exists() else 0;"
        "p.write_text(str(n+1));"
        "sys.exit('AssertionError: got %d' % (n+7))"
    )
    assert verify_repro(str(tmp_path), _py(code), runs=3).ok


def test_missing_runner_is_rejected(tmp_path):
    v = verify_repro(str(tmp_path), "definitely-not-a-real-runner --x")
    assert not v.ok
    assert "not installed" in v.reason


def test_timeout_is_rejected(tmp_path):
    v = verify_repro(str(tmp_path), _py("import time; time.sleep(5)"), runs=1, timeout=1)
    assert not v.ok
    assert "timed out" in v.reason


def test_empty_command_is_rejected(tmp_path):
    assert not verify_repro(str(tmp_path), "  ").ok
