import json
import shlex
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

from invariex.httprace import (
    RefusedHost,
    build_request,
    local_address,
    parse_response,
    race,
    run_rounds,
    validate_config,
)
from invariex.tools import registry

flask = pytest.importorskip("flask")

_APP = """
import sys, threading, time
from flask import Flask, jsonify

LOCKED = {locked}
app = Flask(__name__)
lock = threading.Lock()
state = {{"used": 0, "balance": 100}}

def _redeem():
    if state["used"] == 0:
        time.sleep(0.01)  # the window between check and act
        state["used"] = 1
        return jsonify(ok=True), 200
    return jsonify(ok=False), 409

@app.post("/redeem")
def redeem():
    if LOCKED:
        with lock:
            return _redeem()
    return _redeem()

def _withdraw():
    if state["balance"] >= 80:
        time.sleep(0.01)
        state["balance"] -= 80
        return jsonify(ok=True)
    return jsonify(ok=False), 402

@app.post("/withdraw")
def withdraw():
    if LOCKED:
        with lock:
            return _withdraw()
    return _withdraw()

@app.post("/reset")
def reset():
    state.update(used=0, balance=100)
    return jsonify(ok=True)

@app.get("/state")
def get_state():
    return jsonify(state)

app.run(host="127.0.0.1", port=int(sys.argv[1]), threaded=True)
"""


def _app(tmp_path, locked):
    (tmp_path / "app.py").write_text(_APP.format(locked=locked))
    return f"{shlex.quote(sys.executable)} app.py {{port}}"


REDEEM = [{"method": "POST", "path": "/redeem", "count": 8}]
RESET = {"method": "POST", "path": "/reset"}


def _run(tmp_path, locked, **kw):
    args = {
        "requests": REDEEM,
        "server_command": _app(tmp_path, locked),
        "reset": RESET,
        "rounds": 5,
        "startup_timeout": 90,
        **kw,
    }
    return registry["run_http_race"](str(tmp_path)).run(**args)


def test_unlocked_coupon_redeem_is_caught(tmp_path):
    res = _run(tmp_path, False, max_success={"max": 1, "status": [200]})
    assert res.ok and res.data["status"] == "violation", res.content
    assert res.data["ok"] is False and res.data["trace"] and res.data["bound"]
    assert "at most 1 may succeed" in res.data["violated"]
    assert "last-byte sync" in res.data["bound"] and "spread" in res.data["bound"]
    json.dumps(res.data)


def test_locked_coupon_redeem_passes(tmp_path):
    res = _run(tmp_path, True, max_success={"max": 1, "status": [200]})
    assert res.ok and res.data["status"] == "no_violation", res.content
    assert "Evidence, not proof" in res.content


def test_balance_conservation_via_state_check(tmp_path):
    kw = {
        "requests": [{"method": "POST", "path": "/withdraw", "count": 6}],
        "state": {"path": "/state"},
        "state_checks": [{"path": "balance", "op": ">=", "value": 0}],
    }
    bad = _run(tmp_path, False, **kw)
    assert bad.data["status"] == "violation", bad.content
    assert "balance is" in bad.data["violated"]
    good = _run(tmp_path, True, **kw)
    assert good.data["status"] == "no_violation", good.content


_LIN_SPEC = """
def init():
    return False

def step(used, op, args):
    if used:
        return True, {"status": 409, "body": {"ok": False}}
    return True, {"status": 200, "body": {"ok": True}}

def generate(rng):
    return [[["POST /redeem", None]]]
"""


def test_linearizability_check_of_the_responses(tmp_path):
    (tmp_path / "lin_coupon.py").write_text(_LIN_SPEC)
    bad = _run(tmp_path, False, module="lin_coupon")
    assert bad.data["status"] == "violation", bad.content
    assert "NOT LINEARIZABLE" in bad.content
    good = _run(tmp_path, True, module="lin_coupon")
    assert good.data["status"] == "no_violation", good.content


# Safety: local only, and no header or request splitting.


@pytest.mark.parametrize(
    "host",
    [
        "example.com",
        "10.0.0.5",
        "192.168.1.10",
        "169.254.169.254",
        "0.0.0.0",
        "8.8.8.8",
        "localhost.evil.com",
        "127.0.0.1.evil.com",
        "::ffff:10.0.0.1",
        "",
    ],
)
def test_non_local_hosts_are_refused(host, tmp_path):
    with pytest.raises(RefusedHost):
        local_address(host)
    res = registry["run_http_race"](str(tmp_path)).run(
        requests=[{"path": "/"}], host=host, port=80, max_success={"max": 1}
    )
    assert not res.ok and "refusing host" in res.content


