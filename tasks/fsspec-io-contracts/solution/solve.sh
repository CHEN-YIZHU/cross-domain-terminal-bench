#!/usr/bin/env bash
set -euo pipefail
cd /app
git apply "$(cd "$(dirname "$0")" && pwd)/reference.patch"
