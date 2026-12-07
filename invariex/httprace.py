"""HTTP race mode: fire requests at a local endpoint so they land at the same moment.

Limit-overrun bugs (a coupon redeemed twice, a balance that goes negative, an
"only one" check-then-act) hide behind network jitter: sent one after another the
requests are handled one after another. This module removes the jitter.

**Last-byte synchronisation over HTTP/1.1.** Every request gets its own TCP
connection. Each is sent whole except its final byte, so the server has parsed
nothing it can act on yet. Then the final byte of every connection is written in one
tight loop. The server finishes parsing all of them within a few tens of
microseconds of each other. The spread is measured and reported (``spread_us``), not
assumed. HTTP/2 single-packet multiplexing needs an HTTP/2 stack that the standard
library lacks, so it is not implemented; the report says which technique ran.

**Local only.** A host is accepted only if it is ``localhost`` or a loopback address
(127.0.0.0/8, ``::1``). Names are never resolved: ``localhost`` is mapped to 127.0.0.1
here. In the agent tool the target server normally runs inside the sandbox, where
loopback is the only network there is (see :func:`serve_and_run`).

The recorded responses are a history (``thread``, ``op``, ``args``, ``result``,
``call``, ``ret``) that the linearizability checker accepts, and they are also checked
against declarative conservation invariants: "at most N responses matched status S",
and conditions on a state endpoint read after the race ("balance >= 0").

Everything here is evidence of what happened in the rounds that ran, not proof. A
round with no violation says only that these requests did not collide this time.
"""

from __future__ import annotations

import ipaddress
import json
import operator
import os
import re
import selectors
import shlex
import signal
import socket
import statistics
import subprocess
import tempfile
import time
from typing import Any

MAX_COUNT_PER_REQUEST = 100
MAX_CONCURRENT = 200
MAX_ROUNDS = 200
MAX_BODY_BYTES = 64 * 1024
_TOKEN = re.compile(r"^[!#$%&'*+\-.^_`|~0-9A-Za-z]+$")
_OPS = {
    "==": operator.eq,
    "!=": operator.ne,
    "<": operator.lt,
    "<=": operator.le,
    ">": operator.gt,
    ">=": operator.ge,
}

TECHNIQUE = "last-byte sync over HTTP/1.1 (one connection per request)"


class RefusedHost(ValueError):
    """The target is not localhost or a loopback address."""


def local_address(host: str) -> str:
    """The loopback address to connect to for ``host``, or raise :class:`RefusedHost`."""
    h = str(host).strip().strip("[]").lower()
    if h == "localhost":
        return "127.0.0.1"
    try:
        ip = ipaddress.ip_address(h)
    except ValueError:
        raise RefusedHost(
            f"refusing host {host!r}: only localhost and loopback addresses are allowed"
        ) from None
    if not ip.is_loopback:
        raise RefusedHost(f"refusing host {host!r}: only localhost and loopback are allowed")
    return str(ip)


def _check_port(port: Any) -> int:
    if isinstance(port, bool) or not isinstance(port, int) or not 1 <= port <= 65535:
        raise ValueError(f"bad port: {port!r}")
    return port


def _clean(value: str, what: str) -> str:
    if not isinstance(value, str) or any(c in value for c in "\r\n\x00"):
        raise ValueError(f"{what} must be a string without line breaks")
    return value


def build_request(spec: dict[str, Any], host: str, port: int) -> bytes:
    """One raw HTTP/1.1 request. Only origin-form paths: no absolute URLs, no CR/LF."""
    method = str(spec.get("method", "GET")).upper()
    if not _TOKEN.match(method):
        raise ValueError(f"bad method: {method!r}")
    path = _clean(str(spec.get("path", "/")), "path")
    if not path.startswith("/") or " " in path:
        raise ValueError(f"path must start with '/' and contain no spaces: {path!r}")
    headers: dict[str, str] = {}
    for k, v in (spec.get("headers") or {}).items():
        if not _TOKEN.match(str(k)):
            raise ValueError(f"bad header name: {k!r}")
        headers[str(k)] = _clean(str(v), "header value")
    body = spec.get("body")
    if body is None:
        data = b""
    elif isinstance(body, (dict, list)):
        data = json.dumps(body).encode()
        headers.setdefault("Content-Type", "application/json")
    else:
        data = str(body).encode()
    if "host" not in {k.lower() for k in headers}:
        headers["Host"] = f"{host}:{port}"
    headers = {
        k: v for k, v in headers.items() if k.lower() not in ("connection", "content-length")
    }
    headers["Connection"] = "close"
    if data or method in ("POST", "PUT", "PATCH"):
        headers["Content-Length"] = str(len(data))
    head = f"{method} {path} HTTP/1.1\r\n" + "".join(f"{k}: {v}\r\n" for k, v in headers.items())
    return head.encode() + b"\r\n" + data


