"""Run untrusted code (the target repo's tests, agent-written harnesses) safely.

Scanning a repo means executing code its author wrote, plus code an LLM wrote
after reading it. Neither is trusted. Everything that executes goes through
:func:`run_sandboxed`:

* it runs in a **throwaway copy** of the repo, so the user's tree is never written;
* the **network is off** (bubblewrap ``--unshare-net``, container ``--network none``);
* the filesystem is **read-only** apart from that copy and a private tmpfs, and the
  user's home directory (ssh keys, tokens, shell history) is **not mounted**;
* the environment is **scrubbed** to an allowlist, so API keys and tokens in the
  parent's environment never reach the code;
* it has a **wall-clock timeout** (the whole process group is killed), CPU, memory
  and file-size limits, and **captured output is capped**.

Backends, strongest first: ``bwrap`` (bubblewrap), ``podman``/``docker`` (needs
``INVARIEX_SANDBOX_IMAGE``), then ``none``. ``none`` has resource limits and a
scrubbed environment but **no network or filesystem isolation**, so it only runs
when the user explicitly opts in. With no strong backend and no opt-in, execution
is refused rather than silently falling back.

Platforms: bwrap (and its seccomp filter and cgroup scope) is Linux only. On macOS
and Windows the strong backends are podman/docker; ``none`` still applies what
the OS offers (rlimits on macOS, a scrubbed environment and a killed process tree
on both).
"""

from __future__ import annotations

import os
import re
import shlex
import shutil
import signal
import subprocess
import sys
import tempfile
import time
import uuid
from dataclasses import dataclass, field
from pathlib import Path

from .seccomp import build_filter

try:
    import resource
except ImportError:  # Windows
    resource = None  # type: ignore[assignment]

IS_WINDOWS = os.name == "nt"

WORKDIR_IN_SANDBOX = "/work"
_STRONG = ("bwrap", "podman", "docker")

# Only these variables are passed through. Everything else (tokens, API keys,
# cloud credentials, SSH agent sockets) is dropped.
_ENV_ALLOW = ("PATH", "LANG", "LC_ALL", "LC_CTYPE", "TERM", "TZ")
# Windows cannot start most programs (Python included) without these. None is a secret.
_ENV_ALLOW_WINDOWS = ("SYSTEMROOT", "WINDIR", "COMSPEC", "PATHEXT", "SYSTEMDRIVE", "TEMP", "TMP")

_COPY_IGNORE_BASE = shutil.ignore_patterns(
    ".git", ".invariex", "node_modules", "target", ".venv", "venv", "__pycache__", ".tox"
)

# Credential files that must not enter the throwaway copy. The network is off, but the
# captured stdout/stderr goes back to the caller (and from there to an LLM or a report),
# so anything readable in the copy can leave through the output channel.
_SECRET_NAMES = (
    ".env", ".env.*", "*.pem", "*.key", "*.p12", "*.pfx", "*.jks", "*.keystore",
    "id_rsa*", "id_dsa*", "id_ecdsa*", "id_ed25519*", ".npmrc", ".yarnrc*", ".netrc",
    "_netrc", ".pypirc", ".git-credentials", ".pgpass", ".my.cnf",
    "credentials.json", "service-account*.json", "*.tfstate", ".aws", ".ssh", ".gnupg",
    ".docker", ".kube", ".azure",
)  # fmt: skip
_SECRET_OK_SUFFIXES = (".example", ".sample", ".template", ".dist", ".pub")
_secret_match = shutil.ignore_patterns(*_SECRET_NAMES)


def _copy_ignore(directory: str, names: list[str]) -> set[str]:
    skip = set(_COPY_IGNORE_BASE(directory, names))
    skip |= {n for n in _secret_match(directory, names) if not n.endswith(_SECRET_OK_SUFFIXES)}
    return skip


class SandboxUnavailable(RuntimeError):
    """No strong sandbox is available and unsandboxed execution was not allowed."""


