"""Job state persistence: one JSON file per job.

The whole job record is serialized to JSON and kept in ``<job_id>.json`` in the state
directory. Scans are long-running loops with retries, and the store only needs to let us
stop and resume and to list jobs, not run queries.

Each job has its own file and one scan writes only its own job, so parallel scans do not
share a file. A write goes to a temporary file in the same directory and is moved into
place with an atomic rename, so a crash leaves the old record or the new one, never half.
Files are created ``0600`` and the directory ``0700``: a record holds findings and
reproductions of bugs that may not be fixed yet.
"""

from __future__ import annotations

import json
import os
import re
import tempfile
import warnings
from pathlib import Path

from .config import DbConfig
from .home import make_private_dir
from .models import Job
from .serialize import job_from_dict, job_to_dict

_JOB_ID = re.compile(r"[A-Za-z0-9_-]{1,64}")


class StoreError(RuntimeError):
    """The state location cannot be used."""


def valid_job_id(job_id: str) -> bool:
    return bool(_JOB_ID.fullmatch(job_id))


class Store:
    """Resumable job store: a directory of ``<job_id>.json`` files."""

    def __init__(self, config: DbConfig | str | Path | None = None) -> None:
        if config is None:
            config = DbConfig()
        elif isinstance(config, (str, Path)):
            config = DbConfig(path=str(config))
        self.config = config
        self.dir = Path(config.path)
        if self.dir.exists() and not self.dir.is_dir():
            raise StoreError(f"{self.dir} is a file, not a directory")
        self._make_dir()

    def _make_dir(self) -> None:
        make_private_dir(self.dir)

    def _path(self, job_id: str) -> Path:
        if not valid_job_id(job_id):
            raise ValueError(f"invalid job id: {job_id!r}")
        return self.dir / f"{job_id}.json"

    # --- lifecycle ------------------------------------------------------
    def close(self) -> None:
        """Nothing is held open; kept so callers can use ``with`` or call it."""

    def __enter__(self) -> Store:
        return self

    def __exit__(self, *exc: object) -> None:
        self.close()

    # --- CRUD -----------------------------------------------------------
    def save(self, job: Job) -> None:
        target = self._path(job.id)
        self._make_dir()
        data = json.dumps(job_to_dict(job))
        fd, tmp = tempfile.mkstemp(dir=self.dir, prefix=f".{job.id}.", suffix=".tmp")
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as f:
                f.write(data)
                f.flush()
                os.fsync(f.fileno())
            try:
                os.chmod(tmp, 0o600)
            except OSError:
                pass
            os.replace(tmp, target)
        except BaseException:
            try:
                os.unlink(tmp)
            except OSError:
                pass
            raise

    def load(self, job_id: str) -> Job | None:
        if not valid_job_id(job_id):
            return None
        try:
            text = self._path(job_id).read_text(encoding="utf-8")
        except FileNotFoundError:
            return None
        try:
            return job_from_dict(json.loads(text))
        except (ValueError, KeyError, TypeError) as e:
            raise StoreError(f"job {job_id} is unreadable ({type(e).__name__}: {e})") from e

    def list_jobs(self) -> list[tuple[str, str, float]]:
        rows: list[tuple[str, str, float]] = []
        for p in self.dir.glob("*.json"):
            if not valid_job_id(p.stem):
                continue
            try:
                d = json.loads(p.read_text(encoding="utf-8"))
                rows.append((p.stem, str(d["status"]), float(d["created_at"])))
            except (OSError, ValueError, KeyError, TypeError):
                warnings.warn(f"invariex: skipping unreadable job file {p.name}", stacklevel=2)
        return sorted(rows, key=lambda r: r[2], reverse=True)

    def exists(self, job_id: str) -> bool:
        return valid_job_id(job_id) and self._path(job_id).is_file()

    def delete(self, job_id: str) -> None:
        if not valid_job_id(job_id):
            return
        try:
            self._path(job_id).unlink()
        except FileNotFoundError:
            pass

    def delete_all(self) -> int:
        """Delete every job file, readable or not, and temp files a crash left behind.

        Returns how many job files were removed.
        """
        count = 0
        for p in self.dir.iterdir():
            is_job = p.suffix == ".json" and valid_job_id(p.stem)
            is_tmp = p.name.startswith(".") and p.name.endswith(".tmp")
            if not (is_job or is_tmp) or p.is_dir():
                continue
            try:
                p.unlink()
            except FileNotFoundError:
                continue
            count += is_job
        return count
