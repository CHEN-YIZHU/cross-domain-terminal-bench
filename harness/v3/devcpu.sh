#!/usr/bin/env bash
# Optional launcher for the already authorized devcpu RLE installation.
set -euo pipefail
cd "$(dirname "$0")/../.."
: "${V3_RLE_CREDENTIALS:?Path to the private authorized RLE config}"
: "${V3_COMPANY_HARBOR:?Path to the compatible company Harbor src directory}"
export BENCH_BACKEND=rle
exec ./run.sh "$@"
