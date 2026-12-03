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
    # peek()'s bare `return self.balance` (line 14) is one atomic load in Python and is
    # not reported; the unguarded write in reset() is.
    assert reps[0].guarded_line == 11 and {a.line for a in reps[0].unguarded} == {17}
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


CHECK_THEN_ACT = """
import threading

class Cache:
    def __init__(self):
        self._lock = threading.Lock()
        self.value = None

    def set(self, v):
        with self._lock:
            self.value = v

    def get_or_load(self, load):
        if self.value is None:   # unguarded check of a lock-guarded field
            return load()
        return self.value
"""


def test_unguarded_read_in_a_condition_is_reported():
    reps = analyze_source(CHECK_THEN_ACT)
    assert [(r.field, [a.line for a in r.unguarded]) for r in reps] == [("value", [14])]


CALLED_CONTEXT_MANAGER = """
import contextlib, threading

class Consumer:
    def __init__(self):
        self._conn = None

    @contextlib.contextmanager
    def reconnect_on_error(self):
        yield

    def drain(self):
        with self.reconnect_on_error():
            self._conn = object()

    def start(self):
        self._conn = object()
"""


def test_a_called_context_manager_is_not_a_lock():
    assert analyze_source(CALLED_CONTEXT_MANAGER) == []


LOCKED_HELPER = """
import contextlib, threading

class Consumer:
    def __init__(self):
        self._lk = threading.Lock()
        self.subs = set()

    @contextlib.contextmanager
    def _locked(self):
        with self._lk:
            yield

    def add(self, k):
        with self._locked():
            self.subs = self.subs | {k}

    def drop(self, k):
        self.subs = self.subs - {k}
"""


def test_a_lock_named_context_helper_still_counts():
    reps = analyze_source(LOCKED_HELPER)
    assert [(r.field, r.lock) for r in reps] == [("subs", "_locked")]


COUNTING_SEMAPHORE = """
import threading

class Conn:
    def __init__(self, n):
        self._slots = threading.Semaphore(n)
        self.events = {}

    def open_stream(self, sid):
        with self._slots:
            self.events = {**self.events, sid: []}

    def close_stream(self, sid):
        self.events = {k: v for k, v in self.events.items() if k != sid}
"""


def test_a_counting_semaphore_excludes_nothing():
    assert analyze_source(COUNTING_SEMAPHORE) == []
    binary = COUNTING_SEMAPHORE.replace("Semaphore(n)", "Semaphore(1)")
    assert [r.field for r in analyze_source(binary)] == ["events"]


CALLER_HOLDS_LOCK = """
import threading

class Pool:
    def __init__(self):
        self._lock = threading.Lock()
        self._min = 0

    def getconn(self):
        with self._lock:
            return self._take()

    def _take(self):
        self._min = self._min - 1   # every caller holds self._lock

    def reset(self):
        with self._lock:
            self._min = 0
"""


def test_a_private_helper_inherits_the_lock_all_callers_hold():
    assert analyze_source(CALLER_HOLDS_LOCK) == []
    leaked = (
        CALLER_HOLDS_LOCK
        + """
    def stats(self):
        return self._take()
"""
    )
    assert [r.field for r in analyze_source(leaked)] == ["_min"]


ASYNC_LOCK = """
import asyncio

class Registry:
    def __init__(self):
        self._lock = asyncio.Lock()
        self.items = {}

    async def add(self, k, v):
        async with self._lock:
            self.items = {**self.items, k: v}{AWAIT}

    def reset(self):
        self.items = {}
"""


def test_an_asyncio_lock_that_never_awaits_guards_nothing_extra():
    # No await inside the region: the event loop already runs it atomically.
    assert analyze_source(ASYNC_LOCK.replace("{AWAIT}", "")) == []
    # With an await inside, reset() can run mid-region: report it.
    yielding = ASYNC_LOCK.replace("{AWAIT}", "\n            await asyncio.sleep(0)")
    assert [r.field for r in analyze_source(yielding)] == ["items"]