@dataclass(frozen=True)
class SandboxPolicy:
    backend: str = "auto"  # auto | bwrap | podman | docker | none
    timeout: int = 300
    memory_mb: int = 4096  # address-space limit (bwrap/none) or container memory
    cpu_seconds: int = 600
    max_output: int = 200_000  # bytes kept per stream
    max_file_mb: int = 512
    allow_unsandboxed: bool = False
    image: str = ""  # container image for podman/docker (must contain the runner)
    extra_ro_binds: tuple[str, ...] = ()  # read-only mounts, e.g. a toolchain under $HOME
    seccomp: bool = True  # bwrap: deny io_uring/bpf/mount/ptrace/... (see invariex.seccomp)
    tmpfs_mb: int = 256  # size of the private /tmp (bwrap >= 0.9 --size; cgroup covers older)
    max_work_mb: int = 2048  # growth allowed in the work dir before the run is killed
    tasks_max: int = 512  # cgroup task limit (fork bombs)
    cgroup: str = "auto"  # auto | off | require: systemd-run --user --scope memory/tasks limits

    @classmethod
    def from_env(cls, env: dict[str, str] | None = None) -> SandboxPolicy:
        env = dict(os.environ if env is None else env)
        binds = tuple(p for p in env.get("INVARIEX_SANDBOX_RO_BINDS", "").split(os.pathsep) if p)
        return cls(
            backend=env.get("INVARIEX_SANDBOX", "auto").strip().lower() or "auto",
            timeout=int(env.get("INVARIEX_SANDBOX_TIMEOUT", "300")),
            allow_unsandboxed=env.get("INVARIEX_ALLOW_UNSANDBOXED", "").strip().lower()
            in {"1", "true", "yes", "on"},
            image=env.get("INVARIEX_SANDBOX_IMAGE", ""),
            extra_ro_binds=binds,
            seccomp=env.get("INVARIEX_SANDBOX_SECCOMP", "1").strip().lower()
            not in {"0", "false", "no", "off"},
            tmpfs_mb=int(env.get("INVARIEX_SANDBOX_TMPFS_MB", "256")),
            max_work_mb=int(env.get("INVARIEX_SANDBOX_MAX_WORK_MB", "2048")),
            cgroup=env.get("INVARIEX_SANDBOX_CGROUP", "auto").strip().lower() or "auto",
        )


@dataclass
class SandboxResult:
    returncode: int
    stdout: str
    stderr: str
    backend: str
    timed_out: bool = False
    truncated: bool = False
    argv: list[str] = field(default_factory=list)
    disk_exceeded: bool = False  # killed for writing more than policy.max_work_mb
    oom_killed: bool = False  # the cgroup scope hit MemoryMax and systemd killed the run

    @property
    def resource_killed(self) -> str:
        """Why the run was killed for exceeding a sandbox budget, or ``""``.

        Such a failure says nothing about the code under test, so it must never
        count as a reproduction.
        """
        if self.disk_exceeded:
            return "exceeded the work-dir disk budget (INVARIEX_SANDBOX_MAX_WORK_MB)"
        if self.oom_killed:
            return "exceeded the sandbox memory limit (cgroup MemoryMax)"
        return ""

    @property
    def output(self) -> str:
        return self.stdout + self.stderr


# ---- backend detection -------------------------------------------------------

_PROBE_CACHE: dict[str, bool] = {}


def _probe_bwrap() -> bool:
    """bwrap can be installed yet unusable (no user namespaces); try it once."""
    if "bwrap" not in _PROBE_CACHE:
        ok = False
        if shutil.which("bwrap"):
            try:
                mounts: list[str] = []
                for d in _SYSTEM_RO:
                    if Path(d).is_symlink():
                        mounts += ["--symlink", os.readlink(d), d]
                    elif Path(d).exists():
                        mounts += ["--ro-bind", d, d]
                proc = subprocess.run(
                    ["bwrap", "--unshare-all", *mounts, "/usr/bin/true"],
                    capture_output=True,
                    timeout=10,
                    check=False,
                )
                ok = proc.returncode == 0
            except (OSError, subprocess.TimeoutExpired):
                ok = False
        _PROBE_CACHE["bwrap"] = ok
    return _PROBE_CACHE["bwrap"]


