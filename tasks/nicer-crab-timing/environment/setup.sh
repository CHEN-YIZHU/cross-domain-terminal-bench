#!/usr/bin/env bash
set -euo pipefail
src=$(cd "$(dirname "$0")" && pwd)
mkdir -p /app/data /logs/artifacts
install -m 644 "$src"/{crab.detector00.fits.gz,crab.orbit.fits.gz,de421.bsp,observation.json} /app/data/
python3 -m pip install --no-index --no-deps "$src"/wheels/*.whl
