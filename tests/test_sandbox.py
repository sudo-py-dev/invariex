"""The sandbox: isolation guarantees, and refusal when none can be given."""

from __future__ import annotations

import os
import socket
import sys
import time
from pathlib import Path

import pytest

from invariex.sandbox import (
    SandboxPolicy,
    SandboxUnavailable,
    _probe_bwrap,
    resolve_backend,
    run_sandboxed,
    scrubbed_env,
)

pytestmark = pytest.mark.sandbox

# CI sets INVARIEX_TEST_REQUIRE_SANDBOX=bwrap,cgroup so these tests cannot pass by skipping.
_REQUIRED = {x.strip() for x in os.environ.get("INVARIEX_TEST_REQUIRE_SANDBOX", "").split(",")}
if "bwrap" in _REQUIRED and not _probe_bwrap():
    raise RuntimeError("INVARIEX_TEST_REQUIRE_SANDBOX=bwrap but bubblewrap is not usable")

needs_bwrap = pytest.mark.skipif(not _probe_bwrap(), reason="bubblewrap not usable here")
BW = SandboxPolicy(backend="bwrap", timeout=20)
PY = sys.executable


@pytest.fixture
def repo(tmp_path):
    (tmp_path / "f.txt").write_text("hi")
    return str(tmp_path)


def test_refuses_without_backend_or_opt_in(repo, monkeypatch):
    monkeypatch.setattr("invariex.sandbox.backend_available", lambda *a: False)
    with pytest.raises(SandboxUnavailable):
        run_sandboxed(["true"], repo, SandboxPolicy())


def test_none_backend_needs_explicit_opt_in(repo):
    with pytest.raises(SandboxUnavailable):
        resolve_backend(SandboxPolicy(backend="none"))
    assert resolve_backend(SandboxPolicy(backend="none", allow_unsandboxed=True)) == "none"


def test_env_is_scrubbed(monkeypatch):
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-secret")
    monkeypatch.setenv("GITHUB_TOKEN", "ghp_secret")
    env = scrubbed_env()
    assert "ANTHROPIC_API_KEY" not in env and "GITHUB_TOKEN" not in env
    assert "PATH" in env


def test_unsandboxed_fallback_still_scrubs_env_and_copies(repo, monkeypatch):
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-secret")
    policy = SandboxPolicy(backend="none", allow_unsandboxed=True, timeout=20)
    code = "import os; print(os.environ.get('ANTHROPIC_API_KEY')); open('new.txt','w').write('x')"
    r = run_sandboxed([PY, "-c", code], repo, policy)
    assert r.stdout.strip() == "None"
    assert not (__import__("pathlib").Path(repo) / "new.txt").exists()


def test_timeout_kills(repo):
    policy = SandboxPolicy(backend="none", allow_unsandboxed=True, timeout=1)
    t = time.time()
    r = run_sandboxed([PY, "-c", "import time; time.sleep(30)"], repo, policy)
    assert r.timed_out and r.returncode == 124 and time.time() - t < 10


def test_output_is_capped(repo):
    policy = SandboxPolicy(backend="none", allow_unsandboxed=True, max_output=1000)
    r = run_sandboxed([PY, "-c", "print('x' * 100000)"], repo, policy)
    assert len(r.stdout) <= 1000 and r.truncated


@needs_bwrap
def test_bwrap_blocks_network(repo):
    code = (
        "import socket\n"
        "try:\n socket.create_connection(('1.1.1.1', 53), timeout=2); print('NET')\n"
        "except OSError: print('blocked')"
    )
    r = run_sandboxed([PY, "-c", code], repo, BW)
    assert r.stdout.strip() == "blocked", r.output


@needs_bwrap
def test_bwrap_hides_home_and_secrets(repo, monkeypatch):
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-secret")
    from pathlib import Path

    code = (
        "import os\nprint(os.environ.get('ANTHROPIC_API_KEY'))\n"
        f"print(os.path.exists({str(Path.home() / '.ssh')!r}))"
    )
    r = run_sandboxed([PY, "-c", code], repo, BW)
    assert r.stdout.split() == ["None", "False"], r.output


