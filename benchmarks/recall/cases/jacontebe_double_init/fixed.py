import threading
import time

class Cache:
    def __init__(self):
        self.items = {}
        self.built = 0
        self._lock = threading.Lock()

    def get(self, key):
        with self._lock:
            if key not in self.items:
                time.sleep(0.0005)
                self.built += 1
                self.items[key] = self.built
            return self.items[key]


def make():
    return Cache()


def apply(obj, op, args):
    return getattr(obj, op)(*args)


def generate(rng):
    return [[["get", ["k"]], ["get", ["k"]]] for _ in range(3)]
