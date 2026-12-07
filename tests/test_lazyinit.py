# ruff: noqa: E501  (one-line source snippets)
"""Lazy initialization without a lock: found cases and guard cases."""

from __future__ import annotations

import pytest

from invariex.lazyinit import analyze_source

HEAD = "import threading\n"

FOUND = {
    "global": HEAD
    + "_c = None\n\ndef get():\n    global _c\n    if _c is None:\n        _c = make()\n    return _c\n",
    "not": HEAD
    + "_c = None\n\ndef get():\n    global _c\n    if not _c:\n        _c = make()\n    return _c\n",
    "classattr": HEAD + "class S:\n    _inst = None\n    @classmethod\n    def get(cls):\n"
    "        if cls._inst is None:\n            cls._inst = cls()\n        return cls._inst\n",
    "selffield": HEAD
    + "class P:\n    def __init__(self):\n        self._conn = None\n    def conn(self):\n"
    "        if self._conn is None:\n            self._conn = connect()\n        return self._conn\n",
    "lock-outside-only": HEAD
    + "_c = None\nlk = threading.Lock()\n\ndef get():\n    global _c\n    if _c is None:\n"
    "        _c = make()\n    with lk:\n        pass\n    return _c\n",
    "executor": "from concurrent.futures import ThreadPoolExecutor\n_c = None\n\ndef get():\n"
    "    global _c\n    if _c is None:\n        _c = make()\n    return _c\n",
}

SILENT = {
    "locked": HEAD + "_c = None\nlk = threading.Lock()\n\ndef get():\n    global _c\n    with lk:\n"
    "        if _c is None:\n            _c = make()\n    return _c\n",
    "double-checked": HEAD
    + "_c = None\nlk = threading.Lock()\n\ndef get():\n    global _c\n    if _c is None:\n"
    "        with lk:\n            if _c is None:\n                _c = make()\n    return _c\n",
    "no-threads-in-file": "_c = None\n\ndef get():\n    global _c\n    if _c is None:\n"
    "        _c = make()\n    return _c\n",
    "local-variable": HEAD
    + "def get():\n    c = None\n    if c is None:\n        c = make()\n    return c\n",
    "init": HEAD
    + "class P:\n    def __init__(self):\n        if self.x is None:\n            self.x = 1\n",
    "no-assignment": HEAD
    + "_c = None\n\ndef get():\n    global _c\n    if _c is None:\n        raise RuntimeError('x')\n",
}


@pytest.mark.parametrize("src", FOUND.values(), ids=FOUND.keys())
def test_unlocked_lazy_creation_is_found(src):
    found = analyze_source(src)
    assert len(found) == 1
    assert "no lock" in found[0].text()


@pytest.mark.parametrize("src", SILENT.values(), ids=SILENT.keys())
def test_guarded_or_unthreaded_code_is_not_reported(src):
    assert analyze_source(src) == []


def test_reports_name_line_and_function():
    (r,) = analyze_source(FOUND["global"])
    assert (r.name, r.function, r.line) == ("_c", "get", 7)


def test_unparseable_source_is_empty():
    assert analyze_source("def broken(:\n") == []


def test_acquire_release_double_check_is_not_reported():
    src = (
        "import threading\n_c = None\n_lk = threading.Lock()\n\n"
        "def get():\n    global _c\n    if _c is None:\n        _lk.acquire()\n"
        "        try:\n            if _c is None:\n                _c = make()\n"
        "        finally:\n            _lk.release()\n    return _c\n"
    )
    assert analyze_source(src) == []


def test_a_flag_or_counter_is_not_a_lazy_object():
    src = (
        "import threading\n\nclass C:\n    def close(self):\n"
        "        if not self.closed:\n            self.closed = True\n"
    )
    assert analyze_source(src) == []
