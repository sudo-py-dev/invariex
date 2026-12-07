"""Fault injection through seccomp user notification (Linux only).

Does the code survive the world misbehaving? A disk that reports EIO on ``fsync``
(and then drops the dirty pages), a full disk, a connection reset, a clock that jumps.
Real faults are rare and cannot be replayed; this makes them happen on a schedule.

How it works. The command runs as a child whose seccomp filter answers
``SECCOMP_RET_USER_NOTIF`` for **only the syscalls a fault names**. The kernel pauses
each such call and hands it to the supervisor (this process), which either fails it
with the chosen errno (the call never reaches the kernel) or lets it through
(``SECCOMP_USER_NOTIF_FLAG_CONTINUE``). Every fault that fired is recorded.

Platform and honesty:

* Linux with seccomp user notification (kernel 5.0+), x86_64 or aarch64. Anywhere else,
  or when the kernel or container refuses the filter, the result is ``unavailable``
  with the reason. It never pretends to have injected anything, and a run in which no
  fault fired is reported as such, never as a pass.
* ``CONTINUE`` is racy by design (the kernel re-reads the arguments afterwards). That is
  fine for fault injection and would be unsafe as a security control; nothing here is.
* A fault is matched by syscall, by how many matching calls to skip (``after``), how many
  to fail (``times``) and, for file calls, by a substring of the fd's path.
* ``write``-family faults apply to regular files only (fds whose path is absolute), so
  stdout, stderr and pipes keep working.
* ``clock_jump`` adds an offset to ``clock_gettime`` results, but only for code that makes
  the real syscall. glibc and CPython read the clock through the vDSO, which never enters
  the kernel, so for them the jump does NOT fire. This is reported (``fired`` stays empty
  and the run is INCONCLUSIVE), not hidden.

Run it in the sandbox (the ``run_with_faults`` tool does): the supervisor and the code
under test share the sandbox's namespaces.
"""

from __future__ import annotations

import ctypes
import errno as _errno
import os
import platform
import shlex
import signal
import socket
import struct
import subprocess
import sys
import tempfile
import time
from typing import Any

# seccomp(2) constants.
_SECCOMP_SET_MODE_FILTER = 1
_FLAG_NEW_LISTENER = 1 << 3
_RET_ALLOW = 0x7FFF0000
_RET_USER_NOTIF = 0x7FC00000
_RET_KILL_PROCESS = 0x80000000
_USER_NOTIF_FLAG_CONTINUE = 1
_IOCTL_NOTIF_RECV = 0xC0502100
_IOCTL_NOTIF_SEND = 0xC0182101
_IOCTL_NOTIF_ID_VALID = 0x40082102
_AUDIT_ARCH = {"x86_64": 0xC000003E, "aarch64": 0xC00000B7}
_SECCOMP_NR = {"x86_64": 317, "aarch64": 277}

SYSCALLS: dict[str, dict[str, int]] = {
    "x86_64": {
        "write": 1, "pwrite64": 18, "writev": 20, "fsync": 74, "fdatasync": 75,
        "connect": 42, "sendto": 44, "sendmsg": 46, "clock_gettime": 228,
    },
    "aarch64": {
        "write": 64, "pwrite64": 68, "writev": 66, "fsync": 82, "fdatasync": 83,
        "connect": 203, "sendto": 206, "sendmsg": 211, "clock_gettime": 113,
    },
}  # fmt: skip
FILE_CALLS = {"write", "pwrite64", "writev", "fsync", "fdatasync"}
SOCKET_CALLS = {"connect", "sendto", "sendmsg"}
_FD_ARG_CALLS = FILE_CALLS | {"sendto", "sendmsg"}  # args[0] is an fd

# Friendly names for the faults the backlog asks for.
ERRNOS = {
    name: getattr(_errno, name)
    for name in ("EIO", "ENOSPC", "ECONNRESET", "EPIPE", "EAGAIN", "EINTR", "ETIMEDOUT", "EROFS")
}
MAX_FAULTS = 8
MAX_FIRED_RECORDED = 200
MAX_TIMEOUT = 600


