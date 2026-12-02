"""mine_invariants inside the real sandbox."""

import pytest

from invariex.sandbox import SandboxPolicy, _probe_bwrap
from invariex.tools import registry

pytestmark = [
    pytest.mark.sandbox,
    pytest.mark.skipif(not _probe_bwrap(), reason="bubblewrap not usable here"),
]

BW = SandboxPolicy(backend="bwrap", timeout=60)


def test_mine_invariants_in_bwrap(tmp_path):
    (tmp_path / "acct.py").write_text(
        "class Acct:\n    def __init__(self):\n        self.bal = 0\n        self.cap = 50\n"
        "    def add(self, n):\n        self.bal += n\n"
        "a = Acct()\nfor n in (1, 2, 3, 4, 5, 6):\n    a.add(n)\n"
    )
    res = registry["mine_invariants"](str(tmp_path), BW).run(command="python3 acct.py")
    assert res.ok, res.content
    assert res.data["verdict"] == "candidates", res.content
    assert any(c["expr"] == "s['cap'] == 50" for c in res.data["candidates"])
