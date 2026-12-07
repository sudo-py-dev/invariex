"""Git history mining: past concurrency fixes and skipped tests point at risky code.

Everything here reads git and the working tree. Nothing runs repo code. Commit subjects and
file contents are repo text: callers must treat them as data.
"""

from __future__ import annotations

import re
import subprocess
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from .gitsafe import NO_HELPERS, git_argv, git_env
from .variants import CODE_EXTS, MAX_MATCHES, Variant, _files, regex_from_snippet

# Words in a commit subject or body that mark a concurrency fix, and the signal kind they name.
FIX_WORDS: dict[str, re.Pattern[str]] = {
    "race": re.compile(r"\b(data[- ]?race|race condition|racy|races?|toctou)\b", re.I),
    "deadlock": re.compile(r"\b(dead-?lock|livelock|lock order)\b", re.I),
    "flaky": re.compile(r"\b(flak(?:y|e|iness)|intermittent|nondetermin\w*)\b", re.I),
    "lock": re.compile(r"\b(lock(?:ing|s|ed)?|mutex|atomic|synchroni[sz]\w*)\b", re.I),
    "retry": re.compile(r"\b(retr(?:y|ies)|backoff)\b", re.I),
    "idempotent": re.compile(r"\b(idempoten\w*|double[- ]?(?:spend|apply|send)|duplicate)\b", re.I),
}
_FIX_VERB = re.compile(r"\b(fix(?:es|ed)?|resolve[sd]?|prevent|avoid|correct|repair|patch)\b", re.I)
_REVERT = re.compile(r"^(revert|merge)\b", re.I)

# A test marked skipped or flaky, per language.
_SKIP_MARKS = re.compile(
    r"(@pytest\.mark\.(?:skip|xfail|flaky)\b|@unittest\.skip\w*|@flaky\b|\bpytest\.skip\(|"
    r"\bt\.Skip(?:f|Now)?\(|#\[ignore\b|@Disabled\b|@Ignore\b|\b(?:it|test|describe)\.skip\(|"
    r"\bxit\(|\bxdescribe\(|\bxtest\()"
)
_FLAKY_WORD = re.compile(r"flak(?:y|e)|intermittent|race|sometimes fails", re.I)
_TEST_FILE = re.compile(
    r"(^|/)(tests?|__tests__|spec)(/|$)|(^|/)(test_[^/]*|[^/]*_test\.\w+|[^/]*\.test\.\w+)$"
)

MAX_COMMITS = 400
MAX_SKIPS = 200


@dataclass
class FixCommit:
    sha: str
    subject: str
    kinds: list[str]
    files: list[str] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return {"sha": self.sha, "subject": self.subject, "kinds": self.kinds, "files": self.files}


@dataclass
class SkipMark:
    file: str
    line: int
    text: str
    flaky_reason: bool

    def to_dict(self) -> dict[str, Any]:
        return {"file": self.file, "line": self.line, "text": self.text}


def _git(repo: Path, *args: str, timeout: int = 20) -> str | None:
    try:
        p = subprocess.run(
            git_argv(str(repo), *args),
            env=git_env(),
            capture_output=True,
            text=True,
            timeout=timeout,
            encoding="utf-8",
            errors="replace",
        )
    except (OSError, subprocess.SubprocessError):
        return None
    return p.stdout if p.returncode == 0 else None


def is_git_repo(repo: str) -> bool:
    return _git(Path(repo), "rev-parse", "--is-inside-work-tree") is not None


def fix_kinds(message: str) -> list[str]:
    """Kinds named by a commit message; empty unless it reads like a fix and names a kind."""
    first = message.splitlines()[0] if message else ""
    if _REVERT.match(first.strip()):
        return []
    kinds = [k for k, rx in FIX_WORDS.items() if rx.search(message)]
    if not kinds:
        return []
    # "fix" in the subject, or a strong kind (race, deadlock, flaky) anywhere in it.
    if _FIX_VERB.search(first) or {"race", "deadlock", "flaky"} & set(kinds):
        return kinds
    return []


def fix_commits(repo: str, max_commits: int = MAX_COMMITS) -> list[FixCommit]:
    """Past commits that fixed a race, deadlock, flaky test, lock, retry or idempotency bug."""
    out = _git(
        Path(repo),
        "log",
        f"--max-count={max_commits}",
        "--no-merges",
        "--name-only",
        "--pretty=format:%x00%h%x1f%s%x1f%b%x1e",
    )
    if not out:
        return []
    found: list[FixCommit] = []
    for chunk in out.split("\x00")[1:]:
        head, _, rest = chunk.partition("\x1e")
        parts = head.split("\x1f")
        if len(parts) < 3:
            continue
        sha, subject, body = parts[0], parts[1], parts[2]
        kinds = fix_kinds(f"{subject}\n{body}")
        if not kinds:
            continue
        files = [f.strip() for f in rest.splitlines() if f.strip()]
        found.append(FixCommit(sha, subject.strip()[:160], kinds, files[:40]))
    return found


def skipped_tests(repo: str) -> list[SkipMark]:
    """Tests marked skip, xfail, ignore or flaky, with whether a nearby comment says why."""
    root = Path(repo).resolve()
    marks: list[SkipMark] = []
    for p, rel in _files(root, set(CODE_EXTS)):
        posix = rel.as_posix()
        if not _TEST_FILE.search(posix.lower()):
            continue
        try:
            lines = p.read_text(encoding="utf-8", errors="replace").splitlines()
        except OSError:
            continue
        for n, raw in enumerate(lines, 1):
            if _SKIP_MARKS.search(raw):
                window = " ".join(lines[max(0, n - 3) : n + 1])
                marks.append(
                    SkipMark(posix, n, raw.strip()[:160], bool(_FLAKY_WORD.search(window)))
                )
                if len(marks) >= MAX_SKIPS:
                    return marks
    return marks


