"""A leader keeps revoking leases after it lost leadership (TOCTOU).

The leader takes a batch of expired leases, checks that it is still leader once
per batch, then revokes each. If leadership moves mid-batch the new leader may
already have renewed a lease; the old leader, working from stale data, revokes
it anyway. Modelled on a real bug class in Raft-based key-value stores.

Fault: leadership changes and the new leader renews the second lease.
Invariant: a node that is no longer leader never revokes a renewed lease.
"""

from ..checker import ConcurrencyModel, Fault

INITIAL = {
    "leader": 0,
    "renewed": {"l1": False, "l2": False},
    "revoked": [],
    "believes_leader": False,
    "stale_revoke": False,
}


def check_leader_once(state, tid):
    state["believes_leader"] = state["leader"] == 0
    return state


def _revoke(lease):
    def op(state, tid):
        # buggy: relies on the once-per-batch check, no re-check before acting.
        if state["believes_leader"]:
            if state["leader"] != 0 and state["renewed"][lease]:
                state["stale_revoke"] = True
            state["revoked"].append(lease)
        return state

    return op


def leadership_change(state):
    state["leader"] = 1
    state["renewed"]["l2"] = True
    return state


def invariant(state) -> bool:
    return not state["stale_revoke"]


MODEL = ConcurrencyModel(
    name="stale_leader_revoke",
    initial=INITIAL,
    ops=[("noop", lambda s, t: s)],
    programs=[
        [
            ("check_leader_once", check_leader_once),
            ("revoke_l1", _revoke("l1")),
            ("revoke_l2", _revoke("l2")),
        ]
    ],
    faults=[Fault("leadership_change", leadership_change, limit=1)],
    invariant=invariant,
    threads=1,
    invariant_desc="a stale leader revoked a lease renewed by the new leader",
)
