from invariex.config import DbConfig
from invariex.models import Job
from invariex.store import Store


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
    cfg = DbConfig(path=str(tmp_path / "state.db"))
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
    with Store(DbConfig(path=str(tmp_path / "s.db"))) as s:
        s.save(Job(repo_path="/r"))
        assert s.list_jobs()


def test_accepts_plain_path(tmp_path):
    s = Store(str(tmp_path / "plain.db"))
    try:
        assert s.config.mode == "local"
    finally:
        s.close()
