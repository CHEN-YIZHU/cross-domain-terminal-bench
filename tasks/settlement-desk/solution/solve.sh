#!/bin/bash
set -euo pipefail
install -m 0644 "$(dirname "$0")"/desk/*.py /app/desk/
