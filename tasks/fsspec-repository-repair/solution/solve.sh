#!/usr/bin/env bash
set -euo pipefail
cd /filesystem_spec
git -c core.hooksPath=/dev/null apply /solution/reference.patch
