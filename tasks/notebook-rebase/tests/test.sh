#!/bin/bash
set -euo pipefail
mkdir -p /logs/verifier
cd /tests
# Harbor looks for a reward file even after a script failure. Only publish
# results for success (0) and explicit candidate rejection (42).
if python3 -I -B -S /tests/judge.py; then
    score=1
else
    code=$?
    if [[ "$code" != 42 ]]; then exit "$code"; fi
    score=0
fi
printf '%s\n' "$score" > /logs/verifier/reward.tmp
mv /logs/verifier/reward.{tmp,txt}
