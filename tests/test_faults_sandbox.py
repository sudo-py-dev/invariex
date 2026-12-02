"""run_with_faults inside the real sandbox: supervisor and code share its namespaces."""

import pytest

from invariex.sandbox import SandboxPolicy, _probe_bwrap
from invariex.tools import registry

pytestmark = [
    pytest.mark.sandbox,
    pytest.mark.skipif(not _probe_bwrap(), reason="bubblewrap not usable here"),
]

BW = SandboxPolicy(backend="bwrap", timeout=60)

PROG = """
import os
fd = os.open("data.bin", os.O_WRONLY | os.O_CREAT | os.O_TRUNC)
os.write(fd, b"important")
try:
    os.fsync(fd)
except OSError:
    pass
os.close(fd)
print("saved")
"""


def test_fsync_fault_in_bwrap_is_caught_or_reported_unavailable(tmp_path):
    (tmp_path / "prog.py").write_text(PROG)
    res = registry["run_with_faults"](str(tmp_path), BW).run(
        command="python3 prog.py", faults=[{"syscall": "fsync", "errno": "EIO"}]
    )
    assert res.ok, res.content
    if res.data["verdict"] == "unavailable":
        # Some kernels or containers refuse a user-notify filter inside bwrap's own filter.
        # That must be said plainly, never reported as a clean run.
        assert "Nothing was injected" in res.content
        pytest.skip(f"user-notify not usable inside bwrap here: {res.data['reason']}")
    assert res.data["verdict"] == "violation", res.content
    assert res.data["fired"][0]["path"].endswith("data.bin")
