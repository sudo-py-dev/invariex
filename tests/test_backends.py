"""Optional TLA+ and Z3 backends: parsing, sandboxing and graceful absence."""

from __future__ import annotations

import os
import stat

import pytest

from invariex.backends import parse_tlc, tlc_available, z3_available
from invariex.tools import registry

TLC_VIOLATION = """\
Error: Invariant NoDoubleCharge is violated.
Error: The behavior up to this point is:
State 1: <Initial predicate>
/\\ charged = 0
/\\ pc = <<"a", "a">>

State 2: <Charge line 12, col 5 to line 14, col 9 of module Lease>
/\\ charged = 1
/\\ pc = <<"b", "a">>

State 3: <Charge line 12, col 5 to line 14, col 9 of module Lease>
/\\ charged = 2
/\\ pc = <<"b", "b">>

12 states generated, 9 distinct states found, 0 states left on queue.
"""
TLC_OK = (
    "Model checking completed. No error has been found.\n"
    "20 states generated, 14 distinct states found, 0 states left on queue.\n"
)


def test_parse_tlc_counterexample():
    r = parse_tlc(TLC_VIOLATION)
    assert r["verdict"] == "counterexample" and r["ok"] is False
    assert r["violated"] == "NoDoubleCharge" and r["explored"] == 9
    assert [s["op"] for s in r["trace"]] == ["Initial predicate", "Charge", "Charge"]
    assert "charged = 2" in r["trace"][-1]["text"]


def test_parse_tlc_ok_and_error():
    assert parse_tlc(TLC_OK)["ok"] and parse_tlc(TLC_OK)["explored"] == 14
    assert parse_tlc("Fatal errors while parsing TLA+ spec")["verdict"] == "error"
    assert parse_tlc("")["verdict"] == "error"


def test_tools_degrade_when_backends_are_missing(tmp_path, monkeypatch):
    monkeypatch.setenv("PATH", "/nonexistent")
    monkeypatch.delenv("TLA2TOOLS_JAR", raising=False)
    assert not tlc_available() and not z3_available()
    (tmp_path / "a.tla").write_text("x")
    r = registry["run_tlc"](str(tmp_path)).run(tla_path="a.tla", cfg_path="a.cfg")
    assert not r.ok and "not installed" in r.content
    assert not registry["run_z3"](str(tmp_path)).run(smt_path="a.smt2").ok


def _fake(bin_dir, name, script):
    if os.name == "nt":
        pytest.skip("the fake runner is a #!/bin/sh script")
    p = bin_dir / name
    p.write_text("#!/bin/sh\n" + script)
    p.chmod(p.stat().st_mode | stat.S_IEXEC)


def test_z3_tool_with_a_fake_solver(tmp_path, monkeypatch):
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    _fake(bin_dir, "z3", 'echo sat\necho "(model (define-fun x () Int 2))"\n')
    monkeypatch.setenv("PATH", f"{bin_dir}{os.pathsep}{os.environ['PATH']}")
    repo = tmp_path / "repo"
    repo.mkdir()
    (repo / "q.smt2").write_text("(check-sat)")
    r = registry["run_z3"](str(repo)).run(smt_path="q.smt2")
    assert r.ok and r.data["verdict"] == "sat" and "define-fun" in r.data["model"]
    assert r.content.startswith("SAT")


def test_tlc_tool_with_a_fake_tlc(tmp_path, monkeypatch):
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    _fake(bin_dir, "tlc", f"cat <<'OUT'\n{TLC_VIOLATION}OUT\n")
    monkeypatch.setenv("PATH", f"{bin_dir}{os.pathsep}{os.environ['PATH']}")
    repo = tmp_path / "repo"
    repo.mkdir()
    (repo / "Lease.tla").write_text("x")
    (repo / "Lease.cfg").write_text("x")
    r = registry["run_tlc"](str(repo)).run(tla_path="Lease.tla", cfg_path="Lease.cfg")
    assert r.ok and r.data["verdict"] == "counterexample"
    assert r.data["ok"] is False and "COUNTEREXAMPLE (NoDoubleCharge)" in r.content


def test_paths_cannot_escape_the_repo(tmp_path, monkeypatch):
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    _fake(bin_dir, "z3", "echo unsat\n")
    monkeypatch.setenv("PATH", f"{bin_dir}{os.pathsep}{os.environ['PATH']}")
    repo = tmp_path / "repo"
    repo.mkdir()
    r = registry["run_z3"](str(repo)).run(smt_path="../../etc/passwd")
    assert not r.ok and "escapes" in r.content


@pytest.mark.skipif(not z3_available(), reason="z3 not installed")
def test_real_z3_unsat(tmp_path):
    (tmp_path / "q.smt2").write_text(
        "(declare-const x Int)(assert (and (> x 1) (< x 1)))(check-sat)"
    )
    r = registry["run_z3"](str(tmp_path)).run(smt_path="q.smt2")
    assert r.ok and r.data["verdict"] == "unsat"