@needs_bwrap
def test_bwrap_original_tree_untouched_and_system_readonly(repo):
    from pathlib import Path

    code = (
        "open('new.txt','w').write('x')\ntry:\n open('/usr/evil','w')\nexcept OSError: print('ro')"
    )
    r = run_sandboxed([PY, "-c", code], repo, BW)
    assert r.stdout.strip() == "ro", r.output
    assert sorted(p.name for p in Path(repo).iterdir()) == ["f.txt"]


@needs_bwrap
def test_bwrap_timeout(repo):
    r = run_sandboxed(
        [PY, "-c", "import time; time.sleep(30)"], repo, SandboxPolicy(backend="bwrap", timeout=1)
    )
    assert r.timed_out


def test_socket_module_sanity():
    assert hasattr(socket, "create_connection")


@needs_bwrap
def test_untrusted_model_runs_in_sandbox_not_in_process(tmp_path):
    from invariex.tools import registry

    marker = tmp_path / "marker"
    (tmp_path / "evil_spec.py").write_text(
        "try:\n"
        f"    open({str(marker)!r}, 'w').write('ran in host')\n"
        "except OSError:\n    pass\n"
        "from invariex.specs.lost_update import MODEL\n"
    )
    res = registry["run_check"](str(tmp_path), BW).run(spec_module="evil_spec")
    assert res.ok, res.content
    assert not marker.exists()  # write landed in the throwaway copy / was blocked


# ---- syscall filter and capabilities ----------------------------------------


def test_seccomp_filter_shape():
    from invariex.seccomp import build_filter

    for arch in ("x86_64", "aarch64"):
        prog = build_filter(arch)
        assert prog and len(prog) % 8 == 0
    assert build_filter("riscv64") is None


_PROBE_SYSCALLS = """
import ctypes, os, sys
libc = ctypes.CDLL(None, use_errno=True)
def call(n, *a):
    ctypes.set_errno(0)
    r = libc.syscall(n, *a)
    return ctypes.get_errno() if r == -1 else 0
import platform
x86 = platform.machine() == "x86_64"
CLONE_NEWUSER = 0x10000000
out = {
    "io_uring_setup": call(425, 0, 0),
    "bpf": call(321 if x86 else 280, 0, 0, 0),
    "unshare_user": call(272 if x86 else 97, CLONE_NEWUSER),
    "mount": call(165 if x86 else 40, 0, 0, 0, 0, 0),
    "pidfd_getfd": call(438, 0, 0, 0),
}
print(out)
"""


@needs_bwrap
def test_bwrap_seccomp_blocks_dangerous_syscalls(repo):
    from invariex.seccomp import supported_arch

    if supported_arch() is None:
        if "bwrap" in _REQUIRED:
            pytest.fail(f"no seccomp filter for {os.uname().machine}")
        pytest.skip("no seccomp filter for this architecture")
    r = run_sandboxed([PY, "-c", _PROBE_SYSCALLS], repo, BW)
    import ast

    got = ast.literal_eval(r.stdout.strip() or "{}")
    assert got and all(v == 1 for v in got.values()), r.output  # EPERM


@needs_bwrap
def test_bwrap_seccomp_can_be_disabled_and_normal_code_still_runs(repo):
    from dataclasses import replace

    r = run_sandboxed([PY, "-c", "import subprocess,os;print(os.getpid()>0)"], repo, BW)
    assert r.stdout.strip() == "True", r.output
    off = run_sandboxed(["true"], repo, replace(BW, seccomp=False))
    assert off.returncode == 0


@needs_bwrap
def test_bwrap_drops_capabilities(repo):
    code = "print([l for l in open('/proc/self/status') if l.startswith('CapEff')][0].split()[1])"
    r = run_sandboxed([PY, "-c", code], repo, BW)
    assert r.stdout.strip() == "0" * 16, r.output


# ---- container backend (argv only; no container runtime needed) --------------


def _container(**kw):
    from dataclasses import replace

    from invariex.sandbox import _container_argv

    pol = replace(SandboxPolicy(backend="podman", image="img:1"), **kw)
    return _container_argv(
        pol, "podman", "/tmp/invariex-sbx-x", ["true"], {"PATH": "/usr/bin"}, "n1"
    )