def _module_stem(path: str) -> str:
    stem = Path(path).stem.lower()
    for pre in ("test_",):
        if stem.startswith(pre):
            stem = stem[len(pre) :]
    for suf in ("_test", ".test", "_spec"):
        if stem.endswith(suf):
            stem = stem[: -len(suf)]
    return stem


def apply_history(repo: str, targets: list[Any], hit_cls: type) -> None:
    """Boost ranked targets using the repo's fix commits and skipped tests, in place.

    +12 per fix commit that touched the file (at most 3), +4 per signal kind a file shares
    with a fixed file in the same language (at most 8), +8 for a test marked skipped or flaky
    that names the module. Each boost adds a hit explaining it, so the lead is auditable.
    """
    if not is_git_repo(repo) or not targets:
        return
    commits = fix_commits(repo)
    skips = skipped_tests(repo)
    if not commits and not skips:
        return
    by_path = {t.path: t for t in targets}
    touched: dict[str, list[FixCommit]] = {}
    for c in commits:
        for f in c.files:
            if f in by_path:
                touched.setdefault(f, []).append(c)
    fixed_kinds: dict[str, set[str]] = {}  # language -> signal kinds seen in fixed files
    for f, cs in touched.items():
        t = by_path[f]
        t.score += 12 * min(len(cs), 3)
        t.signals["fix-history"] = len(cs)
        fixed_kinds.setdefault(t.language, set()).update(k for k in t.signals if k != "fix-history")
        for c in cs[:2]:
            t.hits.append(hit_cls(1, "fix-history", f"{c.sha} {c.subject}"))
    for t in targets:
        if t.path in touched:
            continue
        shared = [k for k in t.signals if k in fixed_kinds.get(t.language, set())]
        if shared:
            t.score += min(4 * len(shared), 8)
            t.signals["sibling-of-fix"] = len(shared)
    for m in skips:
        stem = _module_stem(m.file)
        if len(stem) < 3:
            continue
        for t in targets:
            if _module_stem(t.path) == stem and not t.is_test and t.path != m.file:
                t.score += 8 if m.flaky_reason else 4
                t.signals["skipped-test"] = t.signals.get("skipped-test", 0) + 1
                t.hits.append(hit_cls(1, "skipped-test", f"{m.file}:{m.line} {m.text}"))
                break


_HUNK = re.compile(r"^@@ -(\d+)(?:,\d+)? \+\d+(?:,\d+)? @@")


def removed_blocks(repo: str, sha: str) -> list[tuple[str, int, str]]:
    """(file, first line, text) for each run of removed lines in a commit's diff."""
    out = _git(
        Path(repo), "show", *NO_HELPERS, "--no-color", "-U0", "--pretty=format:", sha, timeout=30
    )
    if not out:
        return []
    blocks: list[tuple[str, int, str]] = []
    cur_file = ""
    old_line = 0
    run: list[str] = []
    run_start = 0

    def flush() -> None:
        nonlocal run
        if run and cur_file:
            blocks.append((cur_file, run_start, "\n".join(run)))
        run = []

    for raw in out.splitlines():
        if raw.startswith("--- "):
            flush()
            cur_file = raw[6:] if raw.startswith("--- a/") else ""
        elif raw.startswith("+++ "):
            continue
        elif raw.startswith("@@"):
            flush()
            m = _HUNK.match(raw)
            old_line = int(m.group(1)) if m else 0
        elif raw.startswith("-"):
            if not run:
                run_start = old_line
            run.append(raw[1:])
            old_line += 1
        elif raw.startswith("+"):
            flush()
    flush()
    return blocks


def incomplete_fix(repo: str, sha: str) -> tuple[list[Variant], dict[str, Any]]:
    """Where the code a fix removed still appears. Each match is a lead, not a verdict.

    The removed lines of a fix are the buggy shape. If that shape still matches at HEAD,
    the fix may be incomplete. Blocks of fewer than two meaningful lines are skipped:
    they are too generic to say anything.
    """
    root = Path(repo).resolve()
    blocks = removed_blocks(repo, sha)
    found: list[Variant] = []
    used: list[str] = []
    skipped = 0
    for file, line, text in blocks:
        snippet = "\n".join(text.splitlines()[:12])
        meaningful = [ln for ln in snippet.splitlines() if re.search(r"\w", ln)]
        if len(meaningful) < 2 or Path(file).suffix.lower() not in CODE_EXTS:
            skipped += 1
            continue
        try:
            rx = re.compile(regex_from_snippet(snippet), re.MULTILINE)
        except Exception:
            skipped += 1
            continue
        used.append(f"{file}:{line}")
        for p, rel in _files(root, {Path(file).suffix.lower()}):
            try:
                body = p.read_text(encoding="utf-8", errors="replace")
            except OSError:
                continue
            for m in rx.finditer(body):
                at = body.count("\n", 0, m.start()) + 1
                # The fixed place itself, in its new shape, is not a variant.
                if rel.as_posix() == file and abs(at - line) <= len(snippet.splitlines()) + 10:
                    continue
                first = m.group().strip().splitlines()[0][:200]
                found.append(Variant(rel.as_posix(), at, first, via=f"removed in {sha}"))
                if len(found) >= MAX_MATCHES:
                    break
            if len(found) >= MAX_MATCHES:
                break
    info = {"commit": sha, "removed_blocks": len(blocks), "scanned_blocks": used,
            "skipped_blocks": skipped, "capped": len(found) >= MAX_MATCHES}  # fmt: skip
    return found, info
