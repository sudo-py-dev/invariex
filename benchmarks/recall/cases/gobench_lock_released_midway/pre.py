import threading
import time

class Stat:
    def __init__(self):
        self.v = 0
        self._lock = threading.Lock()

    def incr(self):
        with self._lock:
            v = self.v
        time.sleep(0.0005)
        with self._lock:
            self.v = v + 1
            return self.v


def make():
    return Stat()


def apply(obj, op, args):
    return getattr(obj, op)(*args)


def generate(rng):
    return [[["incr", []], ["incr", []]] for _ in range(3)]