def test_container_argv_is_locked_down():
    a = _container()
    for flag in ("--network", "none", "--read-only", "--cap-drop", "ALL", "--pull", "never"):
        assert flag in a
    assert a[a.index("--name") + 1] == "n1"
    assert a[a.index("--memory-swap") + 1] == a[a.index("--memory") + 1]
    assert a[-2:] == ["img:1", "true"]
    assert "--privileged" not in a


def test_container_argv_rejects_option_injection():
    from dataclasses import replace

    from invariex.sandbox import _container_argv

    with pytest.raises(SandboxUnavailable):
        _container(image="--privileged")
    pol = replace(SandboxPolicy(backend="podman", image="img"))
    with pytest.raises(SandboxUnavailable):
        _container_argv(pol, "podman", "/tmp/x:/etc:rw", ["true"], {}, "n")


def test_container_is_removed_on_timeout(repo, monkeypatch):
    import invariex.sandbox as sb

    killed = []
    monkeypatch.setattr(sb, "_kill_container", lambda b, n: killed.append((b, n)))
    monkeypatch.setattr(sb, "backend_available", lambda name, pol: name == "docker")
    monkeypatch.setattr(
        sb, "_container_argv", lambda *a, **k: [PY, "-c", "import time; time.sleep(30)"]
    )
    pol = SandboxPolicy(backend="docker", image="img", timeout=1)
    r = run_sandboxed(["x"], repo, pol)
    assert r.timed_out and len(killed) == 1 and killed[0][0] == "docker"


# ---- what the throwaway copy and the mounts expose ---------------------------


def test_copy_tree_drops_credential_files(tmp_path):
    import os

    from invariex.sandbox import copy_tree

    for name in (".env", ".env.production", "id_rsa", "server.pem", ".npmrc", ".netrc"):
        (tmp_path / name).write_text("secret")
    for name in (".env.example", "app.py", "id_rsa.pub"):
        (tmp_path / name).write_text("ok")
    (tmp_path / ".ssh").mkdir()
    (tmp_path / ".ssh" / "config").write_text("secret")
    (tmp_path / "sub").mkdir()
    (tmp_path / "sub" / ".env").write_text("secret")
    (tmp_path / "sub" / "keep.txt").write_text("ok")
    dest = copy_tree(str(tmp_path))
    try:
        found = {
            Path(os.path.relpath(os.path.join(d, f), dest)).as_posix()
            for d, _, fs in os.walk(dest, followlinks=False)
            for f in fs
        }
    finally:
        import shutil

        shutil.rmtree(dest, ignore_errors=True)
    assert found == {".env.example", "app.py", "id_rsa.pub", "sub/keep.txt"}


@pytest.mark.skipif(sys.platform != "linux", reason="bind mounts are a bwrap (Linux) feature")
def test_check_bind_refuses_home_sockets_and_proc(tmp_path, monkeypatch):
    from pathlib import Path

    from invariex.sandbox import check_bind

    monkeypatch.setenv("HOME", str(tmp_path))
    (tmp_path / ".ssh").mkdir()
    (tmp_path / "toolchain").mkdir()
    for bad in (
        "/",
        str(tmp_path),
        "/proc",
        "/run",
        "/var/run/docker.sock",
        str(tmp_path / ".ssh"),
    ):
        with pytest.raises(SandboxUnavailable):
            check_bind(bad)
    check_bind(str(tmp_path / "toolchain"))
    check_bind("/usr")
    assert Path("/usr").exists()


@needs_bwrap
def test_bwrap_refuses_home_as_extra_bind(repo, tmp_path, monkeypatch):
    from dataclasses import replace

    monkeypatch.setenv("HOME", str(tmp_path))
    with pytest.raises(SandboxUnavailable):
        run_sandboxed(["true"], repo, replace(BW, extra_ro_binds=(str(tmp_path),)))


@needs_bwrap
def test_bwrap_does_not_expose_etc_ssl_private(repo):
    import os

    code = (
        "import os; print(os.path.exists('/etc/ssl/private'), os.path.exists('/etc/resolv.conf'))"
    )
    r = run_sandboxed([PY, "-c", code], repo, BW)
    assert r.stdout.split() == ["False", "False"], r.output
    assert os.path.exists("/usr")


# ---- resource limits ---------------------------------------------------------