def backend_available(name: str, policy: SandboxPolicy) -> bool:
    if name == "bwrap":
        return _probe_bwrap()
    if name in ("podman", "docker"):
        return bool(shutil.which(name)) and bool(policy.image)
    return name == "none"


def resolve_backend(policy: SandboxPolicy) -> str:
    """Pick the backend to use, or refuse. Never degrades silently."""
    if policy.backend in _STRONG:
        if backend_available(policy.backend, policy):
            return policy.backend
        raise SandboxUnavailable(
            f"sandbox backend '{policy.backend}' is not usable here"
            + (" (set INVARIEX_SANDBOX_IMAGE)" if policy.backend != "bwrap" else "")
        )
    if policy.backend == "none":
        if policy.allow_unsandboxed:
            return "none"
        raise SandboxUnavailable(_REFUSAL)
    if policy.backend != "auto":
        raise SandboxUnavailable(f"unknown sandbox backend '{policy.backend}'")
    for name in _STRONG:
        if backend_available(name, policy):
            return name
    if policy.allow_unsandboxed:
        return "none"
    raise SandboxUnavailable(_REFUSAL)


_REFUSAL = (
    "no sandbox available (install bubblewrap, or set INVARIEX_SANDBOX_IMAGE with "
    "podman/docker). Refusing to run the repo's code unsandboxed. To run it anyway on "
    "a repo you trust, opt in with --allow-unsandboxed or INVARIEX_ALLOW_UNSANDBOXED=1: "
    "there is then no network or filesystem isolation."
)


def ensure_available(policy: SandboxPolicy) -> str:
    """Preflight: return the backend that will be used, or raise SandboxUnavailable."""
    return resolve_backend(policy)


# ---- helpers -----------------------------------------------------------------


def scrubbed_env(extra: dict[str, str] | None = None) -> dict[str, str]:
    allow = {*_ENV_ALLOW, *(_ENV_ALLOW_WINDOWS if IS_WINDOWS else ())}
    # os.environ keys are upper-case on Windows ("Path" -> "PATH").
    env = {k: v for k, v in os.environ.items() if k.upper() in allow}
    env.setdefault("PATH", os.defpath if IS_WINDOWS else "/usr/local/bin:/usr/bin:/bin")
    env["HOME"] = "/tmp/home"
    env.update(extra or {})
    return env


def copy_tree(src: str) -> str:
    """Copy a repo into a fresh temp dir; the original is never written."""
    dest = tempfile.mkdtemp(prefix="invariex-sbx-")
    shutil.copytree(src, dest, ignore=_copy_ignore, dirs_exist_ok=True, symlinks=True)
    return dest


def _python_prefixes() -> list[str]:
    """Where the interpreter and this package live, so the runner works inside."""
    import invariex

    real_exe = Path(sys.executable).resolve()  # a venv python links to the real interpreter
    paths = {
        sys.prefix,
        sys.base_prefix,
        sys.base_exec_prefix,
        str(real_exe.parent.parent),
        str(Path(invariex.__file__).resolve().parent.parent),
    }
    return sorted(p for p in paths if p and Path(p).exists())


_SYSTEM_RO = (
    "/usr",
    "/bin",
    "/sbin",
    "/lib",
    "/lib32",
    "/lib64",
    "/opt",
    "/etc/alternatives",
    "/etc/ld.so.cache",
    "/etc/ld.so.conf",
    "/etc/ld.so.conf.d",
    "/etc/ssl/certs",  # not all of /etc/ssl: it holds private/ (server keys)
    "/etc/localtime",
    "/etc/passwd",
    "/etc/group",
    "/etc/nsswitch.conf",
)