def _dechunk(raw: bytes) -> bytes:
    out, i = b"", 0
    while True:
        j = raw.find(b"\r\n", i)
        if j < 0:
            return out
        try:
            size = int(raw[i:j].split(b";")[0], 16)
        except ValueError:
            return out
        if size == 0:
            return out
        out += raw[j + 2 : j + 2 + size]
        i = j + 2 + size + 2


def parse_response(raw: bytes) -> dict[str, Any]:
    """``{"status": int, "body": parsed JSON or text}``, or ``{"error": ...}``."""
    head, sep, body = raw.partition(b"\r\n\r\n")
    if not sep:
        return {"error": "incomplete response"} if raw else {"error": "no response"}
    lines = head.decode("latin-1").split("\r\n")
    parts = lines[0].split(" ", 2)
    try:
        status = int(parts[1])
    except (IndexError, ValueError):
        return {"error": f"bad status line: {lines[0][:60]!r}"}
    hdrs = {}
    for line in lines[1:]:
        k, _, v = line.partition(":")
        hdrs[k.strip().lower()] = v.strip()
    if "chunked" in hdrs.get("transfer-encoding", "").lower():
        body = _dechunk(body)
    text = body[:MAX_BODY_BYTES].decode("utf-8", "replace")
    parsed: Any = text.strip()
    if text.strip()[:1] in ("{", "[") or "json" in hdrs.get("content-type", ""):
        try:
            parsed = json.loads(text)
        except ValueError:
            pass
    return {"status": status, "body": parsed}


def _connect(addr: str, port: int, timeout: float) -> socket.socket:
    family = socket.AF_INET6 if ":" in addr else socket.AF_INET
    s = socket.socket(family, socket.SOCK_STREAM)
    s.settimeout(timeout)
    s.connect((addr, port))
    s.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
    return s


def request_once(
    addr: str, host: str, port: int, spec: dict[str, Any], timeout: float = 10.0
) -> dict[str, Any]:
    """One ordinary request (used for reset and state reads between races)."""
    raw = build_request(spec, host, port)
    try:
        with _connect(addr, port, timeout) as s:
            s.sendall(raw)
            buf = b""
            while len(buf) < MAX_BODY_BYTES * 2:
                chunk = s.recv(65536)
                if not chunk:
                    break
                buf += chunk
    except OSError as e:
        return {"error": f"{type(e).__name__}: {e}"}
    return parse_response(buf)


def race(
    addr: str, host: str, port: int, specs: list[dict[str, Any]], timeout: float = 10.0
) -> tuple[list[dict[str, Any]], float]:
    """Send ``specs`` with last-byte sync. Returns (history, spread in microseconds)."""
    raws = [build_request(s, host, port) for s in specs]
    socks: list[socket.socket | None] = []
    events: list[dict[str, Any]] = []
    for i, (spec, raw) in enumerate(zip(specs, raws, strict=True)):
        events.append(
            {
                "thread": i,
                "op": f"{str(spec.get('method', 'GET')).upper()} {spec.get('path', '/')}",
                "args": spec.get("body"),
                "result": {"error": "not sent"},
                "call": None,
                "ret": None,
            }
        )
        try:
            s = _connect(addr, port, timeout)
            s.sendall(raw[:-1])
            socks.append(s)
        except OSError as e:
            socks.append(None)
            events[i]["result"] = {"error": f"{type(e).__name__}: {e}"}
    live = [i for i, s in enumerate(socks) if s is not None]
    sel = selectors.DefaultSelector()
    bufs: dict[int, bytes] = dict.fromkeys(live, b"")
    calls: list[int] = []
    try:
        for i in live:
            s = socks[i]
            assert s is not None
            s.setblocking(False)
            sel.register(s, selectors.EVENT_READ, i)
        # Release: one byte per connection, back to back.
        for i in live:
            s = socks[i]
            assert s is not None
            t = time.monotonic_ns()
            try:
                s.send(raws[i][-1:])
                events[i]["call"] = t
                calls.append(t)
            except OSError as e:
                events[i]["result"] = {"error": f"{type(e).__name__}: {e}"}
                sel.unregister(s)
                s.close()
                socks[i] = None
        pending = {i for i in live if socks[i] is not None}
        deadline = time.monotonic() + timeout
        while pending and time.monotonic() < deadline:
            for key, _ in sel.select(timeout=max(0.0, min(0.2, deadline - time.monotonic()))):
                i = key.data
                try:
                    chunk = key.fileobj.recv(65536)  # type: ignore[union-attr]
                except BlockingIOError:
                    continue
                except OSError as e:
                    events[i]["ret"] = time.monotonic_ns()
                    events[i]["result"] = {"error": f"{type(e).__name__}: {e}"}
                    sel.unregister(key.fileobj)
                    pending.discard(i)
                    continue
                if chunk:
                    if len(bufs[i]) < MAX_BODY_BYTES * 2:
                        bufs[i] += chunk
                    continue
                events[i]["ret"] = time.monotonic_ns()
                events[i]["result"] = parse_response(bufs[i])
                sel.unregister(key.fileobj)
                pending.discard(i)
        for i in pending:  # never finished: a pending call, which the checker allows
            events[i]["result"] = {"error": "timeout"}
    finally:
        sel.close()
        for s in socks:
            if s is not None:
                s.close()
    spread = (max(calls) - min(calls)) / 1000.0 if len(calls) > 1 else 0.0
    return events, spread


