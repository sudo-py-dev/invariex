"""Shared fixtures."""

from __future__ import annotations

import pytest

from invariex.config import DbConfig, Settings
from invariex.store import Store


@pytest.fixture
def store(tmp_path):
    """A local libSQL store on a throwaway file."""
    s = Store(DbConfig(path=str(tmp_path / "state.db")))
    yield s
    s.close()


@pytest.fixture
def settings(tmp_path):
    return Settings(db=DbConfig(path=str(tmp_path / "state.db")), model="test-model")
