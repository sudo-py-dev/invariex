"""Failed fsync, then a retry that "succeeds", then a reboot that loses data.

Modelled on a real class of bug in databases that log writes and call fsync. After
a failed fsync on Linux the kernel may drop the dirty pages and mark them clean,
so a second fsync reports success while the earlier data is not on disk. If a
background thread retries, sees success and clears the node's error flag, the
node accepts writes again with the lost entry silently missing.

Writer: append an entry, then fsync. Background: if the error flag is set,
retry the fsync and clear the flag on success. Fault: the first fsync fails.
Invariant: the error flag is never clear while an acknowledged entry was dropped.
"""

from ..checker import ConcurrencyModel, Fault

INITIAL = {
    "dirty": [],
    "durable": [],
    "dropped": [],
    "err": False,
    "fail_next_fsync": False,
}


def _fsync(state):
    if state["fail_next_fsync"]:
        # The kernel gives up on these pages but marks them clean.
        state["dropped"].extend(state["dirty"])
        state["dirty"] = []
        state["fail_next_fsync"] = False
        state["err"] = True
    else:
        state["durable"].extend(state["dirty"])
        state["dirty"] = []
    return state


def append(state, tid):
    state["dirty"].append("e1")
    return state


def fsync(state, tid):
    return _fsync(state)


def retry_fsync(state, tid):
    # buggy: a successful retry clears the flag even though earlier data was dropped.
    if state["err"]:
        _fsync(state)
        state["err"] = False
    return state


def io_error(state):
    state["fail_next_fsync"] = True
    return state


def invariant(state) -> bool:
    return not (not state["err"] and state["dropped"])


MODEL = ConcurrencyModel(
    name="fsync_retry",
    initial=INITIAL,
    ops=[("noop", lambda s, t: s)],
    programs=[[("append", append), ("fsync", fsync)], [("retry_fsync", retry_fsync)]],
    faults=[Fault("io_error", io_error, limit=1)],
    invariant=invariant,
    threads=2,
    invariant_desc="data loss: error flag cleared while an acknowledged entry was dropped",
)