def _expand(requests: list[dict[str, Any]]) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    for r in requests:
        n = int(r.get("count", 1))
        if not 1 <= n <= MAX_COUNT_PER_REQUEST:
            raise ValueError(f"count must be 1..{MAX_COUNT_PER_REQUEST}")
        out += [{k: v for k, v in r.items() if k != "count"}] * n
    if not 1 <= len(out) <= MAX_CONCURRENT:
        raise ValueError(f"total concurrent requests must be 1..{MAX_CONCURRENT}")
    return out


def _lookup(doc: Any, path: str) -> Any:
    cur = doc
    for part in [p for p in path.split(".") if p != ""]:
        if isinstance(cur, list):
            cur = cur[int(part)]
        elif isinstance(cur, dict):
            cur = cur[part]
        else:
            raise KeyError(part)
    return cur


def _evaluate(
    cfg: dict[str, Any], history: list[dict[str, Any]], state: dict[str, Any] | None
) -> str:
    """The first violated conservation invariant as text, or ''."""
    ms = cfg.get("max_success")
    if ms:
        statuses = ms.get("status")
        ok = [
            h
            for h in history
            if isinstance(h["result"], dict)
            and "status" in h["result"]
            and (
                h["result"]["status"] in statuses
                if statuses
                else 200 <= h["result"]["status"] < 300
            )
        ]
        if len(ok) > int(ms["max"]):
            what = f"status in {statuses}" if statuses else "a 2xx status"
            return (
                f"{len(ok)} responses had {what}, but at most {ms['max']} may succeed "
                "(a one-time resource was used more than allowed)"
            )
    for chk in cfg.get("state_checks") or []:
        if state is None or "status" not in state:
            return ""
        try:
            actual = _lookup(state["body"], chk["path"])
            if not _OPS[chk["op"]](actual, chk["value"]):
                return (
                    f"state check failed after the race: {chk['path']} is {actual!r}, "
                    f"expected {chk['op']} {chk['value']!r}"
                )
        except (KeyError, IndexError, ValueError, TypeError) as e:
            return f"state check could not read {chk['path']!r}: {type(e).__name__}"
    return ""


def validate_config(cfg: dict[str, Any]) -> dict[str, Any]:
    """Check shapes and limits up front, so a bad request never reaches the network."""
    local_address(cfg.get("host", "127.0.0.1"))
    if cfg.get("port") is not None:
        _check_port(cfg["port"])
    reqs = cfg.get("requests")
    if not isinstance(reqs, list) or not reqs:
        raise ValueError("requests must be a non-empty list")
    _expand(reqs)
    rounds = int(cfg.get("rounds", 20))
    if not 1 <= rounds <= MAX_ROUNDS:
        raise ValueError(f"rounds must be 1..{MAX_ROUNDS}")
    for chk in cfg.get("state_checks") or []:
        if chk.get("op") not in _OPS or "path" not in chk or "value" not in chk:
            raise ValueError("state_checks entries need path, op (== != < <= > >=) and value")
    if cfg.get("state_checks") and not cfg.get("state"):
        raise ValueError("state_checks needs a `state` request to read after each round")
    ms = cfg.get("max_success")
    if ms is not None and (not isinstance(ms, dict) or "max" not in ms):
        raise ValueError("max_success needs a `max` count")
    for key in ("reset", "state"):
        if cfg.get(key):
            build_request(cfg[key], "127.0.0.1", 1)
    for r in reqs:
        build_request(r, "127.0.0.1", 1)
    return cfg


def _fail(out: dict[str, Any], error: str, histories: list, rounds_run: int) -> dict[str, Any]:
    return {
        **out,
        "status": "unvalidated",
        "error": error,
        "histories": histories,
        "rounds_run": rounds_run,
    }


