"""Harbor's Docker runner with a fixed, verified offline network namespace."""

import json
import hashlib
import os
from pathlib import Path
import shlex

from harbor.environments.docker.docker import DockerEnvironment
from harbor.models.task.config import NetworkMode

COMPOSE = Path(__file__).with_name("offline-compose.yaml")
PROBE = """import socket
assert {name for _, name in socket.if_nameindex()} == {"lo"}
print("Offline Docker network namespace: loopback only")
"""


class OfflineDocker(DockerEnvironment):
    def __init__(self, *args, extra_docker_compose=None, **kwargs):
        if extra_docker_compose:
            raise ValueError("The offline reviewer backend uses a fixed Compose network")
        super().__init__(*args, extra_docker_compose=[COMPOSE], **kwargs)

    @staticmethod
    def _requires_egress_control(*, startup_network_policy, phase_network_policies):
        policies = (startup_network_policy, *phase_network_policies)
        if any(policy.network_mode != NetworkMode.NO_NETWORK for policy in policies):
            raise ValueError("Every Docker execution phase must use no-network")
        return False

    @property
    def capabilities(self):
        return super().capabilities.model_copy(update={"disable_internet": True})

    async def _apply_network_policy(self, network_policy):
        if network_policy.network_mode != NetworkMode.NO_NETWORK:
            raise ValueError("The review container has a fixed no-network namespace")

    async def start(self, force_build=False):
        await super().start(force_build)
        if '__verifier__' in self.session_id and (self.environment_dir/'expected_nodes.json').is_file():
            clear = await self.exec('rm -rf /tests && mkdir -p /tests', timeout_sec=30)
            if clear.return_code:raise RuntimeError('Could not replace bundled verifier tests')
            await self.upload_dir(self.environment_dir, '/tests')
            expected={str(p.relative_to(self.environment_dir)):hashlib.sha256(p.read_bytes()).hexdigest()
                      for p in self.environment_dir.rglob('*') if p.is_file() and '__pycache__' not in p.parts}
            program="import pathlib,hashlib; expected="+repr(expected)+"; assert all(hashlib.sha256((pathlib.Path('/tests')/k).read_bytes()).hexdigest()==v for k,v in expected.items()); print('CURRENT_VERIFIER_PACKAGE_VERIFIED')"
            checked=await self.exec('python3 -I -c '+shlex.quote(program),timeout_sec=30)
            if checked.return_code:raise RuntimeError('Current verifier package digest mismatch')
            receipt=json.dumps({'verified':True,'files':expected,'image':self.task_env_config.docker_image})
            await self.exec('printf %s '+shlex.quote(receipt)+' > /opt/tb-current-verifier-manifest.json && chmod 600 /opt/tb-current-verifier-manifest.json',timeout_sec=30)
        if '__verifier__' not in self.session_id:
            source = Path(__file__).resolve().parents[1]/'harness/security/network_guard.py'
            software = self.task_env_config.workdir == '/filesystem_spec'
            target = '/opt/tb-peer/network_guard.py' if software else '/opt/terminal-bench/network_guard.py'
            await self.upload_file(source, target)
            if software:
                await self.upload_file(self.environment_dir/'public-native-baseline.json', '/filesystem_spec/ENVIRONMENT_BASELINE.json')
                await self.exec("printf '\n/ENVIRONMENT_BASELINE.json\n' >> /filesystem_spec/.git/info/exclude",timeout_sec=20)
            work = '/filesystem_spec' if software else '/app'
            prepared = await self.exec('mkdir -p /logs/agent /logs/artifacts && chown -R 65534:65534 '+work+' /logs/agent /logs/artifacts', timeout_sec=120)
            if prepared.return_code:
                raise RuntimeError('Candidate workspace preparation failed')
        probe = await self.exec("python3 -I -c " + shlex.quote(PROBE), timeout_sec=20)
        if probe.return_code:
            raise RuntimeError("Reviewer Docker container has an unexpected network interface")
        directory = os.environ.get("TB_DOCKER_RECEIPTS")
        if directory:
            receipts = Path(directory)
            receipts.mkdir(parents=True, exist_ok=True)
            receipt = {"network_probe": probe.stdout, "separate_verifier": "__verifier__" in self.session_id}
            (receipts / (self.session_id + ".json")).write_text(json.dumps(receipt, indent=2) + "\n")
