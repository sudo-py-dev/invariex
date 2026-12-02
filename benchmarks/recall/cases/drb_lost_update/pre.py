import threading
import time

class Sum:
    def __init__(self):
        self.total = 0

    def add(self, n):
        t = self.total
        time.sleep(0.0005)
        self.total = t + n
        return self.total


def make():
    return Sum()


def apply(obj, op, args):
    return getattr(obj, op)(*args)


def generate(rng):
    return [[["add", [1]], ["add", [1]]] for _ in range(3)]
