import sys

import pytest

from invariex.agent import Collector
from invariex.faults import (
    analyse,
    availability,
    check_faults,
    run_with_faults,
    validate_faults,
)
from invariex.tools import registry

linux_only = pytest.mark.skipif(
    availability() != "", reason="seccomp user notification needs Linux x86_64/aarch64"
)


def _usable() -> bool:
    if availability():
        return False
    r = run_with_faults(f"{sys.executable} -c pass", "/tmp", [{"syscall": "fsync", "errno": "EIO"}])
    return r["status"] == "completed"


needs_notif = pytest.mark.skipif(not _usable(), reason="kernel or container refuses user-notify")

IGNORES_FSYNC = """
import os, sys
fd = os.open("data.bin", os.O_WRONLY | os.O_CREAT | os.O_TRUNC)
os.write(fd, b"important")
try:
    os.fsync(fd)
except OSError:
    pass  # BUG: the failed fsync is swallowed
os.close(fd)
print("saved")
"""

CHECKS_FSYNC = IGNORES_FSYNC.replace(
    "    pass  # BUG: the failed fsync is swallowed", "    sys.exit(1)"
)

WRITES_TWICE = """
import os
fd = os.open("data.bin", os.O_WRONLY | os.O_CREAT | os.O_TRUNC)
for i in range(3):
    os.write(fd, b"x" * 10)
os.fsync(fd)
os.close(fd)
print("done")
"""

FSYNC = [{"syscall": "fsync", "errno": "EIO"}]


def _tool(tmp_path):
    return registry["run_with_faults"](str(tmp_path))


@needs_notif
def test_program_that_ignores_an_fsync_error_is_caught(tmp_path):
    (tmp_path / "prog.py").write_text(IGNORES_FSYNC)
    res = _tool(tmp_path).run(command=f"{sys.executable} prog.py", faults=FSYNC)
    assert res.ok and res.data["verdict"] == "violation", res.content
    assert res.content.startswith("FAULT IGNORED")
    assert res.data["fired"][0]["syscall"] == "fsync" and res.data["fired"][0]["effect"] == "EIO"
    assert (
        res.data["ok"] is False and res.data["trace"] and "injected" in res.data["trace"][0]["op"]
    )
    assert "exit 0" in res.data["violated"] or "ignored" in res.data["violated"]
    col = Collector()
    col.observe("run_with_faults", {}, True, res.data)
    assert len(col.leads) == 1 and col.leads[0].counterexample["bound"]


@needs_notif
def test_program_that_checks_fsync_is_not_flagged(tmp_path):
    (tmp_path / "prog.py").write_text(CHECKS_FSYNC)
    res = _tool(tmp_path).run(command=f"{sys.executable} prog.py", faults=FSYNC)
    assert res.data["verdict"] == "ok", res.content
    assert res.data["fired"] and "one run only" in res.content


@needs_notif
def test_enospc_on_write_hits_file_fds_but_not_stdout(tmp_path):
    (tmp_path / "prog.py").write_text(WRITES_TWICE)
    fault = [{"syscall": "write", "errno": "ENOSPC", "after": 1, "times": 1}]
    rep = check_faults({"command": f"{sys.executable} prog.py", "faults": fault}, str(tmp_path))
    assert rep["fired_total"] == 1
    assert rep["fired"][0]["path"].endswith("data.bin") and rep["fired"][0]["call_number"] == 2
    assert rep["faulted"]["returncode"] != 0  # the unchecked os.write raised
    assert "No space left" in rep["faulted"]["stderr"]
    assert rep["verdict"] == "ok"


@needs_notif
def test_after_skips_matching_calls_and_times_limits_them(tmp_path):
    (tmp_path / "prog.py").write_text(WRITES_TWICE)
    fault = [{"syscall": "write", "errno": "EIO", "after": 1, "times": 2, "path_contains": "data"}]
    r = run_with_faults(f"{sys.executable} prog.py", str(tmp_path), fault)
    assert r["fired_total"] == 1  # only 3 matching writes: skip 1, fail the next, then it died
    assert [f["call_number"] for f in r["fired"]] == [2]


@needs_notif
def test_no_fault_fired_is_inconclusive_never_a_pass(tmp_path):
    (tmp_path / "prog.py").write_text("print('hi')")
    res = _tool(tmp_path).run(command=f"{sys.executable} prog.py", faults=FSYNC)
    assert res.data["verdict"] == "inconclusive" and "Not a pass" in res.content


@needs_notif
def test_failing_baseline_is_inconclusive(tmp_path):
    (tmp_path / "prog.py").write_text("raise SystemExit(2)")
    res = _tool(tmp_path).run(command=f"{sys.executable} prog.py", faults=FSYNC)
    assert res.data["verdict"] == "inconclusive" and "without any fault" in res.content


