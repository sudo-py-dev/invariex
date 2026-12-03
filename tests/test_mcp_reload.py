"""Idle-gated restart: fingerprinting, settle logic, and the server's exit point."""

from __future__ import annotations

import io
import json
import os
import time

from invariex.mcp.reload import RESTART_EXIT, IdleWatcher, fingerprint
from invariex.mcp.server import serve_stdio


def _touch(path, ns):
    os.utime(path, ns=(ns, ns))


def _pkg(tmp_path, files):
    for rel, content in files.items():
        p = tmp_path / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(content)
    return tmp_path


def test_fingerprint_tracks_newest_py_and_ignores_pycache(tmp_path):
    # explicit mtimes: some filesystems round mtimes coarsely
    root = _pkg(tmp_path, {"pkg/a.py": "x = 1\n", "pkg/sub/b.py": "y = 2\n"})
    _touch(root / "pkg" / "a.py", 1_700_000_000_000_000_000)
    _touch(root / "pkg" / "sub" / "b.py", 1_700_000_001_000_000_000)
    fp1 = fingerprint(root)
    assert fp1 == 1_700_000_001_000_000_000
    cache = root / "pkg" / "__pycache__"
    cache.mkdir(exist_ok=True)
    pyc = cache / "a.cpython-313.pyc"
    pyc.write_bytes(b"\0")
    _touch(pyc, 1_800_000_000_000_000_000)
    assert fingerprint(root) == fp1
    (root / "pkg" / "c.py").write_text("z = 3\n")
    _touch(root / "pkg" / "c.py", 1_700_000_002_000_000_000)
    assert fingerprint(root) != fp1


def test_watcher_waits_for_the_fingerprint_to_settle(tmp_path):
    root = _pkg(tmp_path, {"pkg/a.py": "x = 1\n"})
    base = 1_700_000_000_000_000_000
    _touch(root / "pkg" / "a.py", base)

    def add(name, offset):
        # second-sized steps: NTFS rounds mtimes to 100ns, so nanosecond offsets
        # collapse back to the baseline and the change is invisible on Windows
        p = root / "pkg" / name
        p.write_text("y = 2\n")
        _touch(p, base + offset * 1_000_000_000)

    w = IdleWatcher(root, poll=1.0)
    t0 = time.monotonic()
    assert not w.changed(t0)  # first poll, unchanged
    add("b.py", 1)  # upgrade starts writing
    assert not w.changed(t0 + 2.0)  # change seen, not yet settled
    assert w.changed(t0 + 4.0)  # stable for a full interval: restart
    # a tree still being written keeps deferring
    w2 = IdleWatcher(root, poll=1.0)
    add("c.py", 2)
    assert not w2.changed(t0 + 6.0)
    add("d.py", 3)
    assert not w2.changed(t0 + 8.0)  # fingerprint moved again
    assert w2.changed(t0 + 10.0)


def _serve(lines, watch=None):
    out = io.StringIO()
    code = serve_stdio(io.StringIO("\n".join(lines) + "\n"), out, watch=watch)
    return code, [json.loads(ln) for ln in out.getvalue().splitlines()]


class _Changed:
    def changed(self):
        return True


def test_restart_between_messages_never_mid_dispatch():
    # a settled change: the pending request gets an error, no tool runs, exit code 42
    code, out = _serve(
        [
            json.dumps({"jsonrpc": "2.0", "id": 1, "method": "ping"}),
            json.dumps({"jsonrpc": "2.0", "id": 2, "method": "ping"}),
        ],
        watch=_Changed(),
    )
    assert code == RESTART_EXIT
    assert len(out) == 1 and out[0]["id"] == 1
    assert "restarting" in out[0]["error"]["message"]


def test_no_watch_serves_normally():
    code, out = _serve([json.dumps({"jsonrpc": "2.0", "id": 1, "method": "ping"})])
    assert code == 0 and out[0]["result"] == {}


def test_notifications_get_no_error_response_on_restart():
    code, out = _serve(
        [json.dumps({"jsonrpc": "2.0", "method": "notifications/initialized"})],
        watch=_Changed(),
    )
    assert code == RESTART_EXIT and out == []
