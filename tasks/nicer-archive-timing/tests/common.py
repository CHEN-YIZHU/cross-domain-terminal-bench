"""Launch candidate code in a disposable low-privilege child."""
import ctypes
import json
import os
from pathlib import Path
import resource
import signal
import stat
import subprocess
import sys


def submission(path, limit=1024 * 1024):
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    except OSError:
        return None
    with os.fdopen(fd, "rb") as handle:
        info = os.fstat(handle.fileno())
        if not stat.S_ISREG(info.st_mode) or info.st_size > limit:
            return None
        raw = handle.read(limit + 1)
        return raw if len(raw) <= limit else None


def child_limits():
    os.setgroups([])
    os.setgid(65534)
    os.setuid(65534)
    libc = ctypes.CDLL(None, use_errno=True)
    if libc.prctl(38, 1, 0, 0, 0) != 0:
        raise OSError(ctypes.get_errno(), "PR_SET_NO_NEW_PRIVS")
    resource.setrlimit(resource.RLIMIT_FSIZE, (32 * 1024**2,) * 2)
    resource.setrlimit(resource.RLIMIT_CORE, (0, 0))
    resource.setrlimit(resource.RLIMIT_NOFILE, (128, 128))


def child(argv, *, cwd, scratch, code=None, timeout=90):
    logdir = Path(scratch).parent
    stamp = str(len(list(logdir.glob("child-*.stdout"))))
    output = logdir / ("child-" + stamp + ".stdout")
    errors = logdir / ("child-" + stamp + ".stderr")
    context = {"PATH": "/usr/local/bin:/usr/bin:/bin", "HOME": str(scratch), "TMPDIR": str(scratch),
               "LC_ALL": "C.UTF-8", "OPENBLAS_NUM_THREADS": "1", "OMP_NUM_THREADS": "1",
               "PYTEST_DISABLE_PLUGIN_AUTOLOAD": "1"}
    with output.open("wb") as out, errors.open("wb") as err:
        proc = subprocess.Popen([sys.executable, "-I", "-B", *argv], cwd=cwd, env=context,
                                stdin=subprocess.PIPE, stdout=out, stderr=err,
                                preexec_fn=child_limits, start_new_session=True)
        try:
            proc.communicate(code, timeout=timeout)
        except subprocess.TimeoutExpired:
            os.killpg(proc.pid, signal.SIGKILL)
            proc.communicate()
        finally:
            try:
                os.killpg(proc.pid, signal.SIGKILL)
            except ProcessLookupError:
                pass
    stdout = output.read_bytes()
    stderr = errors.read_bytes()
    return proc.returncode, stdout, stderr


def result(checks):
    logs = Path("/logs/verifier")
    groups = {}
    for check in checks:
        groups.setdefault(check["group"], True)
        groups[check["group"]] &= check["passed"] is True
    reward = int(bool(checks) and all(groups.values()))
    (logs / "details.json").write_text(json.dumps(
        {"checks": checks, "groups": groups, "reward": reward}, indent=2) + "\n")
    (logs / "reward.txt").write_text(str(reward) + "\n")
