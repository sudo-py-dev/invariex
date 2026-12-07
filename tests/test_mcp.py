import io
import json
import sys

import pytest

from invariex.mcp import dispatch, handle_message, serve_stdio
from invariex.mcp.handlers import TOOLS


def test_initialize_reports_protocol_and_server():
    resp = handle_message({"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {}})
    assert resp["result"]["protocolVersion"]
    assert resp["result"]["serverInfo"]["name"] == "invariex"
    assert "tools" in resp["result"]["capabilities"]


def test_initialized_notification_gets_no_response():
    assert handle_message({"jsonrpc": "2.0", "method": "notifications/initialized"}) is None


def test_tools_list_matches_handlers(monkeypatch):
    monkeypatch.setenv("INVARIEX_MCP_TOOLS", "all")
    resp = handle_message({"jsonrpc": "2.0", "id": 2, "method": "tools/list"})
    names = {t["name"] for t in resp["result"]["tools"]}
    assert names == {t["name"] for t in TOOLS}
    assert {
        "invariex_list_specs",
        "invariex_check",
        "invariex_scan",
        "invariex_report",
        "invariex_languages",
        "invariex_session_start",
        "invariex_session_finish",
        "invariex_run_check",
        "invariex_write_test",
        "invariex_run_test",
        "invariex_log_revision",
    } <= names


def test_default_profile_lists_the_core_loop_and_hidden_tools_stay_callable(monkeypatch):
    from invariex.mcp.handlers import CORE_TOOLS

    monkeypatch.delenv("INVARIEX_MCP_TOOLS", raising=False)
    tools = handle_message({"jsonrpc": "2.0", "id": 2, "method": "tools/list"})["result"]["tools"]
    names = {t["name"] for t in tools}
    assert names == set(CORE_TOOLS)
    assert len(json.dumps(tools)) < len(json.dumps(TOOLS)) / 2
    # Not listed, still callable.
    assert dispatch("invariex_languages", {})["isError"] is False
    monkeypatch.setenv("INVARIEX_MCP_TOOLS", "run_tlc")
    tools = handle_message({"jsonrpc": "2.0", "id": 3, "method": "tools/list"})["result"]["tools"]
    assert {t["name"] for t in tools} == {
        "invariex_run_tlc",
        "invariex_session_start",
        "invariex_session_finish",
    }


def test_unknown_method_is_jsonrpc_error():
    resp = handle_message({"jsonrpc": "2.0", "id": 9, "method": "no/such"})
    assert resp["error"]["code"] == -32601


def test_ping():
    assert handle_message({"jsonrpc": "2.0", "id": 3, "method": "ping"})["result"] == {}


def test_dispatch_list_specs():
    out = dispatch("invariex_list_specs", {})
    assert out["isError"] is False
    assert "invariex.specs.toctou" in out["content"][0]["text"]


def test_dispatch_check_counterexample():
    out = dispatch("invariex_check", {"spec": "toctou"})
    assert "COUNTEREXAMPLE" in out["content"][0]["text"]
    assert out["structuredContent"]["verdict"] == "violation"
    assert out["structuredContent"]["schedule"]


def test_dispatch_check_structured_budget_result():
    out = dispatch("invariex_check", {"spec": "lost_update", "max_threads": 1, "max_states": 1})

    assert not out["isError"]
    assert out["structuredContent"]["verdict"] == "inconclusive"
    assert out["structuredContent"]["explored"] == 1
    assert out["structuredContent"]["exhausted"] is False
    assert out["structuredContent"]["schedule"] == ""


def test_dispatch_check_rejects_invalid_state_budget():
    out = dispatch("invariex_check", {"spec": "lost_update", "max_states": True})
    assert out["isError"]
    assert "max_states" in out["content"][0]["text"]


def test_dispatch_check_missing_arg():
    out = dispatch("invariex_check", {})
    assert out["isError"] is True


@pytest.mark.parametrize("bound", [-1, 0, False, 1.5, "2"])
def test_dispatch_check_rejects_invalid_thread_bound(bound):
    out = dispatch("invariex_check", {"spec": "toctou", "max_threads": bound})
    assert out["isError"] is True
    assert "positive integer" in out["content"][0]["text"]


def test_dispatch_unknown_tool():
    out = dispatch("invariex_nope", {})
    assert out["isError"] is True


def test_dispatch_languages_lists_all():
    out = dispatch("invariex_languages", {})
    assert out["isError"] is False
    assert "Rust" in out["content"][0]["text"]


def test_dispatch_languages_detect(tmp_path, monkeypatch):
    monkeypatch.setenv("INVARIEX_ALLOWED_ROOTS", str(tmp_path))
    (tmp_path / "a.go").write_text("package main\n")
    out = dispatch("invariex_languages", {"detect": str(tmp_path)})
    assert "Go" in out["content"][0]["text"]


def test_tools_call_through_handle_message():
    resp = handle_message(
        {
            "jsonrpc": "2.0",
            "id": 5,
            "method": "tools/call",
            "params": {"name": "invariex_list_specs", "arguments": {}},
        }
    )
    assert resp["result"]["content"][0]["type"] == "text"


def test_serve_stdio_roundtrip():
    requests = "\n".join(
        [
            json.dumps({"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {}}),
            json.dumps({"jsonrpc": "2.0", "method": "notifications/initialized"}),
            json.dumps({"jsonrpc": "2.0", "id": 2, "method": "tools/list"}),
        ]
    )
    out = io.StringIO()
    serve_stdio(stdin=io.StringIO(requests), stdout=out)
    lines = [json.loads(line) for line in out.getvalue().splitlines() if line.strip()]
    # initialize + tools/list responses; the notification produced nothing.
    assert len(lines) == 2
    assert lines[0]["id"] == 1
    assert lines[1]["id"] == 2


def test_serve_stdio_parse_error():
    out = io.StringIO()
    serve_stdio(stdin=io.StringIO("not json\n"), stdout=out)
    resp = json.loads(out.getvalue())
    assert resp["error"]["code"] == -32700


def test_stdio_recovers_after_invalid_messages():
    requests = [
        [],
        {"id": 1, "method": "initialize", "params": "invalid"},
        {"id": 3, "method": "prompts/get", "params": {"name": "hunt", "arguments": [1]}},
        {"id": 2, "method": "ping"},
    ]
    out = io.StringIO()
    serve_stdio(stdin=io.StringIO("\n".join(map(json.dumps, requests))), stdout=out)
    invalid_request, invalid_params, invalid_prompt, ping = map(
        json.loads, out.getvalue().splitlines()
    )
    assert invalid_request["error"]["code"] == -32600
    assert invalid_params["error"]["code"] == -32602
    assert invalid_prompt["error"]["code"] == -32602
    assert ping["result"] == {}


def test_metadata_mode_exposes_only_catalogs():
    def request(method, **params):
        return handle_message({"id": 1, "method": method, "params": params}, metadata_only=True)

    assert set(request("initialize")["result"]["capabilities"]) == {"tools"}
    assert {tool["name"] for tool in request("tools/list")["result"]["tools"]} == {
        "invariex_list_specs",
        "invariex_languages",
    }
    assert not request("tools/call", name="invariex_list_specs")["result"]["isError"]
    assert "error" in request("tools/call", name="invariex_languages", arguments={"detect": "."})
    assert "error" in request("tools/call", name="invariex_scan")
    assert "error" in request("prompts/get", name="hunt")


# ---- host-driven sessions (no API key: the MCP client's model is the agent) ----


def _session_env(tmp_path, monkeypatch):
    monkeypatch.setenv("INVARIEX_ALLOWED_ROOTS", str(tmp_path))
    monkeypatch.setenv("INVARIEX_DB_PATH", str(tmp_path / "state.db"))
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    repo = tmp_path / "repo"
    repo.mkdir()
    (repo / "acct.py").write_text("import threading\nlock = threading.Lock()\n")
    (repo / "pool.py").write_text("def closed():\n    return True\n")
    return repo


def _sid(out):
    line = out["content"][0]["text"].splitlines()[0]
    assert line.startswith("session: ")
    return line.split(": ", 1)[1]


def test_initialize_advertises_prompts_and_instructions():
    resp = handle_message(
        {
            "jsonrpc": "2.0",
            "id": 1,
            "method": "initialize",
            "params": {"protocolVersion": "2025-03-26"},
        }
    )
    res = resp["result"]
    assert res["protocolVersion"] == "2025-03-26"
    assert "prompts" in res["capabilities"]
    assert "invariex_session_start" in res["instructions"]


def test_unknown_protocol_version_falls_back_to_latest():
    resp = handle_message(
        {
            "jsonrpc": "2.0",
            "id": 1,
            "method": "initialize",
            "params": {"protocolVersion": "1999-01-01"},
        }
    )
    assert resp["result"]["protocolVersion"] == "2025-06-18"


def test_prompts_list_and_get():
    names = [
        p["name"]
        for p in handle_message({"jsonrpc": "2.0", "id": 1, "method": "prompts/list"})["result"][
            "prompts"
        ]
    ]
    assert names == ["hunt"]
    got = handle_message(
        {
            "jsonrpc": "2.0",
            "id": 2,
            "method": "prompts/get",
            "params": {"name": "hunt", "arguments": {"hint": "double charge"}},
        }
    )
    text = got["result"]["messages"][0]["content"]["text"]
    assert json.loads(text.splitlines()[-1]) == {"repo": ".", "hint": "double charge"}
    bad = handle_message(
        {"jsonrpc": "2.0", "id": 3, "method": "prompts/get", "params": {"name": "nope"}}
    )
    assert bad["error"]["code"] == -32602


def test_agent_tools_require_session():
    for t in TOOLS:
        if t["name"] in ("invariex_session_start",) or "session" not in t["inputSchema"].get(
            "properties", {}
        ):
            continue
        assert t["inputSchema"]["required"][0] == "session"
    out = dispatch("invariex_run_check", {"session": "nope", "spec_module": "toctou"})
    assert out["isError"] is True


def test_scan_without_key_or_spec_points_to_session(tmp_path, monkeypatch):
    repo = _session_env(tmp_path, monkeypatch)
    out = dispatch("invariex_scan", {"repo": str(repo)})
    assert out["isError"] is True
    assert "invariex_session_start" in out["content"][0]["text"]


def test_session_lead_without_repro_is_not_a_finding(tmp_path, monkeypatch):
    repo = _session_env(tmp_path, monkeypatch)
    start = dispatch("invariex_session_start", {"repo": str(repo), "hint": "race"})
    assert start["isError"] is False
    sid = _sid(start)
    chk = dispatch("invariex_run_check", {"session": sid, "spec_module": "invariex.specs.toctou"})
    assert "COUNTEREXAMPLE" in chk["content"][0]["text"]
    assert "1 lead(s)" in chk["content"][0]["text"]
    fin = dispatch("invariex_session_finish", {"session": sid})
    text = fin["content"][0]["text"]
    assert "proven findings: 0" in text
    assert "unproven lead" in text
    # The session is gone after finishing.
    again = dispatch("invariex_run_check", {"session": sid, "spec_module": "toctou"})
    assert again["isError"] is True


def test_session_repro_is_rerun_by_server(tmp_path, monkeypatch):
    repo = _session_env(tmp_path, monkeypatch)
    sid = _sid(dispatch("invariex_session_start", {"repo": str(repo)}))
    dispatch("invariex_run_check", {"session": sid, "spec_module": "invariex.specs.toctou"})
    w = dispatch(
        "invariex_write_test",
        {
            "session": sid,
            "path": "test_race.py",
            "content": (
                "import pool\n\n\ndef test_race():\n"
                "    assert not pool.closed(), 'double withdraw'\n"
            ),
        },
    )
    assert w["isError"] is False, w
    cmd = f"{sys.executable} -m pytest -q test_race.py"
    r = dispatch("invariex_run_test", {"session": sid, "command": cmd})
    assert r["isError"] is False or "failed" in r["content"][0]["text"].lower()
    fin = dispatch("invariex_session_finish", {"session": sid})
    text = fin["content"][0]["text"]
    assert "proven findings: 1" in text, text
    assert "reports:" in text


def test_session_repro_without_a_model_is_still_proven(tmp_path, monkeypatch):
    # The host found the bug by reading code and wrote a failing test directly. Before,
    # with no model counterexample, the failing run was dropped and finish said 0.
    repo = _session_env(tmp_path, monkeypatch)
    sid = _sid(dispatch("invariex_session_start", {"repo": str(repo)}))
    src = '"""Reproduction: a pool is closed while a request still holds it."""\n'
    src += "import pool\n\n\ndef test_race():\n    assert not pool.closed(), 'closed pool'\n"
    dispatch("invariex_write_test", {"session": sid, "path": "test_race.py", "content": src})
    cmd = f"{sys.executable} -m pytest -q test_race.py"
    dispatch("invariex_run_test", {"session": sid, "command": cmd})
    text = dispatch("invariex_session_finish", {"session": sid})["content"][0]["text"]
    assert "proven findings: 1" in text, text
    assert "a pool is closed while a request still holds it" in text


def test_session_repro_that_passes_on_rerun_is_rejected(tmp_path, monkeypatch):
    repo = _session_env(tmp_path, monkeypatch)
    sid = _sid(dispatch("invariex_session_start", {"repo": str(repo)}))
    # Fails only while a marker file exists; the server's re-runs happen after it is gone.
    marker = repo / "flaky.marker"
    marker.write_text("x")
    src = "import os\ndef test_flaky():\n    assert not os.path.exists('flaky.marker')\n"
    dispatch("invariex_write_test", {"session": sid, "path": "test_flaky.py", "content": src})
    cmd = f"{sys.executable} -m pytest -q test_flaky.py"
    dispatch("invariex_run_test", {"session": sid, "command": cmd})
    marker.unlink()
    text = dispatch("invariex_session_finish", {"session": sid})["content"][0]["text"]
    assert "proven findings: 0" in text, text


def test_log_revision_budget(tmp_path, monkeypatch):
    repo = _session_env(tmp_path, monkeypatch)
    monkeypatch.setenv("INVARIEX_MAX_REVISIONS", "1")
    sid = _sid(dispatch("invariex_session_start", {"repo": str(repo)}))
    ok = dispatch("invariex_log_revision", {"session": sid, "reason": "misread"})
    assert ok["isError"] is False
    over = dispatch("invariex_log_revision", {"session": sid, "reason": "again"})
    assert over["isError"] is True
    dispatch("invariex_session_finish", {"session": sid})


def test_session_start_refuses_outside_roots(tmp_path, monkeypatch):
    monkeypatch.setenv("INVARIEX_ALLOWED_ROOTS", str(tmp_path / "only"))
    (tmp_path / "only").mkdir()
    other = tmp_path / "other"
    other.mkdir()
    out = dispatch("invariex_session_start", {"repo": str(other)})
    assert out["isError"] is True


def test_session_refuses_to_run_client_code_without_a_sandbox(tmp_path, monkeypatch):
    repo = _session_env(tmp_path, monkeypatch)
    monkeypatch.setenv("INVARIEX_SANDBOX", "none")
    monkeypatch.delenv("INVARIEX_ALLOW_UNSANDBOXED", raising=False)
    marker = tmp_path / "ran"
    start = dispatch("invariex_session_start", {"repo": str(repo)})
    assert "UNAVAILABLE" in start["content"][0]["text"]
    sid = _sid(start)
    evil = f"open({str(marker)!r}, 'w')\ndef model(x): return x\n"
    assert not dispatch(
        "invariex_write_file", {"session": sid, "path": "evil.py", "content": evil}
    )["isError"]
    for name, args in [
        ("invariex_run_test", {"command": "python3 evil.py"}),
        ("invariex_run_check", {"spec_module": "evil"}),
        ("invariex_check_model_sanity", {"spec_module": "evil"}),
        ("invariex_run_differential", {"module": "evil"}),
        ("invariex_run_linearizability", {"module": "evil"}),
        (
            "invariex_run_http_race",
            {
                "requests": [{"path": "/"}],
                "server_command": "python3 evil.py",
                "max_success": {"max": 1},
            },
        ),
        (
            "invariex_run_with_faults",
            {"command": "python3 evil.py", "faults": [{"syscall": "fsync", "errno": "EIO"}]},
        ),
        (
            "invariex_mine_invariants",
            {"command": "python3 evil.py"},
        ),
        ("invariex_run_simulation", {"module": "evil"}),
        (
            "invariex_run_crash_points",
            {"workload": "evil.py", "recovery": "python3 recover.py"},
        ),
        ("invariex_run_stress", {"language": "python", "command": "evil.py"}),
        ("invariex_run_isolation", {"scenario": "sqlite_rmw"}),
    ]:
        out = dispatch(name, {"session": sid, **args})
        assert out["isError"] and "refus" in out["content"][0]["text"], (name, out)
    fin = dispatch("invariex_session_finish", {"session": sid})
    assert "proven findings: 0" in fin["content"][0]["text"]
    assert not marker.exists()


def test_session_start_warns_loudly_when_unsandboxed_opt_in(tmp_path, monkeypatch):
    repo = _session_env(tmp_path, monkeypatch)  # conftest opts in to unsandboxed
    out = dispatch("invariex_session_start", {"repo": str(repo)})
    assert "no network or filesystem isolation" in out["content"][0]["text"]
    dispatch("invariex_session_finish", {"session": _sid(out)})


def test_server_exits_quietly_when_the_client_hangs_up():
    import subprocess
    import sys

    init = json.dumps({"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {}})
    lst = json.dumps({"jsonrpc": "2.0", "id": 2, "method": "tools/list"})
    proc = subprocess.Popen(
        [sys.executable, "-m", "invariex.mcp"],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
    )
    proc.stdin.write((init + "\n").encode())
    proc.stdin.flush()
    proc.stdout.readline()  # first response
    proc.stdout.close()  # the client hangs up, like `| grep -q`
    proc.stdin.write((lst + "\n").encode())
    proc.stdin.close()
    err = proc.stderr.read().decode()
    assert proc.wait(timeout=30) == 0, err
    assert "Traceback" not in err, err


def test_client_gone_detection(monkeypatch):
    import errno

    from invariex.mcp import server

    assert server._client_gone(BrokenPipeError(errno.EPIPE, "pipe"))
    einval = OSError(errno.EINVAL, "Invalid argument")
    monkeypatch.setattr(server.os, "name", "nt")
    assert server._client_gone(einval)  # how Windows reports a closed pipe
    monkeypatch.setattr(server.os, "name", "posix")
    assert not server._client_gone(einval)  # a real error elsewhere
    assert not server._client_gone(OSError(errno.ENOSPC, "disk full"))


# ---- session lifecycle under a concurrent dispatcher ----


def _pause_run_check(sess, entered, release):
    """Wrap the session's run_check so it pauses between tool.run() and observe()."""
    real = sess.tools["run_check"]

    class Paused:
        def __getattr__(self, k):
            return getattr(real, k)

        def run(self, **kw):
            r = real.run(**kw)
            entered.set()
            release.wait(timeout=2)  # bounded: the fix makes finish wait on us
            return r

    sess.tools["run_check"] = Paused()


def test_finish_keeps_a_result_recorded_by_an_in_flight_call(tmp_path, monkeypatch):
    """call_agent_tool racing finish: an acknowledged lead must reach the report."""
    import threading

    from invariex.mcp import session

    repo = _session_env(tmp_path, monkeypatch)
    sid = _sid(dispatch("invariex_session_start", {"repo": str(repo)}))
    entered, release = threading.Event(), threading.Event()
    _pause_run_check(session._SESSIONS[sid], entered, release)
    out = {}

    def call():
        out["call"] = dispatch(
            "invariex_run_check", {"session": sid, "spec_module": "invariex.specs.toctou"}
        )["content"][0]["text"]

    def fin():
        entered.wait(timeout=10)
        out["finish"] = dispatch("invariex_session_finish", {"session": sid})["content"][0]["text"]
        release.set()

    threads = [threading.Thread(target=call), threading.Thread(target=fin)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(timeout=30)
    assert "1 lead(s) recorded" in out["call"]
    assert "unproven lead" in out["finish"], out["finish"]


def test_calls_on_a_retired_session_are_refused(tmp_path, monkeypatch):
    """A caller still holding a finished or evicted session gets an error, not an ack."""
    from invariex.mcp import session

    repo = _session_env(tmp_path, monkeypatch)
    sid = _sid(dispatch("invariex_session_start", {"repo": str(repo)}))
    sess = session._SESSIONS[sid]
    with session._LOCK:
        session._close(session._SESSIONS.pop(sid))  # what eviction / expiry do
    monkeypatch.setattr(session, "_get", lambda _sid: sess)  # fetched before it was retired
    out = dispatch("invariex_run_check", {"session": sid, "spec_module": "invariex.specs.toctou"})
    assert out["isError"] is True
    assert "unknown or expired session" in out["content"][0]["text"]
    assert not sess.collector.leads