def run_rounds(cfg: dict[str, Any]) -> dict[str, Any]:
    """Race ``rounds`` times against an already listening local endpoint.

    Returns ``status`` (violation | no_violation | unvalidated), the recorded
    ``histories`` (one per round), and for a violation the round, history and reason.
    """
    cfg = validate_config(cfg)
    host = cfg.get("host", "127.0.0.1")
    addr = local_address(host)
    port = _check_port(cfg["port"])
    specs = _expand(cfg["requests"])
    rounds = int(cfg.get("rounds", 20))
    timeout = float(cfg.get("timeout", 10.0))
    histories: list[list[dict[str, Any]]] = []
    spreads: list[float] = []
    out: dict[str, Any] = {
        "technique": TECHNIQUE,
        "concurrent": len(specs),
        "rounds": rounds,
        "host": host,
        "port": port,
    }
    for rnd in range(rounds):
        if cfg.get("reset"):
            r = request_once(addr, host, port, cfg["reset"], timeout)
            if "error" in r:
                return _fail(out, f"reset failed: {r['error']}", histories, rnd)
        history, spread = race(addr, host, port, specs, timeout)
        histories.append(history)
        spreads.append(spread)
        if all(isinstance(h["result"], dict) and "error" in h["result"] for h in history):
            err = history[0]["result"]["error"]
            return _fail(out, f"every request failed: {err}", histories, rnd + 1)
        state = None
        if cfg.get("state"):
            state = request_once(addr, host, port, cfg["state"], timeout)
            if "error" in state and cfg.get("state_checks"):
                return _fail(out, f"state read failed: {state['error']}", histories, rnd + 1)
        reason = _evaluate(cfg, history, state)
        if reason:
            return {
                **out,
                "status": "violation",
                "round": rnd,
                "rounds_run": rnd + 1,
                "violated": reason,
                "history": history,
                "state": state,
                "histories": histories,
                "spread_us": _spread(spreads),
            }
    return {
        **out,
        "status": "no_violation",
        "rounds_run": rounds,
        "histories": histories,
        "spread_us": _spread(spreads),
    }


def _spread(spreads: list[float]) -> dict[str, float]:
    return {"median": round(statistics.median(spreads), 1), "max": round(max(spreads), 1)}


def history_for_checker(history: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Calls that were never sent are dropped; the rest keep their measured times."""
    return [h for h in history if h.get("call") is not None]


def _free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def serve_and_run(cfg: dict[str, Any]) -> dict[str, Any]:
    """Start ``cfg["server_command"]`` and race it. Meant to run inside the sandbox.

    The sandbox has no network but its own loopback, so the server and the client
    reach each other there and nothing else. ``{port}`` in the command and the PORT
    environment variable carry the port. The server is killed on the way out.
    """
    cfg = validate_config(cfg)
    cmd = cfg.get("server_command")
    if not cmd:
        return run_rounds(cfg)
    port = cfg.get("port") or _free_port()
    cfg = {**cfg, "port": port}
    argv = [a.replace("{port}", str(port)) for a in shlex.split(cmd)]
    log = tempfile.TemporaryFile()
    env = {**os.environ, "PORT": str(port)}
    proc = subprocess.Popen(
        argv,
        stdout=log,
        stderr=subprocess.STDOUT,
        env=env,
        start_new_session=hasattr(os, "killpg"),
    )
    try:
        addr = local_address(cfg.get("host", "127.0.0.1"))
        deadline = time.monotonic() + float(cfg.get("startup_timeout", 30))
        while True:
            if proc.poll() is not None:
                log.seek(0)
                tail = log.read()[-400:].decode("utf-8", "replace")
                return {
                    "status": "unvalidated",
                    "error": f"server exited early: {tail}",
                    "histories": [],
                }
            try:
                _connect(addr, port, 0.5).close()
                break
            except OSError:
                if time.monotonic() > deadline:
                    return {
                        "status": "unvalidated",
                        "error": f"server did not listen on port {port} in time",
                        "histories": [],
                    }
                time.sleep(0.1)
        return run_rounds(cfg)
    finally:
        try:
            if hasattr(os, "killpg"):
                os.killpg(proc.pid, signal.SIGKILL)
            else:
                proc.kill()
        except (OSError, ProcessLookupError):
            pass
        proc.wait()
        log.close()


__all__ = [
    "RefusedHost",
    "build_request",
    "history_for_checker",
    "local_address",
    "parse_response",
    "race",
    "request_once",
    "run_rounds",
    "serve_and_run",
    "validate_config",
]
