"""Causal replay on an isolated copy. Never edits the recorded package."""
import sys
import json
import subprocess
import tempfile
from pathlib import Path

trial=Path(sys.argv[1])
assert trial.name in ("notebook-rebase__f253ytw","notebook-rebase__nJ6RCfp","notebook-rebase__Py8rG8Q","notebook-rebase__zMNrWXv")
source=trial/"artifacts/app/inkbook"
old=b'        delta = len(event["text"]) - (b - a)'
new=old+b'\n        if a == b and not event["text"]:\n            return'
module="plugin.py"
if trial.name.endswith("nJ6RCfp"):
    module="engine.py"
    old=b'        delta = added - (right - left)'
    new=old+b'\n        if left == right and added == 0:\n            return'
if trial.name.endswith("Py8rG8Q"):
    module="engine.py"
    old=b'    s, e, ins_len = offsets'
    new=old+b'\n    if s == e and ins_len == 0:\n        return True  # a no-op splice cannot disturb anything'
if trial.name.endswith("zMNrWXv"):
    module="plugin.py"
    old=b"                if start == end:"
    new=b"                if start == end and not event['text']:\n                    continue\n"+old
with tempfile.TemporaryDirectory() as folder:
    pkg=Path(folder)/"inkbook"
    pkg.mkdir()
    for p in source.glob("*.py"):
        text=p.read_bytes()
        if p.name==module:
            assert text.count(old)==1
            text=text.replace(old,new)
        (pkg/p.name).write_bytes(text)
    for label,root in [("original",source.parent),("noop-only",pkg.parent)]:
        data=json.loads(subprocess.check_output(
            ["bash","harness/recheck.sh","notebook-rebase",str(root)], text=True))
        print(label,json.dumps(data,sort_keys=True),flush=True)
        assert data["passed"]==(156 if label=="original" else 157)
