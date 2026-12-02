"""Crash-point enumeration for file-system code (ALICE / CrashMonkey style).

Does the program's recovery work if the machine dies at any point of a run, with only
part of its unsynced writes on disk? This records the run's file-system operations,
builds every crash state the persistence rules below allow, runs the repo's recovery
command on each and reports the first state where recovery fails.

Recording. A Python workload runs under a small hook (``RECORDER_SRC``) that logs
``open`` for writing, ``write``, ``truncate``, ``rename``/``replace``, ``unlink``,
``mkdir``, ``rmdir`` and ``fsync`` (file or directory) as JSON lines, with paths relative
to the working root. Only Python workloads are recorded; calls made by C extensions or
child processes are not seen, and that is reported, not hidden.

Persistence model (conservative, close to ALICE's defaults):

* Operations reach disk in program order unless a crash drops some. A crash after op k
  keeps ops 0..k-1 as candidates; each unsynced candidate may or may not have persisted.
* ``fsync(file)`` makes every earlier data op on that file durable: write, truncate.
* ``fsync(dir)`` makes every earlier entry op in that directory durable: create, rename
  into or out of it, unlink, mkdir.
* A rename is atomic, a write is atomic (no torn writes), directory entries and file
  data persist independently. That is why a rename without an fsync of the data can
  leave an empty or old file: the entry persisted, the data did not.
* A state whose persisted ops cannot apply (a write whose create was dropped) is not
  reachable and is skipped.

Bounds are stated in every result: the prefixes tried, the drop sets tried per prefix
(none dropped, all unsynced dropped, each single op dropped, each single op kept) and
the state cap. A run that hits the cap, a recovery that fails with nothing dropped
(the recovery itself is broken), or no recorded operations, is INCONCLUSIVE, never a
pass.
"""

from __future__ import annotations

import base64
import json
import os
import shlex
import shutil
import subprocess
import sys
import tempfile
from dataclasses import dataclass
from typing import Any

MAX_STATES = 400
MAX_COPY_BYTES = 20_000_000

