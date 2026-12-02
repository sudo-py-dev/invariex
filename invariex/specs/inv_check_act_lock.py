"""Template: check and act under the same lock. Reserve the last unit of stock.

BUG: the stock check happens before taking the lock, the decrement inside it, so a second
thread acts on a check that is no longer true. The act records that as a stale act.
FIXED takes the lock first, then checks and acts.
"""

from ..checker import ConcurrencyModel
from .invariants import no_stale_act

INITIAL = {"stock": 1, "held": None, "ok": {0: False, 1: False}, "stale": 0}


def check(state, tid):
    state["ok"][tid] = state["stock"] > 0
    return state


def acquire(state, tid):
    state["held"] = tid
    return state


def can_acquire(state, tid):
    return state["held"] is None


def act(state, tid):
    if state["ok"][tid]:
        if state["stock"] <= 0:
            state["stale"] += 1  # the check was true, the world is not
        state["stock"] -= 1
    return state


def release(state, tid):
    state["held"] = None
    return state


INV = no_stale_act("stale")
MODEL = ConcurrencyModel(
    name="inv_check_act_lock",
    initial=INITIAL,
    ops=[
        ("check", check),
        ("acquire", acquire, can_acquire),
        ("act", act),
        ("release", release),
    ],
    invariant=INV,
    threads=2,
    invariant_desc="no act runs on a stale check",
)
FIXED = ConcurrencyModel(
    name="inv_check_act_lock_fixed",
    initial=INITIAL,
    ops=[
        ("acquire", acquire, can_acquire),
        ("check", check),
        ("act", act),
        ("release", release),
    ],
    invariant=INV,
    threads=2,
    invariant_desc="no act runs on a stale check",
)
