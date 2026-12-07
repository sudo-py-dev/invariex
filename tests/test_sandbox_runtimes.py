"""A test that runs on the host must run in the sandbox on the first try.

Runtimes installed under the home directory (nvm, ~/.local, asdf...) and the repo's
installed dependencies are mounted read-only, and a run the sandbox could not start
is reported as an environment error, never as a reproduction.
"""

from __future__ import annotations

import os
import sys
from pathlib import Path

import pytest

from invariex.sandbox import (
    SandboxPolicy,
    _bwrap_argv,
    _probe_bwrap,
    dep_mounts,
    environment_report,
    run_sandboxed,
    runtime_mounts,
    setup_error,
)
from invariex.tools.repro import RunTest, runner_available, verify_repro

pytestmark = pytest.mark.sandbox

needs_bwrap = pytest.mark.skipif(not _probe_bwrap(), reason="bubblewrap not usable here")
linux_only = pytest.mark.skipif(sys.platform != "linux", reason="bind mounts are Linux-only")
posix_only = pytest.mark.skipif(sys.platform == "win32", reason="runs a POSIX shell script")
BW = SandboxPolicy(backend="bwrap", timeout=30)
NONE = SandboxPolicy(backend="none", allow_unsandboxed=True, timeout=30)


def _exe(path: Path, body: str = "#!/bin/sh\necho ok\n") -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(body)
    path.chmod(0o755)
    return path


@pytest.fixture
def home(tmp_path, monkeypatch):
    h = tmp_path / "home"
    h.mkdir()
    monkeypatch.setenv("HOME", str(h))
    return h


# ---- setup errors are not reproductions ----------------------------------------


@pytest.mark.parametrize(
    ("code", "output", "expected"),
    [
        (127, "sh: 1: node: not found\n", "program not found: node"),
        (127, "bash: line 1: cargo: command not found\n", "program not found: cargo"),
        (127, "/usr/bin/env: 'node': No such file or directory\n", "program not found: 'node'"),
        (1, "Error: Cannot find module '/work/node_modules/tsx/dist/cli.mjs'\n", "Node module"),
        (1, "code: 'ERR_MODULE_NOT_FOUND'\n", "Node module not found"),
        (1, "ModuleNotFoundError: No module named 'redis'\n", "Python module not found: redis"),
        (2, "python3: can't open file '/work/t.py': [Errno 2] No such file", "test file"),
        (127, "", "could not start"),
    ],
)
def test_environment_failures_are_recognised(code, output, expected):
    assert expected in setup_error(code, output)


@pytest.mark.parametrize(
    "output",
    [
        "LOST UPDATE: the clip vanished\n\n0 !== 1\n",
        "AssertionError: balance went negative\n",
        "thread 'main' panicked at 'double charge'\n",
        "lookup failed\nkey: not found\n",  # a test's own text, not the shell's
        "GET /api/item: not found\n",
    ],
)
def test_real_failures_are_not_environment_errors(output):
    assert setup_error(1, output) == ""
    assert setup_error(0, "sh: 1: node: not found") == ""


@posix_only
def test_run_test_reports_env_error_instead_of_fail(tmp_path):
    res = RunTest(str(tmp_path), NONE).run("sh -c 'echo \"sh: 1: node: not found\" >&2; exit 127'")
    assert not res.ok
    assert res.content.startswith("ENV_ERROR")
    assert res.data["env_error"] == "program not found: node"


def test_gate_rejects_a_missing_dependency(tmp_path):
    # A script file, not `-c`: nested quotes in a -c string break under the Windows shell.
    script = tmp_path / "missing_dep.py"
    script.write_text("raise ModuleNotFoundError(\"No module named 'zz'\")\n")
    cmd = f'"{sys.executable}" "{script}"'
    # An explicit policy: this file opts out of the unsandboxed test default, and macOS
    # and Windows runners have no bubblewrap, so the default would refuse to run at all.
    v = verify_repro(str(tmp_path), cmd, runs=1, policy=NONE)
    assert not v.ok
    assert "environment error" in v.reason


@posix_only
def test_runner_given_as_a_path_in_the_repo_is_found(tmp_path):
    _exe(tmp_path / "bin" / "run.sh", "#!/bin/sh\nexit 3\n")
    assert runner_available("./bin/run.sh", str(tmp_path))
    assert not runner_available("./bin/missing.sh", str(tmp_path))
    res = RunTest(str(tmp_path), NONE).run("./bin/run.sh")
    assert res.ok and res.data == {"passed": False, "returncode": 3}


# ---- runtimes and dependencies are mounted --------------------------------------


@linux_only
def test_home_installed_runtime_mounts_its_own_prefix(home):
    real = _exe(home / ".local" / "node" / "bin" / "mynode")
    (home / ".local" / "node" / "lib").mkdir()
    link = home / ".local" / "bin" / "mynode"
    link.parent.mkdir(parents=True)
    link.symlink_to(real)
    (m,) = runtime_mounts(("mynode",), path=str(link.parent))
    assert m.mount == str(home / ".local" / "node")
    assert m.bin_dir == str(real.parent)


