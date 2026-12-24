#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$0")"
export PYTHONPATH="$PWD${PYTHONPATH:+:$PYTHONPATH}"
export PYTHONDONTWRITEBYTECODE=1 HARBOR_TELEMETRY=0 LITELLM_LOCAL_MODEL_COST_MAP=True
if [[ -x .venv/bin/harbor ]]; then export PATH="$PWD/.venv/bin:$PATH"; fi
if [[ $# -eq 0 ]]; then
  exec python3 -B -m harness.paired
fi
if [[ "${1:-}" == "--paired" ]]; then
  shift
  exec python3 -B -m harness.paired "$@"
fi
if [[ "${1:-}" == "--fsspec-io" ]]; then
  shift
  exec python3 -B -m harness.fsspec_io_eval "$@"
fi
exec python3 -B -m harness.v3.launch "$@"
