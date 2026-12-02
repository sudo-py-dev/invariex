"""run_isolation records its SQLite transactions inside the real sandbox."""

import pytest

from invariex.sandbox import SandboxPolicy, _probe_bwrap
from invariex.tools import registry

pytestmark = [
    pytest.mark.sandbox,
    pytest.mark.skipif(not _probe_bwrap(), reason="bubblewrap not usable here"),
]

BW = SandboxPolicy(backend="bwrap", timeout=60)


def test_sqlite_pair_in_sandbox(tmp_path):
    tool = registry["run_isolation"](str(tmp_path), BW)
    bad = tool.run(scenario="sqlite_rmw", immediate=False)
    good = tool.run(scenario="sqlite_rmw", immediate=True)
    assert bad.data["ok"] is False and "lost_update" in bad.data["kinds"]
    assert "sandbox" in bad.data["bound"]
    assert good.data["ok"] is True


def test_refuses_without_a_sandbox(tmp_path, monkeypatch):
    monkeypatch.setenv("INVARIEX_SANDBOX", "none")
    monkeypatch.delenv("INVARIEX_ALLOW_UNSANDBOXED", raising=False)
    tool = registry["run_isolation"](str(tmp_path), SandboxPolicy(backend="none"))
    res = tool.run(scenario="sqlite_rmw")
    assert res.ok is False and "refus" in res.content
