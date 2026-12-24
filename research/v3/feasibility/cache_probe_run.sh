python3 -B /tmp/takehome-v3-cache/probe_cache_contract.py --source /tmp/takehome-v3-cache/broken/filesystem_spec-bf64bdf40ca7047f86ae146ac36e5765bf581bf1 > /tmp/takehome-v3-cache/broken-independent.json
python3 -B /tmp/takehome-v3-cache/probe_cache_contract.py --source /tmp/takehome-v3-cache/healthy > /tmp/takehome-v3-cache/healthy-independent.json
python3 -c 'import json;from pathlib import Path;[(print(p.name,p.read_text())) for p in Path("/tmp/takehome-v3-cache").glob("*-independent.json")]'