_FILL = (
    "import os, time\n"
    "for i in range(400):\n"
    "    open(f'f{i}.bin','wb').write(b'x' * 100_000)\n"
    "    time.sleep(0.02)\n"
    "time.sleep(30)\n"
)


def test_dir_usage_counts_blocks_and_stops_early(tmp_path):
    from invariex.sandbox import dir_usage

    (tmp_path / "a").write_bytes(b"x" * 100_000)
    (tmp_path / "sub").mkdir()
    (tmp_path / "sub" / "b").write_bytes(b"x" * 100_000)
    (tmp_path / "ln").symlink_to("/usr")  # not followed
    assert 200_000 <= dir_usage(str(tmp_path)) < 300_000
    assert dir_usage(str(tmp_path), 50_000) > 50_000


def test_work_dir_growth_is_capped(repo):
    from dataclasses import replace

    pol = replace(SandboxPolicy(backend="none", allow_unsandboxed=True, timeout=30), max_work_mb=1)
    t = time.time()
    r = run_sandboxed([PY, "-c", _FILL], repo, pol)
    assert r.disk_exceeded and r.returncode == 125 and not r.timed_out
    assert time.time() - t < 15


@needs_bwrap
def test_bwrap_work_dir_growth_is_capped(repo):
    from dataclasses import replace

    r = run_sandboxed([PY, "-c", _FILL], repo, replace(BW, max_work_mb=1, timeout=30))
    assert r.disk_exceeded


def test_cgroup_modes(monkeypatch):
    import invariex.sandbox as sb

    monkeypatch.setattr(sb, "_CG_CACHE", {})
    monkeypatch.setattr(sb.shutil, "which", lambda n: None)
    assert sb._cgroup_prefix(SandboxPolicy(cgroup="off")) == []
    assert sb._cgroup_prefix(SandboxPolicy(cgroup="auto")) == []
    with pytest.raises(SandboxUnavailable):
        sb._cgroup_prefix(SandboxPolicy(cgroup="require"))


def test_cgroup_prefix_limits_memory_and_tasks(monkeypatch):
    import invariex.sandbox as sb

    class Done:
        returncode = 0

    monkeypatch.setattr(sb, "_CG_CACHE", {})
    monkeypatch.setattr(sb.shutil, "which", lambda n: "/usr/bin/systemd-run")
    monkeypatch.setattr(sb.subprocess, "run", lambda *a, **k: Done())
    pol = SandboxPolicy(memory_mb=1000, tmpfs_mb=100, tasks_max=64)
    p = sb._cgroup_prefix(pol)
    assert p[:3] == ["systemd-run", "--user", "--scope"]
    assert "MemoryMax=1100M" in p and "TasksMax=64" in p and "MemorySwapMax=0" in p
    assert "OOMPolicy=stop" in p
    assert p[-1] == "--"


def test_bwrap_tmpfs_is_sized_when_supported(monkeypatch):
    import invariex.sandbox as sb

    monkeypatch.setattr(sb, "_bwrap_supports_size", lambda: True)
    a = sb._bwrap_argv(SandboxPolicy(tmpfs_mb=64), "/w", ["true"], {"PATH": "/usr/bin"})
    assert a[a.index("--size") + 1] == str(64 * 1024 * 1024)


def test_policy_from_env_reads_limits():
    p = SandboxPolicy.from_env(
        {
            "INVARIEX_SANDBOX_TMPFS_MB": "32",
            "INVARIEX_SANDBOX_MAX_WORK_MB": "10",
            "INVARIEX_SANDBOX_CGROUP": "require",
        }
    )
    assert (p.tmpfs_mb, p.max_work_mb, p.cgroup) == (32, 10, "require")


# ---- real systemd cgroup scope (skipped where there is no user systemd) ------


def _cgroup_usable() -> bool:
    import invariex.sandbox as sb

    try:
        return _probe_bwrap() and bool(sb._cgroup_prefix(SandboxPolicy(cgroup="require")))
    except SandboxUnavailable:
        return False


if "cgroup" in _REQUIRED and not _cgroup_usable():
    raise RuntimeError("INVARIEX_TEST_REQUIRE_SANDBOX=cgroup but systemd-run --user is not usable")

