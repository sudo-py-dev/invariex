"""Replay records: save what is needed to rerun a lead, and render a test that does.

A lead found by a tool is only worth something if it can be reproduced on demand. Each
lead gets a ``replay`` record built from the tool call and its result:

* ``simulation`` (run_simulation): module, entry, seed and network settings. **Exact**:
  the same seed gives the same schedule, so the test fails every time on buggy code.
* ``crash`` (run_crash_points): the recorded op log, the crash prefix and the dropped ops.
  **Exact**: the test rebuilds that very file-system state and runs recovery on it.
* ``linearizability`` (run_linearizability): harness module, seed, the (minimal) plan and
  the observed history. **Not exact**: real threads cannot be forced from outside, so the
  test re-records the plan with the saved seed sequence up to ``attempts`` times and fails
  if any run is not linearizable. It can still flake on a loaded machine, and says so.

``render_replay`` returns a finished test (no TODO) in the same ``Scaffold`` shape as
``scaffold_repro``. The generated tests import ``invariex``: it must be importable where
they run.
"""

from __future__ import annotations

import json
import shlex
import sys
from typing import Any

from .harness import Scaffold, _ident

LIN_ATTEMPTS = 300
_MAX_JSON = 200_000

_NET_KEYS = ("drop", "duplicate", "min_delay", "max_delay")


def build_replay(tool: str, tool_input: dict[str, Any], data: dict[str, Any]) -> dict | None:
    """The replay record for a tool result that is a lead, or None if it cannot be replayed."""
    rep: dict[str, Any] | None = None
    if tool == "run_simulation" and data.get("verdict") == "violation" and "seed" in data:
        rep = {
            "kind": "simulation",
            "exact": True,
            "module": str(tool_input.get("module", "")),
            "entry": str(tool_input.get("entry") or "main"),
            "seed": int(data["seed"]),
            "net": {k: tool_input[k] for k in _NET_KEYS if k in tool_input},
        }
    elif tool == "run_crash_points" and data.get("verdict") == "violation" and data.get("op_log"):
        rep = {
            "kind": "crash",
            "exact": True,
            "recovery": str(tool_input.get("recovery", "")),
            "prefix": int(data["prefix"]),
            "dropped": [int(i) for i in data.get("dropped", [])],
            "op_log": str(data["op_log"]),
            "state": str(data.get("state", "")),
        }
    elif tool == "run_linearizability" and data.get("status") == "violation":
        plan = data.get("minimal_plan") or data.get("original_plan")
        if plan:
            rep = {
                "kind": "linearizability",
                "exact": False,
                "module": str(tool_input.get("module", "")),
                "seed": int(data.get("seed", 0)),
                "plan": plan,
                "history": data.get("history") or data.get("trace") or [],
                "attempts": LIN_ATTEMPTS,
            }
    if rep is not None and len(json.dumps(rep, default=repr)) > _MAX_JSON:
        return None  # too big to keep with the lead; the tool result still has the details
    return rep


def render_replay(replay: dict[str, Any], name: str) -> Scaffold:
    kind = replay.get("kind")
    ident = _ident(name)
    path = f"tests/test_replay_{ident}.py"
    # Bare `python` is not guaranteed to exist; use the interpreter invariex runs on.
    cmd = f"{shlex.quote(sys.executable)} -m pytest {path} -x -q"
    if kind == "simulation":
        src, note = (
            _sim(replay),
            (
                "Deterministic: the seed fixes virtual time, task order and every network fault. "
                "Fails on the buggy code on every run, passes once fixed. Needs invariex "
                "importable."
            ),
        )
    elif kind == "crash":
        src, note = (
            _crash(replay),
            (
                "Deterministic: rebuilds the exact crash state (prefix and dropped ops from the "
                "lead) in a temp copy of the repo and runs the recovery command on it. Needs "
                "invariex importable. Run from the repo root."
            ),
        )
    elif kind == "linearizability":
        src, note = (
            _lin(replay),
            (
                f"NOT exact: real threads cannot be forced from outside. It re-records the saved "
                f"plan with the saved seed sequence up to {replay.get('attempts', LIN_ATTEMPTS)} "
                "times and fails if any run is not linearizable, so it may still flake on a loaded "
                "machine. Needs invariex importable. Run from the repo root."
            ),
        )
    else:
        raise ValueError(f"cannot replay a lead of kind {kind!r}")
    return Scaffold("python", path, cmd, src, note)


def _sim(r: dict[str, Any]) -> str:
    net = ", ".join(f"{k}={v!r}" for k, v in r.get("net", {}).items())
    return f'''"""Replay of a run_simulation lead: seed {r["seed"]} of {r["module"]}."""

import importlib
import sys

sys.path.insert(0, ".")
from invariex.simulation import run_sim


def test_replay_seed_{r["seed"]}():
    mod = importlib.import_module({r["module"]!r})
    res = run_sim(getattr(mod, {r["entry"]!r}), {r["seed"]}{", " + net if net else ""})
    assert res.status == "ok", f"{{res.status}}: {{res.detail}} (seed {r["seed"]})"
    check = getattr(mod, "CHECK", None)
    assert check is None or check(res.result), f"CHECK failed, result={{res.result!r}}"
'''


def _crash(r: dict[str, Any]) -> str:
    return f'''"""Replay of a run_crash_points lead: {r.get("state", "")[:120]}"""

import os
import shlex
import shutil
import subprocess
import tempfile

from invariex.crashpoints import apply_ops, parse_log

OP_LOG = {r["op_log"]!r}
PREFIX = {r["prefix"]}
DROPPED = {r["dropped"]!r}
RECOVERY = {r["recovery"]!r}


def test_recovery_in_the_exact_crash_state():
    ops = parse_log(OP_LOG)
    keep = [i for i in range(PREFIX) if i not in DROPPED]
    with tempfile.TemporaryDirectory() as tmp:
        state = os.path.join(tmp, "state")
        shutil.copytree(".", state, ignore=shutil.ignore_patterns(".git", "__pycache__"))
        assert apply_ops(state, ops, keep), "the crash state could not be rebuilt"
        p = subprocess.run(
            shlex.split(RECOVERY), cwd=state, capture_output=True, text=True, timeout=60
        )
        assert p.returncode == 0, "recovery failed: " + (p.stdout + p.stderr)[-500:]
'''


def _lin(r: dict[str, Any]) -> str:
    return f'''"""Replay of a run_linearizability lead on {r["module"]}, seed {r["seed"]}."""

import importlib
import sys

sys.path.insert(0, ".")
from invariex.linearizability import check_history, record, spec_from_module

PLAN = {r["plan"]!r}
SEED = {r["seed"]}
ATTEMPTS = {r.get("attempts", LIN_ATTEMPTS)}


def test_plan_stays_linearizable():
    mod = importlib.import_module({r["module"]!r})
    spec = spec_from_module(mod)
    for i in range(ATTEMPTS):
        h = record(mod.make, mod.apply, PLAN, seed=SEED + i)
        res = check_history(h, spec)
        assert res.status != "violation", f"not linearizable on attempt {{i}} (seed {{SEED + i}})"
'''
