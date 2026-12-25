"""Prebuilt software images on an owned offline RLE session."""
import json
import hashlib
import shlex
from pathlib import Path
import tempfile
from harness.rle import RLE
GUARD="/opt/tb-peer/network_guard.py"
SOURCE=Path(__file__).resolve().parents[1]/"harness/security/network_guard.py"
REPO="/filesystem_spec"

class SoftwareRLE(RLE):
    @staticmethod
    def type():
        return "offline-repository-repair-rle"

    def _validate_definition(self):
        self.workspace = Path(tempfile.mkdtemp(prefix="repository-repair-rle-"))
        self.receipt = self.workspace / "state.json"

    async def start(self, force_build=False):
        verifier = "__verifier__" in self.session_id
        await self._call("start", "--image", self.task_env_config.docker_image,
                         "--network", "no-network", "--business-id", "rle_code_ducc_online",
                         "--tool-type", "hb-cce-aboard", "--minutes", "745" if not verifier else "140",
                         "--cpu-request", "1", "--cpu-limit", "4",
                         "--memory-request-mb", "4096", "--memory-limit-mb", "16384")
        if verifier:
            # Harbor regards explicit verifier images as owning bundled tests.
            # Overlay this task's protected package before that optimized path runs.
            source = self.environment_dir
            if not (source/'expected_nodes.json').is_file():
                raise RuntimeError('Current verifier package is missing')
            cleared = await self.exec('rm -rf /tests && mkdir -p /tests', cwd='/', timeout_sec=30)
            if cleared.return_code:
                raise RuntimeError('Could not clear the bundled verifier package')
            await self.upload_dir(source, '/tests')
            manifest={str(p.relative_to(source)):hashlib.sha256(p.read_bytes()).hexdigest()
                      for p in source.rglob('*') if p.is_file() and '__pycache__' not in p.parts}
            program="import hashlib,json,pathlib; expected="+repr(manifest)+"; actual={k:hashlib.sha256((pathlib.Path('/tests')/k).read_bytes()).hexdigest() for k in expected}; assert actual==expected; print('CURRENT_VERIFIER_PACKAGE_VERIFIED',len(actual))"
            checked = await self.exec('python3 -I -c '+shlex.quote(program), cwd='/', timeout_sec=30)
            if checked.return_code:
                raise RuntimeError('Verifier package digest mismatch')
            (self.workspace/'verifier-package.json').write_text(json.dumps({'files':manifest,'verified':True},indent=2)+'\n')
            receipt=json.dumps({'verified':True,'files':manifest,'image':self.task_env_config.docker_image})
            logged=await self.exec('printf %s '+shlex.quote(receipt)+' > /opt/tb-current-verifier-manifest.json && chmod 600 /opt/tb-current-verifier-manifest.json',cwd='/',timeout_sec=30)
            if logged.return_code:raise RuntimeError('Could not record verifier attestation')
        if not verifier:
            result = await self.exec(
                "mkdir -p /logs/agent /logs/artifacts /logs/verifier "
                "&& chown -R 65534:65534 /filesystem_spec /logs/agent /logs/artifacts",
                cwd="/", timeout_sec=120)
            if result.return_code:
                raise RuntimeError("Software workspace preparation failed")
            await self.upload_file(SOURCE, GUARD)
            await self.upload_file(self.environment_dir/'public-native-baseline.json', REPO+'/ENVIRONMENT_BASELINE.json')
            extra=await self.exec("printf '\n/ENVIRONMENT_BASELINE.json\n' >> /filesystem_spec/.git/info/exclude",cwd=REPO,timeout_sec=20)
            if extra.return_code:raise RuntimeError('Could not install public baseline metadata')

    async def exec(self, command, cwd=None, env=None, timeout_sec=None, user=None):
        if timeout_sec is None and "__verifier__" in self.session_id:
            timeout_sec = 6900
        return await super().exec(command, cwd=cwd or REPO, env=env, timeout_sec=timeout_sec, user=user)
