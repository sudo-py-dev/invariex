"""Shared fixtures."""

from __future__ import annotations

import pytest

from invariex.config import DbConfig, Settings
from invariex.sandbox import SandboxPolicy
from invariex.store import Store


@pytest.fixture
def store(tmp_path):
    """A local libSQL store on a throwaway file."""
    s = Store(DbConfig(path=str(tmp_path / "state.db")))
    yield s
    s.close()


@pytest.fixture
def settings(tmp_path):
    # Read the sandbox policy from the env the autouse fixture set (unsandboxed opt-in),
    # not the default, which only works on hosts that happen to have bubblewrap.
    return Settings(
        db=DbConfig(path=str(tmp_path / "state.db")),
        model="test-model",
        sandbox=SandboxPolicy.from_env(),
    )


@pytest.fixture(autouse=True)
def _unsandboxed_by_default(monkeypatch, request):
    """Most tests exercise logic, not isolation, and CI runners may lack user namespaces.

    Sandbox tests opt out with the ``sandbox`` marker and pass explicit policies.
    """
    if request.node.get_closest_marker("sandbox"):
        return
    monkeypatch.setenv("INVARIEX_SANDBOX", "none")
    monkeypatch.setenv("INVARIEX_ALLOW_UNSANDBOXED", "1")