class FaultsUnavailable(RuntimeError):
    """Fault injection cannot run here (platform, kernel or container)."""


def supported_arch() -> str | None:
    m = platform.machine().lower()
    return {"x86_64": "x86_64", "amd64": "x86_64", "aarch64": "aarch64", "arm64": "aarch64"}.get(m)


def availability() -> str:
    """'' when seccomp user notification looks usable, else the reason it is not."""
    if not sys.platform.startswith("linux"):
        return f"fault injection is Linux only (this is {sys.platform})"
    if supported_arch() is None:
        return f"unsupported architecture {platform.machine()} (x86_64 and aarch64 only)"
    return ""


def validate_faults(faults: Any) -> list[dict[str, Any]]:
    """Normalise the fault list or raise ValueError."""
    if not isinstance(faults, list) or not faults:
        raise ValueError("faults must be a non-empty list")
    if len(faults) > MAX_FAULTS:
        raise ValueError(f"at most {MAX_FAULTS} faults")
    arch = supported_arch() or "x86_64"
    out = []
    for f in faults:
        if not isinstance(f, dict):
            raise ValueError("each fault must be an object")
        sc = str(f.get("syscall", ""))
        if sc not in SYSCALLS[arch]:
            raise ValueError(f"unknown syscall {sc!r}; choose from {sorted(SYSCALLS[arch])}")
        item: dict[str, Any] = {"syscall": sc}
        if sc == "clock_gettime":
            offset = f.get("offset_seconds")
            if isinstance(offset, bool) or not isinstance(offset, (int, float)):
                raise ValueError("clock_gettime fault needs offset_seconds (a number, may be < 0)")
            item["offset_seconds"] = float(offset)
        else:
            name = str(f.get("errno", ""))
            if name not in ERRNOS:
                raise ValueError(f"unknown errno {name!r}; choose from {sorted(ERRNOS)}")
            item["errno"] = name
        after, times = f.get("after", 0), f.get("times", 1)
        if not isinstance(after, int) or isinstance(after, bool) or after < 0:
            raise ValueError("after must be an integer >= 0")
        if times is not None and (
            not isinstance(times, int) or isinstance(times, bool) or times < 1
        ):
            raise ValueError("times must be an integer >= 1, or null for every call")
        item["after"], item["times"] = after, times
        pc = f.get("path_contains")
        if pc is not None:
            if sc not in FILE_CALLS or not isinstance(pc, str) or not pc:
                raise ValueError("path_contains is a non-empty string for file syscalls only")
            item["path_contains"] = pc
        out.append(item)
    return out


def describe(fault: dict[str, Any]) -> str:
    what = (
        f"clock_gettime +{fault['offset_seconds']}s"
        if fault["syscall"] == "clock_gettime"
        else f"{fault['syscall']} -> {fault['errno']}"
    )
    n = "every call" if fault["times"] is None else f"{fault['times']}x"
    extra = f", path contains {fault['path_contains']!r}" if fault.get("path_contains") else ""
    return f"{what} ({n} after {fault['after']} matching calls{extra})"


def _bpf(arch: str, numbers: list[int]) -> bytes:
    def ins(code: int, jt: int, jf: int, k: int) -> bytes:
        return struct.pack("<HBBI", code, jt, jf, k)

    ld, jeq, ret = 0x20, 0x15, 0x06
    prog = [
        ins(ld, 0, 0, 4),
        ins(jeq, 1, 0, _AUDIT_ARCH[arch]),
        ins(ret, 0, 0, _RET_KILL_PROCESS),
        ins(ld, 0, 0, 0),
    ]
    for nr in numbers:
        prog += [ins(jeq, 0, 1, nr), ins(ret, 0, 0, _RET_USER_NOTIF)]
    prog.append(ins(ret, 0, 0, _RET_ALLOW))
    return b"".join(prog)


