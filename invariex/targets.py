"""Find where to look: rank files by concurrency risk and pull out stated intent.

Two cheap, deterministic passes over a repo, no LLM:

* **signals**: shared-state and distributed-systems primitives (locks, atomics,
  channels, async tasks, fsync, leases, retries, leader election, ...) with the
  file:line of each hit, summed into a score per file;
* **intent**: lines in comments, docs and test names that state an invariant
  ("must hold the lock", "exactly once", "never", "not thread-safe"), so the agent
  starts from what the authors say should be true.

The result is a ranked :class:`Target` list the agent (or ``invariex targets``)
can use to choose what to model first. Text is data from the repo and is scanned
for injection attempts like any other repo content.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from pathlib import Path, PurePosixPath
from typing import Any

from .asynccheck import analyze_c_like, analyze_python
from .checkact import analyze_source as analyze_check_act
from .languages import for_extension
from .lazyinit import analyze_source as analyze_lazy_init
from .lockdiscipline import analyze_source
from .sharedstate import analyze_source as analyze_shared_state
from .untrusted import reveal_hidden, scan

# name -> (weight, regex). Heavier weights are stronger signs of a real race or
# ordering hazard than of mere use of a primitive.
SIGNALS: dict[str, tuple[int, re.Pattern[str]]] = {
    "lock": (
        3,
        re.compile(
            r"\b(Mutex|RwLock|RLock|Lock\(|\.lock\(|\.acquire\(|synchronized|"
            r"sync\.(Mutex|RWMutex)|pthread_mutex|ReentrantLock|Semaphore)|\bflock\b"
        ),
    ),
    "atomic": (
        3,
        re.compile(
            r"\b(Atomic[A-Z]\w*|atomic\.|compare_exchange|compareAndSet|fetch_add|"
            r"\.load\(Ordering|Ordering::\w+|volatile)"
        ),
    ),
    "thread/task": (
        2,
        re.compile(
            r"\b(thread::spawn|tokio::spawn|std::thread|threading\.Thread|asyncio\.(create_task|gather)|"
            r"go func|\bgo [a-z_]\w*\(|ThreadPool|ExecutorService|Promise\.all|new Worker|spawn\()"
        ),
    ),
    "channel": (
        2,
        re.compile(r"\b(mpsc|channel|chan |Queue\(|BlockingQueue|select!|\.recv\(|\.send\()"),
    ),
    "check-then-act": (
        4,
        re.compile(
            r"\b(if\b.{0,40}\b(exists|contains|is_none|== nil|is None|not in)\b|"
            r"os\.path\.exists|\.exists\(\)|\.contains_key\()"
        ),
    ),
    "durability": (3, re.compile(r"\b(fsync|fdatasync|sync_all|sync_data|O_SYNC|msync|rename\()")),
    "distributed": (
        3,
        re.compile(
            r"\b(lease|leader|election|quorum|fencing|epoch|term\b|heartbeat|raft|paxos|"
            r"idempoten\w*|at[- ]least[- ]once|exactly[- ]once|two[- ]phase|saga)\b",
            re.I,
        ),
    ),
    "retry": (2, re.compile(r"\b(retry|retries|backoff|attempt|redeliver\w*|timeout)\b", re.I)),
    "crash-recovery": (
        2,
        re.compile(r"\b(recover\w*|replay|checkpoint|journal|wal\b|rollback|restart)\b", re.I),
    ),
}

# Lines that state what should hold.
_INTENT = re.compile(
    r"\b(must|should|always|never|invariant|guarantee[sd]?|exactly once|at most once|"
    r"only one|thread[- ]safe|not thread[- ]safe|caller (must|should)|requires? (the )?lock|"
    r"holds? the lock|protected by|guarded by|ordering|happens[- ]before|atomic(ally)?|"
    r"idempotent|no more than|at least once)\b",
    re.I,
)
_COMMENT = re.compile(r"^\s*(//+|#+|\*+|/\*+|--|;;|\"\"\"|''')|^\s*[A-Za-z].*$")
_TEST_NAME = re.compile(
    r"\b(fn|def|func|it|test)\s*\(?\s*[\"']?(test_\w+|\w*(race|concurren|atomic|lock|retry|crash|"
    r"duplicate|idempot|ordering)\w*)",
    re.I,
)

_SKIP_DIRS = {
    ".git",
    ".invariex",
    "node_modules",
    "target",
    ".venv",
    "venv",
    "__pycache__",
    "dist",
    "build",
    ".tox",
}
_DOC_EXT = {".md", ".rst", ".txt", ".adoc"}
MAX_FILE_BYTES = 400_000

# Lock discipline: a field used both with and without its lock outranks plain lock users.
DISCIPLINE_BASE = 30
DISCIPLINE_EXTRA = 6
DISCIPLINE_FIELDS_CAP = 4

# Cross-thread loop scheduling: asyncio documents loop.call_soon / call_later / call_at
# as NOT thread-safe; the only legal cross-thread entry point is call_soon_threadsafe.
# A file that runs a loop inside a threading.Thread and schedules onto it with the bare
# methods, without call_soon_threadsafe anywhere, is an ordering/startup race by
# construction, so it scores at the top of the scale, like lock discipline.
CROSS_THREAD_LOOP_BASE = 40
CROSS_THREAD_LOOP_EXTRA = 8
CROSS_THREAD_LOOP_SITES_CAP = 5
_BARE_LOOP_SCHEDULE = re.compile(r"\bloop\.call_(?:soon|later|at)\(")

# Stated lock intent: Java/Kotlin @GuardedBy, Clang thread-safety attributes, Python comments.
_GUARDED = re.compile(
    r"@GuardedBy\(\s*[\"']?([\w.]+)|\b(?:PT_)?GUARDED_BY\(\s*([\w.]+)|"
    r"\bREQUIRES(?:_SHARED)?\(\s*([\w.]+)|\bEXCLUDES\(\s*([\w.]+)|"
    r"\b(?:guarded[_ ]by)\b[:=(]?\s*[\"']?([\w.]+)",
    re.I,
)


@dataclass
class Hit:
    line: int
    kind: str
    text: str

    def to_dict(self) -> dict[str, Any]:
        return {"line": self.line, "kind": self.kind, "text": self.text}


@dataclass
class Target:
    path: str
    score: int = 0
    language: str = ""
    is_test: bool = False
    signals: dict[str, int] = field(default_factory=dict)
    hits: list[Hit] = field(default_factory=list)  # strongest signal lines, file:line
    intents: list[Hit] = field(default_factory=list)  # stated invariants
    warnings: list[dict[str, Any]] = field(default_factory=list)
    lifecycle_facts: Any = None  # lifecycle.Facts for .py files; link pass input

    def to_dict(self) -> dict[str, Any]:
        return {
            "path": self.path,
            "score": self.score,
            "language": self.language,
            "signals": self.signals,
            "locations": [f"{self.path}:{h.line}" for h in self.hits],
            "hits": [h.to_dict() for h in self.hits],
            "intents": [h.to_dict() for h in self.intents],
        }


def _is_test_path(rel: Path) -> bool:
    name = rel.name.lower()
    parts = {p.lower() for p in rel.parts[:-1]}
    return (
        bool(parts & {"test", "tests", "__tests__", "spec"})
        or name.startswith("test_")
        or any(
            name.endswith(s)
            for s in ("_test.go", "_test.py", ".test.js", ".test.ts", "_spec.rb", "tests.rs")
        )
    )


def analyze_file(path: Path, rel: Path, max_hits: int = 6, max_intents: int = 6) -> Target | None:
    try:
        if path.stat().st_size > MAX_FILE_BYTES:
            return None
        text = path.read_text("utf-8", "replace")
    except OSError:
        return None
    lang = for_extension(path.suffix.lower())
    is_doc = path.suffix.lower() in _DOC_EXT
    t = Target(
        str(rel),
        language=lang.name if lang else ("docs" if is_doc else ""),
        is_test=_is_test_path(rel),
    )
    scored: list[tuple[int, Hit]] = []
    guarded_intents: list[Hit] = []
    disc = analyze_source(text) if path.suffix.lower() == ".py" and not is_doc else []
    for r in disc:
        # A two-locks report has no unguarded access: point at the other lock's site.
        if r.unguarded:
            line = r.unguarded[0].line
        elif r.different:
            line = r.different[1]
        else:
            line = r.guarded_line
        h = Hit(line, "lock-discipline", r.text())
        scored.append((10, h))
    if disc:
        t.signals["lock-discipline"] = len(disc)
    shared = analyze_shared_state(text) if path.suffix.lower() == ".py" and not is_doc else []
    for r in shared:
        scored.append((10, Hit(r.line, "unsynchronized-rmw", r.text()[:200])))
    if shared:
        t.signals["unsynchronized-rmw"] = len(shared)
    lazy = analyze_lazy_init(text) if path.suffix.lower() == ".py" and not is_doc else []
    for r in lazy:
        scored.append((6, Hit(r.line, "lazy-init", r.text()[:200])))
    if lazy:
        t.signals["lazy-init"] = len(lazy)
    cta = analyze_check_act(text) if path.suffix.lower() == ".py" and not is_doc else []
    for r in cta:
        scored.append((6, Hit(r.line, "unguarded-check-act", r.text()[:200])))
    if cta:
        t.signals["unguarded-check-act"] = len(cta)
    ext = path.suffix.lower()
    races = []
    if not is_doc and ext == ".py":
        races = analyze_python(text)
    elif not is_doc and ext in {".js", ".jsx", ".ts", ".tsx", ".mjs", ".rs"}:
        races = analyze_c_like(text)
    for r in races:
        scored.append((10, Hit(r.write_line, "async-check-act", r.text()[:200])))
    if races:
        t.signals["async-check-act"] = len(races)
    if not is_doc and ext == ".py":
        from .lifecycle import extract

        t.lifecycle_facts = extract(text, str(rel))
        for d in t.lifecycle_facts.disposals:
            scored.append((8, Hit(d.line, "evict-and-dispose", d.text)))
        if t.lifecycle_facts.disposals:
            t.signals["evict-and-dispose"] = len(t.lifecycle_facts.disposals)
    for n, raw in enumerate(text.splitlines(), 1):
        line = raw.strip()
        if not line or len(line) > 400:
            continue
        if not is_doc:
            for kind, (weight, rx) in SIGNALS.items():
                if rx.search(line):
                    t.signals[kind] = t.signals.get(kind, 0) + 1
                    scored.append((weight, Hit(n, kind, reveal_hidden(line)[:160])))
        if not is_doc and (g := _GUARDED.search(line)):
            lock = next(x for x in g.groups() if x)
            guarded_intents.append(Hit(n, "guarded-by", f"guarded by {lock}: {line[:140]}"))
            t.signals["guarded-by"] = t.signals.get("guarded-by", 0) + 1
            scored.append((3, Hit(n, "guarded-by", reveal_hidden(line)[:160])))
        if _INTENT.search(line) and (is_doc or (_COMMENT.match(raw) and _looks_like_comment(raw))):
            t.intents.append(Hit(n, "intent", reveal_hidden(line)[:200]))
        elif t.is_test and _TEST_NAME.search(line):
            t.intents.append(Hit(n, "test", reveal_hidden(line)[:200]))
    if not scored and not (is_doc and t.intents):
        return None
    if not is_doc and ext == ".py":
        bare_sites = [m.start() for m in _BARE_LOOP_SCHEDULE.finditer(text)]
        if (
            bare_sites
            and "threading.Thread" in text
            and ("run_forever" in text or "run_until_complete" in text)
            and "call_soon_threadsafe" not in text
        ):
            t.signals["cross-thread-loop"] = len(bare_sites)
            for pos in bare_sites[:6]:
                n = text.count("\n", 0, pos) + 1
                line = text.splitlines()[n - 1].strip()
                scored.append((10, Hit(n, "cross-thread-loop", reveal_hidden(line)[:160])))
    weights = {k: v[0] for k, v in SIGNALS.items()}
    weights["guarded-by"] = 3
    weights["evict-and-dispose"] = 8
    n_disc = t.signals.pop("lock-discipline", 0)
    n_xt = t.signals.pop("cross-thread-loop", 0)
    weights["async-check-act"] = 8
    weights["unsynchronized-rmw"] = 8
    weights["lazy-init"] = 4
    weights["unguarded-check-act"] = 5
    # Diminishing returns per kind (so 200 `.send(` calls do not outrank one real hazard),
    # and a bonus for files mixing several kinds of hazard.
    t.score = sum(weights[k] * min(c, 5) for k, c in t.signals.items())
    t.score += 3 * max(0, len(t.signals) - 1)
    if n_disc:
        t.signals["lock-discipline"] = n_disc
        t.score += DISCIPLINE_BASE + DISCIPLINE_EXTRA * (min(n_disc, DISCIPLINE_FIELDS_CAP) - 1)
    if n_xt:
        t.signals["cross-thread-loop"] = n_xt
        t.score += CROSS_THREAD_LOOP_BASE + CROSS_THREAD_LOOP_EXTRA * (
            min(n_xt, CROSS_THREAD_LOOP_SITES_CAP) - 1
        )
    if t.is_test:
        t.score //= 3  # tests mention primitives; the code under test is the target
    scored.sort(key=lambda x: (-x[0], x[1].line))
    t.hits = sorted((h for _, h in scored[:max_hits]), key=lambda h: h.line)
    t.intents = (guarded_intents + t.intents)[:max_intents]
    t.warnings = scan(text, str(rel))
    return t


def _looks_like_comment(raw: str) -> bool:
    s = raw.strip()
    return (
        s.startswith(("//", "#", "*", "/*", "--", ";;", '"""', "'''"))
        or "  //" in raw
        or "  #" in raw
    )