def _is_under(path: str, root: str) -> bool:
    p, r = Path(path).resolve(), Path(root).resolve()
    return p == r or r in p.parents


def _seccomp_fd(policy: SandboxPolicy) -> int | None:
    """An fd holding the BPF deny-list for ``bwrap --seccomp``, or None (off/unsupported)."""
    prog = build_filter() if policy.seccomp else None
    if prog is None:
        return None
    fd = os.memfd_create("invariex-seccomp")
    os.write(fd, prog)
    os.lseek(fd, 0, os.SEEK_SET)
    return fd


_FORBIDDEN_BIND_ROOTS = ("/proc", "/sys", "/dev", "/run", "/var/run", "/var/lib", "/root", "/boot")
_FORBIDDEN_BIND_NAMES = ("docker.sock", "podman.sock", "containerd.sock", "shadow", "sudoers")
_SECRET_DIRS = (".ssh", ".aws", ".gnupg", ".kube", ".docker", ".azure", ".netrc")


def check_bind(path: str) -> None:
    """Refuse a read-only mount that would expose the host (home, sockets, /proc, ...).

    Applies to ``INVARIEX_SANDBOX_RO_BINDS`` and to the interpreter prefixes the runner
    mounts: a venv or checkout that *is* ``$HOME`` (or ``/``) would hand the code every
    key and token the home directory holds.
    """
    real = Path(path).resolve()
    home = Path.home().resolve()
    if real == Path("/") or real == home or real in home.parents:
        raise SandboxUnavailable(
            f"refusing to mount '{path}': it is or contains the home directory"
        )
    for root in _FORBIDDEN_BIND_ROOTS:
        r = Path(root)
        if real == r or r in real.parents:
            raise SandboxUnavailable(f"refusing to mount '{path}': under {root}")
    if real.name in _FORBIDDEN_BIND_NAMES or any(
        part in _SECRET_DIRS for part in real.relative_to(real.anchor).parts
    ):
        raise SandboxUnavailable(f"refusing to mount '{path}': credentials or a control socket")
    # An ancestor of a well-known secret dir (e.g. mounting a directory holding ~/.ssh).
    for d in _SECRET_DIRS:
        if (home / d).exists() and (real == home / d or real in (home / d).parents):
            raise SandboxUnavailable(f"refusing to mount '{path}': contains ~/{d}")


def _bwrap_argv(
    policy: SandboxPolicy,
    work: str,
    argv: list[str],
    env: dict[str, str],
    seccomp_fd: int | None = None,
) -> list[str]:
    cmd = ["bwrap", "--unshare-all", "--die-with-parent", "--new-session", "--clearenv"]
    cmd += ["--cap-drop", "ALL"]
    if seccomp_fd is not None:
        cmd += ["--seccomp", str(seccomp_fd)]
    for k, v in env.items():
        cmd += ["--setenv", k, v]
    # tmpfs first: a toolchain mounted under /tmp (e.g. a venv) must not be hidden by it.
    if policy.tmpfs_mb > 0 and _bwrap_supports_size():
        cmd += ["--size", str(policy.tmpfs_mb * 1024 * 1024)]
    cmd += ["--tmpfs", "/tmp", "--dir", "/tmp/home"]
    mounted: list[str] = []
    for p in (*_SYSTEM_RO, *_python_prefixes(), *policy.extra_ro_binds):
        if p not in _SYSTEM_RO:
            check_bind(p)
        if Path(p).is_symlink():
            # Merged-/usr systems: /bin, /lib, /lib64 are symlinks into /usr. Recreate
            # the link rather than mounting through it, or the dynamic loader is missing.
            cmd += ["--symlink", os.readlink(p), p]
        elif Path(p).exists() and not any(_is_under(p, m) for m in mounted):
            cmd += ["--ro-bind", p, p]
            mounted.append(p)
    cmd += ["--dev", "/dev", "--proc", "/proc"]
    cmd += ["--bind", work, WORKDIR_IN_SANDBOX, "--chdir", WORKDIR_IN_SANDBOX]
    return [*cmd, *argv]


