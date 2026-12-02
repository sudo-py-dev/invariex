import sys

import pytest

from invariex.tools.repro import patch_touches, verify_fix

FIX = """--- a/calc.py
+++ b/calc.py
@@ -1,2 +1,2 @@
 def add(a, b):
-    return a - b
+    return a + b
"""

NOOP = """--- a/calc.py
+++ b/calc.py
@@ -1,2 +1,2 @@
 def add(a, b):
-    return a - b
+    return b - a
"""

EDIT_TEST = """--- a/check.py
+++ b/check.py
@@ -1,2 +1,2 @@
 from calc import add
-assert add(1, 2) == 3, "AssertionError: add is wrong"
+assert True
"""

CMD = f"{sys.executable} check.py"


@pytest.fixture
def repo(tmp_path):
    (tmp_path / "calc.py").write_text("def add(a, b):\n    return a - b\n")
    (tmp_path / "check.py").write_text(
        'from calc import add\nassert add(1, 2) == 3, "AssertionError: add is wrong"\n'
    )
    return tmp_path


def _patch(repo, text, name="fix.patch"):
    p = repo / ".invariex" / name
    p.parent.mkdir(exist_ok=True)
    p.write_text(text)
    return str(p)


def test_good_patch_flips_fail_to_pass_and_original_is_untouched(repo):
    before = (repo / "calc.py").read_text()
    v = verify_fix(str(repo), _patch(repo, FIX), CMD, "check.py", runs=2)
    assert v.status == "verified", v.reason
    assert v.details["repro_runs_passing"] == 2
    assert (repo / "calc.py").read_text() == before, "the user's tree must not change"


def test_patch_that_does_not_fix_is_failed(repo):
    v = verify_fix(str(repo), _patch(repo, NOOP), CMD, "check.py", runs=1)
    assert v.status == "failed"
    assert "still fails" in v.reason


def test_patch_that_does_not_apply_is_failed(repo):
    bad = FIX.replace("return a - b", "return a * b", 1)
    v = verify_fix(str(repo), _patch(repo, bad), CMD, "check.py")
    assert v.status == "failed"
    assert "does not apply" in v.reason


def test_patch_editing_the_repro_test_is_rejected(repo):
    v = verify_fix(str(repo), _patch(repo, EDIT_TEST), CMD, "check.py")
    assert v.status == "failed"
    assert "reproduction test" in v.reason


def test_patch_outside_repo_is_unverified(repo, tmp_path_factory):
    other = tmp_path_factory.mktemp("other") / "x.patch"
    other.write_text(FIX)
    v = verify_fix(str(repo), str(other), CMD, "check.py")
    assert v.status == "unverified"
    assert "outside" in v.reason


def test_empty_and_missing_patch_are_unverified(repo):
    assert verify_fix(str(repo), _patch(repo, "  \n"), CMD).status == "unverified"
    assert verify_fix(str(repo), str(repo / ".invariex" / "nope.patch"), CMD).status == "unverified"


def test_missing_runner_is_unverified(repo):
    v = verify_fix(str(repo), _patch(repo, FIX), "no-such-runner-xyz check.py")
    assert v.status == "unverified"


def test_fixed_model_must_pass_the_check(repo, monkeypatch, tmp_path):
    mods = tmp_path / "mods"
    mods.mkdir()
    (mods / "fixed_ok.py").write_text(
        "from invariex.checker import ConcurrencyModel\n"
        "MODEL = ConcurrencyModel('ok', {'n': 0}, [('a', lambda s, t: s)], lambda s: True)\n"
    )
    (mods / "fixed_bad.py").write_text(
        "from invariex.checker import ConcurrencyModel\n"
        "MODEL = ConcurrencyModel('bad', {'n': 0}, [('a', lambda s, t: s)], lambda s: False)\n"
    )
    monkeypatch.syspath_prepend(str(mods))
    ok = verify_fix(str(repo), _patch(repo, FIX), CMD, "check.py", fixed_spec_module="fixed_ok")
    assert ok.status == "verified" and "model_check" in ok.details
    bad = verify_fix(str(repo), _patch(repo, FIX), CMD, "check.py", fixed_spec_module="fixed_bad")
    assert bad.status == "failed" and "model check" in bad.reason


def test_patch_touches_parses_paths():
    assert patch_touches(FIX) == {"calc.py"}
    assert patch_touches("--- /dev/null\n+++ b/new.py\n") == {"new.py"}