# Runs inside the workload process. Plain Python, no invariex import.
RECORDER_SRC = r"""
import base64, builtins, io, json, os, runpy, sys

_LOG = open(os.environ["CRASHREC_LOG"], "a", buffering=1)
_ROOT = os.path.realpath(os.environ["CRASHREC_ROOT"])
_real_open, _real_os_open = builtins.open, os.open
_fds = {}


def _rel(p):
    try:
        p = os.path.realpath(os.fspath(p))
    except TypeError:
        return None
    if p == _ROOT or p.startswith(_ROOT + os.sep):
        return os.path.relpath(p, _ROOT)
    return None


def _log(**kw):
    if "data" in kw:
        kw["data"] = base64.b64encode(kw["data"]).decode()
    _LOG.write(json.dumps(kw) + "\n")


class _F:
    def __init__(self, f, rel, existed, append):
        self._f, self._rel, self._pend, self._pos = f, rel, [], 0
        self._append = append
        try:
            self._pos = f.seek(0, 2) if append else 0
        except Exception:
            pass
        _fds[f.fileno()] = rel

    def write(self, d):
        n = self._f.write(d)
        enc = getattr(self._f, "encoding", None) or "utf-8"
        b = d if isinstance(d, (bytes, bytearray)) else d.encode(enc)
        self._pend.append(bytes(b))
        return n

    def writelines(self, ls):
        for x in ls:
            self.write(x)

    def flush(self):
        self._f.flush()
        if self._pend:
            d = b"".join(self._pend)
            _log(op="write", path=self._rel, offset=self._pos, data=d)
            self._pos += len(d)
            self._pend = []

    def truncate(self, *a):
        self.flush()
        r = self._f.truncate(*a)
        _log(op="truncate", path=self._rel, size=r)
        return r

    def close(self):
        if not self._f.closed:
            self.flush()
            _fds.pop(self._f.fileno(), None)
            self._f.close()

    def __enter__(self):
        return self

    def __exit__(self, *a):
        self.close()

    def __iter__(self):
        return iter(self._f)

    def __getattr__(self, n):
        return getattr(self._f, n)


def _open(file, mode="r", *a, **k):
    f = _real_open(file, mode, *a, **k)
    rel = _rel(file) if isinstance(file, (str, bytes, os.PathLike)) else None
    if rel is not None and any(c in mode for c in "wax+"):
        existed = os.path.exists(file)
        if "w" in mode or "x" in mode:
            _log(op="create", path=rel, truncate=True)
        elif not existed:
            _log(op="create", path=rel, truncate=False)
        return _F(f, rel, existed, "a" in mode)
    return f


def _os_open(path, flags, *a, **k):
    existed = os.path.exists(path)
    fd = _real_os_open(path, flags, *a, **k)
    rel = _rel(path)
    if rel is not None:
        _fds[fd] = rel
        if flags & (os.O_CREAT | os.O_TRUNC) and not os.path.isdir(path):
            if not existed or flags & os.O_TRUNC:
                _log(op="create", path=rel, truncate=bool(flags & os.O_TRUNC) or not existed)
    return fd


_real_write, _real_close, _real_fsync = os.write, os.close, os.fsync
_pos = {}


def _write(fd, data):
    n = _real_write(fd, data)
    rel = _fds.get(fd)
    if rel is not None:
        off = _pos.get(fd)
        if off is None:
            try:
                off = os.lseek(fd, 0, os.SEEK_CUR) - n
            except OSError:
                off = 0
        _log(op="write", path=rel, offset=max(off, 0), data=bytes(data)[:n])
        _pos[fd] = max(off, 0) + n
    return n


def _fsync(fd):
    fd = fd if isinstance(fd, int) else fd.fileno()
    rel = _fds.get(fd)
    r = _real_fsync(fd)
    if rel is not None:
        full = os.path.join(_ROOT, rel)
        _log(op="fsync_dir" if os.path.isdir(full) else "fsync", path=rel)
    return r


def _close(fd):
    _fds.pop(fd, None)
    _pos.pop(fd, None)
    return _real_close(fd)


def _wrap1(name, fn_log):
    real = getattr(os, name)

    def w(*a, **k):
        pre = fn_log(a)
        r = real(*a, **k)
        if pre:
            _log(**pre)
        return r

    setattr(os, name, w)


def _rename(a):
    s, d = _rel(a[0]), _rel(a[1])
    return {"op": "rename", "path": s, "dst": d} if s is not None and d is not None else None


def _unlink(a):
    p = _rel(a[0])
    return {"op": "unlink", "path": p} if p is not None else None


def _mkdir(a):
    p = _rel(a[0])
    return {"op": "mkdir", "path": p} if p is not None else None


def _rmdir(a):
    p = _rel(a[0])
    return {"op": "rmdir", "path": p} if p is not None else None


def _trunc(a):
    p = _rel(a[0]) if isinstance(a[0], (str, bytes, os.PathLike)) else None
    return {"op": "truncate", "path": p, "size": a[1]} if p is not None else None


builtins.open = _open
io.open = _open
os.open, os.write, os.fsync, os.close = _os_open, _write, _fsync, _close
for _n, _f in (("rename", _rename), ("replace", _rename), ("unlink", _unlink),
               ("remove", _unlink), ("mkdir", _mkdir), ("rmdir", _rmdir),
               ("truncate", _trunc)):
    _wrap1(_n, _f)

script = sys.argv[1]
sys.argv = sys.argv[1:]
sys.path.insert(0, os.path.dirname(os.path.abspath(script)))
try:
    runpy.run_path(script, run_name="__main__")
finally:
    _LOG.flush()
"""

_DATA = {"write", "truncate"}
_ENTRY = {"create", "rename", "unlink", "mkdir", "rmdir"}


@dataclass
class Op:
    op: str
    path: str
    dst: str | None = None
    offset: int = 0
    data: bytes = b""
    size: int = 0
    truncate: bool = False

    def describe(self) -> str:
        if self.op == "rename":
            return f"rename {self.path} -> {self.dst}"
        if self.op == "write":
            return f"write {self.path}@{self.offset} ({len(self.data)} bytes)"
        return f"{self.op} {self.path}"


def op_log(ops: list[Op]) -> str:
    """The ops as JSON lines, the format ``parse_log`` reads (so a lead can be replayed)."""
    out = []
    for o in ops:
        d: dict[str, Any] = {"op": o.op, "path": o.path}
        if o.dst is not None:
            d["dst"] = o.dst
        if o.op == "write":
            d["offset"] = o.offset
            d["data"] = base64.b64encode(o.data).decode()
        if o.op == "truncate":
            d["size"] = o.size
        if o.op == "create":
            d["truncate"] = o.truncate
        out.append(json.dumps(d))
    return "\n".join(out)


def parse_log(text: str) -> list[Op]:
    ops: list[Op] = []
    for line in text.splitlines():
        if not line.strip():
            continue
        d = json.loads(line)
        ops.append(
            Op(
                d["op"],
                d["path"],
                d.get("dst"),
                int(d.get("offset", 0)),
                base64.b64decode(d["data"]) if "data" in d else b"",
                int(d.get("size") or 0),
                bool(d.get("truncate", False)),
            )
        )
    return ops