def _container_argv(
    policy: SandboxPolicy,
    backend: str,
    work: str,
    argv: list[str],
    env: dict[str, str],
    name: str = "",
) -> list[str]:
    if policy.image.startswith("-"):
        raise SandboxUnavailable("INVARIEX_SANDBOX_IMAGE must not start with '-'")
    # A Windows drive prefix ("C:") is the one ':' docker parses itself.
    bare = work[2:] if IS_WINDOWS and re.match(r"^[A-Za-z]:[\\/]", work) else work
    if ":" in bare or "," in work:
        # `-v src:dst:opts` would let a crafted path add mounts or change the mode.
        raise SandboxUnavailable(f"cannot mount '{work}' into a container (':' or ',' in path)")
    cmd = [
        backend, "run", "--rm", "-i", "--network", "none", "--read-only",
        "--pull", "never", "--ipc", "private",
        "--tmpfs", f"/tmp:rw,nosuid,nodev,size={policy.tmpfs_mb}m", "--cap-drop", "ALL",
        "--security-opt", "no-new-privileges", "--pids-limit", "512",
        "--memory", f"{policy.memory_mb}m", "--memory-swap", f"{policy.memory_mb}m",
        "-v", f"{work}:{WORKDIR_IN_SANDBOX}:rw", "-w", WORKDIR_IN_SANDBOX,
    ]  # fmt: skip
    if name:
        cmd += ["--name", name]
    if hasattr(os, "getuid") and os.getuid() != 0:
        # Run as the caller, not as the image's root, so /work stays writable and a
        # container-root bug starts one step further from the host.
        if backend == "podman":
            cmd += ["--userns", "keep-id"]
        cmd += ["--user", f"{os.getuid()}:{os.getgid()}"]
    for k, v in env.items():
        cmd += ["-e", f"{k}={v}"]
    return [*cmd, policy.image, *argv]


def _kill_container(backend: str, name: str) -> None:
    """SIGKILL on the client does not stop the container; remove it explicitly."""
    try:
        subprocess.run([backend, "rm", "-f", name], capture_output=True, timeout=20, check=False)
    except (OSError, subprocess.TimeoutExpired):
        pass


# ---- resource limits: cgroup wrapper, tmpfs size, work-dir disk budget -------

_CG_ENV = ("XDG_RUNTIME_DIR", "DBUS_SESSION_BUS_ADDRESS")
_CG_CACHE: dict[tuple[int, int, int], list[str] | None] = {}
_BWRAP_SIZE: list[bool] = []


def _bwrap_supports_size() -> bool:
    """``bwrap --size`` (sized tmpfs) arrived in 0.9.0."""
    if not _BWRAP_SIZE:
        try:
            out = subprocess.run(["bwrap", "--help"], capture_output=True, text=True, timeout=10)
            _BWRAP_SIZE.append("--size" in (out.stdout + out.stderr))
        except (OSError, subprocess.TimeoutExpired):
            _BWRAP_SIZE.append(False)
    return _BWRAP_SIZE[0]


def cgroup_env() -> dict[str, str]:
    """The session-bus variables systemd-run needs. Only the wrapper gets them: bwrap
    ``--clearenv`` keeps them out of the sandboxed code."""
    return {k: os.environ[k] for k in _CG_ENV if k in os.environ}