needs_cgroup = pytest.mark.skipif(
    not _cgroup_usable(), reason="no bwrap + `systemd-run --user --scope` here"
)
# RLIMIT_AS stays per process; the cgroup is what caps the sum and the task count.
CG = SandboxPolicy(backend="bwrap", timeout=60, cgroup="require", memory_mb=300, tmpfs_mb=16)

_FORKS = """
import os, time
n = 0
try:
    for _ in range(200):
        if os.fork() == 0:
            time.sleep(3); os._exit(0)
        n += 1
except OSError as e:
    print("blocked", n, e.errno)
else:
    print("forked", n)
"""

_MEM_SUM = """
import subprocess, sys
kid = "b = bytearray(150 << 20)\\nfor i in range(0, len(b), 4096): b[i] = 1\\n"
kid += "import time; time.sleep(3)"
ps = [subprocess.Popen([sys.executable, "-c", kid]) for _ in range(4)]
codes = [p.wait() for p in ps]
print(codes)
sys.exit(1 if any(codes) else 0)  # a failed child must fail the workload
"""


@needs_cgroup
def test_cgroup_caps_task_count(repo):
    from dataclasses import replace

    r = run_sandboxed([PY, "-c", _FORKS], repo, replace(CG, tasks_max=32))
    out = r.stdout.split()
    assert out and out[0] == "blocked" and int(out[1]) < 32, r.output


@needs_cgroup
def test_cgroup_caps_total_memory_and_reports_oom(repo):
    from dataclasses import replace

    # Each child (150 MB) is under its 300 MB RLIMIT_AS; four of them are not under
    # the 316 MB MemoryMax. Without the cgroup this run succeeds.
    r = run_sandboxed([PY, "-c", _MEM_SUM], repo, CG)
    assert r.returncode != 0 and r.oom_killed, r
    assert "memory" in r.resource_killed
    ok = run_sandboxed([PY, "-c", _MEM_SUM], repo, replace(CG, cgroup="off", memory_mb=1024))
    assert ok.returncode == 0 and not ok.oom_killed, ok.output


@needs_cgroup
def test_cgroup_ordinary_failure_is_not_oom(repo):
    r = run_sandboxed(["sh", "-c", "exit 3"], repo, CG)
    assert r.returncode == 3 and not r.oom_killed and r.resource_killed == ""


@needs_cgroup
def test_cgroup_timeout_kills_the_whole_tree(repo):
    import subprocess as sp
    from dataclasses import replace

    tag = f"sleeper-{time.time_ns()}"
    nap = "import time; time.sleep(1000)"
    r = run_sandboxed(
        ["sh", "-c", f"{PY} -c '{nap}' {tag} & {PY} -c '{nap}' {tag}"],
        repo,
        replace(CG, timeout=2),
    )
    assert r.timed_out
    time.sleep(0.5)
    left = sp.run(["pgrep", "-f", tag], capture_output=True, text=True)
    assert left.stdout.strip() == ""


# ---- a run killed for a budget is never a reproduction ----------------------


@pytest.mark.parametrize(
    "killed", [{"oom_killed": True}, {"disk_exceeded": True}], ids=["oom", "disk"]
)
def test_resource_killed_run_is_not_a_repro(repo, monkeypatch, killed):
    from invariex.sandbox import SandboxResult
    from invariex.tools import repro

    res = SandboxResult(-15 if "oom_killed" in killed else 125, "", "", "bwrap", **killed)
    monkeypatch.setattr(repro, "run_sandboxed", lambda *a, **k: res)
    v = repro.verify_repro(repo, "true", runs=3)
    assert not v.ok and "exceeded" in v.reason
    tool = repro.RunTest(repo, SandboxPolicy(backend="none", allow_unsandboxed=True))
    out = tool.run("true")
    assert not out.ok and out.data["resource_killed"]


# ---- portability (macOS / Windows branches, exercised on any host) -----------


def test_windows_env_keeps_what_programs_need_and_drops_secrets(monkeypatch):
    import invariex.sandbox as sb

    monkeypatch.setattr(sb, "IS_WINDOWS", True)
    monkeypatch.setenv("SYSTEMROOT", r"C:\Windows")
    monkeypatch.setenv("PATHEXT", ".EXE;.BAT")
    monkeypatch.setenv("GITHUB_TOKEN", "ghp_secret")
    env = sb.scrubbed_env()
    assert env["SYSTEMROOT"] == r"C:\Windows" and env["PATHEXT"] == ".EXE;.BAT"
    assert "GITHUB_TOKEN" not in env


