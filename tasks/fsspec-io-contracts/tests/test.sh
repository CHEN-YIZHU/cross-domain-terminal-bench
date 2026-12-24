#!/usr/bin/env bash
set -euo pipefail
chmod 700 /logs/verifier
chmod a+rx /tests
chmod a+r /tests/test_contract.py /tests/test_ranges_and_lifetimes.py
exec /opt/fsspec-task/venv/bin/python /tests/grade.py
