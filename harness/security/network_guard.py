"""Deny socket creation for a Linux worker and every child it starts."""

import argparse
import ctypes
import errno
import os
import platform


SCMP_ACT_ALLOW = 0x7FFF0000
SCMP_ACT_ERRNO_EPERM = 0x00050000 | errno.EPERM
PR_SET_NO_NEW_PRIVS = 38


def restrict_network():
    if platform.system() != "Linux" or platform.machine() != "x86_64":
        raise RuntimeError("The offline worker requires Linux amd64")

    seccomp = ctypes.CDLL("libseccomp.so.2")
    seccomp.seccomp_init.argtypes = [ctypes.c_uint32]
    seccomp.seccomp_init.restype = ctypes.c_void_p
    seccomp.seccomp_syscall_resolve_name.argtypes = [ctypes.c_char_p]
    seccomp.seccomp_rule_add.argtypes = [
        ctypes.c_void_p, ctypes.c_uint32, ctypes.c_int, ctypes.c_uint,
    ]
    seccomp.seccomp_load.argtypes = [ctypes.c_void_p]
    seccomp.seccomp_release.argtypes = [ctypes.c_void_p]

    libc = ctypes.CDLL(None, use_errno=True)
    if libc.prctl(PR_SET_NO_NEW_PRIVS, 1, 0, 0, 0) != 0:
        error = ctypes.get_errno()
        raise OSError(error, os.strerror(error))

    context = seccomp.seccomp_init(SCMP_ACT_ALLOW)
    if not context:
        raise RuntimeError("Could not initialize offline worker policy")
    try:
        for syscall in (b"socket", b"io_uring_setup"):
            number = seccomp.seccomp_syscall_resolve_name(syscall)
            if number < 0 or seccomp.seccomp_rule_add(
                context, SCMP_ACT_ERRNO_EPERM, number, 0
            ):
                raise RuntimeError(f"Could not block {syscall.decode()}")
        if seccomp.seccomp_load(context):
            raise RuntimeError("Could not load offline worker policy")
    finally:
        seccomp.seccomp_release(context)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--worker-uid", type=int)
    parser.add_argument("--allow-local-sockets", action="store_true", help="Use the container provider network policy; retain sockets required by local tests.")
    parser.add_argument("command", nargs=argparse.REMAINDER)
    args = parser.parse_args()
    command = args.command
    if command and command[0] == "--":
        command = command[1:]
    if not command:
        parser.error("A command is required")

    if args.allow_local_sockets:
        libc = ctypes.CDLL(None, use_errno=True)
        if libc.prctl(PR_SET_NO_NEW_PRIVS, 1, 0, 0, 0) != 0:
            raise OSError(ctypes.get_errno(), "PR_SET_NO_NEW_PRIVS")
    else:
        restrict_network()
    if args.worker_uid is not None:
        os.setgroups([])
        os.setgid(args.worker_uid)
        os.setuid(args.worker_uid)
    os.closerange(3, os.sysconf("SC_OPEN_MAX"))
    os.execvp(command[0], command)


if __name__ == "__main__":
    main()
