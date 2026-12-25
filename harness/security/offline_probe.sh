#!/usr/bin/env bash
set -euo pipefail
python3 - <<'PY'
import json
import platform
import urllib.request

url = "https://registry.opendata.aws/nasa-heasarc/"
try:
    with urllib.request.urlopen(url, timeout=4) as response:
        reachable = True
except OSError as error:
    reachable = False
    print(json.dumps({"network_error_type": type(error).__name__}))
print(json.dumps({"machine": platform.machine(), "python": platform.python_version(),
                  "public_https_reachable": reachable}))
if reachable:
    raise SystemExit("public request succeeded under no-network policy")
PY
