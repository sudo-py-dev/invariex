"""Template: unique ids. An allocator reads the counter, then writes it back plus one.

Both threads read the same counter and issue the same id. FIXED takes and bumps it in
one step.
"""

from ..checker import ConcurrencyModel
from .invariants import unique_ids

INITIAL = {"next": 1, "issued": [], "seen": {0: None, 1: None}}


def read_next(state, tid):
    state["seen"][tid] = state["next"]
    return state


def issue_stale(state, tid):
    state["issued"].append(state["seen"][tid])  # buggy: id from the stale read
    state["next"] = state["seen"][tid] + 1
    return state


def issue_atomic(state, tid):
    state["issued"].append(state["next"])
    state["next"] += 1
    return state


INV = unique_ids("issued")
MODEL = ConcurrencyModel(
    name="inv_unique_ids",
    initial=INITIAL,
    ops=[("read_next", read_next), ("issue", issue_stale)],
    invariant=INV,
    threads=2,
    invariant_desc="no id is issued twice",
)
FIXED = ConcurrencyModel(
    name="inv_unique_ids_fixed",
    initial=INITIAL,
    ops=[("issue", issue_atomic)],
    invariant=INV,
    threads=2,
    invariant_desc="no id is issued twice",
)