def _install_filter(numbers: list[int]) -> int:
    """In the child: install the filter and return the listener fd. Raises OSError."""
    arch = supported_arch()
    assert arch is not None
    libc = ctypes.CDLL(None, use_errno=True)
    if libc.prctl(38, 1, 0, 0, 0) != 0:  # PR_SET_NO_NEW_PRIVS
        raise OSError(ctypes.get_errno(), "prctl(NO_NEW_PRIVS)")
    prog = _bpf(arch, numbers)
    buf = ctypes.create_string_buffer(prog, len(prog))

    class SockFprog(ctypes.Structure):
        _fields_ = [("len", ctypes.c_ushort), ("filter", ctypes.c_void_p)]

    fprog = SockFprog(len(prog) // 8, ctypes.cast(buf, ctypes.c_void_p))
    libc.syscall.restype = ctypes.c_long
    fd = libc.syscall(
        _SECCOMP_NR[arch],
        _SECCOMP_SET_MODE_FILTER,
        _FLAG_NEW_LISTENER,
        ctypes.byref(fprog),
    )
    if fd < 0:
        e = ctypes.get_errno()
        raise OSError(e, f"seccomp(NEW_LISTENER): {os.strerror(e)}")
    return int(fd)


def _fd_path(pid: int, fd: int) -> str:
    try:
        return os.readlink(f"/proc/{pid}/fd/{fd}")
    except OSError:
        return ""


def _respond(nfd: int, nid: int, *, error: int = 0, val: int = 0, cont: bool = False) -> None:
    resp = struct.pack(
        "<QqiI", nid, val, -error if error else 0, _USER_NOTIF_FLAG_CONTINUE if cont else 0
    )
    try:
        import fcntl

        fcntl.ioctl(nfd, _IOCTL_NOTIF_SEND, resp)
    except OSError:
        pass  # the tracee died or was interrupted: nothing to answer


def _write_tracee(pid: int, addr: int, data: bytes) -> bool:
    try:
        with open(f"/proc/{pid}/mem", "r+b", buffering=0) as mem:
            mem.seek(addr)
            mem.write(data)
        return True
    except OSError:
        return False


def _read_text(f, limit: int = 20_000) -> str:
    f.seek(0)
    data = f.read()
    text = data[-limit:].decode("utf-8", "replace")
    return ("[...truncated]\n" if len(data) > limit else "") + text


def run_with_faults(
    command: str, cwd: str, faults: list[dict[str, Any]], timeout: float = 120.0
) -> dict[str, Any]:
    """Run ``command`` with ``faults`` injected. Returns a JSON-able report.

    ``status`` is ``completed`` (the command ran to its end, killed or not),
    ``unavailable`` (nothing was injected; see ``reason``). ``fired`` lists every
    injected fault; ``calls_seen`` counts the intercepted calls per syscall.
    """
    reason = availability()
    if reason:
        return {"status": "unavailable", "reason": reason, "fired": []}
    faults = validate_faults(faults)
    timeout = max(1.0, min(float(timeout), MAX_TIMEOUT))
    arch = supported_arch()
    assert arch is not None
    table = SYSCALLS[arch]
    names = {table[f["syscall"]]: f["syscall"] for f in faults}
    numbers = sorted(names)
    argv = shlex.split(command)
    if not argv:
        raise ValueError("empty command")

    parent_sock, child_sock = socket.socketpair()
    out_f, err_f = tempfile.TemporaryFile(), tempfile.TemporaryFile()

    def child_setup() -> None:  # runs in the child between fork and exec
        try:
            os.setsid()
            fd = _install_filter(numbers)
            socket.send_fds(child_sock, [b"ok"], [fd])
            os.close(fd)
        except BaseException as e:
            try:
                child_sock.send(f"error:{type(e).__name__}: {e}".encode()[:500])
            finally:
                os._exit(127)

    try:
        proc = subprocess.Popen(
            argv,
            cwd=cwd,
            stdin=subprocess.DEVNULL,
            stdout=out_f,
            stderr=err_f,
            preexec_fn=child_setup,
            pass_fds=(child_sock.fileno(),),
        )
    except OSError as e:
        return {"status": "unavailable", "reason": f"cannot start the command: {e}", "fired": []}
    child_sock.close()
    parent_sock.settimeout(10)
    try:
        msg, fds, _, _ = socket.recv_fds(parent_sock, 512, 1)
    except (OSError, TimeoutError) as e:
        msg, fds = f"error:no reply from the child ({e})".encode(), []
    if not fds:
        proc.wait()
        text = msg.decode("utf-8", "replace").removeprefix("error:")
        return {
            "status": "unavailable",
            "reason": f"seccomp user notification is not usable here: {text}",
            "fired": [],
        }
    import fcntl
    import select

    nfd = fds[0]
    counts = dict.fromkeys(set(names.values()), 0)
    remaining = [dict(f, _matched=0, _fired=0) for f in faults]
    fired: list[dict[str, Any]] = []
    fired_total = 0
    timed_out = False
    deadline = time.monotonic() + timeout
    poller = select.poll()
    poller.register(nfd, select.POLLIN)
    try:
        while True:
            if time.monotonic() > deadline:
                timed_out = True
                break
            events = poller.poll(100)
            if not events:
                if proc.poll() is not None:
                    break
                continue
            ev = events[0][1]
            if ev & select.POLLIN:
                buf = bytearray(80)
                try:
                    fcntl.ioctl(nfd, _IOCTL_NOTIF_RECV, buf, True)
                except OSError as e:
                    if e.errno in (_errno.ENOENT, _errno.EINTR):
                        continue
                    break
                nid, pid, _flags, nr, _arch, _ip = struct.unpack_from("<QIIiIQ", buf, 0)
                args = struct.unpack_from("<6Q", buf, 32)
                name = names.get(nr, "")
                counts[name] = counts.get(name, 0) + 1
                chosen = None
                fd_path = ""
                if name in _FD_ARG_CALLS:
                    fd_path = _fd_path(pid, args[0] & 0xFFFFFFFF)
                for f in remaining:
                    if f["syscall"] != name:
                        continue
                    if name in FILE_CALLS and not fd_path.startswith("/"):
                        continue  # stdout, pipes, sockets are left alone
                    if name in ("sendto", "sendmsg") and not fd_path.startswith("socket:"):
                        continue
                    if f.get("path_contains") and f["path_contains"] not in fd_path:
                        continue
                    f["_matched"] += 1
                    if f["_matched"] <= f["after"]:
                        continue
                    if f["times"] is not None and f["_fired"] >= f["times"]:
                        continue
                    chosen = f
                    break
                if chosen is None:
                    _respond(nfd, nid, cont=True)
                    continue
                record = {
                    "syscall": name,
                    "pid": pid,
                    "call_number": counts[name],
                    "path": fd_path,
                }
                if name == "clock_gettime":
                    off = chosen["offset_seconds"]
                    ts = time.clock_gettime_ns(args[0] & 0xFFFFFFFF) + int(off * 1e9)
                    ok = _write_tracee(pid, args[1], struct.pack("<qq", ts // 10**9, ts % 10**9))
                    if not ok:
                        _respond(nfd, nid, cont=True)
                        continue
                    record["effect"] = f"clock +{off}s"
                    _respond(nfd, nid, val=0)
                else:
                    record["effect"] = chosen["errno"]
                    _respond(nfd, nid, error=ERRNOS[chosen["errno"]])
                chosen["_fired"] += 1
                fired_total += 1
                if len(fired) < MAX_FIRED_RECORDED:
                    fired.append(record)
            elif ev & (select.POLLHUP | select.POLLERR):
                break
    finally:
        if proc.poll() is None:
            try:
                os.killpg(proc.pid, signal.SIGKILL)
            except OSError:
                proc.kill()
        proc.wait()
        os.close(nfd)
        parent_sock.close()
    return {
        "status": "completed",
        "returncode": proc.returncode,
        "timed_out": timed_out,
        "fired": fired,
        "fired_total": fired_total,
        "calls_seen": counts,
        "faults": [describe(f) for f in faults],
        "stdout": _read_text(out_f),
        "stderr": _read_text(err_f),
    }


def analyse(
    baseline: dict[str, Any], faulted: dict[str, Any], expect_failure: bool
) -> dict[str, Any]:
    """Verdict from a clean run and a faulted run: violation | ok | inconclusive | unavailable.

    The default expectation is that a program whose syscall was failed must not report
    success: it should exit non-zero (or the caller sets ``expect_failure`` false and
    reads the output itself). A program that exits 0 after an injected error swallowed it.
    """
    if faulted.get("status") == "unavailable":
        return {"verdict": "unavailable", "detail": faulted["reason"]}
    if baseline.get("status") == "unavailable":
        return {"verdict": "unavailable", "detail": baseline["reason"]}
    if baseline.get("timed_out") or baseline.get("returncode") != 0:
        return {
            "verdict": "inconclusive",
            "detail": "the command already fails or hangs without any fault "
            f"(exit {baseline.get('returncode')}, timed out: {baseline.get('timed_out')}), "
            "so a faulted run proves nothing",
        }
    if not faulted.get("fired_total"):
        return {
            "verdict": "inconclusive",
            "detail": "no fault fired: the command never made a matching call "
            f"(calls seen: {faulted.get('calls_seen')}). Not a pass.",
        }
    if faulted.get("timed_out"):
        return {
            "verdict": "inconclusive",
            "detail": "the command hung after the fault (killed at the timeout). "
            "That may be a hang bug, but it is not a verified finding.",
        }
    if expect_failure and faulted.get("returncode") == 0:
        return {
            "verdict": "violation",
            "detail": f"exit 0 after injected faults ({'; '.join(faulted['faults'])}): "
            "the error was ignored or swallowed",
        }
    return {
        "verdict": "ok",
        "detail": f"the command reacted to the injected fault (exit {faulted.get('returncode')})",
    }


def _plain_run(command: str, cwd: str, timeout: float) -> dict[str, Any]:
    """The same command with no filter at all: does it pass when nothing goes wrong?"""
    argv = shlex.split(command)
    with tempfile.TemporaryFile() as out_f, tempfile.TemporaryFile() as err_f:
        try:
            proc = subprocess.Popen(
                argv, cwd=cwd, stdin=subprocess.DEVNULL, stdout=out_f, stderr=err_f,
                start_new_session=True,
            )  # fmt: skip
        except OSError as e:
            return {"status": "completed", "returncode": 127, "timed_out": False,
                    "stdout": "", "stderr": str(e)}  # fmt: skip
        timed_out = False
        try:
            proc.wait(timeout=timeout)
        except subprocess.TimeoutExpired:
            timed_out = True
            try:
                os.killpg(proc.pid, signal.SIGKILL)
            except OSError:
                proc.kill()
            proc.wait()
        return {
            "status": "completed",
            "returncode": proc.returncode,
            "timed_out": timed_out,
            "stdout": _read_text(out_f),
            "stderr": _read_text(err_f),
        }


def check_faults(cfg: dict[str, Any], cwd: str) -> dict[str, Any]:
    """Baseline run, faulted run, verdict. ``cfg``: command, faults, timeout, expect_failure."""
    reason = availability()
    if reason:
        return {"verdict": "unavailable", "detail": reason, "fired": []}
    faults = validate_faults(cfg.get("faults"))
    timeout = max(1.0, min(float(cfg.get("timeout", 120)), MAX_TIMEOUT))
    baseline = _plain_run(cfg["command"], cwd, timeout)
    faulted = run_with_faults(cfg["command"], cwd, faults, timeout)
    verdict = analyse(baseline, faulted, bool(cfg.get("expect_failure", True)))
    return {
        **verdict,
        "faults": [describe(f) for f in faults],
        "fired": faulted.get("fired", []),
        "fired_total": faulted.get("fired_total", 0),
        "calls_seen": faulted.get("calls_seen", {}),
        "baseline": {k: baseline.get(k) for k in ("returncode", "timed_out", "stdout", "stderr")},
        "faulted": {k: faulted.get(k) for k in ("returncode", "timed_out", "stdout", "stderr")},
    }


__all__ = [
    "ERRNOS",
    "SYSCALLS",
    "FaultsUnavailable",
    "analyse",
    "availability",
    "check_faults",
    "describe",
    "run_with_faults",
    "validate_faults",
]
