"""Verify the host-staged protected package after Harbor resets log directories."""
import hashlib
import json
from pathlib import Path

proof = json.loads(Path('/opt/tb-current-verifier-manifest.json').read_text())
expected = proof['files']
actual = {name: hashlib.sha256((Path('/tests') / name).read_bytes()).hexdigest()
          for name in expected}
if actual != expected:
    raise RuntimeError('Current verifier inputs do not match the staged package')
proof.update(verified=True, files=actual)
Path('/logs/verifier/verifier-inputs.json').write_text(json.dumps(proof, indent=2) + '\n')
