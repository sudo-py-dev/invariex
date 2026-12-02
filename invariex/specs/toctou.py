"""Check-then-act (TOCTOU) race: two threads both "create" a resource.

Each thread checks `exists == False`, then creates. Without atomicity, both can
pass the check before either creates, so the resource is created twice.
Invariant: a resource is created at most once.
"""

from ..checker import ConcurrencyModel

INITIAL = {"exists": False, "creates": 0, "ok_to_create": {0: False, 1: False}}


def check_absent(state, tid):
    state["ok_to_create"][tid] = not state["exists"]
    return state


def create(state, tid):
    # buggy: acts on a stale check instead of re-checking atomically.
    if state["ok_to_create"][tid]:
        state["exists"] = True
        state["creates"] += 1
    return state


def invariant(state) -> bool:
    return state["creates"] <= 1


MODEL = ConcurrencyModel(
    name="toctou",
    initial=INITIAL,
    ops=[("check_absent", check_absent), ("create", create)],
    invariant=invariant,
    threads=2,
    invariant_desc="TOCTOU: resource created more than once",
)
