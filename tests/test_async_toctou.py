"""Check-then-act across an await: detection in targets, and the spec counterexample."""

import asyncio
import runpy
from pathlib import Path

from invariex.asynccheck import analyze_c_like, analyze_python
from invariex.checker import check
from invariex.specs import load_model
from invariex.specs.async_toctou import FIXED
from invariex.targets import find_targets

FIX = Path(__file__).parent / "fixtures" / "async_toctou"


def test_python_fixture_detected_and_locked_one_is_not():
    bad = analyze_python((FIX / "bad_wallet.py").read_text())
    assert [(r.state, r.check_line, r.await_line, r.write_line) for r in bad] == [
        ("self.balance", 11, 12, 13)
    ]
    assert analyze_python((FIX / "good_wallet.py").read_text()) == []


def test_no_await_between_check_and_act_is_clean():
    src = (
        "class A:\n    async def f(self):\n        if self.n > 0:\n            self.n -= 1\n"
        "        await g()\n"
    )
    assert analyze_python(src) == []


def test_module_level_cache_and_local_copy():
    src = (
        "cache = {}\n\nasync def get(k):\n    if k not in cache:\n"
        "        v = await load(k)\n        cache[k] = v\n    return cache[k]\n"
    )
    assert [r.state for r in analyze_python(src)] == ["cache"]
    src2 = (
        "class A:\n    async def f(self):\n        n = self.count\n"
        "        await g()\n        self.count = n + 1\n"
    )
    assert [r.state for r in analyze_python(src2)] == ["self.count"]


def test_js_and_rust_fixtures_detected():
    js = analyze_c_like((FIX / "bad_cache.js").read_text())
    assert [(r.check_line, r.await_line, r.write_line) for r in js] == [(5, 6, 7)]
    rs = analyze_c_like((FIX / "bad_counter.rs").read_text())
    assert [(r.check_line, r.await_line, r.write_line) for r in rs] == [(3, 4, 5)]
    locked = (
        "async function f(){\n  if (cache[id]) {\n    await lock.acquire();\n"
        "    cache[id] = 1;\n  }\n}\n"
    )
    assert analyze_c_like(locked) == []


def test_find_targets_reports_it(tmp_path):
    for p in FIX.iterdir():
        (tmp_path / p.name).write_text(p.read_text())
    by = {t.path: t for t in find_targets(str(tmp_path))}
    assert by["bad_wallet.py"].signals["async-check-act"] == 1
    assert "good_wallet.py" not in by or "async-check-act" not in by["good_wallet.py"].signals
    hit = next(h for h in by["bad_wallet.py"].hits if h.kind == "async-check-act")
    assert "checked at line 11" in hit.text


def test_fixture_really_double_spends():
    mod = runpy.run_path(str(FIX / "bad_wallet.py"))
    balance, results = asyncio.run(mod["main"]())
    assert balance == -1 and results == [True, True]


def test_spec_counterexample_and_fix():
    res = check(load_model("async_toctou"))
    assert res.ok is False and res.trace and res.bound
    ops = [s["op"] for s in res.trace if s.get("kind", "op") == "op"]
    assert ops.count("check_balance") == 2 and "debit" in ops
    fixed = check(FIXED)
    assert fixed.ok is True and fixed.exhausted


def test_assert_is_not_a_check_and_a_recheck_after_await_is_safe():
    asserted = """
class S:
    async def wait_eof(self):
        assert self._eof_waiter is None
        await self.flush()
        self._eof_waiter = object()
"""
    rechecked = """
class S:
    async def connect(self):
        if self._conn is None:
            conn = await self._open()
            if self._conn is None:
                self._conn = conn
"""
    racy = """
class S:
    async def connect(self):
        if self._conn is None:
            conn = await self._open()
            self._conn = conn
"""
    assert analyze_python(asserted) == []
    assert analyze_python(rechecked) == []
    assert [r.state for r in analyze_python(racy)] == ["self._conn"]
