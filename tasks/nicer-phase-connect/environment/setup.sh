#!/usr/bin/env bash
set -euo pipefail
src=$(cd "$(dirname "$0")" && pwd)
mkdir -p /app/data /logs/artifacts
install -m 644 "$src"/*.fits.gz "$src"/*.orb.gz "$src"/de421.bsp "$src"/fit.json /app/data/
python3 -m pip install --no-index --no-deps "$src"/wheels/*.whl