def _cgroup_prefix(policy: SandboxPolicy) -> list[str]:
    """``systemd-run --user --scope`` with memory/tasks limits, or ``[]`` when off.

    The scope bounds what ``RLIMIT_AS`` cannot: tmpfs pages (charged to the memory
    cgroup of the writer), the sum over all processes, and the number of tasks. In
    ``auto`` mode a host without a user systemd bus runs without it; ``require`` refuses.
    """
    if policy.cgroup == "off":
        return []
    mem = policy.memory_mb + policy.tmpfs_mb
    key = (mem, policy.tasks_max, 0)
    if key not in _CG_CACHE:
        prefix = [
            # No --collect: a failed scope must outlive its processes so its Result
            # (oom-kill) can be read; _scope_result resets it. Clean scopes are GC'd.
            "systemd-run", "--user", "--scope", "--quiet",
            "-p", f"MemoryMax={mem}M", "-p", "MemorySwapMax=0",
            "-p", f"TasksMax={policy.tasks_max}",
            # Pinned, not inherited: only `stop` both ends the run and records
            # Result=oom-kill (`kill` and `continue` leave Result=success), and a
            # host DefaultOOMPolicy=continue would otherwise hide budget kills.
            "-p", "OOMPolicy=stop", "--",
        ]  # fmt: skip
        ok = False
        if shutil.which("systemd-run"):
            # Probe the real thing, including that an extra fd (the seccomp program)
            # survives the wrapper: bwrap would otherwise fail on a closed fd.
            r, w = os.pipe()
            try:
                proc = subprocess.run(
                    [*prefix, "sh", "-c", f"test -e /proc/self/fd/{r}"],
                    capture_output=True,
                    timeout=15,
                    check=False,
                    env={"PATH": os.environ.get("PATH", ""), **cgroup_env()},
                    pass_fds=(r,),
                )
                ok = proc.returncode == 0
            except (OSError, subprocess.TimeoutExpired):
                ok = False
            finally:
                os.close(r)
                os.close(w)
        _CG_CACHE[key] = prefix if ok else None
    prefix = _CG_CACHE[key]
    if prefix is None:
        if policy.cgroup == "require":
            raise SandboxUnavailable(
                "INVARIEX_SANDBOX_CGROUP=require but no usable `systemd-run --user --scope`"
            )
        return []
    return list(prefix)


def _scope_result(unit: str) -> str:
    """The systemd Result of a finished scope (``oom-kill``, ...), then forget the unit."""
    env = {"PATH": os.environ.get("PATH", ""), **cgroup_env()}
    try:
        out = subprocess.run(
            ["systemctl", "--user", "show", "-p", "Result", "--value", unit],
            capture_output=True, text=True, timeout=10, check=False, env=env,
        ).stdout.strip()  # fmt: skip
    except (OSError, subprocess.TimeoutExpired):
        return ""
    if out and out != "success":
        try:  # best effort: a failed cleanup must not lose the result already read
            subprocess.run(
                ["systemctl", "--user", "reset-failed", unit],
                capture_output=True, timeout=10, check=False, env=env,
            )  # fmt: skip
        except (OSError, subprocess.TimeoutExpired):
            pass
    return out


def dir_usage(path: str, limit: int | None = None) -> int:
    """Bytes of disk used under ``path`` (allocated blocks, symlinks not followed).

    Stops early once ``limit`` is passed, so a huge tree is not walked to the end.
    """
    total = 0
    stack = [path]
    while stack:
        try:
            with os.scandir(stack.pop()) as it:
                for e in it:
                    try:
                        st = e.stat(follow_symlinks=False)
                    except OSError:
                        continue
                    blocks = getattr(st, "st_blocks", None)  # absent on Windows
                    total += blocks * 512 if blocks is not None else st.st_size
                    if e.is_dir(follow_symlinks=False):
                        stack.append(e.path)
                    if limit is not None and total > limit:
                        return total
        except OSError:
            continue
    return total