@needs_notif
def test_connect_reset_is_injected(tmp_path):
    prog = (
        "import socket, sys\n"
        "s = socket.socket()\n"
        "try:\n"
        "    s.connect(('127.0.0.1', 9))\n"
        "except ConnectionResetError:\n"
        "    print('reset'); sys.exit(0)\n"
        "except OSError as e:\n"
        "    print('other', e); sys.exit(0)\n"
    )
    (tmp_path / "prog.py").write_text(prog)
    r = run_with_faults(
        f"{sys.executable} prog.py", str(tmp_path), [{"syscall": "connect", "errno": "ECONNRESET"}]
    )
    assert r["fired_total"] == 1 and "reset" in r["stdout"]


@needs_notif
def test_clock_jump_fires_for_a_raw_syscall(tmp_path):
    prog = (
        "import ctypes, struct\n"
        "libc = ctypes.CDLL(None, use_errno=True)\n"
        "buf = ctypes.create_string_buffer(16)\n"
        "libc.syscall(228, 1, buf)  # clock_gettime(CLOCK_MONOTONIC) via the real syscall\n"
        "print(struct.unpack('<qq', buf.raw)[0])\n"
    )
    (tmp_path / "prog.py").write_text(prog)
    import time

    r = run_with_faults(
        f"{sys.executable} prog.py",
        str(tmp_path),
        [{"syscall": "clock_gettime", "offset_seconds": 100000}],
    )
    if r["fired_total"] == 0:  # aarch64 uses another number: skip rather than mislead
        pytest.skip("syscall number differs on this arch")
    assert int(r["stdout"]) > time.clock_gettime(time.CLOCK_MONOTONIC) + 99000


@needs_notif
def test_clock_jump_does_not_fire_through_the_vdso(tmp_path):
    (tmp_path / "prog.py").write_text("import time; print(time.time())")
    res = _tool(tmp_path).run(
        command=f"{sys.executable} prog.py",
        faults=[{"syscall": "clock_gettime", "offset_seconds": 3600}],
    )
    assert res.data["verdict"] == "inconclusive"  # reported, not hidden


def test_validation_rejects_bad_faults():
    for bad in (
        [],
        [{"syscall": "open", "errno": "EIO"}],
        [{"syscall": "fsync", "errno": "EBOGUS"}],
        [{"syscall": "fsync"}],
        [{"syscall": "fsync", "errno": "EIO", "after": -1}],
        [{"syscall": "fsync", "errno": "EIO", "times": 0}],
        [{"syscall": "connect", "errno": "ECONNRESET", "path_contains": "x"}],
        [{"syscall": "clock_gettime"}],
        [{"syscall": "fsync", "errno": "EIO"}] * 9,
    ):
        with pytest.raises(ValueError):
            validate_faults(bad)


def test_analyse_never_calls_unfired_or_hung_runs_clean():
    ok_base = {"status": "completed", "returncode": 0, "timed_out": False}
    fired = {"status": "completed", "returncode": 0, "timed_out": False, "fired_total": 1,
             "faults": ["fsync -> EIO"]}  # fmt: skip
    assert analyse(ok_base, fired, True)["verdict"] == "violation"
    assert analyse(ok_base, fired, False)["verdict"] == "ok"
    assert analyse(ok_base, {**fired, "fired_total": 0}, True)["verdict"] == "inconclusive"
    assert analyse(ok_base, {**fired, "timed_out": True}, True)["verdict"] == "inconclusive"
    assert analyse({**ok_base, "returncode": 1}, fired, True)["verdict"] == "inconclusive"
    unavailable = {"status": "unavailable", "reason": "no"}
    assert analyse(ok_base, unavailable, True)["verdict"] == "unavailable"


def test_unavailable_off_linux_says_so_and_injects_nothing(tmp_path, monkeypatch):
    monkeypatch.setattr(sys, "platform", "darwin")
    res = _tool(tmp_path).run(command="true", faults=FSYNC)
    assert res.ok and res.data["verdict"] == "unavailable"
    assert res.content.startswith("UNAVAILABLE") and "Nothing was injected" in res.content
    assert "fired" not in res.data
    col = Collector()
    col.observe("run_with_faults", {}, True, res.data)
    assert col.leads == []


def test_kernel_refusal_is_unavailable_not_a_pass(tmp_path, monkeypatch):
    import invariex.faults as f

    def refuse(numbers):
        raise OSError(1, "seccomp(NEW_LISTENER): Operation not permitted")

    monkeypatch.setattr(f, "_install_filter", refuse)
    if availability():
        pytest.skip("not Linux")
    r = f.run_with_faults(f"{sys.executable} -c pass", str(tmp_path), FSYNC)
    assert r["status"] == "unavailable" and "not usable" in r["reason"] and r["fired"] == []
