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
"""

from __future__ import annotations

import os
import resource
import shutil
import signal
import subprocess
import sys
import tempfile
import uuid
from dataclasses import dataclass, field
from pathlib import Path

from .seccomp import build_filter

WORKDIR_IN_SANDBOX = "/work"
_STRONG = ("bwrap", "podman", "docker")

# Only these variables are passed through. Everything else (tokens, API keys,
# cloud credentials, SSH agent sockets) is dropped.
_ENV_ALLOW = ("PATH", "LANG", "LC_ALL", "LC_CTYPE", "TERM", "TZ")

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
    env = {k: v for k, v in os.environ.items() if k in _ENV_ALLOW}
    env.setdefault("PATH", "/usr/local/bin:/usr/bin:/bin")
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
    if ":" in work or "," in work:
        # `-v src:dst:opts` would let a crafted path add mounts or change the mode.
        raise SandboxUnavailable(f"cannot mount '{work}' into a container (':' or ',' in path)")
    cmd = [
        backend, "run", "--rm", "-i", "--network", "none", "--read-only",
        "--pull", "never", "--ipc", "private",
        "--tmpfs", "/tmp:rw,nosuid,nodev,size=256m", "--cap-drop", "ALL",
        "--security-opt", "no-new-privileges", "--pids-limit", "512",
        "--memory", f"{policy.memory_mb}m", "--memory-swap", f"{policy.memory_mb}m",
        "-v", f"{work}:{WORKDIR_IN_SANDBOX}:rw", "-w", WORKDIR_IN_SANDBOX,
    ]  # fmt: skip
    if name:
        cmd += ["--name", name]
    if os.getuid() != 0:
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


def _limits(policy: SandboxPolicy):
    def apply() -> None:
        os.setsid()
        resource.setrlimit(resource.RLIMIT_CORE, (0, 0))
        resource.setrlimit(resource.RLIMIT_CPU, (policy.cpu_seconds, policy.cpu_seconds))
        fsize = policy.max_file_mb * 1024 * 1024
        resource.setrlimit(resource.RLIMIT_FSIZE, (fsize, fsize))
        if policy.memory_mb > 0:
            mem = policy.memory_mb * 1024 * 1024
            resource.setrlimit(resource.RLIMIT_AS, (mem, mem))

    return apply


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
    cleanup_container = False
    try:
        pass_fds: tuple[int, ...] = ()
        if backend == "bwrap":
            sec_fd = _seccomp_fd(policy)
            pass_fds = (sec_fd,) if sec_fd is not None else ()
            full = _bwrap_argv(policy, work, argv, child_env, sec_fd)
            popen_env: dict[str, str] | None = {"PATH": child_env["PATH"]}
            cwd = None
        elif backend in ("podman", "docker"):
            cname = f"invariex-{uuid.uuid4().hex[:12]}"
            full = _container_argv(policy, backend, work, argv, child_env, cname)
            popen_env, cwd = {"PATH": child_env["PATH"]}, None
        else:
            full, popen_env, cwd = argv, child_env, work
            popen_env = {**child_env, "HOME": work}
        timed_out = False
        try:
            proc = subprocess.Popen(
                full,
                cwd=cwd,
                env=popen_env,
                stdin=subprocess.PIPE if stdin is not None else subprocess.DEVNULL,
                stdout=out_f,
                stderr=err_f,
                preexec_fn=_limits(policy),
                pass_fds=pass_fds,
            )
        except FileNotFoundError as e:
            return SandboxResult(127, "", f"command not found: {e}", backend, argv=full)
        try:
            proc.communicate(stdin.encode() if stdin is not None else None, timeout=policy.timeout)
        except subprocess.TimeoutExpired:
            timed_out = True
            try:
                os.killpg(proc.pid, signal.SIGKILL)
            except (ProcessLookupError, PermissionError):
                proc.kill()
            proc.wait()
            cleanup_container = bool(cname)
        out_f.close()
        err_f.close()
        stdout, t1 = _read_capped(out_f.name, policy.max_output)
        stderr, t2 = _read_capped(err_f.name, policy.max_output)
        return SandboxResult(
            proc.returncode if not timed_out else 124,
            stdout,
            stderr,
            backend,
            timed_out=timed_out,
            truncated=t1 or t2,
            argv=full,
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