def _parent(p: str) -> str:
    return os.path.dirname(p)


def synced(ops: list[Op], k: int) -> set[int]:
    """Indices of ops in ops[:k] that an fsync inside the prefix made durable."""
    durable: set[int] = set()
    for j in range(k):
        o = ops[j]
        if o.op == "fsync":
            # Data only: the file's directory entry needs an fsync of the directory.
            durable |= {i for i in range(j) if ops[i].op in _DATA and ops[i].path == o.path}
        elif o.op == "fsync_dir":
            durable |= {
                i
                for i in range(j)
                if ops[i].op in _ENTRY
                and (
                    _parent(ops[i].path) == o.path or (ops[i].dst and _parent(ops[i].dst) == o.path)
                )
            }
    return durable


def drop_sets(unsynced: list[int]) -> list[tuple[int, ...]]:
    """Bounded drop sets: none, all, each single op dropped, each single op kept."""
    seen: list[tuple[int, ...]] = [()]
    allset = tuple(unsynced)
    cands = [
        allset,
        *[(i,) for i in unsynced],
        *[tuple(j for j in unsynced if j != i) for i in unsynced],
    ]
    for c in cands:
        if c not in seen:
            seen.append(c)
    return seen


def apply_ops(root: str, ops: list[Op], keep: list[int]) -> bool:
    """Apply ops[i] for i in keep, in order, under root. False if one cannot apply."""

    def p(rel: str) -> str:
        return os.path.join(root, rel)

    for i in keep:
        o = ops[i]
        try:
            if o.op == "create":
                if not os.path.isdir(_parent(p(o.path))):
                    return False
                if o.truncate or not os.path.exists(p(o.path)):
                    with open(p(o.path), "wb"):
                        pass
            elif o.op == "mkdir":
                os.mkdir(p(o.path))
            elif o.op == "rmdir":
                os.rmdir(p(o.path))
            elif o.op == "unlink":
                os.unlink(p(o.path))
            elif o.op == "rename":
                if o.dst is None or not os.path.exists(p(o.path)):
                    return False
                os.replace(p(o.path), p(o.dst))
            elif o.op == "write":
                if not os.path.isfile(p(o.path)):
                    return False
                with open(p(o.path), "r+b") as f:
                    f.seek(o.offset)
                    f.write(o.data)
            elif o.op == "truncate":
                if not os.path.isfile(p(o.path)):
                    return False
                os.truncate(p(o.path), o.size)
        except OSError:
            return False
    return True


@dataclass
class CrashState:
    prefix: int
    dropped: tuple[int, ...]

    def label(self, ops: list[Op]) -> str:
        after = ops[self.prefix - 1].describe() if self.prefix else "start"
        drop = ", ".join(ops[i].describe() for i in self.dropped)
        return f"crash after op {self.prefix} ({after}); not persisted: {drop or 'nothing'}"


def enumerate_states(ops: list[Op], max_states: int = MAX_STATES) -> tuple[list[CrashState], bool]:
    """All crash states within the bounds. Second value: True if the cap cut the list."""
    states: list[CrashState] = []
    for k in range(len(ops) + 1):
        dur = synced(ops, k)
        unsynced = [i for i in range(k) if i not in dur]
        for d in drop_sets(unsynced):
            states.append(CrashState(k, d))
            if len(states) >= max_states:
                return states, True
    return states, False


def _copy_tree(src: str, dst: str) -> None:
    shutil.copytree(
        src, dst, dirs_exist_ok=True, ignore=shutil.ignore_patterns(".git", "__pycache__")
    )


def _tree_bytes(path: str) -> int:
    total = 0
    for dp, _dn, fn in os.walk(path):
        for f in fn:
            try:
                total += os.path.getsize(os.path.join(dp, f))
            except OSError:
                pass
    return total


def record(command: str, root: str, timeout: float = 60.0) -> tuple[list[Op], dict[str, Any]]:
    """Run a Python workload under the recorder; ``root`` is its working directory."""
    argv = shlex.split(command)
    if not argv or not argv[0].endswith(".py"):
        raise ValueError("the workload must be `script.py [args]` (a Python script)")
    with tempfile.TemporaryDirectory() as tmp:
        log = os.path.join(tmp, "ops.jsonl")
        boot = os.path.join(tmp, "boot.py")
        with open(boot, "w") as f:
            f.write(RECORDER_SRC)
        env = {**os.environ, "CRASHREC_LOG": log, "CRASHREC_ROOT": root}
        try:
            p = subprocess.run(
                [sys.executable, boot, *argv],
                cwd=root,
                env=env,
                capture_output=True,
                text=True,
                timeout=timeout,
            )
        except subprocess.TimeoutExpired:
            return [], {"returncode": None, "detail": "the workload timed out"}
        text = open(log).read() if os.path.exists(log) else ""
    ops = parse_log(text)
    return ops, {"returncode": p.returncode, "stderr": p.stderr[-500:], "detail": ""}