def find_targets(
    repo: str, limit: int = 10, include_tests: bool = False, history: bool = True
) -> list[Target]:
    """Rank the repo's files by concurrency risk, strongest first.

    With ``history`` (default) and a git repo, files touched by past race, deadlock, flaky,
    lock, retry or idempotency fixes, their siblings with the same signals, and modules with a
    skipped or flaky test rank higher (see history.apply_history).
    """
    base = Path(repo).resolve()
    found: list[Target] = []
    docs: list[Target] = []
    for p in sorted(base.rglob("*")):
        rel = PurePosixPath(p.relative_to(base).as_posix())  # same report on every OS
        if not p.is_file() or _SKIP_DIRS & set(rel.parts):
            continue
        t = analyze_file(p, rel)
        if t is None:
            continue
        if t.language == "docs":
            docs.append(t)
        elif include_tests or not t.is_test:
            found.append(t)
        elif t.intents:
            docs.append(t)  # test names still inform intent
    _apply_lifecycle_links(found)
    if history:
        from .history import apply_history

        apply_history(repo, found, Hit)
    found.sort(key=lambda t: (-t.score, t.path))
    top = found[:limit]
    _attach_related_intent(top, docs)
    return top


def _apply_lifecycle_links(found: list[Target]) -> None:
    """Credit files whose classes a sibling module disposes on eviction.

    A file only receives credit when it already ranks for some signal; the cross-file
    edge raises its score, it does not create a target from nothing (lifecycle.py states
    the inference limits).
    """
    from .lifecycle import DISPOSED_ELSEWHERE_CAP, DISPOSED_ELSEWHERE_SCORE, link

    facts = {t.path: t.lifecycle_facts for t in found if t.lifecycle_facts is not None}
    if not facts:
        return
    for b_path, sources in link(facts).items():
        t = next((x for x in found if x.path == b_path), None)
        if t is None:
            continue
        counted = sources[:DISPOSED_ELSEWHERE_CAP]
        t.signals["disposed-elsewhere"] = len(sources)
        t.score += DISPOSED_ELSEWHERE_SCORE * len(counted)
        for a_path, d, names in counted:
            t.hits.append(
                Hit(
                    0,
                    "disposed-elsewhere",
                    f"{', '.join(sorted(names))} disposed on eviction in {a_path}:{d.line}",
                )
            )


def _attach_related_intent(targets: list[Target], docs: list[Target]) -> None:
    """Add intent from docs and tests that name the target's module."""
    for t in targets:
        stem = Path(t.path).stem.lower()
        if len(stem) < 3:
            continue
        for d in docs:
            for h in d.intents:
                if stem in h.text.lower() and len(t.intents) < 12:
                    t.intents.append(Hit(h.line, f"from {d.path}", h.text))
        t.warnings += [w for d in docs for w in d.warnings if stem in w.get("source", "").lower()]


def format_targets(targets: list[Target]) -> str:
    if not targets:
        return "(no concurrency-relevant code found)"
    out: list[str] = []
    for i, t in enumerate(targets, 1):
        sig = ", ".join(f"{k}x{v}" for k, v in sorted(t.signals.items(), key=lambda kv: -kv[1]))
        out.append(f"{i}. {t.path}  score={t.score}  [{sig}]")
        for h in t.hits[:3]:
            out.append(f"     {t.path}:{h.line}  {h.kind}: {h.text}")
        for h in t.intents[:3]:
            out.append(f"     intent {t.path}:{h.line}  {h.text}")
    return "\n".join(out)
