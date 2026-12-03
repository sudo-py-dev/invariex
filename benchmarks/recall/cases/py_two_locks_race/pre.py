import threading


class ShardRouter:
    """Reads use the read lock; rebalancing switched to the write lock."""

    def __init__(self):
        self._read_lock = threading.Lock()
        self._write_lock = threading.Lock()
        self._routes = {}

    def lookup(self, key):
        with self._read_lock:
            return self._routes.get(key)

    def add_route(self, key, shard):
        with self._read_lock:
            self._routes[key] = shard

    def rebalance(self, key, shard):
        with self._write_lock:
            self._routes[key] = shard
