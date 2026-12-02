"""Template: a side effect at most once. Send a notification if `sent` is false.

Both threads read `sent == False`, then both send. FIXED tests and sets the flag in one step.
"""

from ..checker import ConcurrencyModel
from .invariants import at_most_once

INITIAL = {"sent": False, "sends": 0, "go": {0: False, 1: False}}


def check_unsent(state, tid):
    state["go"][tid] = not state["sent"]
    return state


def send_if_checked(state, tid):
    if state["go"][tid]:  # buggy: acts on a stale check
        state["sent"] = True
        state["sends"] += 1
    return state


def test_and_set(state, tid):
    if not state["sent"]:
        state["sent"] = True
        state["sends"] += 1
    return state


INV = at_most_once("sends")
MODEL = ConcurrencyModel(
    name="inv_at_most_once",
    initial=INITIAL,
    ops=[("check_unsent", check_unsent), ("send", send_if_checked)],
    invariant=INV,
    threads=2,
    invariant_desc="the notification is sent at most once",
)
FIXED = ConcurrencyModel(
    name="inv_at_most_once_fixed",
    initial=INITIAL,
    ops=[("test_and_set", test_and_set)],
    invariant=INV,
    threads=2,
    invariant_desc="the notification is sent at most once",
)
