"""Crash-point enumeration: the rename-without-fsync fixture is caught, the synced one is not."""

from __future__ import annotations

import shlex
import shutil
import sys
from pathlib import Path

import pytest

from invariex.crashpoints import (
    Op,
    apply_ops,
    check_crashes,
    enumerate_states,
    parse_log,
    synced,
)

posix_only = pytest.mark.skipif(
    sys.platform == "win32", reason="directory fsync and the crash model are POSIX"
)
FIX = Path(__file__).parent / "fixtures" / "crash"


def _repo(tmp_path, script):
    shutil.copy(FIX / script, tmp_path / script)
    shutil.copy(FIX / "recover.py", tmp_path / "recover.py")
    (tmp_path / "data.txt").write_text("version-1 complete payload\n")
    return str(tmp_path)


def _cfg(script):
    py = shlex.quote(sys.executable)
    return {"workload": f"{script}", "recovery": f"{py} recover.py", "timeout": 30}


@posix_only
def test_rename_without_fsync_is_caught(tmp_path):
    rep = check_crashes(_cfg("rename_nosync.py"), _repo(tmp_path, "rename_nosync.py"))
    assert rep["verdict"] == "violation", rep
    assert "rename" in rep["state"] and "write" in rep["state"]
    assert "torn or empty" in rep["recovery_output"]
    assert "crash states tried" in rep["bound"]


@posix_only
def test_fsynced_rename_is_not_flagged(tmp_path):
    rep = check_crashes(_cfg("rename_synced.py"), _repo(tmp_path, "rename_synced.py"))
    assert rep["verdict"] == "ok", rep
    assert "every enumerated crash state" in rep["detail"]


@posix_only
def test_recovery_broken_without_any_crash_is_inconclusive(tmp_path):
    root = _repo(tmp_path, "rename_synced.py")
    cfg = _cfg("rename_synced.py")
    cfg["recovery"] = f"{shlex.quote(sys.executable)} -c 'raise SystemExit(3)'"
    assert check_crashes(cfg, root)["verdict"] == "inconclusive"


@posix_only
def test_no_recorded_ops_is_inconclusive_and_cap_is_reported(tmp_path):
    (tmp_path / "noop.py").write_text("x = 1\n")
    (tmp_path / "recover.py").write_text("")
    rep = check_crashes(_cfg("noop.py"), str(tmp_path))
    assert rep["verdict"] == "inconclusive" and "no file-system operation" in rep["detail"]
    root = _repo(tmp_path / "c", "rename_synced.py") if (tmp_path / "c").mkdir() is None else ""
    cfg = {**_cfg("rename_synced.py"), "max_states": 3}
    assert check_crashes(cfg, root)["verdict"] == "inconclusive"


def test_fsync_rules_and_state_bounds():
    ops = [
        Op("create", "a.tmp", truncate=True),
        Op("write", "a.tmp", data=b"x"),
        Op("fsync", "a.tmp"),
        Op("rename", "a.tmp", dst="a"),
        Op("fsync_dir", ""),
    ]
    assert synced(ops, 5) == {0, 1, 3}  # create, write, rename (dir fsynced)
    assert synced(ops, 4) == {1}  # only the data is durable before the dir fsync
    states, capped = enumerate_states(ops)
    assert not capped and all(s.prefix <= 5 for s in states)
    assert (4, (3,)) in {(s.prefix, s.dropped) for s in states}


def test_apply_ops_skips_unreachable_states(tmp_path):
    ops = [Op("create", "f", truncate=True), Op("write", "f", data=b"hi")]
    assert apply_ops(str(tmp_path), ops, [0, 1]) and (tmp_path / "f").read_bytes() == b"hi"
    other = tmp_path / "o"
    other.mkdir()
    assert apply_ops(str(other), ops, [1]) is False  # write without its create


def test_parse_log_round_trip():
    line = '{"op": "write", "path": "a", "offset": 2, "data": "aGk="}\n'
    (op,) = parse_log(line)
    assert (op.op, op.offset, op.data) == ("write", 2, b"hi")


def test_tool_registered_and_refuses_without_a_sandbox(tmp_path):
    from invariex.sandbox import SandboxPolicy
    from invariex.tools import registry

    tool = registry["run_crash_points"](str(tmp_path), SandboxPolicy(backend="none"))
    res = tool.run(workload="w.py", recovery="true")
    assert not res.ok and "refusing" in res.content


@posix_only
def test_violation_carries_what_is_needed_to_replay_the_exact_state(tmp_path):
    from invariex.crashpoints import op_log

    rep = check_crashes(_cfg("rename_nosync.py"), _repo(tmp_path, "rename_nosync.py"))
    ops = parse_log(rep["op_log"])
    assert op_log(ops) == rep["op_log"]  # round trip
    state = tmp_path / "state"
    shutil.copytree(tmp_path, state, ignore=shutil.ignore_patterns("state"))
    keep = [i for i in range(rep["prefix"]) if i not in rep["dropped"]]
    assert apply_ops(str(state), ops, keep)
    assert (state / "data.txt").read_text() == ""  # entry persisted, data did not
