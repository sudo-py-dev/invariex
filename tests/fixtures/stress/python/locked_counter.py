"""Same counter, with a lock: must stay clean under stress."""

import threading

n = 0
lock = threading.Lock()


def work():
    global n
    for _ in range(300):
        with lock:
            v = n
            n = v + 1


ts = [threading.Thread(target=work) for _ in range(4)]
for t in ts:
    t.start()
for t in ts:
    t.join()
assert n == 1200
