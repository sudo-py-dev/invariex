"""The seccomp filter, evaluated for every supported arch without that hardware.

The kernel test (tests/test_sandbox.py) only runs on the CI machine's own arch. Here a
small classic-BPF interpreter runs the exact program bwrap would load against
synthetic ``struct seccomp_data``, so the arch check, the x32 guard, the clone and
clone3 rules, the deny-list and every jump offset are verified for x86_64 *and*
aarch64 on any host. Syscall numbers are also checked against the kernel's uapi
headers when they are installed.
"""

from __future__ import annotations

import re
import struct
from pathlib import Path

import pytest

from invariex import seccomp as sc

ALLOW, KILL = 0x7FFF0000, 0x00000000
EPERM, ENOSYS = 0x00050000 | 1, 0x00050000 | 38
AUDIT_ARCH_I386 = 0x40000003
AUDIT_ARCH_ARM = 0x40000028
CLONE_NEWUSER = 0x10000000

ARCHES = {
    "x86_64": {
        "audit": sc._AUDIT_ARCH_X86_64,
        "deny": sc._DENY_X86_64,
        "compat": AUDIT_ARCH_I386,
        # read, write, openat, mmap, futex, execve, exit_group, wait4, socket
        "harmless": [0, 1, 257, 9, 202, 59, 231, 61, 41],
    },
    "aarch64": {
        "audit": sc._AUDIT_ARCH_AARCH64,
        "deny": sc._DENY_AARCH64,
        "compat": AUDIT_ARCH_ARM,
        # read, write, openat, mmap, futex, execve, exit_group, wait4, socket
        "harmless": [63, 64, 56, 222, 98, 221, 94, 260, 198],
    },
}


def run_bpf(prog: bytes, nr: int, arch: int, args: tuple[int, ...] = ()) -> int:
    """Interpret a classic-BPF seccomp program over one ``struct seccomp_data``."""
    args6 = [*args, *[0] * (6 - len(args))]
    data = struct.pack("<iIQ6Q", nr, arch, 0, *args6)
    ins = [struct.unpack_from("<HBBI", prog, o) for o in range(0, len(prog), 8)]
    assert 0 < len(ins) <= 4096  # BPF_MAXINSNS
    a, pc = 0, 0
    while True:
        assert 0 <= pc < len(ins), f"jump out of the program at pc={pc}"
        code, jt, jf, k = ins[pc]
        cls = code & 0x07
        if cls == 0x00:  # BPF_LD | BPF_W | BPF_ABS
            assert code == 0x20 and k % 4 == 0 and k + 4 <= len(data), (pc, code, k)
            (a,) = struct.unpack_from("<I", data, k)
            pc += 1
        elif cls == 0x05:  # BPF_JMP
            op = code & 0xF0
            if op == 0x10:  # JEQ
                taken = a == k
            elif op == 0x40:  # JSET
                taken = bool(a & k)
            else:
                raise AssertionError(f"unexpected jump op {code:#x} at {pc}")
            pc += 1 + (jt if taken else jf)
        elif cls == 0x06:  # BPF_RET | BPF_K
            return k
        else:
            raise AssertionError(f"unexpected instruction class {code:#x} at {pc}")


@pytest.fixture(params=sorted(ARCHES))
def arch(request):
    name = request.param
    return name, ARCHES[name], sc.build_filter(name)


def test_denied_syscalls_get_eperm(arch):
    _, a, prog = arch
    for name, nr in a["deny"].items():
        assert run_bpf(prog, nr, a["audit"]) == EPERM, name


def test_ordinary_syscalls_are_allowed(arch):
    _, a, prog = arch
    for nr in a["harmless"]:
        assert nr not in a["deny"].values()
        assert run_bpf(prog, nr, a["audit"]) == ALLOW, nr


def test_wrong_or_compat_arch_is_killed(arch):
    name, a, prog = arch
    other = ARCHES["aarch64" if name == "x86_64" else "x86_64"]["audit"]
    for bad in (a["compat"], other, 0):
        assert run_bpf(prog, a["harmless"][0], bad) == KILL


def test_clone_newuser_refused_plain_clone_allowed(arch):
    name, a, prog = arch
    clone = sc._CLONE[name]
    sigchld = 17
    assert run_bpf(prog, clone, a["audit"], (sigchld,)) == ALLOW
    assert run_bpf(prog, clone, a["audit"], (0x003D0F00,)) == ALLOW  # pthread_create flags
    assert run_bpf(prog, clone, a["audit"], (CLONE_NEWUSER | sigchld,)) == EPERM
    # Only the low 32 bits of flags are inspected; the kernel takes flags as unsigned long
    # but every CLONE_* flag that matters fits in the low word.
    assert run_bpf(prog, clone, a["audit"], ((1 << 32) | CLONE_NEWUSER,)) == EPERM


def test_clone3_gets_enosys(arch):
    name, a, prog = arch
    assert run_bpf(prog, sc._CLONE3[name], a["audit"]) == ENOSYS


def test_x32_abi_is_killed_on_x86_64():
    prog = sc.build_filter("x86_64")
    a = ARCHES["x86_64"]
    assert run_bpf(prog, sc._X32_BIT | 0, a["audit"]) == KILL  # x32 read
    assert run_bpf(prog, sc._X32_BIT | 101, a["audit"]) == KILL  # x32 ptrace


def test_unsupported_arch_has_no_filter():
    assert sc.build_filter("riscv64") is None
    assert sc.build_filter("ppc64le") is None


def _uapi(path: str) -> dict[str, int]:
    text = Path(path).read_text()
    out: dict[str, int] = {}
    for m in re.finditer(r"#define\s+__NR(?:3264)?_(\w+)\s+(\d+)\b", text):
        out.setdefault(m.group(1), int(m.group(2)))
    return out


@pytest.mark.parametrize(
    ("arch_name", "header"),
    [
        ("x86_64", "/usr/include/x86_64-linux-gnu/asm/unistd_64.h"),
        ("aarch64", "/usr/include/asm-generic/unistd.h"),  # arm64 uses the generic table
    ],
)
def test_syscall_numbers_match_kernel_headers(arch_name, header):
    if not Path(header).exists():
        pytest.skip(f"{header} not installed (linux-libc-dev)")
    nrs = _uapi(header)
    a = ARCHES[arch_name]
    wrong = {k: (v, nrs.get(k)) for k, v in a["deny"].items() if nrs.get(k) != v}
    assert not wrong, wrong
    assert nrs["clone"] == sc._CLONE[arch_name]
    assert nrs["clone3"] == sc._CLONE3[arch_name]
