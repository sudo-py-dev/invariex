"""Check-then-act across an await: two coroutines both pass the balance check.

An asyncio task only yields at an ``await``, so each await is a point where the other
coroutine can run. Each coroutine does: check `balance >= 1`, await (the payment call),
then debit. Both can check before either debits, so the balance goes negative.
The `await_io` step changes state (it records the yield) so the model is not vacuous.

MODEL is the buggy code (the checker finds the schedule); FIXED does the check and the
debit with no await between them (or under one asyncio.Lock), which the checker clears.
"""

from ..checker import ConcurrencyModel

INITIAL = {"balance": 1, "ok": {0: False, 1: False}, "awaited": {0: False, 1: False}}


def check_balance(state, tid):
    state["ok"][tid] = state["balance"] >= 1
    return state


def await_io(state, tid):
    state["awaited"][tid] = True  # the coroutine yields here; the other one may run
    return state


def debit(state, tid):
    if state["ok"][tid]:  # buggy: acts on the check made before the await
        state["balance"] -= 1
    return state


def check_and_debit(state, tid):
    if state["balance"] >= 1:  # no await between check and act
        state["balance"] -= 1
    state["awaited"][tid] = True
    return state


def invariant(state) -> bool:
    return state["balance"] >= 0


MODEL = ConcurrencyModel(
    name="async_toctou",
    initial=INITIAL,
    ops=[("check_balance", check_balance), ("await_io", await_io), ("debit", debit)],
    invariant=invariant,
    threads=2,
    invariant_desc="balance never negative: a check made before an await still held at the debit",
)

FIXED = ConcurrencyModel(
    name="async_toctou_fixed",
    initial=INITIAL,
    ops=[("check_and_debit", check_and_debit)],
    invariant=invariant,
    threads=2,
    invariant_desc="balance never negative",
)
