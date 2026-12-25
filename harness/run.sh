#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$0")/.."
export PYTHONPATH="$PWD${PYTHONPATH:+:$PYTHONPATH}"
export PYTHONDONTWRITEBYTECODE=1 HARBOR_TELEMETRY=0 LITELLM_LOCAL_MODEL_COST_MAP=True
if [[ -x .venv/bin/python ]]; then
  export PATH="$PWD/.venv/bin:$PATH"
  python=.venv/bin/python
elif [[ -n "${BENCH_PYTHON:-}" ]]; then
  python=$BENCH_PYTHON
  if [[ "$python" == */* ]]; then export PATH="$(dirname "$python"):$PATH"; fi
elif command -v python3.12 >/dev/null 2>&1; then
  python=python3.12
else
  python=python3
fi
exec "$python" -B -m harness.cli "$@"
