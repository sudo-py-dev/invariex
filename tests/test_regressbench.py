"""Regression benchmark: scoring, gating and offline behavior, all network-free."""

import json
from pathlib import Path

from invariex.regressbench import format_readme_table, format_table, run_case

BUGGY = """
import threading

class Pool:
    def __init__(self):
        self._lock = threading.Lock()
        self._items = {}

    def put(self, k, v):
        with self._lock:
            self._items[k] = v

    def evict(self, k):
        self._items.pop(k)  # bare in-place write: the pre-fix revision
"""

FIXED = """
import threading

class Pool:
    def __init__(self):
        self._lock = threading.Lock()
        self._items = {}

    def put(self, k, v):
        with self._lock:
            self._items[k] = v

    def evict(self, k):
        with self._lock:
            self._items.pop(k)
"""

PLAIN = """
def helper(x):
    return x + 1
"""


def _tree(base: Path, buggy: bool) -> Path:
    (base / "pkg").mkdir(parents=True)
    (base / "pkg" / "__init__.py").write_text("")
    (base / "pkg" / "pool.py").write_text(BUGGY if buggy else FIXED)
    for i in range(12):
        (base / "pkg" / f"mod_{i}.py").write_text(PLAIN)
    return base


def _case(tmp_path: Path, **over):
    pre = _tree(tmp_path / "pre", buggy=True)
    fixed = _tree(tmp_path / "fixed", buggy=False)
    case = {
        "id": "fixture",
        "pre": {"path": str(pre)},
        "fixed": {"path": str(fixed)},
        "bug_files": ["pkg/pool.py"],
        "budget": 5,
        "verification": {"engine": "lockdiscipline"},
        "expected": {
            "selected_in_budget": True,
            "fail_on_old": True,
            "pass_on_fixed": True,
        },
    }
    case.update(over)
    return case


def test_selected_and_flagged_then_clean(tmp_path):
    res = run_case(_case(tmp_path))
    assert not res.skipped
    legs = {leg.name: leg for leg in res.legs}
    assert legs["discovery"].observed == "selected"
    assert legs["fail on old"].observed == "flagged"
    assert legs["pass on fixed"].observed == "clean"
    assert res.as_expected


def test_discovery_miss_when_nothing_signals(tmp_path):
    case = _case(tmp_path, bug_files=["pkg/mod_3.py"], expected={"selected_in_budget": False})
    res = run_case(case)
    legs = {leg.name: leg for leg in res.legs}
    assert legs["discovery"].observed == "missed"
    assert legs["discovery"].as_expected


def test_changed_expectation_is_visible(tmp_path):
    case = _case(tmp_path, expected={"selected_in_budget": False, "fail_on_old": True})
    res = run_case(case)
    assert not res.as_expected
    assert "CHANGED" in format_table([res])


def test_missing_fixture_skips_never_passes(tmp_path):
    case = _case(tmp_path)
    case["pre"] = {"path": str(tmp_path / "gone")}
    res = run_case(case)
    assert res.skipped
    assert not res.as_expected


def test_uncovered_engine_is_an_honest_zero(tmp_path):
    case = _case(tmp_path, verification={"engine": None, "status": "uncovered"})
    res = run_case(case)
    legs = {leg.name: leg for leg in res.legs}
    assert legs["verification"].observed == "uncovered"
    assert res.as_expected


def test_real_manifest_is_valid_json_with_required_keys():
    manifest = json.loads(
        (Path(__file__).parent.parent / "benchmarks" / "regressions" / "manifest.json").read_text(
            encoding="utf-8"
        )
    )
    for case in manifest["cases"]:
        for key in ("id", "pre", "fixed", "bug_files", "expected", "provenance"):
            assert key in case, (case["id"], key)
        assert "ref" in case["pre"] or "path" in case["pre"]


def test_readme_table_matches_manifest():
    """The published benchmark table is generated from the manifest: no drift."""
    repo = Path(__file__).parent.parent
    manifest = json.loads(
        (repo / "benchmarks" / "regressions" / "manifest.json").read_text(encoding="utf-8")
    )
    readme = (repo / "README.md").read_text(encoding="utf-8")
    start = "<!-- regressbench:table:start -->"
    end = "<!-- regressbench:table:end -->"
    block = readme.split(start)[1].split(end)[0].strip()
    assert block == format_readme_table(manifest), (
        "README benchmark table is stale: regenerate it with "
        "`python -m invariex.regressbench --readme-table`"
    )


REPRO = """
import threading
from pkg.pool import Pool


def test_evict_races_put():
    p = Pool()
    p.put("a", 1)
    p._lock.acquire()  # a put is in progress
    try:
        t = threading.Thread(target=p.evict, args=("a",))
        t.start()
        t.join(1)
        assert t.is_alive(), "evict ran while put held the lock"
    finally:
        p._lock.release()
        t.join(1)
"""


def test_repro_legs_fail_on_old_and_pass_on_fixed(tmp_path):
    case = _case(tmp_path)
    root = tmp_path / "bench"
    (root / "repros").mkdir(parents=True)
    (root / "repros" / "test_fixture.py").write_text(REPRO)
    case["repro"] = {"test": "repros/test_fixture.py", "pythonpath": "."}
    res = run_case(case, cache=tmp_path / "cache", root=root)
    legs = {leg.name: leg for leg in res.legs}
    assert legs["repro on old"].observed == "failed"
    assert legs["repro on fixed"].observed == "passed"
    assert res.as_expected
    # The test file is removed from the trees after the run.
    assert not list((tmp_path / "pre").rglob("test_fixture.py"))


def test_repro_with_missing_dependency_is_skipped_not_scored(tmp_path):
    case = _case(tmp_path)
    root = tmp_path / "bench"
    (root / "repros").mkdir(parents=True)
    (root / "repros" / "test_fixture.py").write_text("import no_such_dep_xyz\n" + REPRO)
    case["repro"] = {"test": "repros/test_fixture.py", "pythonpath": "."}
    res = run_case(case, cache=tmp_path / "cache", root=root)
    legs = {leg.name: leg for leg in res.legs}
    assert legs["repro on old"].observed == "skipped"
    assert res.as_expected
