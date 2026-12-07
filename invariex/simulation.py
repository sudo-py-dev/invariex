"""Deterministic simulation for Python asyncio code (FoundationDB / turmoil / madsim idea).

A distributed bug that needs one rare interleaving or one lost message is hard to see
and harder to replay. Here the whole world is a function of one integer, the seed:

* ``SimLoop`` is an asyncio event loop with **virtual time**. ``asyncio.sleep(3600)``
  costs no real time, the clock jumps to the next timer. Nothing reads the wall clock
  or the network.
* Before every loop iteration the ready queue is **shuffled by the seed**, so tasks that
  are runnable together run in a seed-chosen order. Different seeds are different
  interleavings, the same seed is the same one.
* ``Network`` is an in-memory fake network. Each ``write`` is a message that is
  **delayed** by a random time, **dropped** or **duplicated** with the given
  probabilities, so messages can also arrive **reordered**. It uses the same seeded rng.
* If the main coroutine is not finished and nothing is scheduled, the run is a
  **deadlock** and says so. A virtual time limit and a step limit catch live-locks.

Honesty about bounds:

* Only code that uses asyncio primitives (``sleep``, tasks, queues, events, locks) and
  this ``Network`` is simulated. Real sockets, threads, subprocesses and ``time.time()``
  are not virtualized: a real socket never becomes ready, so such code hangs and is
  reported as a deadlock or INCONCLUSIVE, never as passing.
* Shuffling covers interleavings the loop can produce, not every one. N seeds explore N
  schedules. A clean result is evidence for those seeds only.
* A failure is a seed. ``replay`` reruns it and compares a hash of the event trace, so
  "replays from seed S" is checked, not assumed.
"""

from __future__ import annotations

import asyncio
import collections
import hashlib
import random
import re
import selectors
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from typing import Any

_ADDR = re.compile(r"0x[0-9a-fA-F]+|Task-\d+|\bid=\d+")
MAX_VIRTUAL_SECONDS = 3600.0
MAX_STEPS = 200_000


class SimDeadlock(RuntimeError):
    """Main is not done and nothing is scheduled or ready."""


class SimLimit(RuntimeError):
    """The virtual time or step limit was reached (a live-lock or runaway loop)."""


class _SimSelector(selectors.BaseSelector):
    """Never blocks: advancing the virtual clock is what 'waiting' means."""

    def __init__(self, loop: SimLoop) -> None:
        self._loop = loop
        self._map: dict[Any, selectors.SelectorKey] = {}

    def register(self, fileobj, events, data=None):  # type: ignore[no-untyped-def]
        key = selectors.SelectorKey(
            fileobj, getattr(fileobj, "fileno", lambda: id(fileobj))(), events, data
        )
        self._map[fileobj] = key
        return key

    def unregister(self, fileobj):  # type: ignore[no-untyped-def]
        return self._map.pop(fileobj)

    def modify(self, fileobj, events, data=None):  # type: ignore[no-untyped-def]
        return self.register(fileobj, events, data)

    def select(self, timeout=None):  # type: ignore[no-untyped-def]
        loop = self._loop
        if timeout is None:
            if not loop._ready and not loop._scheduled:
                raise SimDeadlock("nothing is scheduled and the main coroutine is not finished")
        elif timeout > 0:
            loop._now += timeout
        if loop._now > MAX_VIRTUAL_SECONDS:
            raise SimLimit(f"virtual time passed {MAX_VIRTUAL_SECONDS:.0f}s")
        return []

    def get_map(self):  # type: ignore[no-untyped-def]
        return self._map


