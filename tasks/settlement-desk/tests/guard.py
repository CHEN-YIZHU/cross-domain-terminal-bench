"""Trusted controller. Import this file only from the immutable tests tree."""

import json
import os
import selectors
import stat
import subprocess
import sys
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
LIMIT = 4 * 1024 * 1024


class Wrong(Exception):
    pass


def need(ok, reason):
    if not ok:
        raise Wrong(reason)


def decode(line):
    def unique(pairs):
        d = {}
        for k, v in pairs:
            need(k not in d, "duplicate key")
            d[k] = v
        return d

    def bad(value):
        raise Wrong("non-integral value")

    try:
        return json.loads(
            line.decode("utf-8"), object_pairs_hook=unique, parse_constant=bad, parse_float=bad
        )
    except (ValueError, RecursionError, OverflowError):
        raise Wrong("invalid JSON") from None


def keys(item, fields):
    need(type(item) is dict and set(item) == set(fields.split()), "incorrect fields")


def submission(path):
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
        with os.fdopen(fd, "rb") as f:
            st = os.fstat(fd)
            need(stat.S_ISREG(st.st_mode) and 0 < st.st_size <= 131072, "file type or size")
            return f.read(131073).decode("utf-8")
    except (OSError, UnicodeError):
        raise Wrong("missing or unreadable source") from None


class Cell:
    def __init__(self, source, callback, helper=None):
        self.spec = {"source": source, "callback": callback}
        if helper is not None:
            self.spec["helper"] = helper
        self.proc = None

    def __enter__(self):
        self.deadline = time.monotonic() + 15
        self.proc = subprocess.Popen(
            [sys.executable, "-I", "-B", "-S", str(HERE / "cell.py")],
            cwd="/",
            env={"LANG": "C.UTF-8"},
            close_fds=True,
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            bufsize=0,
        )
        try:
            os.set_blocking(self.proc.stdout.fileno(), False)
            os.set_blocking(self.proc.stdin.fileno(), False)
            if self.line(self.spec) != b"READY":
                raise RuntimeError("child initialization failed")
            return self
        except Exception as e:
            self.clean()
            raise RuntimeError("isolated interpreter unavailable") from e

    def line(self, value):
        inp, out = self.proc.stdin, self.proc.stdout
        pending = memoryview((json.dumps(value, ensure_ascii=False) + "\n").encode())
        received = bytearray()
        with selectors.DefaultSelector() as sel:
            sel.register(inp, selectors.EVENT_WRITE)
            sel.register(out, selectors.EVENT_READ)
            while True:
                remaining = self.deadline - time.monotonic()
                need(remaining > 0, "deadline")
                ready = sel.select(remaining)
                need(ready, "deadline")
                for key, _ in ready:
                    if key.fileobj is inp:
                        try:
                            sent = os.write(inp.fileno(), pending[:4096])
                        except BrokenPipeError:
                            raise Wrong("child closed input") from None
                        pending = pending[sent:]
                        if not pending:
                            sel.unregister(inp)
                    else:
                        part = os.read(out.fileno(), 65536)
                        need(part, "no complete response")
                        received.extend(part)
                        need(len(received) <= LIMIT + 1, "oversized response")
                        if b"\n" in part:
                            need(
                                not pending
                                and received.count(b"\n") == 1
                                and received.endswith(b"\n"),
                                "unsolicited output",
                            )
                            return bytes(received[:-1])

    def ask(self, value):
        return decode(self.line(value))

    def clean(self):
        p = self.proc
        if p.poll() is None:
            p.kill()
        p.wait()
        p.stdin.close()
        p.stdout.close()

    def __exit__(self, kind, error, tb):
        try:
            if kind is None:
                self.proc.stdin.close()
                try:
                    status = self.proc.wait(timeout=max(0.01, self.deadline - time.monotonic()))
                except subprocess.TimeoutExpired:
                    raise Wrong("did not exit") from None
                need(
                    status == 0 and self.proc.stdout.read(1) == b"",
                    "exit status or trailing output",
                )
        finally:
            self.clean()


def run_cases(func):
    try:
        func()
    except Wrong as e:
        print("FAIL", str(e), flush=True)
        raise SystemExit(42)


def package(root):
    """Only text crosses into a child. Never import from a candidate tree."""
    root = Path(root)
    files = {}
    try:
        need(root.is_dir() and not root.is_symlink(), "package")
        for p in root.glob("*.py"):
            need(p.stem.isascii() and p.stem.isidentifier() and len(files) < 24, "module")
            need(p.is_file() and not p.is_symlink(), "regular file")
            if p.stat().st_size == 0:
                files[p.stem] = ""
            else:
                files[p.stem] = submission(p)
        need("__init__" in files and sum(len(v.encode()) for v in files.values()) <= 524288, "package size")
        return files
    except OSError:
        raise Wrong("missing package") from None
