import pytest

from invariex.mcp.handlers import dispatch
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


def test_safe_state_subdir_refuses_symlinked_dotdir(tmp_path):
    repo = tmp_path / "repo"
    repo.mkdir()
    outside = tmp_path / "outside"
    outside.mkdir()
    (repo / ".invariex").symlink_to(outside)
    with pytest.raises(PathNotAllowed):
        safe_state_subdir(repo, "leads")


def test_safe_state_subdir_ok(tmp_path):
    assert safe_state_subdir(tmp_path, "leads") == tmp_path.resolve() / ".invariex" / "leads"


def test_mcp_scan_refuses_repo_outside_roots(tmp_path, monkeypatch):
    root = tmp_path / "root"
    root.mkdir()
    outside = tmp_path / "outside"
    outside.mkdir()
    monkeypatch.setenv("INVARIEX_ALLOWED_ROOTS", str(root))
    res = dispatch("invariex_scan", {"repo": str(outside)})
    assert res["isError"] is True
    assert "refused" in res["content"][0]["text"]


def test_mcp_languages_detect_refuses_outside_roots(tmp_path, monkeypatch):
    root = tmp_path / "root"
    root.mkdir()
    monkeypatch.setenv("INVARIEX_ALLOWED_ROOTS", str(root))
    res = dispatch("invariex_languages", {"detect": "/"})
    assert res["isError"] is True
