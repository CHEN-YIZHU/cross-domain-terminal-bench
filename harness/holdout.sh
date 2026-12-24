#!/bin/bash
set -euo pipefail
cd "$(dirname "$0")/.."
for task in notebook-rebase settlement-desk; do
    echo "$task oracle"
    bash harness/recheck.sh "$task" "tasks/$task/solution" --holdout
    for trial in runs/evidence/v2/20*Z/evaluated/"$task"__*; do
        [[ -f "$trial/verifier/reward.txt" ]] || continue
        echo "$task ${trial##*/}"
        bash harness/recheck.sh "$task" "$trial/artifacts/app" --holdout
    done
done
