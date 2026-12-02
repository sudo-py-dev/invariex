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
