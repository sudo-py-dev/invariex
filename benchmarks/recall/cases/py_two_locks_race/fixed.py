import threading


class ShardRouter:
    """Fixed: one lock guards every access, reached through a local alias."""

    def __init__(self):
        self._lock = threading.Lock()
        self._routes = {}

    def lookup(self, key):
        lock = self._lock
        with lock:
            return self._routes.get(key)

    def add_route(self, key, shard):
        lock = self._lock
        with lock:
            self._routes[key] = shard

    def rebalance(self, key, shard):
        lock = self._lock
        with lock:
            self._routes[key] = shard
