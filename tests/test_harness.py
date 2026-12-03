"""Repro scaffolds: valid skeletons that can never pass the gate unfinished."""

from __future__ import annotations

import shutil
import subprocess
import sys

import pytest

from invariex.harness import PLACEHOLDER_MARKER, SUPPORTED, render
from invariex.tools import registry
from invariex.tools.repro import verify_repro

TRACE = [
    {"thread": 0, "op": "read_balance", "kind": "op"},
    {"thread": 1, "op": "read_balance", "kind": "op"},
    {"thread": -1, "op": "leader_change", "kind": "fault"},
    {"thread": 0, "op": "write_balance", "kind": "op"},
    {"thread": 1, "op": "write_balance", "kind": "op"},
]


@pytest.mark.parametrize("lang", SUPPORTED)
def test_every_scaffold_embeds_the_schedule_and_the_marker(lang):
    sc = render(lang, "Double Charge!", TRACE)
    assert PLACEHOLDER_MARKER in sc.source and "read_balance" in sc.source
    assert "leader_change" in sc.source and sc.command and sc.path
    assert "double_charge" in sc.path.lower() or "DoubleCharge" in sc.command


def test_unknown_language_is_an_error():
    with pytest.raises(ValueError):
        render("cobol", "x", TRACE)
    res = registry["scaffold_repro"]("/tmp").run(language="cobol", name="x", trace=TRACE)
    assert not res.ok


def test_aliases():
    assert render("rust", "x", TRACE).language == "rust-shuttle"
    assert render("loom", "x", TRACE).language == "rust-loom"
    assert "check_pct" in render("rust", "x", TRACE).source
    assert "loom::model" in render("loom", "x", TRACE).source
    assert "--cfg=loom" in render("loom", "x", TRACE).command


def test_unfinished_python_scaffold_is_rejected_by_the_gate(tmp_path):
    sc = render("python", "dc", TRACE)
    (tmp_path / "tests").mkdir()
    (tmp_path / sc.path).write_text(sc.source)
    cmd = sc.command  # already names the current interpreter, not bare "python"
    v = verify_repro(str(tmp_path), cmd, runs=1)
    assert not v.ok and "placeholder" in v.reason


def test_python_turnstile_enforces_the_schedule(tmp_path):
    sc = render("python", "dc", TRACE)
    src = sc.source.replace("pass  # TODO", "LOG.append(__STEP__)  # TODO")
    # number each step body in order of appearance
    parts = src.split("__STEP__")
    src = "".join(p + (str(i) if i < len(parts) - 1 else "") for i, p in enumerate(parts))
    src = src.replace("import threading\n", "import threading\n\nLOG = []\n", 1)
    src = src.replace(
        f'raise AssertionError("{PLACEHOLDER_MARKER}: replace the TODOs '
        'with real calls and an assertion")',
        "assert LOG == [0, 1, 2, 3, 4], LOG",
    )
    (tmp_path / "test_x.py").write_text(src)
    for _ in range(5):  # deterministic, not lucky
        r = subprocess.run(
            [sys.executable, "-m", "pytest", "-q", "test_x.py"],
            cwd=tmp_path,
            capture_output=True,
            text=True,
        )
        assert r.returncode == 0, r.stdout + r.stderr


@pytest.mark.skipif(shutil.which("node") is None, reason="node not installed")
def test_javascript_scaffold_runs_and_fails_with_marker(tmp_path):
    sc = render("javascript", "dc", TRACE)
    (tmp_path / "test").mkdir()
    (tmp_path / sc.path).write_text(sc.source)
    r = subprocess.run(sc.command.split(), cwd=tmp_path, capture_output=True, text=True)
    assert r.returncode != 0 and PLACEHOLDER_MARKER in r.stdout + r.stderr


@pytest.mark.skipif(shutil.which("go") is None, reason="go not installed")
def test_go_scaffold_compiles_and_fails_with_marker(tmp_path):
    sc = render("go", "dc", TRACE)
    (tmp_path / "go.mod").write_text("module repro\n\ngo 1.20\n")
    (tmp_path / sc.path).write_text(sc.source)
    r = subprocess.run(
        ["go", "test", "-count=1", "./..."], cwd=tmp_path, capture_output=True, text=True
    )
    assert r.returncode != 0 and PLACEHOLDER_MARKER in r.stdout + r.stderr


def test_tool_returns_source_path_and_command():
    res = registry["scaffold_repro"]("/tmp").run(language="go", name="dc", trace=TRACE)
    assert res.ok and res.data["path"].endswith("_test.go")
    assert res.data["command"].startswith("go test -race")
