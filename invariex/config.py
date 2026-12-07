"""Runtime configuration, driven by environment variables.

Keeping all environment lookups in one place makes the rest of the package
pure and testable: callers pass a ``Settings`` object instead of reading
``os.environ`` directly.

Database (Turso / libSQL)
-------------------------
``invariex`` stores job state in libSQL (Turso). Three modes, chosen from the
environment:

* **local file** (default): a libSQL database file on disk. No account needed.
* **remote**: a Turso database, when ``TURSO_DATABASE_URL`` is set and
  ``INVARIEX_DB_SYNC`` is not truthy. Every read/write goes to the remote.
* **embedded replica**: a local file kept in sync with a remote Turso database,
  when ``TURSO_DATABASE_URL`` is set and ``INVARIEX_DB_SYNC`` is truthy. Fast local
  reads, with ``.sync()`` pulling remote changes.

Environment variables
----------------------
``INVARIEX_DB_PATH``            local database file (default ``.invariex/state.db``)
``TURSO_DATABASE_URL``    remote Turso URL (``libsql://...`` or ``https://...``)
``TURSO_AUTH_TOKEN``      Turso auth token
``INVARIEX_DB_SYNC``            ``1``/``true`` to use an embedded replica
``INVARIEX_DB_ENCRYPTION_KEY``  optional at-rest encryption key for the local file
``ANTHROPIC_API_KEY``     CLI/autonomous scan only: enables the API-driven agent (else
                          the dry-run agent). Not needed over MCP, where the client drives.
``INVARIEX_MODEL``              default LLM model id
``INVARIEX_SANDBOX``            auto | bwrap | podman | docker | none (see ``invariex.sandbox``)
``INVARIEX_ALLOW_UNSANDBOXED``  ``1`` to run untrusted code with no isolation (off by default)
``INVARIEX_SANDBOX_IMAGE``      container image for podman/docker
``INVARIEX_SANDBOX_TIMEOUT``    per-command wall-clock limit, seconds
``INVARIEX_SANDBOX_MAX_WORK_MB`` work-dir growth allowed before the run is killed (default 2048)
``INVARIEX_SANDBOX_TMPFS_MB``   size of the sandbox /tmp (default 256)
``INVARIEX_SANDBOX_CGROUP``    auto | off | require: systemd-run --user --scope memory/task caps
``INVARIEX_SANDBOX_RO_BINDS``   extra read-only mounts (toolchains), ``:``-separated
``INVARIEX_SANDBOX_AUTO_RUNTIMES`` ``0`` to stop mounting runtimes found on PATH (default on)
``INVARIEX_SANDBOX_DEPS``       ``0`` to stop mounting the repo's node_modules (default on)
"""

from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path

from .sandbox import SandboxPolicy

DEFAULT_MODEL = "claude-opus-5-5"
DEFAULT_DB_PATH = ".invariex/state.db"


def _truthy(value: str | None) -> bool:
    return (value or "").strip().lower() in {"1", "true", "yes", "on"}


@dataclass(frozen=True)
class DbConfig:
    """How to open the libSQL / Turso connection."""

    path: str = DEFAULT_DB_PATH
    sync_url: str | None = None
    auth_token: str | None = None
    embedded_replica: bool = False
    encryption_key: str | None = None

    @property
    def mode(self) -> str:
        if self.sync_url and self.embedded_replica:
            return "embedded-replica"
        if self.sync_url:
            return "remote"
        return "local"

    @property
    def describe(self) -> str:
        if self.mode == "remote":
            return f"remote Turso ({self.sync_url})"
        if self.mode == "embedded-replica":
            return f"embedded replica ({self.path} <- {self.sync_url})"
        return f"local libSQL ({self.path})"

    @classmethod
    def from_env(cls, env: dict[str, str] | None = None) -> DbConfig:
        env = dict(os.environ if env is None else env)
        url = env.get("TURSO_DATABASE_URL") or None
        token = env.get("TURSO_AUTH_TOKEN") or None
        sync = _truthy(env.get("INVARIEX_DB_SYNC"))
        return cls(
            path=env.get("INVARIEX_DB_PATH", DEFAULT_DB_PATH),
            sync_url=url,
            auth_token=token,
            embedded_replica=bool(url) and sync,
            encryption_key=env.get("INVARIEX_DB_ENCRYPTION_KEY") or None,
        )


@dataclass(frozen=True)
class Settings:
    db: DbConfig = field(default_factory=DbConfig)
    model: str = DEFAULT_MODEL
    anthropic_api_key: str | None = None
    max_revisions: int = 5  # model revisions allowed per target
    max_targets: int = 5  # files auto-selected when none are given
    max_leads: int = 5  # distinct counterexamples examined per target
    repro_runs: int = 3  # consecutive identical failures needed to accept a repro
    sandbox: SandboxPolicy = field(default_factory=SandboxPolicy)  # how untrusted code runs

    @property
    def llm_available(self) -> bool:
        return bool(self.anthropic_api_key)

    @classmethod
    def from_env(cls, env: dict[str, str] | None = None) -> Settings:
        env = dict(os.environ if env is None else env)
        return cls(
            db=DbConfig.from_env(env),
            model=env.get("INVARIEX_MODEL", DEFAULT_MODEL),
            anthropic_api_key=env.get("ANTHROPIC_API_KEY") or None,
            repro_runs=max(1, int(env.get("INVARIEX_REPRO_RUNS", "3"))),
            max_revisions=max(0, int(env.get("INVARIEX_MAX_REVISIONS", "5"))),
            max_leads=max(1, int(env.get("INVARIEX_MAX_LEADS", "5"))),
            max_targets=max(1, int(env.get("INVARIEX_MAX_TARGETS", "5"))),
            sandbox=SandboxPolicy.from_env(env),
        )


def ensure_parent(path: str | Path) -> None:
    """Create the parent directory of a local database file if needed."""
    p = Path(path)
    if p.parent and not p.parent.exists():
        p.parent.mkdir(parents=True, exist_ok=True)
