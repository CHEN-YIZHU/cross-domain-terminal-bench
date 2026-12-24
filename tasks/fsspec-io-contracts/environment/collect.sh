#!/usr/bin/env bash
set -euo pipefail
cd /app
read -r baseline < /opt/fsspec-task/baseline.sha
git add -A -- fsspec ':(exclude,glob)fsspec/**/tests/**'
git diff --cached --no-ext-diff --no-textconv --binary "$baseline" -- fsspec ':(exclude,glob)fsspec/**/tests/**' > /logs/artifacts/model.patch
