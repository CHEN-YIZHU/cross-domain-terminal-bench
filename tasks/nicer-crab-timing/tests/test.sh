#!/usr/bin/env bash
set -euo pipefail
cd /tests
chmod 700 /tests /logs/verifier
exec python3 -B /tests/grade.py