def _limits(policy: SandboxPolicy):
    """A ``preexec_fn`` applying rlimits in the child, or None where there is none (Windows)."""
    if IS_WINDOWS or resource is None:
        return None
    limits = [
        (resource.RLIMIT_CORE, 0),
        (resource.RLIMIT_CPU, policy.cpu_seconds),
        (resource.RLIMIT_FSIZE, policy.max_file_mb * 1024 * 1024),
    ]
    if policy.memory_mb > 0:
        limits.append((resource.RLIMIT_AS, policy.memory_mb * 1024 * 1024))

    def apply() -> None:
        os.setsid()
        for res, value in limits:
            try:
                resource.setrlimit(res, (value, value))
            except (ValueError, OSError):
                # macOS refuses some (RLIMIT_AS above the hard limit, or unsupported);
                # failing here would abort every run, so keep the limits that do apply.
                pass

    return apply


def _popen_platform_kwargs(policy: SandboxPolicy) -> dict:
    if IS_WINDOWS:
        return {"creationflags": subprocess.CREATE_NEW_PROCESS_GROUP}
    return {"preexec_fn": _limits(policy)}


def _kill_tree(proc: subprocess.Popen) -> None:
    """Kill the child and everything it started."""
    if IS_WINDOWS:
        try:
            subprocess.run(
                ["taskkill", "/F", "/T", "/PID", str(proc.pid)],
                capture_output=True, timeout=20, check=False,
            )  # fmt: skip
        except (OSError, subprocess.TimeoutExpired):
            pass
        proc.kill()
        return
    try:
        os.killpg(proc.pid, signal.SIGKILL)
    except (ProcessLookupError, PermissionError):
        proc.kill()


def split_command(command: str) -> list[str]:
    """Split a command line into argv the way the host's shell would.

    POSIX ``shlex`` treats ``\\`` as an escape, which mangles Windows paths
    (``D:\\a\\python.exe`` -> ``D:apython.exe``). On Windows, split without
    escapes and drop the outer quotes ourselves.
    """
    if not IS_WINDOWS:
        return shlex.split(command)
    parts = shlex.split(command, posix=False)
    return [p[1:-1] if len(p) >= 2 and p[0] == p[-1] and p[0] in "\"'" else p for p in parts]


def _host_env(child_env: dict[str, str]) -> dict[str, str]:
    """What the wrapper process (bwrap, docker, podman) itself needs to start."""
    keep = ("PATH", *(_ENV_ALLOW_WINDOWS if IS_WINDOWS else ()))
    return {k: child_env[k] for k in keep if k in child_env}


def shell_argv(command: str, policy: SandboxPolicy | None = None) -> list[str]:
    """argv that runs ``command`` through the shell the sandboxed process will have.

    Containers and bwrap are Linux userlands (``sh``); unsandboxed on Windows it is ``cmd``.
    """
    if IS_WINDOWS:
        try:
            if resolve_backend(policy or SandboxPolicy.from_env()) == "none":
                return ["cmd", "/d", "/s", "/c", command]
        except SandboxUnavailable:
            pass
    return ["sh", "-c", command]


def _read_capped(path: str, limit: int) -> tuple[str, bool]:
    with open(path, "rb") as fh:
        data = fh.read(limit + 1)
    return data[:limit].decode("utf-8", errors="replace"), len(data) > limit


# ---- the one entry point -----------------------------------------------------


