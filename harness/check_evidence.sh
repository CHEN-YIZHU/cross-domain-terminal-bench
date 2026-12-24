#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$0")/.."
d=runs/evidence/v2
python3 -ISB harness/verify_records.py "$d"/20*Z
python3 -ISB harness/compare.py --check
python3 -ISB harness/session_table.py --check
