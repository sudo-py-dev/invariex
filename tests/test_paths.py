import pytest

from invariex.paths import PathNotAllowed, safe_out_dir, safe_repo, safe_state_subdir


def test_safe_repo_allows_dir_under_root(tmp_path):
    repo = tmp_path / "r"
    repo.mkdir()
    assert safe_repo(repo, roots=[tmp_path]) == repo.resolve()


def test_safe_repo_refuses_outside_root(tmp_path):
    other = tmp_path / "other"
    other.mkdir()
    root = tmp_path / "root"
    root.mkdir()
    with pytest.raises(PathNotAllowed):
        safe_repo(other, roots=[root])


def test_safe_repo_refuses_symlink_escape(tmp_path):
    root = tmp_path / "root"
    root.mkdir()
    outside = tmp_path / "outside"
    outside.mkdir()
    (root / "link").symlink_to(outside)
    with pytest.raises(PathNotAllowed):
        safe_repo(root / "link", roots=[root])


def test_safe_repo_refuses_broad_dirs(tmp_path):
    with pytest.raises(PathNotAllowed):
        safe_repo("/", roots=["/"])
    with pytest.raises(PathNotAllowed):
        safe_repo("~", roots=["/"])


def test_safe_out_dir(tmp_path):
    base = tmp_path / "repo"
    base.mkdir()
    assert safe_out_dir(base / "out", [base]) == (base / "out").resolve()
    with pytest.raises(PathNotAllowed):
        safe_out_dir(tmp_path / "elsewhere", [base])
    with pytest.raises(PathNotAllowed):
        safe_out_dir(base / ".." / "elsewhere", [base])


def test_safe_state_subdir_is_outside_the_repo(tmp_path, monkeypatch):
    home = tmp_path / "home"
    monkeypatch.setenv("INVARIEX_HOME", str(home))
    repo = tmp_path / "repo"
    repo.mkdir()
    d = safe_state_subdir(repo, "leads")
    assert home in d.parents
    assert repo.resolve() not in d.parents
    assert d.name == "leads"


def test_safe_state_subdir_refuses_traversal_parts(tmp_path):
    for bad in ("..", "a/b", ""):
        with pytest.raises(PathNotAllowed):
            safe_state_subdir(tmp_path, bad)
