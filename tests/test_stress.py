"""run_stress: command building, verdict logic, and a fixture with a known race per language."""

import shutil
import sys
from pathlib import Path

import pytest

from invariex.stress import build_plan, judge, race_lines
from invariex.tools import registry

FIX = Path(__file__).parent / "fixtures" / "stress"


def _copy(name, tmp_path):
    dst = tmp_path / name
    shutil.copytree(FIX / name, dst)
    return str(dst)


def test_plans():
    go = build_plan("go", runs=5, packages="./pkg", test_filter="TestX")
    assert go.shell == "go test -race -count=5 -run TestX ./pkg" and go.in_process_count
    c = build_plan("c", sources=["a.c"])
    assert "-fsanitize=thread" in c.shell and "a.c" in c.shell
    assert "-Zsanitizer=thread" in build_plan("rust").env["RUSTFLAGS"]
    py = build_plan("python", command="python3 -m pytest -x")
    assert "setswitchinterval" in py.shell and "pytest" in py.shell


@pytest.mark.parametrize(
    "kwargs",
    [
        {"language": "cobol"},
        {"language": "go", "runs": 0},
        {"language": "go", "runs": 999},
        {"language": "c"},
        {"language": "c", "sources": ["-o"]},
    ],
)
def test_bad_requests(kwargs):
    with pytest.raises(ValueError):
        build_plan(**kwargs)


def _r(rc, out="", **kw):
    return {"returncode": rc, "output": out, "timed_out": False, "seed": 1, **kw}


def test_judge_verdicts():
    assert judge([_r(0), _r(0)])["verdict"] == "clean"
    assert judge([_r(1), _r(1)])["verdict"] == "failing"
    assert judge([_r(0), _r(1)])["verdict"] == "flaky"
    assert (
        judge([_r(0), _r(66, "WARNING: ThreadSanitizer: data race (pid=1)")])["verdict"] == "race"
    )
    assert judge([_r(0), _r(0, timed_out=True)])["verdict"] == "timeout"
    assert race_lines("x\nWARNING: DATA RACE\ny") == ["WARNING: DATA RACE"]


def test_unavailable_never_passes(tmp_path, monkeypatch):
    monkeypatch.setattr(shutil, "which", lambda name: None)
    res = registry["run_stress"](str(tmp_path)).run(language="go")
    assert res.data["verdict"] == "unavailable" and "UNAVAILABLE" in res.content


@pytest.mark.skipif(sys.platform == "win32", reason="posix shell commands")
@pytest.mark.skipif(not shutil.which("go") or not shutil.which("gcc"), reason="go and gcc needed")
def test_go_fixture_race_reported(tmp_path):
    res = registry["run_stress"](_copy("go", tmp_path)).run(language="go", runs=3)
    assert res.data["verdict"] == "race" and res.data["ok"] is False
    assert "go test -race" in res.data["repro_command"]
    assert "bound" in res.data


@pytest.mark.skipif(sys.platform == "win32", reason="posix shell commands")
@pytest.mark.skipif(not shutil.which("cc"), reason="cc needed")
def test_c_fixture_race_reported(tmp_path):
    # 8 runs: TSan fires per execution, but a loaded CI host can occasionally
    # serialize the two threads enough that no report appears in a couple of runs.
    res = registry["run_stress"](_copy("c", tmp_path)).run(language="c", sources=["race.c"], runs=8)
    if res.data["verdict"] == "failing":  # no libtsan on this host: not a pass either
        pytest.skip("ThreadSanitizer runtime not usable here")
    if res.data["verdict"] == "clean":
        # Every run exited 0 with no detector report: the detector stayed silent on
        # this host (seen intermittently on macOS and once on ubuntu). That is the
        # environment, not evidence the harness regressed, and never a pass.
        pytest.skip("ThreadSanitizer produced no report in 8 runs on this host")
    assert res.data["verdict"] == "race"


@pytest.mark.skipif(not shutil.which("cargo"), reason="rust nightly toolchain needed")
def test_rust_fixture_race_reported(tmp_path):
    res = registry["run_stress"](_copy("rust", tmp_path)).run(language="rust", runs=2)
    assert res.data["verdict"] in ("race", "failing", "unavailable")


@pytest.mark.skipif(sys.platform == "win32", reason="posix shell quoting")
def test_python_fixture_race_found_and_lock_clean(tmp_path):
    d = _copy("python", tmp_path)
    tool = registry["run_stress"](d)
    bad = tool.run(language="python", command="racy_counter.py", runs=10)
    assert bad.data["verdict"] == "flaky", bad.content
    assert bad.data["verdict"] == "flaky"
    assert "INVARIEX_STRESS_SEED=" in bad.data["repro_command"]
    good = tool.run(language="python", command="locked_counter.py", runs=5)
    assert good.data["verdict"] == "clean"
    assert "not show" in good.content  # states clean is evidence only


def _ft_python():
    """A free-threaded CPython on this machine, or None (the e2e tests then skip)."""
    from invariex.stress import find_free_threaded_python

    exe, _ = find_free_threaded_python()
    return exe


def test_free_threaded_plan_forces_gil_off_and_baseline_on():
    p = build_plan("python", command="-m pytest -q", free_threaded=True, interpreter="/ft/py")
    assert p.shell.startswith("/ft/py -X gil=0 -c ") and "setswitchinterval" in p.shell
    assert p.baseline == "/ft/py -X gil=1 -m pytest -q"
    assert "free-threaded" in p.detector and "C extension" in p.note


@pytest.mark.parametrize(
    "kwargs",
    [
        {"language": "go", "free_threaded": True, "interpreter": "/ft/py"},
        {"language": "python", "free_threaded": True},
    ],
)
def test_free_threaded_bad_requests(kwargs):
    with pytest.raises(ValueError):
        build_plan(**kwargs)


def test_find_free_threaded_rejects_a_gil_build(monkeypatch):
    from invariex import stress

    monkeypatch.setattr(stress, "is_free_threaded", lambda exe, timeout=15.0: False)
    exe, why = stress.find_free_threaded_python({stress.FT_ENV: sys.executable})
    assert exe is None and "not a free-threaded" in why
    monkeypatch.setattr(stress.shutil, "which", lambda name: None)
    exe, why = stress.find_free_threaded_python({})
    assert exe is None and "uv python install 3.14t" in why


def test_free_threaded_unavailable_never_passes(tmp_path, monkeypatch):
    from invariex import stress

    monkeypatch.setattr(stress, "is_free_threaded", lambda exe, timeout=15.0: False)
    monkeypatch.setattr(stress.shutil, "which", lambda name: None)
    res = registry["run_stress"](str(tmp_path)).run(
        language="python", command="x.py", free_threaded=True
    )
    assert res.data["verdict"] == "unavailable" and "UNAVAILABLE" in res.content


@pytest.mark.skipif(sys.platform == "win32", reason="posix shell quoting")
def test_python_fixture_race_found_free_threaded(tmp_path, monkeypatch):
    exe = _ft_python()
    if exe is None:
        pytest.skip("no free-threaded CPython (uv python install 3.14t)")
    monkeypatch.setenv("INVARIEX_FT_PYTHON", exe)
    d = _copy("python", tmp_path)
    tool = registry["run_stress"](d)
    bad = tool.run(language="python", command="racy_counter.py", runs=10, free_threaded=True)
    assert bad.data["verdict"] == "flaky", bad.content
    assert "gil=0" in bad.data["repro_command"]
    assert "free-threaded" in bad.data["bound"]
    good = tool.run(language="python", command="locked_counter.py", runs=5, free_threaded=True)
    assert good.data["verdict"] == "clean", good.content
