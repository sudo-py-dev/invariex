"""Concurrent withdrawals lose money (lost-update on a balance).

Two threads each withdraw 1 from a balance of 1. Both read the balance, both
see it is sufficient, both write `seen - 1`. Two withdrawals succeed, but the
balance only drops by one: a unit of money vanishes from the ledger.

Invariant (conservation): the drop in balance equals the total withdrawn.
"""

from ..checker import ConcurrencyModel

START_BALANCE = 1
AMOUNT = 1
INITIAL = {"balance": START_BALANCE, "withdrawn": 0, "seen": {0: None, 1: None}}


def read_balance(state, tid):
    state["seen"][tid] = state["balance"]
    return state


def withdraw(state, tid):
    # buggy: decides and writes from a stale local read, no compare-and-swap.
    seen = state["seen"][tid]
    if seen is not None and seen >= AMOUNT:
        state["balance"] = seen - AMOUNT
        state["withdrawn"] += AMOUNT
    return state


def invariant(state) -> bool:
    # Money is conserved: what left the account equals what was withdrawn.
    return (START_BALANCE - state["balance"]) == state["withdrawn"]


MODEL = ConcurrencyModel(
    name="bank_overdraft",
    initial=INITIAL,
    ops=[("read_balance", read_balance), ("withdraw", withdraw)],
    invariant=invariant,
    threads=2,
    invariant_desc="money not conserved: a concurrent withdrawal was lost",
)
