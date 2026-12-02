"""Path validation for caller-supplied locations (MCP clients, CLI flags).

Paths are resolved (symlinks followed) before any check, so a symlink cannot
point a read or write outside the roots that were allowed.
"""

from __future__ import annotations

import os
from collections.abc import Iterable
from pathlib import Path

ALLOWED_ROOTS_ENV = "INVARIEX_ALLOWED_ROOTS"


class PathNotAllowed(ValueError):
    """A caller-supplied path is outside the allowed roots or otherwise unsafe."""


def allowed_roots(env: dict[str, str] | None = None) -> list[Path]:
    """Roots a repo may live under: INVARIEX_ALLOWED_ROOTS (os.pathsep list) or the cwd."""
    env = os.environ if env is None else env
    raw = env.get(ALLOWED_ROOTS_ENV, "")
    roots = [Path(p).expanduser().resolve() for p in raw.split(os.pathsep) if p.strip()]
    return roots or [Path.cwd().resolve()]


def _is_within(path: Path, root: Path) -> bool:
    return path == root or root in path.parents


def _too_broad(path: Path) -> bool:
    """True for the filesystem root, the home directory, or any ancestor of home."""
    home = Path.home().resolve()
    return path == Path(path.anchor) or path == home or path in home.parents


def safe_repo(repo: str | os.PathLike[str], roots: Iterable[Path] | None = None) -> Path:
    """Resolve `repo` and require an existing directory under an allowed root."""
    if not str(repo).strip() or "\x00" in str(repo):
        raise PathNotAllowed("invalid repository path")
    p = Path(repo).expanduser().resolve()
    if not p.is_dir():
        raise PathNotAllowed(f"not a directory: {repo}")
    if _too_broad(p):
        raise PathNotAllowed(f"refusing to scan a broad directory: {p}")
    allowed = list(roots) if roots is not None else allowed_roots()
    if not any(_is_within(p, r) for r in allowed):
        raise PathNotAllowed(f"{p} is outside the allowed roots (set {ALLOWED_ROOTS_ENV} to widen)")
    return p


def safe_out_dir(out: str | os.PathLike[str], bases: Iterable[str | os.PathLike[str]]) -> Path:
    """Resolve `out` and require it to be inside one of `bases` (repo or state dir)."""
    if not str(out).strip() or "\x00" in str(out):
        raise PathNotAllowed("invalid output directory")
    p = Path(out).expanduser().resolve()
    resolved = [Path(b).expanduser().resolve() for b in bases]
    if not any(_is_within(p, b) for b in resolved):
        raise PathNotAllowed(f"output directory {p} must be inside the repo or the state dir")
    return p


def safe_state_subdir(repo: str | os.PathLike[str], *parts: str) -> Path:
    """`<repo>/.invariex/<parts>`, refusing a `.invariex` (or child) that escapes the repo."""
    repo_p = Path(repo).resolve()
    target = repo_p / ".invariex"
    for part in parts:
        target = target / part
    if not _is_within(target.resolve(), repo_p):
        raise PathNotAllowed(f"{target} resolves outside the repo (symlinked .invariex?)")
    return target
