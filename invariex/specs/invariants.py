"""Generic default invariants: templates the agent instantiates when the code states none.

Each template returns an ``Invariant`` (``state -> bool``) for a ``ConcurrencyModel`` plus,
through ``TEMPLATES``, a description of the state it expects. Instantiate one, write the
ops from the code, and still run ``check_model_sanity``: a template that is true in every
reachable state, or whose ops never touch its keys, is vacuous and proves nothing.

Every template has a failing and a passing example: ``invariex.specs.inv_<name>`` exposes
``MODEL`` (the bug, the checker finds it) and ``FIXED`` (the repaired ops, no violation
within the bound).
"""

from __future__ import annotations

from collections.abc import Callable, Sequence
from typing import Any

Invariant = Callable[[dict], bool]


def conservation(keys: Sequence[str], total: Any) -> Invariant:
    """The sum of ``state[k]`` over ``keys`` always equals ``total`` (money, stock, tokens)."""
    keys = tuple(keys)
    return lambda s: sum(s[k] for k in keys) == total


def monotonic(history_key: str) -> Invariant:
    """``state[history_key]`` (a list of the values a field took, appended on every write,
    e.g. an epoch, term or version) never decreases."""
    return lambda s: all(a <= b for a, b in zip(s[history_key], s[history_key][1:], strict=False))


def unique_ids(issued_key: str) -> Invariant:
    """The ids in the list ``state[issued_key]`` are all distinct."""
    return lambda s: len(s[issued_key]) == len(set(s[issued_key]))


def at_most_once(count_key: str, limit: int = 1) -> Invariant:
    """A side effect (send, charge, create) happened at most ``limit`` times."""
    return lambda s: s[count_key] <= limit


def no_stale_act(stale_key: str) -> Invariant:
    """Check-and-act under one lock: no act ran on a check that stopped being true.

    Model it by having the act op add 1 to ``state[stale_key]`` whenever the condition it
    checked earlier no longer holds when it acts.
    """
    return lambda s: s[stale_key] == 0


def no_lost_write(data_key: str, acked_key: str) -> Invariant:
    """Every write that was acknowledged (in the set ``state[acked_key]``) is still present
    in ``state[data_key]``."""
    return lambda s: set(s[acked_key]) <= set(s[data_key])


TEMPLATES: dict[str, dict[str, str]] = {
    "conservation": {
        "factory": "conservation(keys, total)",
        "use": "ledgers, balances, inventory, token buckets: the parts always sum to a constant",
        "module": "invariex.specs.inv_conservation",
    },
    "monotonic": {
        "factory": "monotonic(history_key)",
        "use": "epoch, term, generation or version numbers that must never go backwards",
        "module": "invariex.specs.inv_monotonic",
    },
    "unique_ids": {
        "factory": "unique_ids(issued_key)",
        "use": "id, sequence or ticket allocators",
        "module": "invariex.specs.inv_unique_ids",
    },
    "at_most_once": {
        "factory": "at_most_once(count_key, limit=1)",
        "use": "emails, charges, webhooks, resource creation: one side effect per request",
        "module": "invariex.specs.inv_at_most_once",
    },
    "no_stale_act": {
        "factory": "no_stale_act(stale_key)",
        "use": "a check and the act it guards must happen under the same lock",
        "module": "invariex.specs.inv_check_act_lock",
    },
    "no_lost_write": {
        "factory": "no_lost_write(data_key, acked_key)",
        "use": "read-modify-write on shared collections: an acknowledged write must survive",
        "module": "invariex.specs.inv_no_lost_write",
    },
}
