import io
import json

from invariex.mcp import dispatch, handle_message, serve_stdio
from invariex.mcp.handlers import TOOLS


def test_initialize_reports_protocol_and_server():
    resp = handle_message({"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {}})
    assert resp["result"]["protocolVersion"]
    assert resp["result"]["serverInfo"]["name"] == "invariex"
    assert "tools" in resp["result"]["capabilities"]


def test_initialized_notification_gets_no_response():
    assert handle_message({"jsonrpc": "2.0", "method": "notifications/initialized"}) is None


def test_tools_list_matches_handlers():
    resp = handle_message({"jsonrpc": "2.0", "id": 2, "method": "tools/list"})
    names = {t["name"] for t in resp["result"]["tools"]}
    assert names == {t["name"] for t in TOOLS}
    assert names == {
        "invariex_list_specs",
        "invariex_check",
        "invariex_scan",
        "invariex_report",
        "invariex_languages",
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


def test_dispatch_check_missing_arg():
    out = dispatch("invariex_check", {})
    assert out["isError"] is True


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
