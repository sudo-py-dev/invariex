"""run_http_race: make N requests arrive at the same moment and check what came back."""

from __future__ import annotations

import json
from typing import Any

from ..httprace import (
    TECHNIQUE,
    RefusedHost,
    history_for_checker,
    run_rounds,
    validate_config,
)
from ..runner import RunnerError, sandbox_http_race, sandbox_lin
from ..sandbox import SandboxUnavailable
from .base import Tool, ToolResult, register

_REQUEST = {
    "type": "object",
    "properties": {
        "method": {"type": "string", "description": "HTTP method (default GET)."},
        "path": {"type": "string", "description": "Path and query, starting with '/'."},
        "headers": {"type": "object", "description": "Extra headers."},
        "body": {"description": "JSON value (sent as JSON) or string body."},
        "count": {"type": "integer", "description": "Send this many copies (default 1)."},
    },
    "required": ["path"],
}


@register
class RunHttpRace(Tool):
    name = "run_http_race"
    description = (
        "Find limit-overrun and check-then-act races in a web handler (a coupon redeemed "
        "twice, a balance that goes negative) by sending N identical or mixed requests so "
        "they arrive at the same moment: one connection per request, every request sent "
        "except its last byte, then all last bytes released back to back (HTTP/1.1 last-byte "
        "sync; HTTP/2 single-packet is not implemented). LOCAL ONLY: any host that is not "
        "localhost or a loopback address is refused. Pass `server_command` (for example "
        "`python3 app.py {port}`; PORT is also set) and the server is started INSIDE the "
        "sandbox and raced there. Or pass `port` for a server you already run on localhost. "
        "Decide pass or fail with `max_success` (at most N responses may match status codes, "
        "default 2xx: 'coupon used once'), and/or `state` plus `state_checks` (a request read "
        "after each round and conditions on its JSON, e.g. balance >= 0), and/or a "
        "linearizability `module` (init/step spec; each request is a call named 'METHOD path' "
        "with result {status, body}). `reset` is a request run before each round to restore "
        "the initial state. A violation is a lead: write a failing reproduction test. A clean "
        "run is evidence only, never proof."
    )
    input_schema = {
        "type": "object",
        "properties": {
            "requests": {
                "type": "array",
                "items": _REQUEST,
                "description": "The requests to race. Mixed requests are allowed.",
            },
            "server_command": {
                "type": "string",
                "description": "Command that starts the target server in the sandbox. "
                "`{port}` is replaced by the port; PORT is set too.",
            },
            "host": {"type": "string", "description": "localhost or a loopback IP only."},
            "port": {"type": "integer", "description": "Port (required without server_command)."},
            "rounds": {"type": "integer", "description": "Races to run (default 20, max 200)."},
            "reset": {**_REQUEST, "description": "Request run before each round to reset state."},
            "state": {**_REQUEST, "description": "Request read after each round (JSON body)."},
            "state_checks": {
                "type": "array",
                "items": {
                    "type": "object",
                    "properties": {
                        "path": {"type": "string", "description": "Dotted path in the JSON body."},
                        "op": {"type": "string", "description": "== != < <= > >="},
                        "value": {},
                    },
                    "required": ["path", "op", "value"],
                },
            },
            "max_success": {
                "type": "object",
                "properties": {
                    "max": {"type": "integer"},
                    "status": {"type": "array", "items": {"type": "integer"}},
                },
                "required": ["max"],
            },
            "module": {
                "type": "string",
                "description": "Optional linearizability harness (init/step spec, generate).",
            },
            "timeout": {"type": "number", "description": "Seconds to wait per round (default 10)."},
            "startup_timeout": {
                "type": "number",
                "description": "Seconds to wait for the server to listen (default 30).",
            },
            "workdir": {"type": "string", "description": "Repo-relative cwd (default '.')."},
        },
        "required": ["requests"],
    }

    def run(
        self,
        requests: list[dict[str, Any]],
        server_command: str | None = None,
        host: str = "127.0.0.1",
        port: int | None = None,
        rounds: int = 20,
        reset: dict[str, Any] | None = None,
        state: dict[str, Any] | None = None,
        state_checks: list[dict[str, Any]] | None = None,
        max_success: dict[str, Any] | None = None,
        module: str | None = None,
        timeout: float = 10.0,
        startup_timeout: float = 30.0,
        workdir: str = ".",
    ) -> ToolResult:
        from .fs import _resolve

        cfg: dict[str, Any] = {
            "requests": requests,
            "host": host,
            "port": port,
            "rounds": rounds,
            "reset": reset,
            "state": state,
            "state_checks": state_checks,
            "max_success": max_success,
            "timeout": timeout,
            "startup_timeout": startup_timeout,
        }
        if server_command:
            cfg["server_command"] = server_command
        elif port is None:
            return ToolResult(False, "give `server_command` or the `port` of a local server")
        if not (max_success or state_checks or module):
            return ToolResult(
                False,
                "nothing to check: give max_success, state_checks or a linearizability module",
            )
        try:
            validate_config(cfg)  # refuses non-local hosts before anything is sent
            cwd = str(_resolve(self.workdir, workdir))
        except RefusedHost as e:
            return ToolResult(False, str(e))
        except (ValueError, KeyError, TypeError) as e:
            return ToolResult(False, f"bad request: {e}")
        try:
            if server_command:
                # The server is repo code: it runs in the sandbox, whose only network is
                # its own loopback, and the race runs there too.
                rep = sandbox_http_race(cfg, cwd, self.policy)
            else:
                rep = run_rounds(cfg)
        except SandboxUnavailable as e:
            return ToolResult(False, f"refusing to run the target server: {e}")
        except RunnerError as e:
            return ToolResult(False, f"cannot race: {e}")
        return self._report(rep, module, cwd)

    def _report(self, rep: dict[str, Any], module: str | None, cwd: str) -> ToolResult:
        histories = rep.pop("histories", [])
        status = rep.get("status")
        base = {"http_race": True, "technique": TECHNIQUE}
        if status == "unvalidated":
            err = rep.get("error", "")
            return ToolResult(
                True, f"UNVALIDATED: {err}", {**base, "status": "unvalidated", "error": err}
            )
        sp = rep.get("spread_us", {})
        bound = (
            f"{rep.get('rounds_run')} rounds x {rep.get('concurrent')} concurrent requests, "
            f"{TECHNIQUE}, localhost:{rep.get('port')}; request spread median "
            f"{sp.get('median')} us, max {sp.get('max')} us"
        )
        if status == "violation":
            history = rep["history"]
            trace = [
                {"thread": h["thread"], "op": f"{h['op']} -> {_brief(h['result'])}", "kind": "op"}
                for h in sorted(history_for_checker(history), key=lambda h: h["call"])
            ]
            data = {
                **base,
                "ok": False,
                "status": "violation",
                "violated": rep["violated"],
                "bound": bound,
                "trace": trace,
                "schedule": " -> ".join(f"T{t['thread']}:{t['op']}" for t in trace),
                "history": history,
                "round": rep.get("round"),
            }
            json.dumps(data, default=repr)
            msg = (
                f"RACE FOUND in round {rep.get('round')} ({bound}): {rep['violated']}.\n"
                "This is a lead: write a reproduction test that fires the same requests "
                "concurrently (scaffold_repro) and fails on the current code."
            )
            return ToolResult(True, msg, data)
        # No declarative violation: optionally check the recorded histories for linearizability.
        if module:
            checked = [history_for_checker(h) for h in histories]
            try:
                lin = sandbox_lin(module, cwd, len(checked), 0, self.policy, checked)
            except SandboxUnavailable as e:
                return ToolResult(False, f"refusing to run the linearizability spec: {e}")
            except RunnerError as e:
                return ToolResult(False, f"cannot run harness {module}: {e}")
            if lin.get("status") == "violation":
                lin = {**base, **lin, "bound": f"{lin.get('bound')}; {bound}"}
                return ToolResult(
                    True,
                    f"NOT LINEARIZABLE under {module} ({lin['bound']}): "
                    + "; ".join(lin.get("explanation", [])[:3])
                    + "\nThis is a lead: write a failing reproduction test.",
                    lin,
                )
            if lin.get("status") != "linearizable":
                st = lin.get("status")
                return ToolResult(
                    True,
                    f"{str(st).upper()}: {lin.get('error') or 'search budget exceeded'}",
                    {**base, "status": st, "error": lin.get("error", "")},
                )
        data = {**base, "status": "no_violation", "ok": True, "bound": bound}
        return ToolResult(
            True,
            f"NO RACE OBSERVED in {bound}. Evidence, not proof: the requests collided only "
            "in the rounds that ran. Try more rounds or more concurrent requests.",
            data,
        )


def _brief(result: Any) -> str:
    if isinstance(result, dict) and "status" in result:
        body = json.dumps(result.get("body"), default=repr)
        return f"{result['status']} {body[:40]}"
    return str(result)[:60]
