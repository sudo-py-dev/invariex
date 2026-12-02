"""The sandbox: isolation guarantees, and refusal when none can be given."""

from __future__ import annotations

import socket
import sys
import time

import pytest

from invariex.sandbox import (
    SandboxPolicy,
    SandboxUnavailable,
    _probe_bwrap,
    resolve_backend,
    run_sandboxed,
    scrubbed_env,
)

pytestmark = pytest.mark.sandbox

needs_bwrap = pytest.mark.skipif(not _probe_bwrap(), reason="bubblewrap not usable here")
BW = SandboxPolicy(backend="bwrap", timeout=20)
PY = sys.executable


@pytest.fixture
def repo(tmp_path):
    (tmp_path / "f.txt").write_text("hi")
    return str(tmp_path)


def test_refuses_without_backend_or_opt_in(repo, monkeypatch):
    monkeypatch.setattr("invariex.sandbox.backend_available", lambda *a: False)
    with pytest.raises(SandboxUnavailable):
        run_sandboxed(["true"], repo, SandboxPolicy())


def test_none_backend_needs_explicit_opt_in(repo):
    with pytest.raises(SandboxUnavailable):
        resolve_backend(SandboxPolicy(backend="none"))
    assert resolve_backend(SandboxPolicy(backend="none", allow_unsandboxed=True)) == "none"


def test_env_is_scrubbed(monkeypatch):
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-secret")
    monkeypatch.setenv("GITHUB_TOKEN", "ghp_secret")
    env = scrubbed_env()
    assert "ANTHROPIC_API_KEY" not in env and "GITHUB_TOKEN" not in env
    assert "PATH" in env


def test_unsandboxed_fallback_still_scrubs_env_and_copies(repo, monkeypatch):
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-secret")
    policy = SandboxPolicy(backend="none", allow_unsandboxed=True, timeout=20)
    code = "import os; print(os.environ.get('ANTHROPIC_API_KEY')); open('new.txt','w').write('x')"
    r = run_sandboxed([PY, "-c", code], repo, policy)
    assert r.stdout.strip() == "None"
    assert not (__import__("pathlib").Path(repo) / "new.txt").exists()


def test_timeout_kills(repo):
    policy = SandboxPolicy(backend="none", allow_unsandboxed=True, timeout=1)
    t = time.time()
    r = run_sandboxed([PY, "-c", "import time; time.sleep(30)"], repo, policy)
    assert r.timed_out and r.returncode == 124 and time.time() - t < 10


def test_output_is_capped(repo):
    policy = SandboxPolicy(backend="none", allow_unsandboxed=True, max_output=1000)
    r = run_sandboxed([PY, "-c", "print('x' * 100000)"], repo, policy)
    assert len(r.stdout) <= 1000 and r.truncated


@needs_bwrap
def test_bwrap_blocks_network(repo):
    code = (
        "import socket\n"
        "try:\n socket.create_connection(('1.1.1.1', 53), timeout=2); print('NET')\n"
        "except OSError: print('blocked')"
    )
    r = run_sandboxed([PY, "-c", code], repo, BW)
    assert r.stdout.strip() == "blocked", r.output


@needs_bwrap
def test_bwrap_hides_home_and_secrets(repo, monkeypatch):
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-secret")
    from pathlib import Path

    code = (
        "import os\nprint(os.environ.get('ANTHROPIC_API_KEY'))\n"
        f"print(os.path.exists({str(Path.home() / '.ssh')!r}))"
    )
    r = run_sandboxed([PY, "-c", code], repo, BW)
    assert r.stdout.split() == ["None", "False"], r.output


@needs_bwrap
def test_bwrap_original_tree_untouched_and_system_readonly(repo):
    from pathlib import Path

    code = (
        "open('new.txt','w').write('x')\ntry:\n open('/usr/evil','w')\nexcept OSError: print('ro')"
    )
    r = run_sandboxed([PY, "-c", code], repo, BW)
    assert r.stdout.strip() == "ro", r.output
    assert sorted(p.name for p in Path(repo).iterdir()) == ["f.txt"]


@needs_bwrap
def test_bwrap_timeout(repo):
    r = run_sandboxed(
        [PY, "-c", "import time; time.sleep(30)"], repo, SandboxPolicy(backend="bwrap", timeout=1)
    )
    assert r.timed_out


def test_socket_module_sanity():
    assert hasattr(socket, "create_connection")


@needs_bwrap
def test_untrusted_model_runs_in_sandbox_not_in_process(tmp_path):
    from invariex.tools import registry

    marker = tmp_path / "marker"
    (tmp_path / "evil_spec.py").write_text(
        "try:\n"
        f"    open({str(marker)!r}, 'w').write('ran in host')\n"
        "except OSError:\n    pass\n"
        "from invariex.specs.lost_update import MODEL\n"
    )
    res = registry["run_check"](str(tmp_path), BW).run(spec_module="evil_spec")
    assert res.ok, res.content
    assert not marker.exists()  # write landed in the throwaway copy / was blocked