def run_sandboxed(
    argv: list[str],
    workdir: str,
    policy: SandboxPolicy | None = None,
    *,
    stdin: str | None = None,
    copy: bool = True,
    env: dict[str, str] | None = None,
) -> SandboxResult:
    """Run ``argv`` with ``workdir`` as its cwd, isolated as the policy says.

    With ``copy=True`` (default) the command runs in a throwaway copy of
    ``workdir``; changes are discarded. ``copy=False`` is for a directory that is
    already a disposable copy. Raises :class:`SandboxUnavailable` when there is no
    allowed way to isolate the run.
    """
    policy = policy or SandboxPolicy.from_env()
    backend = resolve_backend(policy)
    if not argv:
        raise ValueError("empty command")
    work = copy_tree(workdir) if copy else workdir
    out_f = tempfile.NamedTemporaryFile(prefix="invariex-out-", delete=False)
    err_f = tempfile.NamedTemporaryFile(prefix="invariex-err-", delete=False)
    child_env = scrubbed_env(env)
    sec_fd: int | None = None

    cname = ""
    scope = ""
    cleanup_container = False
    try:
        pass_fds: tuple[int, ...] = ()
        if backend == "bwrap":
            sec_fd = _seccomp_fd(policy)
            pass_fds = (sec_fd,) if sec_fd is not None else ()
            cg = _cgroup_prefix(policy)
            if cg:
                scope = f"invariex-{uuid.uuid4().hex[:12]}.scope"
                cg = [*cg[:-1], f"--unit={scope}", "--"]
            full = [*cg, *_bwrap_argv(policy, work, argv, child_env, sec_fd)]
            popen_env: dict[str, str] | None = _host_env(child_env)
            if cg:
                popen_env.update(cgroup_env())
            cwd = None
        elif backend in ("podman", "docker"):
            cname = f"invariex-{uuid.uuid4().hex[:12]}"
            full = _container_argv(policy, backend, work, argv, child_env, cname)
            popen_env, cwd = _host_env(child_env), None
        else:
            full, popen_env, cwd = argv, child_env, work
            popen_env = {**child_env, "HOME": work}
            if IS_WINDOWS:
                popen_env["USERPROFILE"] = work
        timed_out = False
        try:
            proc = subprocess.Popen(
                full,
                cwd=cwd,
                env=popen_env,
                stdin=subprocess.PIPE if stdin is not None else subprocess.DEVNULL,
                stdout=out_f,
                stderr=err_f,
                pass_fds=pass_fds,
                **_popen_platform_kwargs(policy),
            )
        except FileNotFoundError as e:
            # Windows' message does not name the program; say which one it was.
            msg = f"command not found: {full[0]}: {e}"
            return SandboxResult(127, "", msg, backend, argv=full)
        disk_limit = (
            dir_usage(work) + policy.max_work_mb * 1024 * 1024 if policy.max_work_mb > 0 else None
        )
        disk_exceeded = False
        next_disk_check = time.monotonic() + 1.0
        deadline = time.monotonic() + policy.timeout
        first_input = stdin.encode() if stdin is not None else None
        while True:
            remaining = deadline - time.monotonic()
            try:
                proc.communicate(first_input, timeout=max(0.05, min(0.5, remaining)))
                break
            except subprocess.TimeoutExpired:
                first_input = None
                over = False
                if disk_limit is not None and time.monotonic() >= next_disk_check:
                    over = dir_usage(work, disk_limit) > disk_limit
                    next_disk_check = time.monotonic() + 1.0
                if over:
                    disk_exceeded = True
                elif remaining > 0:
                    continue
                else:
                    timed_out = True
                _kill_tree(proc)
                proc.wait()
                cleanup_container = bool(cname)
                break
        out_f.close()
        err_f.close()
        stdout, t1 = _read_capped(out_f.name, policy.max_output)
        stderr, t2 = _read_capped(err_f.name, policy.max_output)
        oom = False
        if scope and proc.returncode != 0 and not timed_out:
            oom = _scope_result(scope) == "oom-kill"
        return SandboxResult(
            124 if timed_out else (125 if disk_exceeded else proc.returncode),
            stdout,
            stderr,
            backend,
            timed_out=timed_out,
            truncated=t1 or t2,
            argv=full,
            disk_exceeded=disk_exceeded,
            oom_killed=oom,
        )
    finally:
        if sec_fd is not None:
            os.close(sec_fd)

        if cname and (cleanup_container or sys.exc_info()[0] is not None):
            _kill_container(backend, cname)  # SIGKILL on the client leaves the container up
        for f in (out_f, err_f):
            try:
                f.close()
                os.unlink(f.name)
            except OSError:
                pass
        if copy:
            shutil.rmtree(work, ignore_errors=True)
