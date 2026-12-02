"""Git history mining on a temporary repo with a seeded fix commit."""

from __future__ import annotations

import subprocess

from invariex.history import fix_commits, fix_kinds, incomplete_fix, skipped_tests
from invariex.targets import find_targets
from invariex.tools import registry

BUGGY = """\
import threading

lock = threading.Lock()
balance = 100


def withdraw(n):
    if balance >= n:
        balance -= n
"""

FIXED = """\
import threading

lock = threading.Lock()
balance = 100


def withdraw(n):
    with lock:
        if balance >= n:
            balance -= n
"""


def _git(root, *args):
    subprocess.run(
        ["git", "-c", "user.name=t", "-c", "user.email=t@t", *args],
        cwd=root,
        check=True,
        capture_output=True,
    )


def _repo(tmp_path):
    _git(tmp_path, "init", "-q")
    (tmp_path / "bank.py").write_text(BUGGY)
    (tmp_path / "other.py").write_text(BUGGY.replace("withdraw", "debit"))
    (tmp_path / "plain.py").write_text(
        "import threading\nlock = threading.Lock()\nwith lock:\n    x = 1\n"
    )
    skip = "import pytest\n\n# flaky on CI\n@pytest.mark.skip(reason='flaky')\n"
    (tmp_path / "test_plain.py").write_text(skip + "def test_x():\n    pass\n")
    _git(tmp_path, "add", "-A")
    _git(tmp_path, "commit", "-qm", "add bank")
    (tmp_path / "bank.py").write_text(FIXED)
    _git(tmp_path, "commit", "-qam", "Fix race in withdraw: check and debit under the lock")
    return tmp_path


def test_fix_kinds_needs_a_fix_that_names_a_kind():
    assert "race" in fix_kinds("Fix race in withdraw")
    assert "deadlock" in fix_kinds("deadlock when two locks are taken in opposite order")
    assert fix_kinds("Revert fix race in withdraw") == []
    assert fix_kinds("Add a README") == []
    assert fix_kinds("fix typo in docs") == []


def test_seeded_fix_commit_is_found(tmp_path):
    root = _repo(tmp_path)
    commits = fix_commits(str(root))
    assert len(commits) == 1
    assert "race" in commits[0].kinds and commits[0].files == ["bank.py"]


def test_skipped_flaky_test_is_found(tmp_path):
    marks = skipped_tests(str(_repo(tmp_path)))
    assert [(m.file, m.flaky_reason) for m in marks] == [("test_plain.py", True)]


def test_fix_history_boosts_the_touched_file_and_its_sibling(tmp_path):
    root = _repo(tmp_path)
    plain = {t.path: t.score for t in find_targets(str(root), history=False)}
    boosted = {t.path: t.score for t in find_targets(str(root))}
    assert boosted["bank.py"] == plain["bank.py"] + 12  # touched by the fix
    assert boosted["other.py"] > plain["other.py"]  # same pattern, never fixed
    assert boosted["plain.py"] >= plain["plain.py"] + 8  # skipped flaky test names it
    by = {t.path: t for t in find_targets(str(root))}
    assert any(h.kind == "skipped-test" for h in by["plain.py"].hits)
    assert "sibling-of-fix" in by["other.py"].signals
    top = find_targets(str(root))[0]
    assert top.path == "bank.py" and any(h.kind == "fix-history" for h in top.hits)


def test_no_git_history_leaves_ranking_unchanged(tmp_path):
    (tmp_path / "bank.py").write_text(BUGGY)
    assert [t.score for t in find_targets(str(tmp_path))] == [
        t.score for t in find_targets(str(tmp_path), history=False)
    ]


def test_patch_diff_mode_flags_an_incomplete_fix(tmp_path):
    root = _repo(tmp_path)
    sha = fix_commits(str(root))[0].sha
    found, info = incomplete_fix(str(root), sha)
    assert info["scanned_blocks"], info
    assert [(v.file) for v in found] == ["other.py"]  # bank.py was fixed, other.py was not


def test_tool_reports_unavailable_and_inconclusive(tmp_path):
    tool = registry["mine_history"](str(tmp_path))
    assert "UNAVAILABLE" in tool.run().content
    root = _repo(tmp_path / "r") if (tmp_path / "r").mkdir() is None else None
    tool = registry["mine_history"](str(root))
    assert "INCONCLUSIVE" in tool.run(commit="deadbeef").content
    assert tool.run(commit="not hex!").ok is False
    listing = tool.run()
    assert "race" in listing.content and listing.data["fix_commits"]
    sha = listing.data["fix_commits"][0]["sha"]
    assert "other.py" in tool.run(commit=sha).content
