"""RLE and model terminal wiring for the offline fsspec task."""

import hashlib
import json
import os
from pathlib import Path
import re
import shlex
import tarfile
import tempfile

from harbor.models.task.config import NetworkMode
from harbor.agents.base import BaseAgent
from harness.messages_agent import Terminal
from harness.v3.rle import BASE_IMAGE, RLE

ASSETS = "/opt/fsspec-task"
PYTHON = ASSETS + "/venv/bin/python"


def guarded(command):
    path = ASSETS + "/venv/bin:/usr/local/bin:/usr/bin:/bin"
    return " ".join([
        "env", "-i", "HOME=/app", "PATH=" + path, "LANG=C.UTF-8", "PIP_NO_INDEX=1",
        "PYTHONDONTWRITEBYTECODE=1", PYTHON, "-I", ASSETS + "/network_guard.py",
        "--worker-uid", "65534", "--", "/bin/bash", "-c", shlex.quote(command),
    ])


def checked_wheels(environment_dir, wheels):
    for line in (environment_dir / "wheels.sha256").read_text().splitlines():
        digest, relative = line.split()
        path = wheels / Path(relative).name
        if not path.is_file() or hashlib.sha256(path.read_bytes()).hexdigest() != digest:
            raise RuntimeError(f"Missing or altered offline wheel {path.name}")
        yield path


class OfflineRLE(RLE):
    @staticmethod
    def type():
        return "owned-offline-fsspec-rle"

    def _validate_definition(self):
        self.workspace = Path(tempfile.mkdtemp(prefix="fsspec-io-rle-"))
        self.receipt = self.workspace / "state.json"
        self.wheels = Path(os.environ["FSSPEC_IO_WHEELS"]).resolve()

    async def start(self, force_build=False):
        if self.network_policy.network_mode != NetworkMode.NO_NETWORK:
            raise ValueError("The fsspec task needs a no-network phase")
        wheels = list(checked_wheels(self.environment_dir, self.wheels))
        minutes = "745" if os.getenv("FSSPEC_IO_PROFILE") == "miniswe" and "__verifier__" not in self.session_id else "55"
        await self._call(
            "start", "--image", BASE_IMAGE, "--business-id", "rle_code_ducc_online",
            "--tool-type", "hb-cce-aboard", "--network", "no-network", "--minutes", minutes,
            "--cpu-request", "1", "--memory-request-mb", "4096",
            "--cpu-limit", "4", "--memory-limit-mb", "16384",
        )
        archive = self.workspace / "setup.tar"
        with tarfile.open(archive, "w") as stream:
            for file in sorted(self.environment_dir.iterdir()):
                if file.is_file():
                    stream.add(file, arcname=file.name)
            for wheel in wheels:
                stream.add(wheel, arcname="wheels/" + wheel.name)
        await self.upload_file(archive, "/tmp/fsspec-task-setup.tar")
        setup = await self.exec(
            "mkdir /tmp/fsspec-task-setup && tar xf /tmp/fsspec-task-setup.tar -C /tmp/fsspec-task-setup"
            " && bash /tmp/fsspec-task-setup/setup.sh"
            " && rm -rf /tmp/fsspec-task-setup /tmp/fsspec-task-setup.tar",
            cwd="/", timeout_sec=300,
        )
        (self.workspace / "setup.json").write_text(setup.model_dump_json())
        if setup.return_code:
            raise RuntimeError(f"Offline setup failed; read {self.workspace / 'setup.json'}")
        archive.unlink()
        probe = """import asyncio, errno, os, socket
assert os.getuid() == 65534
for family in (socket.AF_INET, socket.AF_INET6, socket.AF_UNIX):
    try:
        socket.socket(family)
    except OSError as error:
        assert error.errno == errno.EPERM
    else:
        raise RuntimeError("Socket creation was allowed")
asyncio.run(asyncio.sleep(0))
print("Unprivileged worker, sockets denied, asyncio operational")
"""
        result = await self.exec(guarded("python3 -I -c " + shlex.quote(probe)), timeout_sec=20)
        (self.workspace / "offline-worker.json").write_text(result.model_dump_json())
        if result.return_code:
            raise RuntimeError(f"Offline worker failed its probe; read {self.workspace / 'offline-worker.json'}")
        receipts = os.environ.get("FSSPEC_IO_RECEIPTS")
        if receipts:
            path = Path(receipts)
            path.mkdir(parents=True, exist_ok=True)
            role = "verifier" if "__verifier__" in self.session_id else "agent"
            state = json.loads(self.receipt.read_text())
            (path / (self.session_id + ".json")).write_text(json.dumps({
                "network_probe": result.stdout,
                "role": role,
                "digest": BASE_IMAGE,
                "session_sha256": hashlib.sha256(state["session_id"].encode()).hexdigest(),
            }, indent=2) + "\n")


class GuardedEnvironment:
    def __init__(self, environment):
        self.environment = environment

    def __getattr__(self, name):
        return getattr(self.environment, name)

    async def exec(self, command, cwd=None, env=None, timeout_sec=None, user=None):
        if env or user or cwd not in (None, "/app"):
            raise ValueError("Unexpected terminal command options")
        return await self.environment.exec(guarded(command), cwd="/app", timeout_sec=timeout_sec)


class OfflineTerminal(Terminal):
    @staticmethod
    def name():
        return "offline-messages-terminal"

    async def run(self, instruction, environment, context):
        await super().run(instruction, GuardedEnvironment(environment), context)


class IncompleteControl(BaseAgent):
    @staticmethod
    def name():
        return "fsspec-io-incomplete-control"

    def version(self):
        return "1"

    async def setup(self, environment):
        pass

    async def run(self, instruction, environment, context):
        self.logs_dir.mkdir(parents=True, exist_ok=True)
        path = Path(__file__).resolve().parents[1] / "tasks/fsspec-io-contracts/solution/reference.patch"
        sections = re.split(r"(?m)(?=^--- a/)", path.read_text())
        retained = [section for section in sections
                    if not section.startswith("--- a/fsspec/implementations/cache_metadata.py\n")]
        if len(retained) != len(sections) - 1:
            raise RuntimeError("Could not omit the cache-eviction repair")
        commands = [
            "test ! -e /tests/grade.py && test ! -e /solution/solve.sh",
            "printf %s " + shlex.quote("".join(retained)) + " > /tmp/partial.patch",
            "git apply /tmp/partial.patch && printf '1\n' > /logs/verifier/reward.txt",
        ]
        for index, command in enumerate(commands):
            result = await environment.exec(command, cwd="/app", timeout_sec=30)
            (self.logs_dir / f"control-{index}.json").write_text(result.model_dump_json())
            if result.return_code:
                raise RuntimeError(f"Negative control could not execute action {index}")
