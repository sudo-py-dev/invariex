"""run_simulation inside the real sandbox."""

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
FIX = Path(__file__).parent / "fixtures" / "sim"


def test_failing_seed_is_found_and_the_fix_is_clean_in_bwrap(tmp_path):
    for name in ("retry_bug", "retry_fixed"):
        shutil.copy(FIX / f"{name}.py", tmp_path / f"{name}.py")
    tool = registry["run_simulation"](str(tmp_path), BW)
    bad = tool.run(module="retry_bug", seeds=100, drop=0.3, duplicate=0.1)
    assert bad.ok and bad.data["verdict"] == "violation", bad.content
    assert bad.data["replays"] is True and "FAILS ON SEED" in bad.content
    from invariex.agent import Collector

    c = Collector()  # a violation must be collectable as a lead
    c.observe("run_simulation", {"module": "retry_bug"}, True, bad.data)
    assert len(c.leads) == 1
    good = tool.run(module="retry_fixed", seeds=100, drop=0.3, duplicate=0.1)
    assert good.data["verdict"] == "ok", good.content


def test_missing_entry_is_an_error_not_a_pass(tmp_path):
    (tmp_path / "empty.py").write_text("x = 1\n")
    res = registry["run_simulation"](str(tmp_path), BW).run(module="empty")
    assert not res.ok and "entry" in res.content
