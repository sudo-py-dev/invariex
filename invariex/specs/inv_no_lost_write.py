"""Template: no lost write. Each thread adds its own item to a shared set by copy and replace.

Both copy the empty set, add their item and store it back, so one acknowledged item
disappears. FIXED adds in place in one step.
"""

from ..checker import ConcurrencyModel
from .invariants import no_lost_write

INITIAL = {"data": [], "acked": [], "copy": {0: None, 1: None}}


def read_copy(state, tid):
    state["copy"][tid] = list(state["data"])
    return state


def store_copy(state, tid):
    state["data"] = [*state["copy"][tid], tid]  # buggy: overwrites a concurrent add
    state["acked"].append(tid)
    return state


def add_in_place(state, tid):
    state["data"].append(tid)
    state["acked"].append(tid)
    return state


INV = no_lost_write("data", "acked")
MODEL = ConcurrencyModel(
    name="inv_no_lost_write",
    initial=INITIAL,
    ops=[("read_copy", read_copy), ("store", store_copy)],
    invariant=INV,
    threads=2,
    invariant_desc="an acknowledged write is still present",
)
FIXED = ConcurrencyModel(
    name="inv_no_lost_write_fixed",
    initial=INITIAL,
    ops=[("add", add_in_place)],
    invariant=INV,
    threads=2,
    invariant_desc="an acknowledged write is still present",
)
