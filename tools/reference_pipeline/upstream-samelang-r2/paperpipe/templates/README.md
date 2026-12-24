Templates copied verbatim from the official SWE-sweep Harbor port (facebookresearch/swe-sweep,
tasks/swe-sweep__dateutil): `instruction.md`, `agent/mini_swe_agent.yaml`, `tests/test.sh` and the
EOL Debian apt block of `environment/Dockerfile`. The package stage only substitutes the
container path (`/dateutil` -> `/<repo name>`).
