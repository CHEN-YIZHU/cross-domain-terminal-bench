#!/usr/bin/env bash
set -euo pipefail

src=$(cd "$(dirname "$0")" && pwd)
assets=/opt/fsspec-task
mkdir -p /app "$assets" /logs/agent /logs/artifacts /logs/verifier
chmod 1777 /tmp
(cd "$src"; sha256sum -c wheels.sha256)
install -m 0644 "$src/source.tar.gz" "$assets/source.tar.gz"
install -m 0644 "$src/network_guard.py" "$assets/network_guard.py"
install -m 0755 "$src/collect.sh" "$assets/collect.sh"
tar xzf "$assets/source.tar.gz" -C /app

python3 -m venv "$assets/venv"
install_args=(-m pip install --disable-pip-version-check --no-index --no-deps)
python3 -I "$assets/network_guard.py" -- "$assets/venv/bin/python" "${install_args[@]}" "$src"/wheels/*.whl
"$assets/venv/bin/python" -m pip check
# Make the staged tools usable through the normal terminal commands.
ln -sf "$assets/venv/bin/pytest" /usr/local/bin/pytest

git -C /app init -q -b baseline
git -C /app add -A
git -C /app -c user.name='Task baseline' -c user.email='fixture@example.invalid' commit -qm 'Pin the public fsspec working tree'
git -C /app rev-parse HEAD > "$assets/baseline.sha"
git config --system --add safe.directory /app
chown -R 65534:65534 /app /logs/agent /logs/artifacts
