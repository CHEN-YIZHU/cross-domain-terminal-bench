#!/usr/bin/env bash
set -euo pipefail
src=$(cd "$(dirname "$0")" && pwd)
mkdir -p /app/data/products /logs/artifacts
tar xf "$src/products.tar" -C /app/data/products
install -m 644 "$src"/{de421.bsp,fit.json,products.json} /app/data/
python3 -m pip install --no-index --no-deps "$src"/wheels/*.whl
