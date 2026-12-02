"""AB/BA lock ordering: each thread takes the two locks in the opposite order.

Thread 0 takes lock A then lock B. Thread 1 takes lock B then lock A. If each gets
its first lock before the other gets its second, both wait forever.

There is no invariant to break: the bug is that the threads can stop making
progress, which the checker reports as a DEADLOCK verdict with the schedule that
reaches it. Acquiring is an op with a guard (the thread waits while the lock is held).
"""

from ..checker import ConcurrencyModel

INITIAL = {"A": None, "B": None}


def _lock(name):
    def free(state, tid):
        return state[name] is None

    def take(state, tid):
        state[name] = tid
        return state

    return take, free


def _unlock(name):
    def release(state, tid):
        if state[name] == tid:
            state[name] = None
        return state

    return release


def _acquire(name):
    take, free = _lock(name)
    return (f"lock_{name}", take, free)


def _release(name):
    return (f"unlock_{name}", _unlock(name))


MODEL = ConcurrencyModel(
    name="lock_order_deadlock",
    initial=INITIAL,
    ops=[],
    programs=[
        [_acquire("A"), _acquire("B"), _release("B"), _release("A")],
        [_acquire("B"), _acquire("A"), _release("A"), _release("B")],
    ],
    invariant=lambda state: True,
    threads=2,
    invariant_desc="lock-order inversion",
)
