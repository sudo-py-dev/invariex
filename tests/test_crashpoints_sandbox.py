"""run_crash_points inside the real sandbox: workload and recovery both run there."""

import shutil
from pathlib import Path

import pytest

from invariex.sandbox import SandboxPolicy, _probe_bwrap
from invariex.tools import registry

pytestmark = [
    pytest.mark.sandbox,
    pytest.mark.skipif(not _probe_bwrap(), reason="bubblewrap not usable here"),
]

BW = SandboxPolicy(backend="bwrap", timeout=90)
FIX = Path(__file__).parent / "fixtures" / "crash"


def _repo(tmp_path, script):
    shutil.copy(FIX / script, tmp_path / script)
    shutil.copy(FIX / "recover.py", tmp_path / "recover.py")
    (tmp_path / "data.txt").write_text("version-1 complete payload\n")


def test_rename_without_fsync_is_caught_in_bwrap(tmp_path):
    _repo(tmp_path, "rename_nosync.py")
    res = registry["run_crash_points"](str(tmp_path), BW).run(
        workload="rename_nosync.py", recovery="python3 recover.py"
    )
    assert res.ok and res.data["verdict"] == "violation", res.content
    assert "RECOVERY BROKEN" in res.content and "crash states tried" in res.data["bound"]
    # A violation must be collectable as a lead, which needs a trace and carries the replay.
    from invariex.agent import Collector

    c = Collector()
    c.observe("run_crash_points", {"recovery": "python3 recover.py"}, True, res.data)
    assert len(c.leads) == 1 and c.leads[0].counterexample["op_log"]


def test_synced_version_is_recovered_in_bwrap(tmp_path):
    _repo(tmp_path, "rename_synced.py")
    res = registry["run_crash_points"](str(tmp_path), BW).run(
        workload="rename_synced.py", recovery="python3 recover.py"
    )
    assert res.data["verdict"] == "ok", res.content
