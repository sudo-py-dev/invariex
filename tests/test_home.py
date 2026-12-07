import os
import sqlite3
import stat
import sys
from pathlib import Path

import pytest

from invariex import home
from invariex.cli import main
from invariex.config import DbConfig, Settings
from invariex.legacy import LegacyError, import_legacy
from invariex.models import Job
from invariex.serialize import job_to_dict
from invariex.store import Store


def test_invariex_home_wins():
    env = {"INVARIEX_HOME": "/x/h", "XDG_STATE_HOME": "/y", "LOCALAPPDATA": "/z"}
    for plat in ("linux", "darwin", "win32"):
        assert home.data_home(env, plat) == Path("/x/h")


def test_platform_defaults():
    assert home.data_home({"XDG_STATE_HOME": "/xdg"}, "linux") == Path("/xdg/invariex")
    assert home.data_home({}, "linux") == Path.home() / ".local" / "state" / "invariex"
    assert home.data_home({"XDG_STATE_HOME": "relative"}, "linux") == (
        Path.home() / ".local" / "state" / "invariex"
    )
    assert home.data_home({}, "darwin") == (
        Path.home() / "Library" / "Application Support" / "invariex"
    )
    assert home.data_home({"LOCALAPPDATA": "C:/L"}, "win32") == Path("C:/L/invariex")


def test_repo_key_is_stable_and_distinguishes_same_named_repos(tmp_path):
    a = tmp_path / "a" / "app"
    b = tmp_path / "b" / "app"
    a.mkdir(parents=True)
    b.mkdir(parents=True)
    assert home.repo_key(a) == home.repo_key(a)
    assert home.repo_key(a) != home.repo_key(b)
    assert home.repo_key(a).startswith("app-")


def test_default_job_dir_is_in_the_data_home(tmp_path, monkeypatch):
    monkeypatch.setenv("INVARIEX_HOME", str(tmp_path / "h"))
    assert DbConfig.from_env().path == str(tmp_path / "h" / "jobs")
    assert DbConfig().path == str(tmp_path / "h" / "jobs")


@pytest.mark.skipif(os.name == "nt", reason="POSIX modes")
def test_store_creates_private_home(tmp_path, monkeypatch):
    h = tmp_path / "h"
    monkeypatch.setenv("INVARIEX_HOME", str(h))
    with Store(DbConfig()) as s:
        s.save(Job(repo_path="/r"))
    assert stat.S_IMODE(os.stat(h).st_mode) == 0o700
    assert stat.S_IMODE(os.stat(h / "jobs").st_mode) == 0o700


def test_scan_writes_nothing_into_the_repo(tmp_path, monkeypatch):
    from invariex.orchestrator import Orchestrator

    h = tmp_path / "h"
    monkeypatch.setenv("INVARIEX_HOME", str(h))
    repo = tmp_path / "repo"
    repo.mkdir()
    (repo / "m.py").write_text("x = 1\n")
    before = sorted(p.name for p in repo.rglob("*"))
    orch = Orchestrator(settings=Settings())
    job = orch.create_job(repo_path=str(repo), hint="")
    orch.store.save(job)
    from invariex.paths import safe_state_subdir

    out = safe_state_subdir(repo, "out", job.id)
    orch.report(job, str(out))
    assert sorted(p.name for p in repo.rglob("*")) == before
    assert (out / "report.md").exists() or any(out.iterdir())
    assert h in out.parents


def _legacy_db(path, jobs, extra_rows=()):
    con = sqlite3.connect(path)
    con.execute(
        "CREATE TABLE jobs (id TEXT PRIMARY KEY, status TEXT NOT NULL, "
        "created_at REAL NOT NULL, data TEXT NOT NULL)"
    )
    import json

    for j in jobs:
        con.execute(
            "INSERT INTO jobs VALUES (?,?,?,?)",
            (j.id, j.status, j.created_at, json.dumps(job_to_dict(j))),
        )
    for row in extra_rows:
        con.execute("INSERT INTO jobs VALUES (?,?,?,?)", row)
    con.commit()
    con.close()


