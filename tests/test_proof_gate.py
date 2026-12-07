"""The strict prove-it gate: a failing exit code alone is not a reproduction."""

from __future__ import annotations

import sys

import pytest

from invariex.sandbox import SandboxPolicy
from invariex.tools.repro import verify_repro

NONE = SandboxPolicy(backend="none", allow_unsandboxed=True, timeout=30)
PY = f'"{sys.executable}"'


def gate(repo, command, test_path="", strict=True):
    return verify_repro(str(repo), command, runs=2, policy=NONE, test_path=test_path, strict=strict)


def write(repo, name, text):
    (repo / name).parent.mkdir(parents=True, exist_ok=True)
    (repo / name).write_text(text)


@pytest.fixture
def repo(tmp_path):
    write(tmp_path, "bank.py", "def withdraw(n):\n    return n\n")
    return tmp_path


# ---- what the old gate accepted -------------------------------------------------


@pytest.mark.parametrize(
    "command",
    [
        'sh -c "exit 1"',
        f'{PY} -c "assert False"',
        f'{PY} -c "import sys; sys.exit(1)"',
        "false",
    ],
)
def test_inline_commands_are_not_reproductions(repo, command):
    v = gate(repo, command)
    assert not v.ok
    assert "not tied to the repo" in v.reason
    assert v.linked is False


def test_a_test_that_never_touches_the_repo_is_rejected(repo):
    write(repo, "test_x.py", "def test_x():\n    assert 1 == 2, 'nope'\n")
    v = gate(repo, f"{PY} -m pytest -q test_x.py")
    assert not v.ok and v.linked is False
    assert "does not import" in v.reason


def test_a_bare_non_zero_exit_with_no_message_is_rejected(repo):
    write(repo, "check.py", "import bank\nimport sys\nsys.exit(3)\n")
    v = gate(repo, f"{PY} check.py")
    assert not v.ok
    assert "without any failure message" in v.reason


@pytest.mark.parametrize("strict", [True, False])
def test_a_syntax_error_is_never_a_reproduction(repo, strict):
    write(repo, "check.py", "import bank\ndef broken(:\n")
    v = gate(repo, f"{PY} check.py", strict=strict)
    assert not v.ok
    if not strict:
        assert "SyntaxError" in v.reason


# ---- what it must still accept ----------------------------------------------------


def test_a_real_assertion_against_repo_code_is_accepted(repo):
    write(repo, "check.py", "import bank\nassert bank.withdraw(5) == 4, 'lost update'\n")
    v = gate(repo, f"{PY} check.py")
    assert v.ok, v.reason
    assert v.linked is True


def test_test_path_alone_names_the_test(repo):
    write(repo, "tests/test_bank.py", "from bank import withdraw\n\nassert withdraw(1) == 2, 'x'\n")
    v = gate(repo, f"{PY} -m pytest -q", test_path="tests/test_bank.py")
    assert v.linked is True


def test_a_test_that_launches_a_repo_file_by_path_is_linked(repo):
    write(
        repo,
        "check.py",
        "import subprocess, sys\nr = subprocess.run([sys.executable, 'bank.py'])\n",
    )
    v = gate(repo, f"{PY} check.py")
    assert v.linked is True


def test_relative_and_package_imports_are_linked(repo):
    write(repo, "pkg/__init__.py", "")
    write(repo, "pkg/core.py", "def f():\n    return 1\n")
    write(repo, "pkg/test_core.py", "from . import core\n\nassert core.f() == 2, 'x'\n")
    assert gate(repo, f"{PY} pkg/test_core.py").linked is True
    write(repo, "check2.py", "import pkg.core\nassert pkg.core.f() == 2, 'x'\n")
    assert gate(repo, f"{PY} check2.py").linked is True


def test_a_standard_library_import_does_not_count(repo):
    write(repo, "check.py", "import os, json\nassert os.sep == 'x', 'nope'\n")
    v = gate(repo, f"{PY} check.py")
    assert not v.ok and v.linked is False


def test_other_languages_are_reported_unchecked_not_linked(repo):
    write(repo, "bank_test.go", "package bank\n")
    v = gate(repo, f"{PY} -c pass bank_test.go")
    assert v.linked is None


def test_a_suite_runner_is_unchecked(repo):
    # `go` is not installed here, so the gate stops at "runner not installed"; the link
    # check itself runs before that and must not reject a suite runner.
    from invariex.tools.repro_link import link_to_repo

    assert link_to_repo(str(repo), ["go", "test", "./..."])[0] is None
    assert link_to_repo(str(repo), ["cargo", "test"])[0] is None
    assert link_to_repo(str(repo), ["pytest"])[0] is None


def test_non_strict_mode_keeps_the_old_behavior_for_inline_commands(repo):
    v = gate(repo, f"{PY} -c \"raise SystemExit('AssertionError: boom')\"", strict=False)
    assert v.ok and v.linked is None


def test_a_hidden_test_file_outside_the_repo_is_not_followed(repo, tmp_path_factory):
    outside = tmp_path_factory.mktemp("outside")
    write(outside, "t.py", "import bank\n")
    v = gate(repo, f"{PY} {outside / 't.py'}")
    assert v.linked is False
