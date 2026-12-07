"""Job state persistence on libSQL (Turso).

The whole job record is serialized to JSON and kept in one row keyed by job id.
This is deliberately simple: scans are long-running loops with retries, and the
store only needs to let us stop and resume, not run analytical queries.

The backend is libSQL (Turso). Its Python driver is sqlite3-compatible, so the
same code serves a local file, a remote Turso database, or an embedded replica, and
the choice is made by :class:`invariex.config.DbConfig`.
"""

from __future__ import annotations

import warnings
from pathlib import Path
from typing import TYPE_CHECKING, Any

from .config import DbConfig, ensure_parent
from .models import Job
from .serialize import job_from_dict, job_to_dict

if TYPE_CHECKING:  # pragma: no cover - typing only
    import libsql

_SCHEMA = """
CREATE TABLE IF NOT EXISTS jobs (
    id TEXT PRIMARY KEY,
    status TEXT NOT NULL,
    created_at REAL NOT NULL,
    data TEXT NOT NULL
);
"""


def _connect(cfg: DbConfig) -> libsql.Connection:
    try:
        import libsql
    except ImportError as e:  # pragma: no cover - dependency guaranteed in prod
        raise RuntimeError(
            "the 'libsql' package (Turso) is required; install with `uv sync`"
        ) from e

    kwargs: dict[str, Any] = {}
    if cfg.auth_token:
        kwargs["auth_token"] = cfg.auth_token
    if cfg.encryption_key:
        kwargs["encryption_key"] = cfg.encryption_key

    if cfg.mode == "remote":
        # Remote-only: the database handle *is* the Turso URL.
        return libsql.connect(cfg.sync_url, **kwargs)

    if cfg.mode == "embedded-replica":
        ensure_parent(cfg.path)
        conn = libsql.connect(cfg.path, sync_url=cfg.sync_url, **kwargs)
        conn.sync()  # pull the latest remote state before we start
        return conn

    # Local file.
    if cfg.path not in (":memory:",):
        ensure_parent(cfg.path)
    return libsql.connect(cfg.path, **kwargs)


class Store:
    """Resumable job store backed by libSQL / Turso."""

    def __init__(self, config: DbConfig | str | Path | None = None) -> None:
        if config is None:
            config = DbConfig()
        elif isinstance(config, (str, Path)):
            config = DbConfig(path=str(config))
        self.config = config
        self._conn = _connect(config)
        self._conn.execute(_SCHEMA)
        self._conn.commit()

    # --- lifecycle ------------------------------------------------------
    def close(self) -> None:
        self._conn.close()

    def sync(self) -> None:
        """Push/pull with the remote (no-op for a pure local file)."""
        if self.config.mode in {"embedded-replica", "remote"}:
            try:
                self._conn.sync()
            except Exception as e:  # best-effort, but never silent: state may now be local only
                warnings.warn(
                    f"invariex: libSQL sync with the remote failed ({type(e).__name__}: {e}); "
                    "job state stays local until the next successful sync",
                    RuntimeWarning,
                    stacklevel=2,
                )

    def __enter__(self) -> Store:
        return self

    def __exit__(self, *exc: object) -> None:
        self.close()

    # --- CRUD -----------------------------------------------------------
    def save(self, job: Job) -> None:
        import json

        self._conn.execute(
            "INSERT OR REPLACE INTO jobs (id, status, created_at, data) VALUES (?, ?, ?, ?)",
            (job.id, job.status, job.created_at, json.dumps(job_to_dict(job))),
        )
        self._conn.commit()
        self.sync()

    def load(self, job_id: str) -> Job | None:
        import json

        cur = self._conn.execute("SELECT data FROM jobs WHERE id = ?", (job_id,))
        row = cur.fetchone()
        return job_from_dict(json.loads(row[0])) if row else None

    def list_jobs(self) -> list[tuple[str, str, float]]:
        cur = self._conn.execute("SELECT id, status, created_at FROM jobs ORDER BY created_at DESC")
        return [(r[0], r[1], r[2]) for r in cur.fetchall()]

    def delete(self, job_id: str) -> None:
        self._conn.execute("DELETE FROM jobs WHERE id = ?", (job_id,))
        self._conn.commit()
        self.sync()
