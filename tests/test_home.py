import os
import stat
from pathlib import Path

import pytest

from invariex import home
from invariex.cli import main
from invariex.config import DbConfig, Settings
from invariex.models import Job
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


@pytest.mark.skipif(os.name == "nt", reason="POSIX modes")
def test_reports_and_leads_are_private_in_an_open_home(tmp_path, monkeypatch):
    from invariex.orchestrator import Orchestrator
    from invariex.paths import safe_state_subdir

    h = tmp_path / "h"
    h.mkdir(mode=0o755)  # a data folder that already existed and is readable by others
    os.chmod(h, 0o755)
    monkeypatch.setenv("INVARIEX_HOME", str(h))
    old = os.umask(0o022)
    try:
        repo = tmp_path / "repo"
        repo.mkdir()
        orch = Orchestrator(settings=Settings())
        job = orch.create_job(repo_path=str(repo), hint="")
        out = safe_state_subdir(repo, "out", job.id)
        paths = orch.report(job, str(out))
        lead = home.write_private(safe_state_subdir(repo, "leads") / "c.trace.json", "{}")
    finally:
        os.umask(old)
    for d in (h / "repos", out, lead.parent):
        assert stat.S_IMODE(os.stat(d).st_mode) == 0o700, d
    for f in (*map(Path, paths.values()), lead):
        assert stat.S_IMODE(os.stat(f).st_mode) == 0o600, f


@pytest.mark.skipif(os.name == "nt", reason="POSIX modes")
def test_write_private_tightens_an_existing_file(tmp_path):
    f = tmp_path / "r.md"
    f.write_text("old")
    os.chmod(f, 0o644)
    home.write_private(f, "new")
    assert f.read_text() == "new"
    assert stat.S_IMODE(os.stat(f).st_mode) == 0o600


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


def test_forget_job_removes_its_reports(tmp_path, monkeypatch):
    monkeypatch.setenv("INVARIEX_HOME", str(tmp_path / "h"))
    repo = tmp_path / "repo"
    repo.mkdir()
    j1, j2 = Job(repo_path=str(repo)), Job(repo_path=str(repo))
    with Store(DbConfig()) as s:
        s.save(j1)
        s.save(j2)
    out1 = home.write_private(home.repo_state_dir(repo, "out", j1.id) / "r.md", "x").parent
    out2 = home.write_private(home.repo_state_dir(repo, "out", j2.id) / "r.md", "x").parent
    assert main(["forget", "--job", j1.id]) == 0
    assert not out1.exists() and out2.exists()


def test_forget_handles_unreadable_job_files(tmp_path, monkeypatch, capsys):
    h = tmp_path / "h"
    monkeypatch.setenv("INVARIEX_HOME", str(h))
    with Store(DbConfig()) as s:
        s.save(Job(repo_path="/r"))
    jobs = h / "jobs"
    (jobs / "bad1.json").write_text("{not json")
    (jobs / "bad2.json").write_text("{not json")
    (jobs / ".leftover.abc.tmp").write_text("{")
    (jobs / "notes.txt").write_text("keep")  # not ours: left alone

    assert main(["forget", "--job", "bad1"]) == 0
    assert not (jobs / "bad1.json").exists()
    assert "unreadable" in capsys.readouterr().err

    assert main(["forget", "--all", "--yes"]) == 0
    assert "deleted 2 job(s)" in capsys.readouterr().out
    assert sorted(p.name for p in jobs.iterdir()) == ["notes.txt"]