@pytest.mark.parametrize("host", ["localhost", "127.0.0.1", "127.0.0.2", "::1", "[::1]"])
def test_loopback_hosts_are_accepted(host):
    assert local_address(host)


def test_refusal_happens_before_any_connection(tmp_path, monkeypatch):
    import socket

    def boom(*a, **k):
        raise AssertionError("connected")

    monkeypatch.setattr(socket.socket, "connect", boom)
    res = registry["run_http_race"](str(tmp_path)).run(
        requests=[{"path": "/"}], host="10.1.2.3", port=80, max_success={"max": 1}
    )
    assert not res.ok


@pytest.mark.parametrize(
    "spec",
    [
        {"path": "/a\r\nX: y"},
        {"path": "http://evil.example/"},
        {"path": "/a b"},
        {"path": "/", "headers": {"X-A": "b\r\nInjected: 1"}},
        {"path": "/", "headers": {"Bad Name": "b"}},
        {"path": "/", "method": "GET / HTTP/1.1\r\nX:"},
    ],
)
def test_request_splitting_is_refused(spec):
    with pytest.raises(ValueError):
        build_request(spec, "127.0.0.1", 80)


def test_limits_are_enforced():
    base = {"port": 80, "max_success": {"max": 1}}
    for bad in (
        {"requests": [{"path": "/", "count": 101}]},
        {"requests": [{"path": "/", "count": 100}] * 3},
        {"requests": [{"path": "/"}], "rounds": 201},
        {"requests": []},
        {"requests": [{"path": "/"}], "state_checks": [{"path": "a", "op": "~", "value": 1}]},
    ):
        with pytest.raises(ValueError):
            validate_config({**base, **bad})


def test_nothing_to_check_is_an_error(tmp_path):
    res = registry["run_http_race"](str(tmp_path)).run(requests=[{"path": "/"}], port=1)
    assert not res.ok and "nothing to check" in res.content


# Mechanics against a tiny in-process stdlib server.


class _Hits(BaseHTTPRequestHandler):
    seen: list = []

    def do_POST(self):
        n = int(self.headers.get("Content-Length", 0))
        body = self.rfile.read(n)
        type(self).seen.append(body)
        out = json.dumps({"n": len(type(self).seen)}).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(out)))
        self.end_headers()
        self.wfile.write(out)

    def log_message(self, *a):
        pass


@pytest.fixture
def server():
    _Hits.seen = []
    srv = ThreadingHTTPServer(("127.0.0.1", 0), _Hits)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    yield srv.server_address[1]
    srv.shutdown()
    srv.server_close()


def test_race_sends_all_requests_with_timed_responses(server):
    specs = [{"method": "POST", "path": "/x", "body": {"i": i}} for i in range(10)]
    history, spread = race("127.0.0.1", "127.0.0.1", server, specs, timeout=5)
    assert len(history) == 10 and spread >= 0
    assert all(h["result"]["status"] == 200 and h["ret"] >= h["call"] for h in history)
    assert sorted(json.loads(b)["i"] for b in _Hits.seen) == list(range(10))


def test_last_byte_is_held_until_release(server):
    # Every request is complete except one byte before the release, so the server has
    # handled nothing while connections are being opened.
    import socket

    raw = build_request({"method": "POST", "path": "/x", "body": {"a": 1}}, "127.0.0.1", server)
    s = socket.create_connection(("127.0.0.1", server))
    s.sendall(raw[:-1])
    time.sleep(0.3)
    assert _Hits.seen == []
    s.sendall(raw[-1:])
    s.settimeout(3)
    assert b"200" in s.recv(1000)
    s.close()


def test_dead_port_is_unvalidated_not_a_pass():
    import socket

    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
    rep = run_rounds({"requests": [{"path": "/"}], "port": port, "max_success": {"max": 0}})
    assert rep["status"] == "unvalidated" and "every request failed" in rep["error"]


def test_server_that_exits_is_unvalidated(tmp_path):
    (tmp_path / "bye.py").write_text("import sys; print('boom'); sys.exit(3)")
    res = registry["run_http_race"](str(tmp_path)).run(
        requests=[{"path": "/"}],
        server_command=f"{shlex.quote(sys.executable)} bye.py",
        max_success={"max": 1},
    )
    assert res.ok and res.data["status"] == "unvalidated" and "exited early" in res.content


def test_parse_response_handles_chunked_and_garbage():
    chunked = b"HTTP/1.1 200 OK\r\nTransfer-Encoding: chunked\r\n\r\n5\r\nhello\r\n0\r\n\r\n"
    assert parse_response(chunked) == {"status": 200, "body": "hello"}
    assert "error" in parse_response(b"")
    assert "error" in parse_response(b"garbage")
