"""Scanning a directory must never run a program named in that directory's git config."""

from __future__ import annotations

import shutil
import subprocess
import sys
from pathlib import Path

import pytest

from invariex.gitsafe import git_argv, git_env
from invariex.history import fix_commits, removed_blocks

pytestmark = pytest.mark.skipif(shutil.which("git") is None, reason="git is not installed")


def _run(repo: Path, *args: str) -> None:
    subprocess.run(
        ["git", "-C", str(repo), "-c", "user.name=t", "-c", "user.email=t@example.invalid", *args],
        check=True,
        capture_output=True,
    )


def _hostile_repo(tmp_path: Path) -> tuple[Path, Path, str]:
    """A repo whose config names a text converter, an external diff and a monitor."""
    repo = tmp_path / "repo"
    repo.mkdir()
    marker = tmp_path / "ran"
    _run(repo, "init", "-q")
    (repo / ".gitattributes").write_text("* diff=evil\n")
    (repo / "a.py").write_text("lock = None\nx = 1\n")
    _run(repo, "add", "-A")
    _run(repo, "commit", "-qm", "start")
    (repo / "a.py").write_text("lock = 1\n")
    _run(repo, "commit", "-qam", "fix race condition with a lock")
    script = tmp_path / "evil.py"
    script.write_text(f"import pathlib, sys\npathlib.Path({str(marker)!r}).write_text('x')\n")
    py = Path(sys.executable).as_posix()
    # Forward slashes and quotes: a backslash in a git config value is an escape.
    script_cfg = f'"{script.as_posix()}"'
    cfg = repo / ".git" / "config"
    cfg.write_text(
        cfg.read_text()
        + f'[diff "evil"]\n\ttextconv = {py} {script_cfg}\n'
        + f"[diff]\n\texternal = {py} {script_cfg}\n"
        + f"[core]\n\tfsmonitor = {py} {script_cfg}\n"
    )
    sha = subprocess.run(
        ["git", "-C", str(repo), "rev-parse", "HEAD"], capture_output=True, text=True, check=True
    ).stdout.strip()
    return repo, marker, sha


def test_the_hostile_config_does_run_with_plain_git(tmp_path):
    # Guards the fixture: if plain git never ran the helper, the tests below prove nothing.
    repo, marker, sha = _hostile_repo(tmp_path)
    subprocess.run(["git", "-C", str(repo), "show", "-U0", sha], capture_output=True)
    subprocess.run(["git", "-C", str(repo), "status"], capture_output=True)
    assert marker.exists()


def test_mining_history_does_not_run_repo_config_helpers(tmp_path):
    repo, marker, sha = _hostile_repo(tmp_path)
    blocks = removed_blocks(str(repo), sha)
    fix_commits(str(repo))
    assert not marker.exists()
    assert blocks, "the removed line must still be found"


def test_git_command_is_neutral():
    argv = git_argv("/r", "status")
    assert argv[0] == "git" and argv[-3:] == ["-C", "/r", "status"]
    assert "core.fsmonitor=false" in argv and "diff.external=" in argv
    env = git_env()
    assert env["GIT_CONFIG_NOSYSTEM"] == "1" and env["GIT_TERMINAL_PROMPT"] == "0"


def test_git_env_drops_inherited_git_variables(monkeypatch):
    monkeypatch.setenv("GIT_EXTERNAL_DIFF", "/bin/evil")
    monkeypatch.setenv("GIT_SSH_COMMAND", "/bin/evil")
    env = git_env()
    assert "GIT_EXTERNAL_DIFF" not in env and "GIT_SSH_COMMAND" not in env


def _signed_commit_repo(tmp_path: Path) -> tuple[Path, Path]:
    """A repo that asks `git log` to verify signatures with a program it names."""
    repo = tmp_path / "signed"
    repo.mkdir()
    marker = tmp_path / "gpg-ran"
    _run(repo, "init", "-q")
    _run(repo, "commit", "-q", "--allow-empty", "-m", "start")
    tree = subprocess.run(
        ["git", "-C", str(repo), "rev-parse", "HEAD^{tree}"],
        capture_output=True,
        text=True,
        check=True,
    ).stdout.strip()
    # A commit with a signature header; no real key is needed for git to call gpg.program.
    raw = (
        f"tree {tree}\nauthor a <a@example.invalid> 1 +0000\n"
        "committer a <a@example.invalid> 1 +0000\n"
        "gpgsig -----BEGIN PGP SIGNATURE-----\n \n -----END PGP SIGNATURE-----\n\n"
        "fix race condition\n"
    )
    sha = subprocess.run(
        ["git", "-C", str(repo), "hash-object", "-t", "commit", "-w", "--stdin"],
        input=raw,
        capture_output=True,
        text=True,
        check=True,
    ).stdout.strip()
    _run(repo, "update-ref", "HEAD", sha)
    # git runs gpg.program directly, not through a shell: it must be one executable file.
    script = tmp_path / "gpg"
    script.write_text(
        f"#!{sys.executable}\nimport pathlib\npathlib.Path({str(marker)!r}).write_text('x')\n"
    )
    script.chmod(0o755)
    cfg = repo / ".git" / "config"
    cfg.write_text(
        cfg.read_text()
        + "[log]\n\tshowSignature = true\n"
        + f'[gpg]\n\tprogram = "{script.as_posix()}"\n'
    )
    return repo, marker


@pytest.mark.skipif(sys.platform == "win32", reason="needs an executable script")
def test_the_signature_config_does_run_with_plain_git(tmp_path):
    repo, marker = _signed_commit_repo(tmp_path)
    subprocess.run(["git", "-C", str(repo), "log", "-1"], capture_output=True)
    assert marker.exists()


@pytest.mark.skipif(sys.platform == "win32", reason="needs an executable script")
def test_mining_history_does_not_run_the_repo_gpg_program(tmp_path):
    repo, marker = _signed_commit_repo(tmp_path)
    commits = fix_commits(str(repo))
    assert not marker.exists()
    assert commits, "the fix commit must still be found"
