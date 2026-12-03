"""Cross-file resource ownership: disposal-site extraction and repo-wide linking."""

from __future__ import annotations

from invariex.lifecycle import extract, link
from invariex.targets import find_targets

MANAGER_BUGGY = """
from .pool import WidgetPool


class Manager:
    def __init__(self, size):
        self.pools = SizedMap(size, dispose_func=lambda p: p.close())

    def get(self, key):
        pool = self.pools.get(key)
        if pool is None:
            pool = WidgetPool(key)
            self.pools.set(key, pool)
        return pool
"""

MANAGER_FIXED = """
from .pool import WidgetPool


class Manager:
    def __init__(self, size):
        self.pools = SizedMap(size)

    def get(self, key):
        pool = self.pools.get(key)
        if pool is None:
            pool = WidgetPool(key)
            self.pools.set(key, pool)
        return pool
"""

POOL = """
import threading


class WidgetPool:
    def __init__(self, key):
        self.key = key
        self.lock = threading.Lock()

    def close(self):
        with self.lock:
            pass
"""


def _write(tree, files):
    for rel, src in files.items():
        p = tree / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(src)


def test_evict_callback_site():
    facts = extract(MANAGER_BUGGY, "manager.py")
    assert [(d.kind, d.line) for d in facts.disposals] == [("evict-callback", 7)]
    assert "pool" in facts.disposals[0].hints  # self.pools and lambda p


def test_no_callback_no_site():
    assert extract(MANAGER_FIXED, "manager.py").disposals == []


def test_evict_loop_site():
    src = """
class Cache:
    def evict(self):
        while len(self.data) > self.maxsize:
            key, value = self.data.popitem()
            value.close()
"""
    facts = extract(src, "cache.py")
    assert [d.kind for d in facts.disposals] == ["evict-loop"]
    assert "data" in facts.disposals[0].hints or "datum" in facts.disposals[0].hints


def test_plain_close_is_not_a_site():
    src = """
def finish(f):
    f.close()

def work(items):
    item = items.pop(0)
    return item
"""
    assert extract(src, "m.py").disposals == []


def test_unparseable_file_yields_empty_facts():
    assert extract("def broken(:\n", "x.py").disposals == []


def _targets(tmp_path, manager):
    _write(tmp_path, {"pkg/__init__.py": "", "pkg/manager.py": manager, "pkg/pool.py": POOL})
    return {t.path: t for t in find_targets(str(tmp_path), limit=10, include_tests=False)}


def test_ranker_separates_buggy_from_fixed(tmp_path):
    buggy = _targets(tmp_path / "buggy", MANAGER_BUGGY)
    fixed = _targets(tmp_path / "fixed", MANAGER_FIXED)
    assert "evict-and-dispose" in buggy["pkg/manager.py"].signals
    assert "disposed-elsewhere" in buggy["pkg/pool.py"].signals
    assert buggy["pkg/manager.py"].score > fixed["pkg/manager.py"].score
    assert buggy["pkg/pool.py"].score > fixed["pkg/pool.py"].score
    assert "disposed-elsewhere" not in fixed["pkg/pool.py"].signals


def test_link_hints_filter_unrelated_imports():
    src = MANAGER_BUGGY.replace(
        "from .pool import WidgetPool",
        "from .pool import WidgetPool\nfrom .errors import ManagerError",
    )
    facts = {
        "pkg/manager.py": extract(src, "pkg/manager.py"),
        "pkg/pool.py": extract(POOL, "pkg/pool.py"),
        "pkg/errors.py": extract("class ManagerError(Exception):\n    pass\n", "pkg/errors.py"),
    }
    facts["pkg/manager.py"].uses["ManagerError"] = 1
    linked = link(facts)
    assert "pkg/pool.py" in linked
    assert "pkg/errors.py" not in linked  # no hint match: not what the container holds
    a_path, _, names = linked["pkg/pool.py"][0]
    assert a_path == "pkg/manager.py"
    assert names == ["WidgetPool"]


def test_capacity_eviction_counts_but_teardown_and_handout_do_not():
    from invariex.lifecycle import extract

    lru = """
class Cache:
    def put(self, k, v):
        self._items[k] = v
        if len(self._items) > self.max:
            old = self._items.popitem(last=False)[1]
            old.close()
"""
    sized = """
class Cache:
    def put(self, k, v):
        while len(self._conns) >= self.limit:
            self._conns.pop(next(iter(self._conns))).close()
        self._conns[k] = v
"""
    delete = """
class Transport:
    def delete_queue(self, name):
        obj = self._queue_cache.pop(name, None)
        if obj is not None:
            obj.close()
"""
    handout = """
class Pool:
    def get_connection(self):
        conn = self._available.pop()
        if not conn.ok:
            self.other.close()
        return conn
"""
    drain = """
class Pool:
    def close_all(self):
        while self._idle:
            self._idle.popitem()[1].close()
"""
    assert [d.kind for d in extract(lru).disposals] == ["evict-loop"]
    assert [d.kind for d in extract(sized).disposals] == ["evict-loop"]
    for src in (delete, handout, drain):
        assert extract(src).disposals == []