def test_import_legacy_copies_jobs_and_leaves_the_old_file(tmp_path):
    a, b = Job(repo_path="/a", hint="one"), Job(repo_path="/b", hint="two")
    old = tmp_path / "state.db"
    _legacy_db(old, [a, b], extra_rows=[("../evil", "x", 1.0, "{}"), ("job_bad", "x", 1.0, "no")])
    before = old.read_bytes()
    with Store(str(tmp_path / "jobs")) as s:
        assert import_legacy(old, s) == (2, 2)
        assert s.load(a.id).hint == "one"
        assert s.load(b.id).hint == "two"
        assert import_legacy(old, s) == (0, 4)  # second run changes nothing
    assert old.read_bytes() == before
    assert not (tmp_path / "evil.json").exists()


def test_import_legacy_rejects_non_database(tmp_path):
    bad = tmp_path / "state.db"
    bad.write_text("not a database")
    with Store(str(tmp_path / "jobs")) as s:
        with pytest.raises(LegacyError):
            import_legacy(bad, s)
        with pytest.raises(LegacyError):
            import_legacy(tmp_path / "missing.db", s)


@pytest.mark.skipif(sys.platform == "win32", reason="libsql wheel is not installed in tests")
def test_import_legacy_reads_a_real_libsql_file(tmp_path):
    libsql = pytest.importorskip("libsql")
    import json

    job = Job(repo_path="/r", hint="real")
    old = tmp_path / "state.db"
    con = libsql.connect(str(old))
    con.execute(
        "CREATE TABLE jobs (id TEXT PRIMARY KEY, status TEXT NOT NULL, "
        "created_at REAL NOT NULL, data TEXT NOT NULL)"
    )
    con.execute(
        "INSERT INTO jobs VALUES (?,?,?,?)",
        (job.id, job.status, job.created_at, json.dumps(job_to_dict(job))),
    )
    con.commit()
    con.close()
    with Store(str(tmp_path / "jobs")) as s:
        assert import_legacy(old, s) == (1, 0)
        assert s.load(job.id).hint == "real"


def test_forget_job_repo_and_all(tmp_path, monkeypatch, capsys):
    monkeypatch.setenv("INVARIEX_HOME", str(tmp_path / "h"))
    repo = tmp_path / "repo"
    repo.mkdir()
    lead = home.repo_state_dir(repo, "leads")
    lead.mkdir(parents=True)
    (lead / "x.json").write_text("{}")
    j1, j2 = Job(repo_path=str(repo)), Job(repo_path=str(repo))
    with Store(DbConfig()) as s:
        s.save(j1)
        s.save(j2)

    assert main(["forget"]) == 2  # nothing chosen
    assert main(["forget", "--job", "job_nope"]) == 2
    assert main(["forget", "--job", j1.id]) == 0
    with Store(DbConfig()) as s:
        assert s.load(j1.id) is None and s.load(j2.id) is not None
    assert main(["forget", "--repo", str(repo)]) == 0
    assert not lead.exists()
    assert (tmp_path / "repo").exists()  # the scanned repo itself is untouched
    assert main(["forget", "--all"]) == 2  # needs --yes
    with Store(DbConfig()) as s:
        assert s.load(j2.id) is not None
    assert main(["forget", "--all", "--yes"]) == 0
    with Store(DbConfig()) as s:
        assert s.list_jobs() == []


def test_import_legacy_command(tmp_path, monkeypatch, capsys):
    monkeypatch.setenv("INVARIEX_HOME", str(tmp_path / "h"))
    job = Job(repo_path="/r", hint="cli")
    old = tmp_path / "state.db"
    _legacy_db(old, [job])
    assert main(["import-legacy", str(old)]) == 0
    with Store(DbConfig()) as s:
        assert s.load(job.id).hint == "cli"
    assert main(["import-legacy", str(tmp_path / "none.db")]) == 2
