"""Where invariex keeps its own files: one per-user data folder, never the scanned repo.

Job records, leads, traces and reports used to land in ``<repo>/.invariex``. They hold
findings and reproductions of bugs that may not be fixed yet, so they now live in a
private folder under the user's data directory. Nothing is written into the repo that
is being scanned.

Location, first match wins:

1. ``INVARIEX_HOME``
2. Windows: ``%LOCALAPPDATA%\\invariex``
3. macOS: ``~/Library/Application Support/invariex``
4. elsewhere: ``$XDG_STATE_HOME/invariex``, else ``~/.local/state/invariex``

Layout::

    <home>/jobs/<job_id>.json        job records (see invariex.store)
    <home>/repos/<name>-<hash>/...   leads, traces and reports for one scanned repo
"""

from __future__ import annotations

import hashlib
import os
import re
import shutil
import sys
from pathlib import Path

HOME_ENV = "INVARIEX_HOME"


def data_home(env: dict[str, str] | None = None, platform: str | None = None) -> Path:
    """The per-user data folder (not created here)."""
    env = dict(os.environ if env is None else env)
    platform = sys.platform if platform is None else platform
    override = env.get(HOME_ENV, "").strip()
    if override:
        return Path(override).expanduser()
    if platform.startswith("win"):
        base = env.get("LOCALAPPDATA", "").strip() or str(Path.home() / "AppData" / "Local")
        return Path(base) / "invariex"
    if platform == "darwin":
        return Path.home() / "Library" / "Application Support" / "invariex"
    xdg = env.get("XDG_STATE_HOME", "").strip()
    # The XDG spec says a relative value is invalid and must be ignored.
    if xdg and (xdg.startswith("/") or os.path.isabs(xdg)):
        return Path(xdg) / "invariex"
    return Path.home() / ".local" / "state" / "invariex"


def make_private_dir(path: Path) -> Path:
    """Create ``path`` (and parents); a directory this call creates is ``0700``."""
    created = [p for p in (path, *path.parents) if not p.exists()]
    path.mkdir(parents=True, exist_ok=True)
    for p in created:
        try:
            os.chmod(p, 0o700)
        except OSError:  # Windows ignores POSIX modes
            pass
    return path


def repo_key(repo: str | os.PathLike[str]) -> str:
    """A stable folder name for a repo: its name plus a hash of its resolved path."""
    resolved = Path(repo).expanduser().resolve()
    name = re.sub(r"[^A-Za-z0-9._-]", "_", resolved.name)[:40].strip(".") or "repo"
    digest = hashlib.sha256(str(resolved).encode("utf-8", "surrogateescape")).hexdigest()[:10]
    return f"{name}-{digest}"


def repo_state_dir(repo: str | os.PathLike[str], *parts: str) -> Path:
    """``<home>/repos/<key>/<parts>``. Not created; the caller makes what it writes."""
    target = data_home() / "repos" / repo_key(repo)
    for part in parts:
        if not part or part in (".", "..") or "/" in part or "\\" in part:
            raise ValueError(f"unsafe state path part: {part!r}")
        target = target / part
    return target


def forget_repo(repo: str | os.PathLike[str]) -> bool:
    """Delete the leads and reports kept for one repo. True if something was removed."""
    d = data_home() / "repos" / repo_key(repo)
    if d.is_symlink():
        d.unlink()
        return True
    if d.is_dir():
        shutil.rmtree(d)
        return True
    return False


def forget_all_repos() -> bool:
    """Delete the leads and reports kept for every repo. True if something was removed."""
    d = data_home() / "repos"
    if d.is_symlink():
        d.unlink()
        return True
    if d.is_dir():
        shutil.rmtree(d)
        return True
    return False