@linux_only
@pytest.mark.parametrize("secret", ["credentials.toml", "etc/npmrc", ".env"])
def test_prefix_holding_credentials_mounts_only_the_program(home, secret):
    real = _exe(home / "tools" / "bin" / "mytool")
    (home / "tools" / "lib").mkdir()
    assert runtime_mounts(("mytool",), path=str(real.parent))[0].mount == str(home / "tools")
    (home / "tools" / secret).parent.mkdir(parents=True, exist_ok=True)
    (home / "tools" / secret).write_text("token = 'x'")
    (m,) = runtime_mounts(("mytool",), path=str(real.parent))
    assert m.mount == str(real)


@linux_only
def test_never_mounts_home_or_dot_local_whole(home):
    real = _exe(home / ".local" / "bin" / "mytool")
    (m,) = runtime_mounts(("mytool",), path=str(real.parent))
    assert m.mount == str(real)
    assert all(Path(x.mount) not in (home, home / ".local") for x in runtime_mounts())


@linux_only
@pytest.mark.parametrize("marker", [None, ".git"])
def test_only_a_toolchain_install_is_mounted_whole(home, marker):
    """A project checkout (or any bin/ without lib/) on PATH mounts only the program."""
    real = _exe(home / "project" / "bin" / "mytool")
    if marker:
        (home / "project" / "lib").mkdir()
        (home / "project" / marker).mkdir()
    (m,) = runtime_mounts(("mytool",), path=str(real.parent))
    assert m.mount == str(real)


@linux_only
def test_version_manager_proxies_are_not_mounted(home):
    """A rustup proxy without ~/.rustup downloads a toolchain (no network): a hang."""
    proxy = _exe(home / ".cargo" / "bin" / "rustup")
    (home / ".cargo" / "bin" / "mycargo").symlink_to(proxy)
    shim = _exe(home / ".pyenv" / "shims" / "mypython")
    assert runtime_mounts(("mycargo",), path=str(proxy.parent)) == []
    assert runtime_mounts(("mypython",), path=str(shim.parent)) == []


def test_system_runtimes_are_not_mounted_again():
    assert not [m for m in runtime_mounts(("sh",), path="/usr/bin:/bin") if m.program == "sh"]


def test_dep_mounts_maps_node_modules_into_work(tmp_path):
    assert dep_mounts(str(tmp_path)) == []
    (tmp_path / "node_modules").mkdir()
    assert dep_mounts(str(tmp_path)) == [
        (str((tmp_path / "node_modules").resolve()), "/work/node_modules")
    ]


@linux_only
def test_deps_are_mounted_after_the_work_dir(tmp_path):
    work, deps = str(tmp_path / "w"), str(tmp_path / "nm")
    argv = _bwrap_argv(BW, work, ["true"], {}, None, [], [(deps, "/work/node_modules")])
    bind = argv.index("--bind")
    assert argv[bind + 1 : bind + 3] == [work, "/work"]
    i = argv.index(deps)
    assert argv[i - 1] == "--ro-bind" and argv[i + 1] == "/work/node_modules" and i > bind


@needs_bwrap
def test_first_run_finds_home_runtime_and_installed_deps(tmp_path, home, monkeypatch):
    """The yuv-studio case: node under ~/.local, packages in node_modules, no setup."""
    tool = _exe(home / ".local" / "tool" / "bin" / "mytool", "#!/bin/sh\necho tool-ok\n")
    monkeypatch.setenv("PATH", f"{tool.parent}{os.pathsep}{os.environ['PATH']}")
    repo = tmp_path / "repo"
    (repo / "node_modules" / "pkg").mkdir(parents=True)
    (repo / "node_modules" / "pkg" / "index.txt").write_text("dep-ok")
    res = run_sandboxed(
        ["sh", "-c", "mytool && cat node_modules/pkg/index.txt && touch node_modules/x"],
        str(repo),
        BW,
        programs=("mytool",),
    )
    assert "tool-ok" in res.stdout and "dep-ok" in res.stdout
    assert res.returncode != 0, "node_modules must be read-only inside"
    assert not (repo / "node_modules" / "x").exists()

    report = environment_report(str(repo), BW, programs=("mytool",))
    assert "mytool" in report["available"] and "mytool" not in report["missing"]
    assert report["deps"] == ["node_modules"]


@needs_bwrap
def test_auto_runtimes_can_be_turned_off(tmp_path, home, monkeypatch):
    from dataclasses import replace

    tool = _exe(home / ".local" / "tool" / "bin" / "mytool")
    monkeypatch.setenv("PATH", f"{tool.parent}{os.pathsep}{os.environ['PATH']}")
    res = run_sandboxed(
        ["sh", "-c", "mytool"],
        str(tmp_path),
        replace(BW, auto_runtimes=False),
        programs=("mytool",),
    )
    assert res.returncode == 127


def test_policy_reads_the_new_switches():
    p = SandboxPolicy.from_env(
        {"INVARIEX_SANDBOX_AUTO_RUNTIMES": "0", "INVARIEX_SANDBOX_DEPS": "off"}
    )
    assert not p.auto_runtimes and not p.mount_deps
    assert SandboxPolicy.from_env({}).auto_runtimes and SandboxPolicy.from_env({}).mount_deps
