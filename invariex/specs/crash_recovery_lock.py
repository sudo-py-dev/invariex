"""A worker crashes while holding a lock; recovery runs without releasing it.

Two workers update shared state under a lock. A worker can crash between taking
the lock and releasing it. The recovery program restarts the worker but forgets
to release the lock it held, so the other worker can never proceed.

Invariant (liveness proxy): the lock is never held by a crashed-and-recovered
worker.
"""

from ..checker import ConcurrencyModel

INITIAL = {"lock": None, "done": [], "orphaned": False}


def acquire(state, tid):
    if state["lock"] is None:
        state["lock"] = tid
    return state


def work(state, tid):
    if state["lock"] == tid:
        state["done"].append(tid)
    return state


def release(state, tid):
    if state["lock"] == tid:
        state["lock"] = None
    return state


def recover(state, tid):
    # buggy: restarts without releasing a lock this worker held when it crashed.
    if state["lock"] == tid:
        state["orphaned"] = True
    return state


def on_crash(state, tid):
    return state  # the lock lives in shared storage and survives the crash


def invariant(state) -> bool:
    return not state["orphaned"]


MODEL = ConcurrencyModel(
    name="crash_recovery_lock",
    initial=INITIAL,
    ops=[("acquire", acquire), ("work", work), ("release", release)],
    max_crashes=1,
    recovery=[("recover", recover)],
    on_crash=on_crash,
    invariant=invariant,
    threads=2,
    invariant_desc="a recovered worker still holds the lock it held when it crashed",
)
