"""Eviction versus in-flight use: disposal plus handout on the same container."""

from __future__ import annotations

from invariex.eviction import analyze_source

BUGGY = """
class Manager:
    def __init__(self, size):
        self.pools = SizedMap(size, dispose_func=lambda p: p.close())

    def acquire(self, key):
        pool = self.pools.get(key)
        if pool is None:
            pool = Pool(key)
            self.pools.set(key, pool)
        return pool
"""

FIXED = BUGGY.replace(", dispose_func=lambda p: p.close()", "")


def test_disposal_plus_handout_is_flagged():
    (r,) = analyze_source(BUGGY)
    assert r.container == "pools" and r.function == "acquire"
    assert "in use" in r.text()


def test_no_disposal_callback_is_clean():
    assert analyze_source(FIXED) == []


def test_disposal_without_handout_is_clean():
    src = """
class Cache:
    def __init__(self, size):
        self.items = SizedMap(size, dispose_func=lambda v: v.close())

    def put(self, key, value):
        self.items.set(key, value)

    def has(self, key):
        return self.items.get(key) is not None
"""
    # get() result is not returned, only inspected: entries never leave the object
    assert analyze_source(src) == []


def test_subscript_handout_is_flagged():
    src = BUGGY.replace("self.pools.get(key)", "self.pools[key]")
    (r,) = analyze_source(src)
    assert r.container == "pools"


def test_evict_loop_plus_handout_is_flagged():
    src = """
class Store:
    def evict(self):
        while len(self.data) > self.maxsize:
            key, value = self.data.popitem()
            value.close()

    def fetch(self, key):
        return self.data[key]
"""
    (r,) = analyze_source(src)
    assert r.container == "data" and r.function == "fetch"


def test_unparseable_is_clean():
    assert analyze_source("def broken(:\n") == []
