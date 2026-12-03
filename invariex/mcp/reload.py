"""Idle-gated restart so a running MCP server picks up code changes safely.

A ``pipx upgrade`` or a ``git pull`` replaces the package on disk, but a long-lived
server keeps the old code in memory until something restarts it, and restarting in the
middle of a tool call would corrupt a check. This module provides the two halves of a
small, honest design:

* :class:`IdleWatcher` fingerprints the installed package (newest ``.py`` mtime) and
  reports a change only after the fingerprint has been stable for one poll interval,
  so an upgrade that is still writing files does not trigger a restart mid-write.
* The server checks the watcher only between JSON-RPC messages, never mid-dispatch
  (the loop is synchronous, so "between messages" is the only place it can check).
  On a change it answers the pending request with a "restarting" error and exits with
  :data:`RESTART_EXIT`.

Restarting loses in-memory sessions; that is inherent to any restart and is why the
restart waits for idle. ``invariex mcp --watch`` runs a supervisor that respawns the
server on RESTART_EXIT while holding the client's stdio pipe open, so the client never
sees a disconnect. Without ``--watch`` the process simply exits and the client's next
spawn picks up the new code; whether a client respawns on its own is up to the client.
"""

from __future__ import annotations

import os
import time
from pathlib import Path

RESTART_EXIT = 42
PACKAGE_ROOT = Path(__file__).resolve().parent.parent
POLL_SECONDS = 2.0


def fingerprint(root: Path = PACKAGE_ROOT) -> int:
    """Newest mtime (ns) of any package .py; 0 when nothing is readable."""
    newest = 0
    for dirpath, dirnames, filenames in os.walk(root):
        dirnames[:] = [d for d in dirnames if d != "__pycache__"]
        for name in filenames:
            if name.endswith(".py"):
                try:
                    newest = max(newest, os.stat(os.path.join(dirpath, name)).st_mtime_ns)
                except OSError:
                    continue
    return newest


class IdleWatcher:
    """Reports a package change once the fingerprint has settled for a full interval."""

    def __init__(self, root: Path = PACKAGE_ROOT, poll: float = POLL_SECONDS) -> None:
        self.root = root
        self.poll = poll
        self._baseline = fingerprint(root)
        self._candidate: int | None = None
        self._next_poll = 0.0

    def changed(self, now: float | None = None) -> bool:
        now = time.monotonic() if now is None else now
        if now < self._next_poll:
            return False
        self._next_poll = now + self.poll
        fp = fingerprint(self.root)
        if fp == self._baseline:
            self._candidate = None
            return False
        if fp == self._candidate:
            return True  # same changed fingerprint two polls running: settled
        self._candidate = fp  # still writing; check again next interval
        return False