class SimLoop(asyncio.SelectorEventLoop):
    def __init__(self, seed: int) -> None:
        self._now = 0.0
        self.seed = seed
        self.rng = random.Random(seed)
        self.trace: list[str] = []
        self.steps = 0
        super().__init__(_SimSelector(self))
        self._tasks: list[Any] = []  # keeps ids stable; index = creation order
        self.set_task_factory(self._make_task)

    def _make_task(self, loop: Any, coro: Any, **kw: Any) -> Any:
        t = asyncio.Task(coro, loop=loop, **kw)
        self._tasks.append(t)
        return t

    def _describe(self, h: Any) -> str:
        cb = getattr(h, "_callback", h)
        owner = getattr(cb, "__self__", None)
        for i, t in enumerate(self._tasks):
            if t is owner:
                coro = t.get_coro()
                return f"task#{i} {getattr(coro, '__qualname__', '?')}"
        return _ADDR.sub("", repr(cb))[:80]

    def time(self) -> float:
        return self._now

    def _run_once(self) -> None:
        self.steps += 1
        if self.steps > MAX_STEPS:
            raise SimLimit(f"more than {MAX_STEPS} loop iterations (a live-lock?)")
        ready = list(self._ready)
        if len(ready) > 1:
            self.rng.shuffle(ready)
            self._ready = collections.deque(ready)
        for h in ready:
            name = self._describe(h)
            self.trace.append(f"{self._now:.6f} {name}")
        super()._run_once()

    def trace_hash(self) -> str:
        return hashlib.sha256("\n".join(self.trace).encode()).hexdigest()[:16]


class _Pipe:
    """One direction of a connection: a seeded, lossy, delaying message channel."""

    def __init__(self, net: Network) -> None:
        self.net = net
        self.buf = bytearray()
        self.waiters: list[asyncio.Future[None]] = []
        self.closed = False

    def push(self, data: bytes) -> None:
        self.buf += data
        self._wake()

    def close(self) -> None:
        self.closed = True
        self._wake()

    def _wake(self) -> None:
        for w in self.waiters:
            if not w.done():
                w.set_result(None)
        self.waiters = []


class SimReader:
    def __init__(self, pipe: _Pipe) -> None:
        self._p = pipe

    async def _wait(self) -> None:
        fut = asyncio.get_running_loop().create_future()
        self._p.waiters.append(fut)
        await fut

    async def read(self, n: int = -1) -> bytes:
        while not self._p.buf and not self._p.closed:
            await self._wait()
        k = len(self._p.buf) if n < 0 else min(n, len(self._p.buf))
        out = bytes(self._p.buf[:k])
        del self._p.buf[:k]
        return out

    async def readline(self) -> bytes:
        while b"\n" not in self._p.buf and not self._p.closed:
            await self._wait()
        i = self._p.buf.find(b"\n")
        k = len(self._p.buf) if i < 0 else i + 1
        out = bytes(self._p.buf[:k])
        del self._p.buf[:k]
        return out

    async def readexactly(self, n: int) -> bytes:
        while len(self._p.buf) < n and not self._p.closed:
            await self._wait()
        if len(self._p.buf) < n:
            raise asyncio.IncompleteReadError(bytes(self._p.buf), n)
        out = bytes(self._p.buf[:n])
        del self._p.buf[:n]
        return out


class SimWriter:
    def __init__(self, net: Network, dst: _Pipe, label: str) -> None:
        self._net, self._dst, self._label = net, dst, label
        self._closed = False

    def write(self, data: bytes) -> None:
        if self._closed:
            return
        self._net._send(self._dst, bytes(data), self._label)

    def writelines(self, ls: Any) -> None:
        for x in ls:
            self.write(x)

    async def drain(self) -> None:
        await asyncio.sleep(0)

    def close(self) -> None:
        if not self._closed:
            self._closed = True
            loop = asyncio.get_running_loop()
            loop.call_later(self._net.max_delay + 0.001, self._dst.close)

    async def wait_closed(self) -> None:
        await asyncio.sleep(0)


