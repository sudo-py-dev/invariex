"""Lease-revocation race that can double-charge.

A client holds a lease and performs a charge. A revoker expires the lease. If
the holder checks `valid` and then charges without the check and the charge
being atomic, a concurrent revoke-and-reacquire can let two charges land for
one lease epoch. Invariant: at most one charge per epoch.
"""

from ..checker import ConcurrencyModel

INITIAL = {"epoch": 1, "valid": True, "charged_epochs": [], "seen_valid": {0: False, 1: False}}


def check_lease(state, tid):
    state["seen_valid"][tid] = state["valid"]
    return state


def charge(state, tid):
    # buggy: charges based on a stale `seen_valid`, not a re-check under lock.
    if state["seen_valid"][tid]:
        state["charged_epochs"].append(state["epoch"])
    return state


def invariant(state) -> bool:
    # no epoch is charged more than once.
    ce = state["charged_epochs"]
    return len(ce) == len(set(ce))


MODEL = ConcurrencyModel(
    name="lease_double_charge",
    initial=INITIAL,
    ops=[("check_lease", check_lease), ("charge", charge)],
    invariant=invariant,
    threads=2,
    invariant_desc="double charge: an epoch was charged twice",
)
