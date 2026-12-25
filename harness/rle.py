"""Harbor environment backed by an owned session on the company RLE service."""
import asyncio
import base64
import hashlib
import json
import os
from pathlib import Path
import shlex
import shutil
import sys
import tarfile
import tempfile
import uuid

from harbor.environments.base import BaseEnvironment, ExecResult
from harbor.environments.capabilities import EnvironmentCapabilities
from harbor.models.task.config import NetworkMode

BASE_IMAGE = (
    "ccr-2y3xupwh-pub.cnc.bj.baidubce.com/swe-agent-dev/"
    "swe-images-python-rebuild@sha256:a05cf6b290a5b02dd3533e39689bcbd074bcbffa422fc171deb7d63af4128c17"
)
ROOT = Path(__file__).resolve().parents[1]


class RLE(BaseEnvironment):
    @staticmethod
    def type():
        return "owned-rle"

    @property
    def capabilities(self):
        return EnvironmentCapabilities(disable_internet=True)

    def _validate_definition(self):
        if not (self.environment_dir / "setup.sh").is_file():
            raise ValueError("RLE expects environment/setup.sh")
        self.workspace = Path(tempfile.mkdtemp(prefix="v3-rle-"))
        self.receipt = self.workspace / "state.json"
        self.wheels = Path(os.environ["V3_WHEELS"]).resolve()

    async def _call(self, action, *args):
        env = os.environ.copy()
        env["PYTHONPATH"] = env["V3_COMPANY_HARBOR"]
        child = await asyncio.create_subprocess_exec(
            sys.executable, str(ROOT / "tools/rle/owned_session.py"), action,
            "--credentials", env["V3_RLE_CREDENTIALS"],
            "--state", str(self.receipt), *map(str, args),
            env=env, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE,
        )
        stdout, _ = await child.communicate()
        if child.returncode:
            raise RuntimeError(f"RLE {action} failed; inspect local receipt {self.receipt}")
        return stdout.decode()

    async def start(self, force_build=False):
        if self.network_policy.network_mode != NetworkMode.NO_NETWORK:
            raise ValueError("V3 RLE requires no-network")
        await self._call(
            "start", "--image", BASE_IMAGE, "--business-id", "rle_code_ducc_online",
            "--tool-type", "hb-cce-aboard", "--network", "no-network", "--minutes", "55",
            "--cpu-request", os.getenv("V3_RLE_CPU_REQUEST", "1"),
            "--memory-request-mb", os.getenv("V3_RLE_MEMORY_REQUEST_MB", "4096"),
            "--cpu-limit", os.getenv("V3_RLE_CPU_LIMIT", "4"),
            "--memory-limit-mb", os.getenv("V3_RLE_MEMORY_LIMIT_MB", "16384"),
        )
        bundle = self.workspace / "setup.tar"
        with tarfile.open(bundle, "w") as stream:
            for file in sorted(self.environment_dir.iterdir()):
                if file.is_file():
                    stream.add(file, arcname=file.name)
            group = "science" if (self.environment_dir / "de421.bsp").is_file() else "cache"
            for file in sorted((self.wheels / group).glob("*.whl")):
                stream.add(file, arcname="wheels/" + file.name)
        await self.upload_file(bundle, "/tmp/takehome-setup.tar")
        result = await self.exec(
            "mkdir -p /tmp/takehome-setup && tar xf /tmp/takehome-setup.tar -C /tmp/takehome-setup"
            " && bash /tmp/takehome-setup/setup.sh"
            " && rm -rf /tmp/takehome-setup /tmp/takehome-setup.tar",
            timeout_sec=240,
        )
        bundle.unlink()
        (self.workspace / "setup.json").write_text(result.model_dump_json())
        if result.return_code:
            raise RuntimeError(f"RLE setup failed; inspect {self.workspace / 'setup.json'}")
        await self.exec("mkdir -p /logs/agent /logs/verifier /logs/artifacts")
        probe = await self.exec((ROOT / "harness/security/offline_probe.sh").read_text(), timeout_sec=15)
        (self.workspace / "network.json").write_text(probe.model_dump_json())
        if probe.return_code:
            raise RuntimeError(f"offline network probe failed; see {self.workspace / 'network.json'}")

    async def stop(self, delete=True):
        if self.receipt.exists():
            state = json.loads(self.receipt.read_text())
            if state.get("session_id") and not state.get("stopped"):
                await self._call("stop")

    async def exec(self, command, cwd=None, env=None, timeout_sec=None, user=None):
        if user not in (None, "root", 0, "0"):
            raise ValueError("RLE exec user override is unsupported")
        prefix = "".join(
            f"export {key}={shlex.quote(str(value))}\n"
            for key, value in (env or {}).items()
        )
        script = self.workspace / (uuid.uuid4().hex + ".sh")
        result = script.with_suffix(".json")
        script.write_text(prefix + "cd " + shlex.quote(cwd or "/app") + " 2>/dev/null || cd /\n" + command)
        if timeout_sec is None:
            # Harbor supplies a wall deadline around the separate verifier but
            # omits timeout_sec on its test command. Do not impose the agent's
            # shorter terminal timeout on that trusted command.
            timeout_sec = 720 if "__verifier__" in self.session_id else 120
        await self._call("exec", "--file", script, "--output", result, "--timeout", timeout_sec)
        value = ExecResult.model_validate_json(result.read_text())
        script.unlink()
        result.unlink()
        return value

    async def upload_file(self, source_path, target_path):
        result = await self.exec("mkdir -p -- " + shlex.quote(str(Path(target_path).parent)))
        if result.return_code:
            raise RuntimeError("RLE upload parent creation failed")
        source = Path(source_path)
        if source.stat().st_size <= 72 * 1024:
            # Use the exec channel for small trusted uploads. Some RLE workers
            # intermittently stall on the file-transfer endpoint.
            target = shlex.quote(target_path)
            raw = source.read_bytes()
            staging = target_path + ".harbor-" + uuid.uuid4().hex
            chunks = []
            for offset in range(0, max(len(raw), 1), 12000):
                segment = base64.b64encode(raw[offset:offset + 12000]).decode()
                chunk = shlex.quote(f"{staging}.{offset}")
                chunks.append(chunk)
                command = f"printf %s '{segment}' | base64 -d > {chunk}"
                # Rewriting the same chunk makes one retry safe even after an unknown outcome.
                for attempt in range(2):
                    try:
                        result = await self.exec(command, timeout_sec=30)
                        break
                    except RuntimeError:
                        if attempt:
                            raise
                if result.return_code:
                    raise RuntimeError("RLE small upload failed")
            parts = " ".join(chunks)
            final = shlex.quote(staging)
            expected = hashlib.sha256(raw).hexdigest()
            result = await self.exec(
                f"cat {parts} > {final} && test \"$(sha256sum {final} | cut -d' ' -f1)\" = {expected}"
                f" && mv -fT -- {final} {target} && rm -f -- {parts}", timeout_sec=30)
            if result.return_code:
                raise RuntimeError("RLE upload publication failed")
        else:
            await self._call("upload", "--file", source_path, "--output", target_path)

    async def download_file(self, source_path, target_path):
        local = self.workspace / uuid.uuid4().hex
        await self._call("download", "--file", source_path, "--output", local)
        target = Path(target_path)
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.move(local, target)

    async def upload_dir(self, source_dir, target_dir):
        filename = self.workspace / (uuid.uuid4().hex + ".tar")
        remote = "/tmp/" + filename.name
        with tarfile.open(filename, "w") as stream:
            stream.add(source_dir, arcname=".")
        await self.upload_file(filename, remote)
        target = shlex.quote(target_dir)
        result = await self.exec(f"mkdir -p -- {target} && tar xf {remote} -C {target} && rm {remote}")
        if result.return_code:
            raise RuntimeError("RLE directory upload failed")

    async def download_dir(self, source_dir, target_dir):
        filename = self.workspace / (uuid.uuid4().hex + ".tar")
        remote = "/tmp/" + filename.name
        result = await self.exec(f"tar cf {remote} -C {shlex.quote(source_dir)} .")
        if result.return_code:
            raise RuntimeError("RLE directory packing failed")
        await self.download_file(remote, filename)
        with tarfile.open(filename) as stream:
            stream.extractall(target_dir, filter=lambda m, p: (
                tarfile.data_filter(m, p) if m.isfile() or m.isdir() else None
            ))
