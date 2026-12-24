#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$0")/.."
python3 -c 'import sys; assert sys.version_info[:2]==(3,12), "Use CPython 3.12 for this lock file"'
if [[ ! -x .venv/bin/python ]]; then python3 -m venv .venv; fi
case "${1:-}" in
    --offline)
        (cd vendor/wheels && sha256sum --check --quiet ../../harness/wheels.sha256)
        .venv/bin/python -m pip install --disable-pip-version-check --no-index --only-binary=:all: \
            --find-links=vendor/wheels -r harness/requirements-linux-312.txt
        ;;
    --online)
        .venv/bin/python -m pip install --disable-pip-version-check -r harness/requirements-linux-312.txt
        if [[ "${BENCH_BACKEND:-docker}" == namespace ]]; then
            .venv/bin/python harness/image.py --download vendor/oci
        else
            docker pull "$(awk '/^FROM/{print $2}' tasks/notebook-rebase/environment/Dockerfile)"
        fi
        ;;
    *) echo 'Specify --offline (staged wheelhouse) or --online (dependency preparation).' >&2; exit 2 ;;
esac
.venv/bin/harbor --version
