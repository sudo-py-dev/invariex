"""Replay records on leads and the finished tests rendered from them."""

from __future__ import annotations

import ast
import os
import subprocess
import sys
from pathlib import Path

import pytest

from invariex.agent import Collector
from invariex.replay import build_replay, render_replay
from invariex.tools import registry

ROOT = str(Path(__file__).resolve().parent.parent)

HARNESS = """
import threading


class Counter:
    def __init__(self):
        self.n = 0
        self._lock = threading.Lock()

    def incr(self):
        v = self.n
        {sleep}
        self.n = v + 1
        return self.n


def make():
    return Counter()


def apply(obj, op, args):
    return getattr(obj, op)(*(args or []))


def generate(rng):
    return [[["incr", []] for _ in range(3)] for _ in range(3)]
"""


def _run_test(tmp_path, src):
    (tmp_path / "test_replay_x.py").write_text(src)
    env = {**os.environ, "PYTHONPATH": os.pathsep.join([str(ROOT), str(tmp_path)])}
    return subprocess.run(
        [sys.executable, "-m", "pytest", "-q", "-x", "-p", "no:cacheprovider", "test_replay_x.py"],
        cwd=tmp_path,
        capture_output=True,
        text=True,
        env=env,
        timeout=120,
    )


def _lin_replay(module="racy"):
    return {
        "kind": "linearizability",
        "exact": False,
        "module": module,
        "seed": 1,
        "plan": [[["incr", []]] * 2] * 3,
        "history": [],
        "attempts": 300,
    }


def test_linearizability_replay_fails_on_the_race_and_passes_on_the_fix(tmp_path):
    sc = render_replay(_lin_replay("racy"), "lost update")
    ast.parse(sc.source)
    assert "TODO" not in sc.source and "NOT exact" in sc.notes
    (tmp_path / "racy.py").write_text(HARNESS.format(sleep="import time; time.sleep(0.0005)"))
    bad = _run_test(tmp_path, sc.source)
    assert bad.returncode != 0 and "not linearizable on attempt" in bad.stdout, (
        bad.stdout[-600:] + bad.stderr[-600:]
    )
    fixed = HARNESS.format(sleep="pass").replace(
        "        v = self.n\n        pass\n        self.n = v + 1\n        return self.n",
        "        with self._lock:\n            self.n += 1\n            return self.n",
    )
    (tmp_path / "fixed.py").write_text(fixed)
    good = _run_test(tmp_path, render_replay(_lin_replay("fixed"), "lost update").source)
    assert good.returncode == 0, good.stdout[-600:]


def test_build_replay_only_for_replayable_violations():
    lin = {"status": "violation", "seed": 4, "minimal_plan": [[["a", []]]], "trace": []}
    r = build_replay("run_linearizability", {"module": "m"}, lin)
    assert r["kind"] == "linearizability" and r["plan"] == [[["a", []]]] and r["exact"] is False
    assert build_replay("run_linearizability", {"module": "m"}, {"status": "linearizable"}) is None
    assert build_replay("run_check", {}, {"ok": False}) is None
    sim = {"verdict": "violation", "seed": 9}
    r = build_replay("run_simulation", {"module": "m", "drop": 0.3}, sim)
    assert r["seed"] == 9 and r["exact"] is True and r["net"] == {"drop": 0.3}
    crash = {"verdict": "violation", "op_log": "{}", "prefix": 2, "dropped": [1], "state": "s"}
    assert build_replay("run_crash_points", {"recovery": "true"}, crash)["dropped"] == [1]


def test_collector_keeps_the_replay_on_the_lead():
    c = Collector()
    data = {
        "ok": False,
        "status": "violation",
        "seed": 3,
        "trace": [{"thread": 0, "op": "incr", "kind": "op"}],
        "minimal_plan": [[["incr", []]]],
    }
    c.observe("run_linearizability", {"module": "racy"}, True, data)
    (lead,) = c.leads
    assert lead.counterexample["replay"]["seed"] == 3
    assert "replay" not in data  # the tool's own result is not mutated


def test_render_rejects_unknown_kind():
    with pytest.raises(ValueError):
        render_replay({"kind": "nope"}, "x")


def test_scaffold_repro_takes_a_replay_or_language_and_trace(tmp_path):
    tool = registry["scaffold_repro"](str(tmp_path))
    res = tool.run(name="lost update", replay=_lin_replay())
    assert res.ok and "test_replay_lost_update.py" in res.data["path"]
    assert not tool.run(name="x").ok  # neither replay nor language+trace
    old = tool.run(name="x", language="python", trace=[{"thread": 0, "op": "a", "kind": "op"}])
    assert old.ok and "TODO" in old.data["source"]  # the turnstile scaffold is unchanged


def test_simulation_replay_is_exact():
    pytest.importorskip("invariex.simulation")
    fixture = Path(__file__).parent / "fixtures" / "sim"
    if not (fixture / "retry_bug.py").exists():
        pytest.skip("simulation fixtures not present")
    from invariex.simulation import explore

    sys.path.insert(0, str(fixture))
    try:
        import retry_bug

        net = {"drop": 0.3, "duplicate": 0.1}
        rep = explore(retry_bug.main, seeds=100, check=retry_bug.CHECK, **net)
        r = build_replay(
            "run_simulation", {"module": "retry_bug", **net}, {"verdict": "violation", **rep}
        )
    finally:
        sys.path.remove(str(fixture))
    src = render_replay(r, "retry").source
    import shutil

    work = Path(ROOT) / ".replay_tmp"
    work.mkdir(exist_ok=True)
    try:
        shutil.copy(fixture / "retry_bug.py", work / "retry_bug.py")
        out = _run_test(work, src)
    finally:
        shutil.rmtree(work, ignore_errors=True)
    assert out.returncode != 0 and "seed" in out.stdout


def test_crash_replay_is_exact(tmp_path):
    pytest.importorskip("invariex.crashpoints")
    import shutil

    from invariex.crashpoints import check_crashes

    fixtures = Path(__file__).parent / "fixtures" / "crash"
    if sys.platform == "win32" or not (fixtures / "rename_nosync.py").exists():
        pytest.skip("crash fixtures need POSIX and the crash tool")
    repo = tmp_path / "repo"
    repo.mkdir()
    for f in ("rename_nosync.py", "recover.py"):
        shutil.copy(fixtures / f, repo / f)
    (repo / "data.txt").write_text("version-1 complete payload\n")
    cfg = {"workload": "rename_nosync.py", "recovery": f"{sys.executable} recover.py"}
    rep = check_crashes(cfg, str(repo))
    assert rep["verdict"] == "violation"
    r = build_replay("run_crash_points", {"recovery": cfg["recovery"]}, rep)
    src = render_replay(r, "rename").source
    bad = _run_test(repo, src)
    assert bad.returncode != 0 and "recovery failed" in bad.stdout, bad.stdout[-500:]
    # With every op persisted the same replay recovers: the failure is the saved state.
    r["dropped"] = []
    r["prefix"] = len(r["op_log"].splitlines())
    ok = _run_test(repo, render_replay(r, "rename").source)
    assert ok.returncode == 0, ok.stdout[-500:]
