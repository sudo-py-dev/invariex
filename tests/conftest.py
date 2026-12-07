"""Shared fixtures."""

from __future__ import annotations

import sys
from pathlib import Path

import pytest

from invariex.config import DbConfig, Settings
from invariex.sandbox import SandboxPolicy
from invariex.store import Store


@pytest.fixture
def store(tmp_path):
    """A job store in a throwaway directory."""
    s = Store(DbConfig(path=str(tmp_path / "jobs")))
    yield s
    s.close()


@pytest.fixture
def settings(tmp_path):
    # Read the sandbox policy from the env the autouse fixture set (unsandboxed opt-in),
    # not the default, which only works on hosts that happen to have bubblewrap.
    return Settings(
        db=DbConfig(path=str(tmp_path / "jobs")),
        model="test-model",
        sandbox=SandboxPolicy.from_env(),
    )


@pytest.fixture(autouse=True)
def _private_home(tmp_path_factory, monkeypatch):
    """Never write to the real per-user data folder from a test."""
    monkeypatch.setenv("INVARIEX_HOME", str(tmp_path_factory.mktemp("invariex-home")))


@pytest.fixture(autouse=True)
def _unsandboxed_by_default(monkeypatch, request):
    """Most tests exercise logic, not isolation, and CI runners may lack user namespaces.

    Sandbox tests opt out with the ``sandbox`` marker and pass explicit policies.
    """
    if request.node.get_closest_marker("sandbox"):
        return
    monkeypatch.setenv("INVARIEX_SANDBOX", "none")
    monkeypatch.setenv("INVARIEX_ALLOW_UNSANDBOXED", "1")


def failing_repro(repo: str | Path, message: str = "x") -> str:
    """A reproduction command that fails by exercising repo code, as the gate requires.

    Writes `target_mod.py` and `repro_check.py` into `repo`; the check imports the module
    and its assertion fails. An inline `-c` command is rejected by the strict gate.
    """
    root = Path(repo)
    (root / "target_mod.py").write_text("def balance():\n    return 2\n")
    (root / "repro_check.py").write_text(
        f"import target_mod\nassert target_mod.balance() == 1, {message!r}\n"
    )
    return f"{sys.executable} repro_check.py"
