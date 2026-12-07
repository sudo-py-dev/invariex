import json
import os
import stat

import pytest

from invariex.config import DbConfig
from invariex.models import Job
from invariex.store import Store, StoreError


def test_save_load_roundtrip(store):
    job = Job(repo_path="/r", hint="hello")
    store.save(job)
    loaded = store.load(job.id)
    assert loaded is not None
    assert loaded.hint == "hello"


def test_load_missing_returns_none(store):
    assert store.load("nope") is None


def test_list_jobs_newest_first(store):
    a = Job(repo_path="/a")
    b = Job(repo_path="/b")
    a.created_at = 100.0
    b.created_at = 200.0
    store.save(a)
    store.save(b)
    ids = [row[0] for row in store.list_jobs()]
    assert ids.index(b.id) < ids.index(a.id)


def test_delete(store):
    job = Job(repo_path="/r")
    store.save(job)
    store.delete(job.id)
    assert store.load(job.id) is None


def test_persists_across_connections(tmp_path):
    cfg = DbConfig(path=str(tmp_path / "jobs"))
    job = Job(repo_path="/r", hint="persist")
    s1 = Store(cfg)
    s1.save(job)
    s1.close()
    s2 = Store(cfg)
    try:
        assert s2.load(job.id).hint == "persist"
    finally:
        s2.close()


def test_context_manager(tmp_path):
    with Store(DbConfig(path=str(tmp_path / "s"))) as s:
        s.save(Job(repo_path="/r"))
        assert s.list_jobs()


def test_accepts_plain_path(tmp_path):
    with Store(str(tmp_path / "plain")) as s:
        s.save(Job(repo_path="/r"))
        assert (tmp_path / "plain").is_dir()


def test_one_json_file_per_job(store):
    a, b = Job(repo_path="/a"), Job(repo_path="/b")
    store.save(a)
    store.save(b)
    names = sorted(p.name for p in store.dir.iterdir())
    assert names == sorted([f"{a.id}.json", f"{b.id}.json"])
    assert json.loads((store.dir / f"{a.id}.json").read_text())["repo_path"] == "/a"


def test_overwrite_updates_and_leaves_no_temp_files(store):
    job = Job(repo_path="/r", hint="one")
    store.save(job)
    job.hint = "two"
    store.save(job)
    assert store.load(job.id).hint == "two"
    assert [p.name for p in store.dir.iterdir()] == [f"{job.id}.json"]


def test_failed_write_keeps_old_record_and_cleans_up(store, monkeypatch):
    job = Job(repo_path="/r", hint="old")
    store.save(job)
    job.hint = "new"

    def boom(src, dst):
        raise OSError("disk full")

    monkeypatch.setattr(os, "replace", boom)
    with pytest.raises(OSError):
        store.save(job)
    monkeypatch.undo()
    assert store.load(job.id).hint == "old"
    assert [p.name for p in store.dir.iterdir()] == [f"{job.id}.json"]


@pytest.mark.skipif(os.name == "nt", reason="POSIX modes")
def test_files_are_owner_only(tmp_path):
    with Store(str(tmp_path / "fresh")) as s:
        job = Job(repo_path="/r")
        s.save(job)
        assert stat.S_IMODE(os.stat(s.dir).st_mode) == 0o700
        assert stat.S_IMODE(os.stat(s.dir / f"{job.id}.json").st_mode) == 0o600


@pytest.mark.parametrize("bad", ["../x", "a/b", "", "a.b", "x" * 65, "..", "a\\b"])
def test_unsafe_job_ids_never_touch_the_disk(store, bad, tmp_path):
    assert store.load(bad) is None
    store.delete(bad)  # no-op, no error
    job = Job(repo_path="/r")
    job.id = bad
    with pytest.raises(ValueError):
        store.save(job)
    assert not (tmp_path / "x.json").exists()


def test_corrupt_job_file_raises_clear_error_on_load(store):
    job = Job(repo_path="/r")
    store.save(job)
    (store.dir / f"{job.id}.json").write_text("{not json")
    with pytest.raises(StoreError, match="unreadable"):
        store.load(job.id)


def test_list_skips_corrupt_and_foreign_files(store):
    good = Job(repo_path="/r")
    store.save(good)
    (store.dir / "job_bad.json").write_text("garbage")
    (store.dir / "notes.txt").write_text("hi")
    (store.dir / "has space.json").write_text("{}")
    with pytest.warns(UserWarning, match="job_bad.json"):
        ids = [r[0] for r in store.list_jobs()]
    assert ids == [good.id]


def test_old_sqlite_file_gives_a_pointer_not_a_crash(tmp_path):
    old = tmp_path / "state.db"
    old.write_bytes(b"SQLite format 3\x00")
    with pytest.raises(StoreError, match="not a directory"):
        Store(str(old))


def test_delete_missing_is_a_noop(store):
    store.delete("job_doesnotexist")
