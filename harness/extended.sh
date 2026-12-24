#!/usr/bin/env bash
# Optional slower checks. Run after ./run.sh, from a trusted checkout.
set -euo pipefail
cd "$(dirname "$0")/.."
python3 -ISB harness/finance_check.py
python3 -ISB harness/independent.py editor
python3 -ISB harness/independent.py finance
for t in notebook-rebase settlement-desk; do
    python3 -ISB harness/shortcut_checks.py "$t"
    result=$(python3 -ISB harness/mutants.py "$t")
    echo "$result"
    if grep -q SURVIVED <<<"$result"; then exit 1; fi
done
if [[ -d vendor/oci/root ]]; then
    result=$(bash harness/fault_probe.sh)
    echo "$result"
    [[ $result == $'test_exit=3\nreward=absent' ]]
fi
