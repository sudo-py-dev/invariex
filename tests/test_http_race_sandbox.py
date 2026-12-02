"""run_http_race with the target server inside the real sandbox (loopback only)."""

import pytest

from invariex.sandbox import SandboxPolicy, _probe_bwrap
from invariex.tools import registry

pytestmark = [
    pytest.mark.sandbox,
    pytest.mark.skipif(not _probe_bwrap(), reason="bubblewrap not usable here"),
]

BW = SandboxPolicy(backend="bwrap", timeout=60)

_APP = """
import json, sys, threading, time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

LOCKED = {locked}
lock = threading.Lock()
state = {{"used": 0}}

def redeem():
    if state["used"] == 0:
        time.sleep(0.01)
        state["used"] = 1
        return 200
    return 409

class H(BaseHTTPRequestHandler):
    def do_POST(self):
        if self.path == "/reset":
            state["used"] = 0
            code = 200
        elif LOCKED:
            with lock:
                code = redeem()
        else:
            code = redeem()
        out = b'{{"ok": true}}'
        self.send_response(code)
        self.send_header("Content-Length", str(len(out)))
        self.end_headers()
        self.wfile.write(out)
    def log_message(self, *a):
        pass

ThreadingHTTPServer(("127.0.0.1", int(sys.argv[1])), H).serve_forever()
"""


def _run(tmp_path, locked):
    (tmp_path / "app.py").write_text(_APP.format(locked=locked))
    return registry["run_http_race"](str(tmp_path), BW).run(
        requests=[{"method": "POST", "path": "/redeem", "count": 8}],
        server_command="python3 app.py {port}",
        reset={"method": "POST", "path": "/reset"},
        max_success={"max": 1, "status": [200]},
        rounds=5,
    )


def test_server_runs_in_the_sandbox_and_unlocked_handler_is_caught(tmp_path):
    res = _run(tmp_path, False)
    assert res.ok and res.data["status"] == "violation", res.content


def test_locked_handler_passes_in_the_sandbox(tmp_path):
    res = _run(tmp_path, True)
    assert res.ok and res.data["status"] == "no_violation", res.content
