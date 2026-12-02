"""A small seccomp-BPF deny-list for the bubblewrap backend.

bubblewrap isolates namespaces and mounts but installs no syscall filter, so the
sandboxed code reaches the whole kernel. Most public sandbox escapes (and most
kernel local-privilege-escalation bugs) go through a short list of syscalls that a
test run never needs: io_uring, bpf, perf events, keyrings, mount/namespace calls,
ptrace, cross-process memory access and fd theft (``pidfd_getfd``). This module
builds a classic-BPF program that returns ``EPERM`` for those, and ``ENOSYS`` for
``clone3`` (whose flags cannot be inspected; libc falls back to ``clone``).
``clone`` with ``CLONE_NEWUSER`` is refused so the code cannot open a fresh user
namespace to regain capabilities.

Only x86_64 and aarch64 are supported. Elsewhere :func:`build_filter` returns
``None`` and the caller decides what to do. The filter also kills the process if
it is entered with a different architecture (the x32 / compat bypass).
"""

from __future__ import annotations

import platform
import struct

_AUDIT_ARCH_X86_64 = 0xC000003E
_AUDIT_ARCH_AARCH64 = 0xC00000B7
_X32_BIT = 0x40000000

_BPF_LD, _BPF_W, _BPF_ABS = 0x00, 0x00, 0x20
_BPF_JMP, _BPF_JEQ, _BPF_JSET, _BPF_K = 0x05, 0x10, 0x40, 0x00
_BPF_RET = 0x06
_RET_ALLOW = 0x7FFF0000
_RET_KILL = 0x00000000
_RET_ERRNO = 0x00050000
_EPERM, _ENOSYS = 1, 38
_CLONE_NEWUSER = 0x10000000

# Names are kept for readability; numbers are per-architecture.
_DENY_X86_64 = {
    "ptrace": 101, "process_vm_readv": 310, "process_vm_writev": 311, "pidfd_getfd": 438,
    "keyctl": 250, "add_key": 248, "request_key": 249,
    "bpf": 321, "perf_event_open": 298, "userfaultfd": 323,
    "io_uring_setup": 425, "io_uring_enter": 426, "io_uring_register": 427,
    "mount": 165, "umount2": 166, "pivot_root": 155, "chroot": 161,
    "unshare": 272, "setns": 308,
    "open_tree": 428, "move_mount": 429, "fsopen": 430, "fsconfig": 431,
    "fsmount": 432, "fspick": 433, "mount_setattr": 442,
    "open_by_handle_at": 304, "name_to_handle_at": 303,
    "kexec_load": 246, "kexec_file_load": 320, "init_module": 175,
    "finit_module": 313, "delete_module": 176, "reboot": 169,
    "swapon": 167, "swapoff": 168, "acct": 163, "quotactl": 179,
    "settimeofday": 164, "clock_settime": 227, "adjtimex": 159,
    "iopl": 172, "ioperm": 173, "modify_ldt": 154, "vhangup": 153,
    "lookup_dcookie": 212, "syslog": 103,
}  # fmt: skip
_DENY_AARCH64 = {
    "ptrace": 117, "process_vm_readv": 270, "process_vm_writev": 271, "pidfd_getfd": 438,
    "keyctl": 219, "add_key": 217, "request_key": 218,
    "bpf": 280, "perf_event_open": 241, "userfaultfd": 282,
    "io_uring_setup": 425, "io_uring_enter": 426, "io_uring_register": 427,
    "mount": 40, "umount2": 39, "pivot_root": 41, "chroot": 51,
    "unshare": 97, "setns": 268,
    "open_tree": 428, "move_mount": 429, "fsopen": 430, "fsconfig": 431,
    "fsmount": 432, "fspick": 433, "mount_setattr": 442,
    "open_by_handle_at": 265, "name_to_handle_at": 264,
    "kexec_load": 104, "kexec_file_load": 294, "init_module": 105,
    "finit_module": 273, "delete_module": 106, "reboot": 142,
    "swapon": 224, "swapoff": 225, "acct": 89, "quotactl": 60,
    "settimeofday": 170, "clock_settime": 112, "adjtimex": 171,
    "vhangup": 58, "lookup_dcookie": 18, "syslog": 116,
}  # fmt: skip
_CLONE = {"x86_64": 56, "aarch64": 220}
_CLONE3 = {"x86_64": 435, "aarch64": 435}


def _ins(code: int, jt: int, jf: int, k: int) -> bytes:
    return struct.pack("<HBBI", code, jt, jf, k)


def supported_arch() -> str | None:
    m = platform.machine().lower()
    if m in ("x86_64", "amd64"):
        return "x86_64"
    if m in ("aarch64", "arm64"):
        return "aarch64"
    return None


def build_filter(arch: str | None = None) -> bytes | None:
    """Return the BPF program (``struct sock_filter`` array) or ``None`` if unsupported."""
    arch = arch or supported_arch()
    if arch not in ("x86_64", "aarch64"):
        return None
    audit = _AUDIT_ARCH_X86_64 if arch == "x86_64" else _AUDIT_ARCH_AARCH64
    deny = sorted((_DENY_X86_64 if arch == "x86_64" else _DENY_AARCH64).values())
    ld = _BPF_LD | _BPF_W | _BPF_ABS
    jeq = _BPF_JMP | _BPF_JEQ | _BPF_K
    jset = _BPF_JMP | _BPF_JSET | _BPF_K
    ret = _BPF_RET | _BPF_K
    prog = [
        _ins(ld, 0, 0, 4),  # seccomp_data.arch
        _ins(jeq, 1, 0, audit),
        _ins(ret, 0, 0, _RET_KILL),  # wrong arch: kill
        _ins(ld, 0, 0, 0),  # seccomp_data.nr
    ]
    if arch == "x86_64":  # x32 syscalls share the arch value; refuse them outright
        prog += [_ins(_BPF_JMP | _BPF_JSET | _BPF_K, 0, 1, _X32_BIT), _ins(ret, 0, 0, _RET_KILL)]
    # clone3: ENOSYS (flags live behind a pointer and cannot be checked)
    prog += [_ins(jeq, 0, 1, _CLONE3[arch]), _ins(ret, 0, 0, _RET_ERRNO | _ENOSYS)]
    # clone with CLONE_NEWUSER: EPERM. args[0] is the low word of flags at offset 16.
    prog += [
        _ins(jeq, 0, 4, _CLONE[arch]),
        _ins(ld, 0, 0, 16),
        _ins(jset, 0, 1, _CLONE_NEWUSER),
        _ins(ret, 0, 0, _RET_ERRNO | _EPERM),
        _ins(ret, 0, 0, _RET_ALLOW),
    ]
    # reload nr (the clone block clobbered A only on the clone path, but keep it explicit)
    prog.append(_ins(ld, 0, 0, 0))
    for nr in deny:
        prog += [_ins(jeq, 0, 1, nr), _ins(ret, 0, 0, _RET_ERRNO | _EPERM)]
    prog.append(_ins(ret, 0, 0, _RET_ALLOW))
    return b"".join(prog)
