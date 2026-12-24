# RLE network boundary recheck

A new owned RLE session used the V3 base image and resource profile, with the same `no-network` request. Without preparing the task, the probe ran `python3 -m pip download --no-cache-dir --no-deps` for the public fsspec 2024.12.0 wheel in a new temporary directory. The command succeeded and wrote the wheel. The session was stopped. Both the ordinary and user-namespace variants of creating a private network namespace with `unshare` were denied by the platform. [Probe result](no-cache-pip.json)

The v3-eval-2 trial `9aZzW2z` independently identifies the destination as `mirrors.baidubce.com`. The existing probe demonstrated a blocked request to a single NASA HTTPS endpoint. It did not establish a closed network boundary. V3 model logs remain historical results for the observed RLE profile. A strict offline comparison requires a separately validated backend policy before rerunning the frozen comparison.

Harbor's separate verifier creates a new environment and uploads the declared artifact to it, then uploads tests into that environment. Both V3 tasks have this mode enabled. This property is distinct from network egress. The no-cache recheck did not access hidden tests or the reference solution.
