"""A known race: read-modify-write on a shared counter without a lock."""

import threading

n = 0


def work():
    global n
    for _ in range(300):
        v = n
        n = v + 1


ts = [threading.Thread(target=work) for _ in range(4)]
for t in ts:
    t.start()
for t in ts:
    t.join()
assert n == 1200, f"lost updates: {n} != 1200"
