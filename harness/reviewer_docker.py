"""Harbor's Docker runner with a fixed, verified offline network namespace."""

import json
import os
from pathlib import Path
import shlex

from harbor.environments.capabilities import EnvironmentCapabilities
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
        return EnvironmentCapabilities(disable_internet=True)

    async def _apply_network_policy(self, network_policy):
        if network_policy.network_mode != NetworkMode.NO_NETWORK:
            raise ValueError("The review container has a fixed no-network namespace")

    async def start(self, force_build=False):
        await super().start(force_build)
        probe = await self.exec("python3 -I -c " + shlex.quote(PROBE), timeout_sec=20)
        if probe.return_code:
            raise RuntimeError("Reviewer Docker container has an unexpected network interface")
        directory = os.environ.get("TB_DOCKER_RECEIPTS")
        if directory:
            receipts = Path(directory)
            receipts.mkdir(parents=True, exist_ok=True)
            receipt = {"network_probe": probe.stdout, "separate_verifier": "__verifier__" in self.session_id}
            (receipts / (self.session_id + ".json")).write_text(json.dumps(receipt, indent=2) + "\n")
