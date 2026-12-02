import threading


class Stats:
    def __init__(self):
        self.mu = threading.Lock()
        self.hits = 0

    def record(self):
        with self.mu:
            self.hits += 1

    def reset(self):
        with self.mu:
            self.hits = 0