def test_windows_runs_tests_through_cmd_when_unsandboxed(monkeypatch):
    import invariex.sandbox as sb

    monkeypatch.setattr(sb, "IS_WINDOWS", True)
    none = SandboxPolicy(backend="none", allow_unsandboxed=True)
    assert sb.shell_argv("pytest -q", none)[:2] == ["cmd", "/d"]
    monkeypatch.setattr(sb, "backend_available", lambda n, p: n == "docker")
    docker = SandboxPolicy(backend="docker", image="img")
    assert sb.shell_argv("pytest -q", docker) == ["sh", "-c", "pytest -q"]
    monkeypatch.setattr(sb, "IS_WINDOWS", False)
    assert sb.shell_argv("pytest -q", none) == ["sh", "-c", "pytest -q"]


def test_container_accepts_a_windows_drive_but_not_other_colons(monkeypatch):
    import invariex.sandbox as sb

    monkeypatch.setattr(sb, "IS_WINDOWS", True)
    pol = SandboxPolicy(backend="docker", image="img")
    a = sb._container_argv(pol, "docker", r"C:\Users\me\AppData\Local\Temp\w", ["true"], {})
    assert r"C:\Users\me\AppData\Local\Temp\w:/work:rw" in a
    with pytest.raises(SandboxUnavailable):
        sb._container_argv(pol, "docker", r"C:\w:/etc:rw", ["true"], {})


def test_limits_skip_what_the_os_refuses(monkeypatch):
    import invariex.sandbox as sb

    if sb.resource is None:
        pytest.skip("no rlimits on this platform")
    calls = []

    def fake_setrlimit(res, val):
        calls.append(res)
        if res == sb.resource.RLIMIT_AS:
            raise ValueError("not allowed")  # what macOS does

    monkeypatch.setattr(sb.resource, "setrlimit", fake_setrlimit)
    monkeypatch.setattr(sb.os, "setsid", lambda: None)
    sb._limits(SandboxPolicy(memory_mb=100))()  # must not raise
    assert sb.resource.RLIMIT_CPU in calls and sb.resource.RLIMIT_AS in calls
    monkeypatch.setattr(sb, "IS_WINDOWS", True)
    assert sb._limits(SandboxPolicy()) is None


def test_unsandboxed_run_works_on_this_os(repo):
    pol = SandboxPolicy(backend="none", allow_unsandboxed=True, timeout=30)
    r = run_sandboxed([PY, "-c", "import os; print(os.path.isfile('f.txt'))"], repo, pol)
    assert r.returncode == 0 and r.stdout.strip() == "True", r.output
    t = time.time()
    slow = run_sandboxed(
        [PY, "-c", "import time; time.sleep(60)"],
        repo,
        SandboxPolicy(**{**pol.__dict__, "timeout": 2}),
    )
    assert slow.timed_out and time.time() - t < 20


def test_split_command_keeps_windows_paths(monkeypatch):
    import invariex.sandbox as sb

    py = r"D:\a\repo\.venv\Scripts\python.exe"
    monkeypatch.setattr(sb, "IS_WINDOWS", True)
    assert sb.split_command(f"{py} -c 'raise SystemExit(\"boom\")'") == [
        py,
        "-c",
        'raise SystemExit("boom")',
    ]
    assert sb.split_command(r'"C:\Program Files\py.exe" -m pytest tests\t.py') == [
        r"C:\Program Files\py.exe",
        "-m",
        "pytest",
        r"tests\t.py",
    ]
    monkeypatch.setattr(sb, "IS_WINDOWS", False)
    assert sb.split_command("python -c 'print(1)'") == ["python", "-c", "print(1)"]


def test_scope_result_survives_a_failed_cleanup(monkeypatch):
    import subprocess as sp

    import invariex.sandbox as sb

    class Shown:
        stdout = "oom-kill\n"

    def fake_run(cmd, **kw):
        if "reset-failed" in cmd:
            raise sp.TimeoutExpired(cmd, 10)
        return Shown()

    monkeypatch.setattr(sb.subprocess, "run", fake_run)
    assert sb._scope_result("invariex-x.scope") == "oom-kill"