def check_crashes(cfg: dict[str, Any], cwd: str) -> dict[str, Any]:
    """Record the workload, enumerate crash states, run recovery on each. Runs sandboxed."""
    workload = cfg["workload"]
    recovery = cfg["recovery"]
    timeout = float(cfg.get("timeout", 30))
    max_states = max(1, min(int(cfg.get("max_states", MAX_STATES)), 2000))
    if _tree_bytes(cwd) > MAX_COPY_BYTES:
        raise ValueError("the working directory is too large to snapshot for crash states")
    with tempfile.TemporaryDirectory() as tmp:
        init, live = os.path.join(tmp, "init"), os.path.join(tmp, "live")
        _copy_tree(cwd, init)
        _copy_tree(cwd, live)
        ops, info = record(workload, live, timeout)
        if info.get("returncode") not in (0, None) and not ops:
            return {"verdict": "inconclusive", "detail": "the workload failed before any "
                    f"file operation was recorded: {info.get('stderr', '')}"}  # fmt: skip
        if not ops:
            return {"verdict": "inconclusive", "ops": 0,
                    "detail": "no file-system operation under the working directory was "
                    "recorded (a non-Python or C-level writer is not seen)"}  # fmt: skip
        states, capped = enumerate_states(ops, max_states)
        tried = skipped = 0
        base: dict[str, Any] = {
            "ops": len(ops),
            "op_list": [o.describe() for o in ops][:60],
            "workload_returncode": info.get("returncode"),
        }
        full = os.path.join(tmp, "full")
        _copy_tree(init, full)
        if not apply_ops(full, ops, list(range(len(ops)))):
            return {**base, "verdict": "inconclusive", "detail": "cannot replay the recorded ops"}
        rc, out = _recover(recovery, full, timeout)
        if rc != 0:
            detail = f"recovery fails even when nothing is lost, so it is itself broken: {out}"
            return {**base, "verdict": "inconclusive", "detail": detail}
        for n, st in enumerate(states):
            keep = [i for i in range(st.prefix) if i not in st.dropped]
            sdir = os.path.join(tmp, f"s{n}")
            _copy_tree(init, sdir)
            if not apply_ops(sdir, ops, keep):
                skipped += 1
                shutil.rmtree(sdir, ignore_errors=True)
                continue
            tried += 1
            rc, out = _recover(recovery, sdir, timeout)
            files = sorted(
                os.path.relpath(os.path.join(dp, f), sdir)
                for dp, _d, fs in os.walk(sdir)
                for f in fs
                if "__pycache__" not in dp
            )[:20]
            shutil.rmtree(sdir, ignore_errors=True)
            if rc != 0:
                return {
                    **base,
                    "verdict": "violation",
                    "bound": _bound(len(ops), tried, skipped, capped),
                    "state": st.label(ops),
                    "prefix": st.prefix,
                    "dropped": list(st.dropped),
                    "op_log": op_log(ops),
                    "recovery_returncode": rc,
                    "recovery_output": out,
                    "files": files,
                    "detail": f"recovery fails in a reachable crash state: {st.label(ops)}",
                }
        bound = _bound(len(ops), tried, skipped, capped)
        if capped:
            detail = f"state cap {max_states} reached before every state was tried"
            return {**base, "verdict": "inconclusive", "bound": bound, "detail": detail}
        detail = "recovery held in every enumerated crash state"
        return {**base, "verdict": "ok", "bound": bound, "detail": detail}


def _recover(command: str, cwd: str, timeout: float) -> tuple[int, str]:
    try:
        r = subprocess.run(
            shlex.split(command), cwd=cwd, capture_output=True, text=True, timeout=timeout
        )
    except subprocess.TimeoutExpired:
        return -1, "recovery timed out"
    except OSError as e:
        return -2, f"cannot run recovery: {e}"
    return r.returncode, (r.stdout + r.stderr)[-500:]


def _bound(ops: int, tried: int, skipped: int, capped: bool) -> str:
    return (
        f"{ops} recorded ops; {tried} crash states tried ({skipped} unreachable skipped) "
        "over every prefix with drop sets none/all/each-one-dropped/each-one-kept; no torn "
        "writes; Python-level file calls only" + ("; cap hit" if capped else "")
    )
