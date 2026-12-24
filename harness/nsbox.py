"""Small Linux namespace backend for *these* Dockerfiles, for hosts without Docker.
The official Harbor Job/Trial, artifact transfer, agents and verifier are unchanged.
Only a pure COPY app/ build is supported. Do not use as a generic Docker emulator.
"""

import asyncio
import os
import shutil
import signal
import tempfile
from pathlib import Path, PurePosixPath

from harbor.environments.base import BaseEnvironment, ExecResult
from harbor.environments.capabilities import EnvironmentCapabilities


class Namespace(BaseEnvironment):
    @staticmethod
    def type():
        return "inkbook-ns"

    @property
    def capabilities(self):
        return EnvironmentCapabilities(disable_internet=True)

    def _validate_definition(self):
        file = self.environment_dir / "Dockerfile"
        expected = [
            "FROM python:3.12.12-slim-bookworm@sha256:593bd06efe90efa80dc4eee3948be7c0fde4134606dd40d8dd8dbcade98e669c",
            "ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 LANG=C.UTF-8",
            "WORKDIR /app",
            "COPY app/ /app/",
        ]
        if file.read_text().strip().splitlines() != expected:
            raise RuntimeError("unsupported Dockerfile, use Docker")

    async def start(self, force_build):
        self.tmp = tempfile.TemporaryDirectory(prefix="harbor-ns-")
        self.root = Path(self.tmp.name)
        for d in ["app", "tests", "solution", "logs", "tmp", "root"]:
            (self.root / d).mkdir()
        for role in ("agent", "verifier", "artifacts", "user_agent"):
            (self.root / "logs" / role).mkdir()
        await self.upload_dir(self.environment_dir / "app", "/app")
        result = await self.exec(
            "python3 -c 'import ctypes,sys; assert sys.version_info >= (3,12)'"
        )
        if result.return_code:
            raise RuntimeError("namespace preflight failed: " + str(result.stderr))
        if os.getenv("BENCH_IMAGE_ROOT"):
            ver = await self.exec("python3 --version")
            if ver.stdout.strip() != "Python 3.12.12":
                raise RuntimeError("unexpected pinned interpreter")

    async def stop(self, delete):
        if hasattr(self, "tmp"):
            self.tmp.cleanup()

    def local(self, path):
        path = PurePosixPath(path)
        if not path.is_absolute() or ".." in path.parts or len(path.parts) < 2:
            raise ValueError("invalid container path")
        out = self.root
        for part in path.parts[1:]:
            out = out / part
            if out.is_symlink():
                raise ValueError("symbolic links not supported for transfer")
        return out

    async def upload_file(self, source_path, target_path):
        dst = self.local(target_path)
        dst.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(source_path, dst)

    async def upload_dir(self, source_dir, target_dir):
        target = self.local(target_dir)
        shutil.copytree(
            source_dir,
            target,
            dirs_exist_ok=True,
            symlinks=True,
            ignore=shutil.ignore_patterns("__pycache__", "*.pyc"),
        )

    async def download_file(self, source_path, target_path):
        src = self.local(source_path)
        if not src.is_file() or src.stat().st_size > 16 * 1024**2:
            raise ValueError("unsupported output file")
        Path(target_path).parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(src, target_path)

    async def download_dir(self, source_dir, target_dir):
        src = self.local(source_dir)
        for p in src.rglob("*"):
            if p.is_symlink() or not (p.is_file() or p.is_dir()):
                raise ValueError("unsupported output entry")
        shutil.copytree(src, target_dir, dirs_exist_ok=True, symlinks=True)

    async def exec(self, command, cwd=None, env=None, timeout_sec=None, user=None):
        if user not in (None, 0, "0", "root"):
            raise ValueError("backend only supports the default user")
        # Resolve on the trusted host before sanitizing the child PATH.
        bwrap = shutil.which("bwrap")
        if not bwrap:
            raise RuntimeError("Bubblewrap is required on the host PATH")
        argv = [
            "unshare",
            "--user",
            "--map-root-user",
            "--net",
            "--",
            str(Path(bwrap).resolve()),
            "--unshare-pid",
            "--unshare-ipc",
            "--unshare-uts",
            "--die-with-parent",
            "--new-session",
            "--clearenv",
            "--dev",
            "/dev",
            "--proc",
            "/proc",
        ]
        image = os.getenv("BENCH_IMAGE_ROOT")
        if image:
            argv += ["--ro-bind", image + "/usr", "/usr", "--ro-bind", image + "/etc", "/etc"]
            for alias in ("bin", "lib", "lib64", "sbin"):
                argv += ["--symlink", "usr/" + alias, "/" + alias]
        else:
            for d in ("/usr", "/bin", "/lib", "/lib64"):
                if Path(d).exists():
                    argv += ["--ro-bind", d, d]
        for d in ("app", "tests", "solution", "tmp", "logs", "root"):
            argv += ["--bind", str(self.root / d), "/" + d]
        defaults = {
            "PATH": "/usr/local/bin:/usr/bin:/bin",
            "HOME": "/root",
            "LANG": "C.UTF-8",
            "PYTHONDONTWRITEBYTECODE": "1",
            "PYTHONUNBUFFERED": "1",
        }
        for k, v in {**defaults, **(self._merge_env(env) or {})}.items():
            argv += ["--setenv", k, str(v)]
        argv += ["--chdir", cwd or "/app", "--", "/bin/bash", "-c", command]
        p = await asyncio.create_subprocess_exec(
            *argv,
            stdin=asyncio.subprocess.DEVNULL,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
            env={"PATH": "/usr/bin:/bin"},
            start_new_session=True,
        )
        try:
            out, err = await asyncio.wait_for(p.communicate(), timeout=timeout_sec)
        except BaseException:
            if p.returncode is None:
                try:
                    os.killpg(p.pid, signal.SIGKILL)
                except ProcessLookupError:
                    pass
                await p.wait()
            raise
        return ExecResult(
            return_code=p.returncode,
            stdout=out.decode(errors="replace"),
            stderr=err.decode(errors="replace"),
        )
