#!/usr/bin/env bash
set -euo pipefail
src=$(cd "$(dirname "$0")" && pwd)
mkdir -p /app /logs/artifacts
tar -xzf "$src/source.tgz" --strip-components=1 -C /app
python3 -m pip install --no-index --no-deps "$src"/wheels/*.whl
