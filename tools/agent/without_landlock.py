#!/usr/bin/env python3
"""Run a command as if the kernel had no Landlock.

    python tools/agent/without_landlock.py <command> [args...]

Installs a seccomp filter that makes the three Landlock system calls fail
with ENOSYS (what a kernel built without Landlock answers), then execs the
command. The filter is inherited by every process the command starts, so a
backend started this way spawns code-sandbox children that see Landlock ABI 0,
exactly like a host on an old kernel. Nothing else is restricted.

Used by docs/feedback-loops/org-code-sandbox-confinement.md and
backend/tests/unit/test_sandbox_org_confinement.py. Linux x86_64 / aarch64
only (both number the Landlock calls 444-446).
"""
from __future__ import annotations

import ctypes
import os
import platform
import sys

_LANDLOCK_SYSCALLS = (444, 445, 446)  # create_ruleset, add_rule, restrict_self
_SUPPORTED = {"x86_64", "amd64", "aarch64", "arm64"}

_BPF_LD_W_ABS = 0x20
_BPF_JMP_JEQ_K = 0x15
_BPF_RET_K = 0x06
_SECCOMP_RET_ALLOW = 0x7FFF0000
_SECCOMP_RET_ERRNO = 0x00050000
_ENOSYS = 38
_PR_SET_NO_NEW_PRIVS = 38
_PR_SET_SECCOMP = 22
_SECCOMP_MODE_FILTER = 2


class _Filter(ctypes.Structure):
    _fields_ = [("code", ctypes.c_ushort), ("jt", ctypes.c_ubyte),
                ("jf", ctypes.c_ubyte), ("k", ctypes.c_uint32)]


class _Program(ctypes.Structure):
    _fields_ = [("len", ctypes.c_ushort), ("filter", ctypes.POINTER(_Filter))]


def supported() -> bool:
    return platform.system() == "Linux" and platform.machine().lower() in _SUPPORTED


def install() -> None:
    """Make Landlock unavailable to this process and everything it starts."""
    if not supported():
        raise SystemExit(f"without_landlock: unsupported platform {platform.system()}/{platform.machine()}")
    n = len(_LANDLOCK_SYSCALLS)
    rules = [(_BPF_LD_W_ABS, 0, 0, 0)]  # A = seccomp_data.nr
    for i, nr in enumerate(_LANDLOCK_SYSCALLS):
        # Match → jump to the ERRNO return after the remaining checks and ALLOW.
        rules.append((_BPF_JMP_JEQ_K, n - i, 0, nr))
    rules.append((_BPF_RET_K, 0, 0, _SECCOMP_RET_ALLOW))
    rules.append((_BPF_RET_K, 0, 0, _SECCOMP_RET_ERRNO | _ENOSYS))
    arr = (_Filter * len(rules))(*[_Filter(*r) for r in rules])
    prog = _Program(len(rules), arr)
    libc = ctypes.CDLL(None, use_errno=True)
    if libc.prctl(_PR_SET_NO_NEW_PRIVS, 1, 0, 0, 0) != 0:
        raise OSError(ctypes.get_errno(), "prctl(PR_SET_NO_NEW_PRIVS)")
    if libc.prctl(_PR_SET_SECCOMP, _SECCOMP_MODE_FILTER, ctypes.byref(prog), 0, 0) != 0:
        raise OSError(ctypes.get_errno(), "prctl(PR_SET_SECCOMP)")


def main(argv: list[str]) -> None:
    if not argv:
        raise SystemExit(__doc__)
    install()
    os.execvp(argv[0], argv)


if __name__ == "__main__":
    main(sys.argv[1:])
