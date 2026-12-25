"""Add a process-level socket guard to the RLE NICER runner."""

import json
import os
from pathlib import Path
import shlex

from harness.rle import RLE


GUARD = "/opt/terminal-bench/network_guard.py"
SOURCE = Path(__file__).resolve().parents[1] / "harness/security/network_guard.py"
PROBE = """import asyncio, errno, socket
for family in (socket.AF_INET, socket.AF_INET6, socket.AF_UNIX):
    try:
        socket.socket(family)
    except OSError as error:
        assert error.errno == errno.EPERM
    else:
        raise RuntimeError("Socket creation was allowed")
asyncio.run(asyncio.sleep(0))
print("Socket creation denied, asyncio operational")
"""


class ScienceRLE(RLE):
    @staticmethod
    def type():
        return "owned-nicer-offline-rle"

    async def _call(self, action, *args):
        if action == 'start' and '__verifier__' not in self.session_id:
            index = args.index('--minutes')
            args = (*args[:index+1], '745', *args[index+2:])
        return await super()._call(action, *args)

    async def start(self, force_build=False):
        self.guard_active = False
        await super().start(force_build=force_build)
        await self.upload_file(SOURCE, GUARD)
        self.guard_active = True
        result = await self.exec("python3 -I -c " + shlex.quote(PROBE), timeout_sec=20)
        if result.return_code:
            raise RuntimeError("NICER process-level network probe failed")
        receipts = Path(os.environ["NICER_OFFLINE_RECEIPTS"])
        receipts.mkdir(parents=True, exist_ok=True)
        (receipts / (self.session_id + ".json")).write_text(
            json.dumps({"network_probe": result.stdout, "separate_verifier": "__verifier__" in self.session_id},
                       indent=2) + "\n")

    async def exec(self, command, cwd=None, env=None, timeout_sec=None, user=None):
        if getattr(self, "guard_active", False):
            command = f"python3 -I {GUARD} -- /bin/bash -c {shlex.quote(command)}"
        return await super().exec(command, cwd=cwd, env=env, timeout_sec=timeout_sec, user=user)
