"""Classic lost-update race: read-modify-write without a lock.

Two threads each do `tmp = counter; tmp += 1; counter = tmp`. Under some
interleavings an increment is lost, so the invariant "counter == increments
applied" fails. The checker finds the losing schedule and returns it as a
counterexample trace.
"""

from ..checker import ConcurrencyModel

INITIAL = {"counter": 0, "applied": 0, "tmp": {0: None, 1: None}}


def read(state, tid):
    state["tmp"][tid] = state["counter"]
    return state


def write(state, tid):
    # buggy: writes back a stale local copy instead of counter + 1
    state["counter"] = state["tmp"][tid] + 1
    state["applied"] += 1
    return state


def invariant(state) -> bool:
    # every completed read-write pair should have incremented the counter.
    return state["counter"] == state["applied"]


MODEL = ConcurrencyModel(
    name="lost_update",
    initial=INITIAL,
    ops=[("read", read), ("write", write)],
    invariant=invariant,
    threads=2,
    invariant_desc="lost update: counter < number of applied increments",
)
