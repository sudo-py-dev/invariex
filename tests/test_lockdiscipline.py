"""Lock-discipline inference: inconsistently guarded fields rank above plain lock users."""

from invariex.lockdiscipline import analyze_source
from invariex.targets import find_targets

MIXED = """
import threading

class Account:
    def __init__(self):
        self._lock = threading.Lock()
        self.balance = 0

    def deposit(self, n):
        with self._lock:
            self.balance += n

    def peek(self):
        return self.balance  # no lock here

    def reset(self):
        self.balance = 0  # nor here
"""

PLAIN = """
import threading

class Counter:
    def __init__(self):
        self._lock = threading.Lock()
        self.n = 0

    def inc(self):
        with self._lock:
            self.n += 1

    def get(self):
        with self._lock:
            return self.n

    def add(self, k):
        with self._lock:
            self.n += k
"""


def test_mixed_field_is_reported_with_both_lines():
    reps = analyze_source(MIXED)
    assert [(r.cls, r.field, r.lock) for r in reps] == [("Account", "balance", "_lock")]
    assert reps[0].guarded_line == 11 and {a.line for a in reps[0].unguarded} == {14, 17}
    assert "without it" in reps[0].text()


def test_consistent_class_is_clean():
    assert analyze_source(PLAIN) == []


def test_init_only_writes_and_helpers_are_not_flagged():
    src = """
import threading
class C:
    def __init__(self):
        self._lock = threading.RLock()
        self.cfg = 1
        self.n = 0
    def a(self):
        with self._lock:
            self.n += 1
            return self.cfg
    def b(self):
        return self.cfg          # cfg is never written after __init__: fine
    def _bump_locked(self):
        self.n += 1              # caller holds the lock by naming convention
"""
    assert analyze_source(src) == []


def test_acquire_release_counts_as_guarded():
    src = """
import threading
class C:
    def __init__(self):
        self.mu = threading.Lock()
        self.v = 0
    def a(self):
        self.mu.acquire()
        self.v += 1
        self.mu.release()
    def b(self):
        self.v = 5
"""
    reps = analyze_source(src)
    assert [r.field for r in reps] == ["v"]
    assert analyze_source("def broken(:\n") == []


def test_find_targets_ranks_mixed_above_plain_lock_users(tmp_path):
    (tmp_path / "plain.py").write_text(PLAIN)
    (tmp_path / "mixed.py").write_text(MIXED)
    ranked = find_targets(str(tmp_path))
    assert [t.path for t in ranked][:2] == ["mixed.py", "plain.py"]
    top = ranked[0]
    assert top.score > ranked[1].score and top.signals["lock-discipline"] == 1
    assert any(h.kind == "lock-discipline" for h in top.hits)


def test_guardedby_and_clang_annotations_are_stated_intent(tmp_path):
    (tmp_path / "Bank.java").write_text(
        'class Bank {\n  @GuardedBy("lock") private int total;\n  synchronized void f() {}\n}\n'
    )
    (tmp_path / "q.cc").write_text(
        "class Q {\n  int n GUARDED_BY(mu);\n  void f() REQUIRES(mu);\n  std::mutex mu;\n};\n"
    )
    by_path = {t.path: t for t in find_targets(str(tmp_path))}
    java = by_path["Bank.java"]
    assert java.intents[0].kind == "guarded-by" and "lock" in java.intents[0].text
    cc = by_path["q.cc"]
    assert [h.kind for h in cc.intents[:2]] == ["guarded-by", "guarded-by"]


def test_dict_item_mutation_race_is_reported():
    src = """
import threading

class SessionCache:
    def __init__(self):
        self._lock = threading.Lock()
        self._sessions = {}

    def put(self, sid, s):
        with self._lock:
            self._sessions[sid] = s

    def clear_expired(self, now):
        for sid, s in list(self._sessions.items()):
            if s.expires < now:
                del self._sessions[sid]
"""
    reps = analyze_source(src)
    assert [(r.cls, r.field) for r in reps] == [("SessionCache", "_sessions")]
    assert any(a.write for a in reps[0].unguarded)


def test_mutating_method_calls_count_as_writes():
    src = """
import threading

class Q:
    def __init__(self):
        self._lock = threading.Lock()
        self._items = []

    def push(self, x):
        with self._lock:
            self._items.append(x)

    def drain(self):
        self._items.clear()
"""
    reps = analyze_source(src)
    assert [(r.cls, r.field) for r in reps] == [("Q", "_items")]


def test_two_different_locks_are_reported():
    src = """
import threading

class Router:
    def __init__(self):
        self._read_lock = threading.Lock()
        self._write_lock = threading.Lock()
        self._generation = 0

    def bump_readers(self):
        with self._read_lock:
            self._generation += 1

    def rebalance(self):
        with self._write_lock:
            self._generation += 1
"""
    (rep,) = analyze_source(src)
    assert rep.field == "_generation"
    assert rep.different is not None
    assert "different locks" in rep.text()


def test_extra_shared_lock_stays_clean():
    src = """
import threading

class C:
    def __init__(self):
        self._lock = threading.Lock()
        self._busy_lock = threading.Lock()
        self.n = 0

    def a(self):
        with self._lock:
            self.n += 1

    def b(self):
        with self._lock:
            with self._busy_lock:
                self.n += 1
"""
    assert analyze_source(src) == []


def test_simple_lock_alias_is_followed():
    src = """
import threading

class C:
    def __init__(self, lock):
        self.cache_lock = lock
        self.hits = 0

    def __call__(self):
        lock = self.cache_lock
        with lock:
            self.hits += 1

    def clear(self):
        with self.cache_lock:
            self.hits = 0
"""
    assert analyze_source(src) == []


def test_reference_read_of_never_rebound_collection_is_clean():
    src = """
import threading

class C:
    def __init__(self, lock):
        self.cache_lock = lock
        self._data = {}

    def get(self, k):
        data = self._data
        with self.cache_lock:
            return data.get(k)

    def put(self, k, v):
        with self.cache_lock:
            self._data[k] = v
"""
    assert analyze_source(src) == []


def test_non_lock_context_manager_is_not_a_guard():
    # the cachetools _Timer pattern: `with self.timer:` freezes time, it is
    # not mutual exclusion, so it must not mark accesses as guarded
    src = """
class C:
    def __init__(self, timer):
        self.timer = timer
        self._items = {}

    def put(self, k, v):
        self._items[k] = v

    def snapshot(self):
        with self.timer as t:
            return dict(self._items)
"""
    assert analyze_source(src) == []
