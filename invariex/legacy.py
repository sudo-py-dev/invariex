"""Read job records from the old libSQL store (``state.db``) without libsql.

A local libSQL file is an ordinary SQLite file, so the standard library can read it.
Only a local, unencrypted file works; a remote Turso database or an encrypted file is
not readable here.
"""

from __future__ import annotations

import json
import sqlite3
from pathlib import Path

from .serialize import job_from_dict
from .store import Store, valid_job_id


class LegacyError(RuntimeError):
    """The old database cannot be read."""


def import_legacy(db_file: str | Path, store: Store, overwrite: bool = False) -> tuple[int, int]:
    """Copy jobs from ``db_file`` into ``store``. Returns (imported, skipped).

    The old file is opened read-only and is not modified. A job that already exists in
    the store is skipped unless ``overwrite``; an unreadable row is skipped too.
    """
    path = Path(db_file)
    if not path.is_file():
        raise LegacyError(f"no such file: {path}")
    try:
        con = sqlite3.connect(f"{path.resolve().as_uri()}?mode=ro", uri=True)
    except sqlite3.Error as e:
        raise LegacyError(f"cannot open {path}: {e}") from e
    imported = skipped = 0
    try:
        try:
            rows = con.execute("SELECT id, data FROM jobs").fetchall()
        except sqlite3.Error as e:
            raise LegacyError(
                f"{path} is not a readable invariex job database ({e}); an encrypted or "
                "remote database cannot be read without libsql"
            ) from e
        for job_id, data in rows:
            if not isinstance(job_id, str) or not valid_job_id(job_id):
                skipped += 1
                continue
            if not overwrite and store.load(job_id) is not None:
                skipped += 1
                continue
            try:
                job = job_from_dict(json.loads(data))
            except (ValueError, KeyError, TypeError):
                skipped += 1
                continue
            store.save(job)
            imported += 1
    finally:
        con.close()
    return imported, skipped
