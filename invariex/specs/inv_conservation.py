"""Template: conservation of a sum. Transfer between two accounts from a stale read.

Each thread reads A, then writes A back as `seen - 1` and credits B. Two threads that both
read the same A lose a debit, so A + B drifts from 10. FIXED does the move in one step.
"""

from ..checker import ConcurrencyModel
from .invariants import conservation

INITIAL = {"a": 5, "b": 5, "seen": {0: None, 1: None}}


def read_a(state, tid):
    state["seen"][tid] = state["a"]
    return state


def move_stale(state, tid):
    state["a"] = state["seen"][tid] - 1  # buggy: stale local copy
    state["b"] += 1
    return state


def move_atomic(state, tid):
    state["a"] -= 1
    state["b"] += 1
    return state


INV = conservation(["a", "b"], 10)
MODEL = ConcurrencyModel(
    name="inv_conservation",
    initial=INITIAL,
    ops=[("read_a", read_a), ("move", move_stale)],
    invariant=INV,
    threads=2,
    invariant_desc="a + b == 10 (conservation of a sum)",
)
FIXED = ConcurrencyModel(
    name="inv_conservation_fixed",
    initial=INITIAL,
    ops=[("move", move_atomic)],
    invariant=INV,
    threads=2,
    invariant_desc="a + b == 10 (conservation of a sum)",
)
