"""Target and intent extraction."""

from __future__ import annotations

from invariex.cli import main
from invariex.targets import find_targets, format_targets
from invariex.tools import registry

LEASE = """\
// The lease must be revoked before a new leader takes over.
// Invariant: at most one holder per epoch.
fn renew(&self) {
    if self.leader.is_none() {
        let g = self.state.lock().unwrap();
        self.epoch.fetch_add(1, Ordering::SeqCst);
        retry_with_backoff(|| self.fsync());
    }
}
"""


def _repo(tmp_path):
    (tmp_path / "src").mkdir()
    (tmp_path / "src" / "lease.rs").write_text(LEASE)
    (tmp_path / "src" / "util.rs").write_text("pub fn add(a: i32, b: i32) -> i32 { a + b }\n")
    (tmp_path / "src" / "chat.rs").write_text("tx.send(1); tx.send(2); rx.recv();\n")
    (tmp_path / "tests").mkdir()
    (tmp_path / "tests" / "test_lease.rs").write_text(
        "fn test_lease_never_double_held() { let m = Mutex::new(0); }\n"
    )
    (tmp_path / "docs.md").write_text("The lease module guarantees exactly once renewal.\n")
    (tmp_path / "node_modules").mkdir()
    (tmp_path / "node_modules" / "x.js").write_text("Mutex Mutex Mutex lock( lock(\n")
    return tmp_path


def test_ranks_risky_file_first_with_file_line(tmp_path):
    found = find_targets(str(_repo(tmp_path)))
    assert found[0].path == "src/lease.rs"
    assert {"lock", "atomic", "durability"} <= set(found[0].signals)
    assert any(h.line == 5 and h.kind == "lock" for h in found[0].hits)
    assert "src/util.rs" not in [t.path for t in found]
    assert all("node_modules" not in t.path for t in found)


def test_extracts_stated_intent_from_comments_and_docs(tmp_path):
    t = find_targets(str(_repo(tmp_path)))[0]
    texts = " | ".join(h.text for h in t.intents)
    assert "must be revoked" in texts and "at most one holder" in texts
    assert any(h.kind.startswith("from docs.md") and "exactly once" in h.text for h in t.intents)


def test_tests_are_not_targets_but_inform_intent(tmp_path):
    found = find_targets(str(_repo(tmp_path)))
    assert all(not t.is_test for t in found)
    with_tests = find_targets(str(tmp_path), include_tests=True)
    assert any(t.is_test for t in with_tests)


def test_repeated_primitive_does_not_dominate(tmp_path):
    found = find_targets(str(_repo(tmp_path)))
    assert found[0].score > next(t for t in found if t.path == "src/chat.rs").score


def test_tool_fences_output_and_returns_structured_data(tmp_path):
    res = registry["find_targets"](str(_repo(tmp_path))).run(limit=3)
    assert res.ok and "untrusted_repo_content" in res.content
    assert res.data["targets"][0]["locations"][0].startswith("src/lease.rs:")


def test_cli_targets(tmp_path, capsys):
    assert main(["targets", str(_repo(tmp_path)), "--limit", "2"]) == 0
    out = capsys.readouterr().out
    assert "src/lease.rs" in out and "score=" in out


def test_empty_repo(tmp_path):
    assert format_targets(find_targets(str(tmp_path))) == "(no concurrency-relevant code found)"


TWO_LOCKS = """\
import threading


class ShardRouter:
    def __init__(self):
        self._read_lock = threading.Lock()
        self._write_lock = threading.Lock()
        self._routes = {}

    def add_route(self, key, shard):
        with self._read_lock:
            self._routes[key] = shard

    def rebalance(self, key, shard):
        with self._write_lock:
            self._routes[key] = shard
"""


def test_two_locks_report_has_no_unguarded_access(tmp_path):
    # A field guarded by two different locks yields a report with no unguarded
    # access; ranking used to crash indexing it (IndexError).
    (tmp_path / "router.py").write_text(TWO_LOCKS)
    (t,) = find_targets(str(tmp_path))
    assert t.signals["lock-discipline"] == 1
    hit = next(h for h in t.hits if h.kind == "lock-discipline")
    assert hit.line == 16  # the write under _write_lock
    assert "different locks" in hit.text


def test_unlocked_thread_counter_ranks_the_file(tmp_path):
    (tmp_path / "svc.py").write_text(
        "import threading\ncount = 0\n\ndef work():\n    global count\n    count += 1\n\n"
        "for _ in range(4):\n    threading.Thread(target=work).start()\n"
    )
    (tmp_path / "plain.py").write_text("def f():\n    return 1\n")
    found = {t.path: t for t in find_targets(str(tmp_path))}
    assert "unsynchronized-rmw" in found["svc.py"].signals
    assert "plain.py" not in found or "unsynchronized-rmw" not in found["plain.py"].signals


def test_unlocked_lazy_singleton_is_a_signal_in_a_threaded_file(tmp_path):
    (tmp_path / "reg.py").write_text(
        "import threading\n_c = None\n\ndef get():\n    global _c\n    if _c is None:\n"
        "        _c = make()\n    return _c\n"
    )
    found = {t.path: t for t in find_targets(str(tmp_path))}
    assert "lazy-init" in found["reg.py"].signals


def test_unguarded_check_then_set_is_a_signal_in_a_threaded_file(tmp_path):
    (tmp_path / "cache.py").write_text(
        "import threading\ncache = {}\n\ndef get(k):\n    if k not in cache:\n"
        "        cache[k] = load(k)\n    return cache[k]\n"
    )
    (tmp_path / "plain.py").write_text("def f():\n    return 1\n")
    found = {t.path: t for t in find_targets(str(tmp_path))}
    assert "unguarded-check-act" in found["cache.py"].signals
    assert "plain.py" not in found or "unguarded-check-act" not in found["plain.py"].signals
