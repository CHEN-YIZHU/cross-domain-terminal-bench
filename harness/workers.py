"""Sanitized, unprivileged candidate terminals."""
import shlex

class SoftwareWorker:
    def __init__(self,environment):self.environment=environment
    async def exec(self,command,timeout_sec):
        wrapped=("env -i HOME=/filesystem_spec PATH=/usr/local/bin:/usr/bin:/bin LANG=C.UTF-8 PYTHONDONTWRITEBYTECODE=1 "
                 "python3 -I /opt/tb-peer/network_guard.py --allow-local-sockets --worker-uid 65534 -- /bin/bash -c "+shlex.quote(command))
        return await self.environment.exec(wrapped,cwd='/filesystem_spec',timeout_sec=timeout_sec)

class ScienceWorker:
    def __init__(self,environment):self.environment=environment
    async def exec(self,command,timeout_sec):
        wrapped=("env -i HOME=/app PATH=/opt/miniconda3/bin:/usr/local/bin:/usr/bin:/bin LANG=C.UTF-8 "
                 "PIP_NO_INDEX=1 OPENBLAS_NUM_THREADS=1 OMP_NUM_THREADS=1 python3 -I "
                 "/opt/terminal-bench/network_guard.py --worker-uid 65534 -- /bin/bash -c "+shlex.quote(command))
        return await self.environment.exec(wrapped,cwd='/app',timeout_sec=timeout_sec)
