"""Template: a monotonic epoch. A slow writer overwrites a newer epoch with an older one.

T0 reads the epoch and later writes `seen + 1`; T1 advances it by 2 in between, so T0 then
writes the epoch backwards. FIXED writes `max(current, seen + 1)`.
"""

from ..checker import ConcurrencyModel
from .invariants import monotonic

INITIAL = {"epoch": 0, "history": [0], "seen": None}


def read(state, tid):
    state["seen"] = state["epoch"]
    return state


def write_stale(state, tid):
    state["epoch"] = state["seen"] + 1  # buggy: ignores a newer epoch
    state["history"].append(state["epoch"])
    return state


def write_max(state, tid):
    state["epoch"] = max(state["epoch"], state["seen"] + 1)
    state["history"].append(state["epoch"])
    return state


def advance(state, tid):
    state["epoch"] += 2
    state["history"].append(state["epoch"])
    return state


INV = monotonic("history")
MODEL = ConcurrencyModel(
    name="inv_monotonic",
    initial=INITIAL,
    ops=[],
    programs=[[("read", read), ("write", write_stale)], [("advance", advance)]],
    invariant=INV,
    threads=2,
    invariant_desc="the epoch never decreases",
)
FIXED = ConcurrencyModel(
    name="inv_monotonic_fixed",
    initial=INITIAL,
    ops=[],
    programs=[[("read", read), ("write", write_max)], [("advance", advance)]],
    invariant=INV,
    threads=2,
    invariant_desc="the epoch never decreases",
)