@dataclass
class Network:
    """Fake network. Each ``write`` is one message: delayed, maybe dropped or duplicated."""

    loop: SimLoop
    drop: float = 0.0
    duplicate: float = 0.0
    min_delay: float = 0.001
    max_delay: float = 0.05
    servers: dict[str, Callable[[SimReader, SimWriter], Awaitable[None]]] = field(
        default_factory=dict
    )
    stats: dict[str, int] = field(
        default_factory=lambda: {"sent": 0, "dropped": 0, "duplicated": 0, "delivered": 0}
    )

    def listen(self, addr: str, handler: Callable[[SimReader, SimWriter], Awaitable[None]]) -> None:
        self.servers[addr] = handler

    async def open_connection(self, addr: str) -> tuple[SimReader, SimWriter]:
        if addr not in self.servers:
            raise ConnectionRefusedError(addr)
        c2s, s2c = _Pipe(self), _Pipe(self)
        task = asyncio.ensure_future(self.servers[addr](SimReader(c2s), SimWriter(self, s2c, addr)))
        task.add_done_callback(lambda t: t.cancelled() or t.exception())  # surfaced by main
        return SimReader(s2c), SimWriter(self, c2s, "client->" + addr)

    def _send(self, dst: _Pipe, data: bytes, label: str) -> None:
        rng = self.loop.rng
        self.stats["sent"] += 1
        copies = 1
        if rng.random() < self.drop:
            self.stats["dropped"] += 1
            copies = 0
        elif rng.random() < self.duplicate:
            self.stats["duplicated"] += 1
            copies = 2
        for _ in range(copies):
            delay = rng.uniform(self.min_delay, self.max_delay)
            self.loop.call_later(delay, self._deliver, dst, data)

    def _deliver(self, dst: _Pipe, data: bytes) -> None:
        self.stats["delivered"] += 1
        dst.push(data)


@dataclass
class SimResult:
    seed: int
    status: str  # ok | exception | deadlock | limit
    detail: str = ""
    result: Any = None
    virtual_seconds: float = 0.0
    steps: int = 0
    trace_hash: str = ""
    net: dict[str, int] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return {
            "seed": self.seed, "status": self.status, "detail": self.detail,
            "virtual_seconds": round(self.virtual_seconds, 3), "steps": self.steps,
            "trace_hash": self.trace_hash, "net": self.net,
        }  # fmt: skip


def run_sim(
    main: Callable[[Network], Awaitable[Any]],
    seed: int,
    drop: float = 0.0,
    duplicate: float = 0.0,
    min_delay: float = 0.001,
    max_delay: float = 0.05,
) -> SimResult:
    """Run ``main(net)`` to completion on a fresh SimLoop. Same seed, same run."""
    loop = SimLoop(seed)
    net = Network(loop, drop, duplicate, min_delay, max_delay)
    status, detail, value = "ok", "", None
    try:
        value = loop.run_until_complete(main(net))
    except SimDeadlock as e:
        status, detail = "deadlock", str(e)
    except SimLimit as e:
        status, detail = "limit", str(e)
    except Exception as e:  # the program under test failed: that is the finding
        status, detail = "exception", f"{type(e).__name__}: {e}"[:300]
    finally:
        trace, steps, now, h = loop.trace, loop.steps, loop.time(), loop.trace_hash()
        del trace
        try:
            pending = [t for t in asyncio.all_tasks(loop) if not t.done()]
            for t in pending:
                t.cancel()
            if pending:
                loop.run_until_complete(asyncio.gather(*pending, return_exceptions=True))
            loop.close()
        except Exception:  # noqa: S110 - teardown of a finished simulation loop
            pass
    return SimResult(seed, status, detail, value, now, steps, h, dict(net.stats))


def explore(
    main: Callable[[Network], Awaitable[Any]],
    seeds: int = 50,
    start_seed: int = 0,
    check: Callable[[Any], bool] | None = None,
    **net_kw: float,
) -> dict[str, Any]:
    """Run many seeds. The first failing seed is replayed and its trace hash compared."""
    ran = 0
    for s in range(start_seed, start_seed + seeds):
        r = run_sim(main, s, **net_kw)
        ran += 1
        failed = r.status != "ok" or (check is not None and not check(r.result))
        if not failed:
            continue
        why = r.detail or "the invariant check returned false"
        again = run_sim(main, s, **net_kw)
        replays = again.trace_hash == r.trace_hash and again.status == r.status
        return {
            "verdict": "violation", "seed": s, "failure": r.status, "detail": why,
            "replays": replays, "run": r.to_dict(), "seeds_run": ran,
            "bound": _bound(ran, net_kw),
        }  # fmt: skip
    return {"verdict": "ok", "seeds_run": ran, "bound": _bound(ran, net_kw),
            "detail": "no failure in the seeds run"}  # fmt: skip


def _bound(seeds: int, net_kw: dict[str, float]) -> str:
    cfg = ", ".join(f"{k}={v}" for k, v in sorted(net_kw.items())) or "default network"
    return (
        f"{seeds} seeds (one schedule each), virtual-time asyncio only ({cfg}); real sockets, "
        "threads and wall-clock reads are not simulated"
    )
