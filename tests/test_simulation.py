"""Seeded asyncio simulation: virtual time, replay from a seed, drop/delay/reorder, deadlock."""

from __future__ import annotations

import asyncio
import time

from invariex.simulation import explore, run_sim


async def _sleeper(net):
    await asyncio.sleep(3000)
    return "slept"


def test_virtual_time_costs_no_real_time():
    t0 = time.monotonic()
    r = run_sim(_sleeper, 1)
    assert r.status == "ok" and r.result == "slept"
    assert r.virtual_seconds >= 3000 and time.monotonic() - t0 < 5


async def _racy_counter(net):
    """Two tasks read, yield, then write: a lost update under some interleavings."""
    box = {"n": 0}

    async def inc():
        v = box["n"]
        await asyncio.sleep(0)
        box["n"] = v + 1

    await asyncio.gather(inc(), inc(), inc())
    return box["n"]


def test_same_seed_same_run_and_different_seeds_differ():
    a, b = run_sim(_racy_counter, 7), run_sim(_racy_counter, 7)
    assert (a.result, a.trace_hash) == (b.result, b.trace_hash)
    assert len({run_sim(_racy_counter, s).trace_hash for s in range(8)}) > 1


def test_explore_finds_a_failing_seed_and_replays_it():
    rep = explore(_racy_counter, seeds=20, check=lambda n: n == 3)
    assert rep["verdict"] == "violation" and rep["replays"] is True
    assert run_sim(_racy_counter, rep["seed"]).result != 3
    assert "20 seeds" in rep["bound"] or "seeds" in rep["bound"]


async def _echo_once(net):
    async def server(r, w):
        w.write(await r.readline())

    net.listen("srv", server)
    r, w = await net.open_connection("srv")
    w.write(b"hello\n")
    return await asyncio.wait_for(r.readline(), timeout=5)


def test_network_delivers_with_delay_and_lossless_default():
    r = run_sim(_echo_once, 3)
    assert r.status == "ok" and r.result == b"hello\n" and r.net["delivered"] == 2


def test_a_dropped_message_surfaces_as_a_timeout_on_some_seed():
    rep = explore(_echo_once, seeds=40, drop=0.5)
    assert (rep["verdict"] == "violation" and "TimeoutError" in rep["detail"]) or "Timeout" in rep[
        "detail"
    ]
    assert rep["replays"] is True


async def _reorder(net):
    got = []

    async def server(r, w):
        for _ in range(3):
            got.append(await r.readline())

    net.listen("s", server)
    _r, w = await net.open_connection("s")
    for i in range(3):
        w.write(f"{i}\n".encode())
    await asyncio.sleep(1)
    return b"".join(got)


def test_messages_can_arrive_in_a_different_order():
    outs = {run_sim(_reorder, s, max_delay=0.5).result for s in range(30)}
    assert b"0\n1\n2\n" in outs and len(outs) > 1


async def _deadlock(net):
    await asyncio.Event().wait()


def test_deadlock_is_reported_not_passed():
    r = run_sim(_deadlock, 0)
    assert r.status == "deadlock"


def _load(name):
    import importlib.util
    from pathlib import Path

    path = Path(__file__).parent / "fixtures" / "sim" / f"{name}.py"
    spec = importlib.util.spec_from_file_location(name, path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def test_non_idempotent_retry_is_found_with_a_seed_and_the_fix_is_clean():
    bug = _load("retry_bug")
    rep = explore(bug.main, seeds=100, check=bug.CHECK, drop=0.3, duplicate=0.1)
    assert rep["verdict"] == "violation" and rep["replays"] is True, rep
    assert run_sim(bug.main, rep["seed"], drop=0.3, duplicate=0.1).result != 10
    fixed = _load("retry_fixed")
    ok = explore(fixed.main, seeds=100, check=fixed.CHECK, drop=0.3, duplicate=0.1)
    assert ok["verdict"] == "ok" and ok["seeds_run"] == 100
