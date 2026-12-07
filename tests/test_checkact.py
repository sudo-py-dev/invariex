# ruff: noqa: E501  (one-line source snippets)
"""Check-then-act on shared containers: found cases and guard cases."""

from __future__ import annotations

import pytest

from invariex.checkact import analyze_source

H = "import threading\n"

FOUND = {
    "dict-set-if-absent": H
    + "cache = {}\n\ndef get(k):\n    if k not in cache:\n        cache[k] = load(k)\n    return cache[k]\n",
    "dict-get-none": H
    + "cache = {}\n\ndef get(k):\n    if cache.get(k) is None:\n        cache[k] = 1\n",
    "not-get": H + "cache = {}\n\ndef get(k):\n    if not cache.get(k):\n        cache[k] = 1\n",
    "if-else": H
    + "d = {}\n\ndef f(k):\n    if k in d:\n        d[k] += 1\n    else:\n        d[k] = 1\n",
    "exists-then-delete": H + "d = {}\n\ndef f(k):\n    if k in d:\n        del d[k]\n",
    "exists-then-pop": H + "d = {}\n\ndef f(k):\n    if k in d:\n        d.pop(k)\n",
    "set-add": H
    + "seen = set()\n\ndef f(x):\n    if x not in seen:\n        seen.add(x)\n        handle(x)\n",
    "limit": H
    + "items = []\n\ndef add(x):\n    if len(items) >= 10:\n        raise RuntimeError('full')\n    items.append(x)\n",
    "early-return": H
    + "c = {}\n\ndef f(k):\n    if k in c:\n        return c[k]\n    c[k] = load()\n    return c[k]\n",
    "self-attr": H
    + "class S:\n    def __init__(self):\n        self.d = {}\n    def f(self, k):\n        if k in self.d:\n            del self.d[k]\n",
    "class-attr": H
    + "class S:\n    reg = {}\n    @classmethod\n    def f(cls, k):\n        if k not in cls.reg:\n            cls.reg[k] = 1\n",
    "helper-pair": H
    + "c = {}\n\ndef has(k):\n    return k in c\n\ndef drop(k):\n    del c[k]\n\ndef evict(k):\n    if has(k):\n        drop(k)\n",
    "helper-method-pair": H
    + "class S:\n    def __init__(self):\n        self.d = {}\n    def has(self, k):\n        return k in self.d\n    def put(self, k, v):\n        self.d[k] = v\n    def add(self, k, v):\n        if not self.has(k):\n            self.put(k, v)\n",
    "helpers-each-locked": H
    + "c = {}\nlk = threading.Lock()\n\ndef has(k):\n    with lk:\n        return k in c\n\ndef put(k, v):\n    with lk:\n        c[k] = v\n\ndef add(k, v):\n    if not has(k):\n        put(k, v)\n",
    "executor-import": "from concurrent.futures import ThreadPoolExecutor\nc = {}\n\ndef f(k):\n    if k not in c:\n        c[k] = 1\n",
    "lock-only-around-test": H
    + "c = {}\nlk = threading.Lock()\n\ndef f(k):\n    with lk:\n        missing = k not in c\n    if k not in c:\n        c[k] = 1\n",
}

SILENT = {
    "locked": H
    + "c = {}\nlk = threading.Lock()\n\ndef f(k):\n    with lk:\n        if k not in c:\n            c[k] = 1\n",
    "double-checked": H
    + "c = {}\nlk = threading.Lock()\n\ndef f(k):\n    if k in c:\n        return c[k]\n    with lk:\n        if k not in c:\n            c[k] = load()\n    return c[k]\n",
    "caller-style-acquire": H
    + "c = {}\nlk = threading.Lock()\n\ndef f(k):\n    lk.acquire()\n    try:\n        if k not in c:\n            c[k] = 1\n    finally:\n        lk.release()\n",
    "helper-pair-under-one-lock": H
    + "c = {}\nlk = threading.Lock()\n\ndef has(k):\n    return k in c\n\ndef drop(k):\n    del c[k]\n\ndef evict(k):\n    with lk:\n        if has(k):\n            drop(k)\n",
    "setdefault": H + "c = {}\n\ndef f(k):\n    c.setdefault(k, 1)\n",
    "pop-default": H + "c = {}\n\ndef f(k):\n    if k in c:\n        c.pop(k, None)\n",
    "read-only": H + "c = {}\n\ndef f(k):\n    if k in c:\n        return c[k]\n    return None\n",
    "no-threads-in-file": "c = {}\n\ndef f(k):\n    if k not in c:\n        c[k] = 1\n",
    "local-container": H + "def f(k):\n    c = {}\n    if k not in c:\n        c[k] = 1\n",
    "different-containers": H
    + "a = {}\nb = {}\n\ndef f(k):\n    if k not in a:\n        b[k] = 1\n",
    "init-only": H
    + "class S:\n    def __init__(self):\n        self.d = {}\n        if 1 not in self.d:\n            self.d[1] = 2\n",
    "not-a-container": H + "n = 0\n\ndef f(k):\n    if k not in names:\n        names[k] = 1\n",
    "async-left-to-asynccheck": H
    + "c = {}\n\nasync def f(k):\n    if k not in c:\n        c[k] = 1\n",
    "syntax-error": "def (:\n",
}


@pytest.mark.parametrize("name", sorted(FOUND))
def test_found(name):
    assert analyze_source(FOUND[name]), name


@pytest.mark.parametrize("name", sorted(SILENT))
def test_silent(name):
    assert analyze_source(SILENT[name]) == [], name


def test_helper_hit_names_the_helper_and_the_state():
    (r,) = analyze_source(FOUND["helper-pair"])
    assert r.state == "c" and r.via == "has" and r.function == "evict"
    assert "through has()" in r.text()


def test_limit_form_points_at_the_change_line():
    (r,) = analyze_source(FOUND["limit"])
    assert r.state == "items" and r.line == 7
