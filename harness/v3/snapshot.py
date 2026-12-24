"""Small per-command file snapshots, with baseline bytes supplied by the task image."""
import base64
import gzip
import hashlib
import json
from pathlib import Path
import stat

root = Path("/app")
state = Path("/tmp/takehome-trace-inventory.json")
previous = json.loads(state.read_text()) if state.is_file() else {}
initial = not state.exists()
now = {}
changed = {}
for path in sorted(root.rglob("*")):
    name = "/" + str(path.relative_to("/"))
    info = path.lstat()
    if stat.S_ISLNK(info.st_mode):
        now[name] = {"symlink": str(path.readlink())}
    elif stat.S_ISREG(info.st_mode):
        with path.open("rb") as stream:
            digest = hashlib.file_digest(stream, "sha256").hexdigest()
        now[name] = {"sha256": digest, "bytes": info.st_size}
    else:
        continue
    if now[name] == previous.get(name) or initial:
        continue
    record = now[name].copy()
    if "sha256" in record and info.st_size <= 120000:
        raw = path.read_bytes()
        try:
            record["text"] = raw.decode()
        except UnicodeDecodeError:
            record["base64"] = base64.b64encode(raw).decode()
    changed[name] = record
for removed in previous.keys() - now.keys():
    changed[removed] = None
state.write_text(json.dumps(now))
data = gzip.compress(json.dumps({"initial": initial, "changed": changed,
                                 "file_count": len(now)}).encode(), mtime=0)
output = Path("/tmp/takehome-trace-latest.json.gz")
output.write_bytes(data)
print(json.dumps({"compressed_size": len(data),
                  "inline": base64.b64encode(data).decode() if len(data) <= 192000 else None}))
