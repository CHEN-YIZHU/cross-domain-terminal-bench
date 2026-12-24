"""Isolated model and Bash bindings for the cloud rle-mini-swe-agent worker."""

import asyncio
import json
import os
from pathlib import Path
import subprocess
import time

import httpx
from minisweagent import package_dir
from minisweagent.exceptions import Submitted, TimeExceeded
import yaml

from fsspec_mini_gateway import BASH_TIMEOUT, GatewayModel, SUBMIT, WALL

LOGS = Path("/logs/agent")
ASSETS = Path("/opt/fsspec-task")
PYTHON = str(ASSETS / "venv/bin/python")


def append(name, value):
    with open(LOGS / name, "a", encoding="utf-8", opener=private_open) as stream:
        print(json.dumps(value, ensure_ascii=False), file=stream)


def private_open(name, flags):
    return os.open(name, flags, 0o600)


class CloudModel(GatewayModel):
    def __init__(self, model_name, model_kwargs=None, **kwargs):
        params = model_kwargs or {}
        if params.get("max_tokens") != 128000:
            raise ValueError("Expected max_tokens=128000")
        self.deadline = time.monotonic() + WALL
        self.runner = asyncio.Runner()
        client = httpx.AsyncClient(transport=httpx.AsyncHTTPTransport(retries=0), trust_env=False,
                                   timeout=httpx.Timeout(1800, connect=30))
        key = os.environ["MSWEA_API_KEY"]
        base = params.get("api_base") or os.environ["ANTHROPIC_BASE_URL"]
        url = base.rstrip("/") + ("/messages" if base.rstrip("/").endswith("/v1") else "/v1/messages")
        headers = {"x-api-key": key, "anthropic-version": "2023-06-01"}
        settings = yaml.safe_load((package_dir / "config/mini.yaml").read_text())["model"]
        super().__init__(model_name.split("/", 1)[-1], client, self.run_async, self.record,
                         self.record_signatures, settings, url, headers)

    async def request_until_deadline(self, operation):
        async with asyncio.timeout(max(0, self.deadline - time.monotonic())):
            return await operation

    def run_async(self, operation):
        try:
            return self.runner.run(self.request_until_deadline(operation))
        except TimeoutError:
            if time.monotonic() < self.deadline:
                raise
            raise TimeExceeded({"role": "exit", "content": "TimeExceeded",
                                "extra": {"exit_status": "TimeExceeded", "submission": ""}}) from None

    def record(self, event, **data):
        append("fsspec-model-events.jsonl", {"event": event, "at": time.time(), **data})

    def record_signatures(self, request, found):
        if found:
            append("fsspec-thought-signatures.jsonl", {"request": request, "signatures": found})


class CloudEnvironment:
    def __init__(self, cwd="/app", timeout=BASH_TIMEOUT, **kwargs):
        if os.geteuid() != 0 or cwd != "/app" or timeout != BASH_TIMEOUT:
            raise ValueError("Expected the root launcher, /app and a 120-second Bash timeout")
        self.cwd = cwd
        self.number = 0

    def execute(self, action, cwd="", *, timeout=None):
        if cwd not in ("", self.cwd) or timeout not in (None, BASH_TIMEOUT):
            raise ValueError("Unexpected Bash tool options")
        command = action["command"]
        self.number += 1
        append("fsspec-tool-events.jsonl", {"event": "command", "number": self.number, "command": command})
        env = {"HOME": "/app", "PATH": f"{ASSETS}/venv/bin:/usr/local/bin:/usr/bin:/bin",
               "LANG": "C.UTF-8", "PIP_NO_INDEX": "1", "PYTHONDONTWRITEBYTECODE": "1"}
        result = subprocess.run([PYTHON, "-I", str(ASSETS / "network_guard.py"), "--worker-uid", "65534", "--",
                                 "/usr/bin/timeout", "--signal=TERM", "--kill-after=2s", "120s",
                                 "/bin/bash", "-c", command], cwd=self.cwd, env=env,
                                capture_output=True, text=True, encoding="utf-8", errors="replace")
        append("fsspec-tool-events.jsonl", {"event": "terminal", "number": self.number,
                                          "returncode": result.returncode, "stdout": result.stdout,
                                          "stderr": result.stderr})
        lines = result.stdout.lstrip().splitlines()
        if result.returncode == 0 and lines and lines[0].strip() == SUBMIT:
            raise Submitted({"role": "exit", "content": "", "extra": {
                "exit_status": "Submitted", "submission": "\n".join(lines[1:])}})
        return {"output": result.stdout + result.stderr, "returncode": result.returncode,
                "exception_info": "Bash command reached 120 seconds" if result.returncode in (124, 137) else ""}

    def get_template_vars(self):
        return {"cwd": self.cwd, "system": "Linux", "release": "", "version": "", "machine": "x86_64"}

    def serialize(self):
        return {"info": {"config": {"environment": {"cwd": self.cwd, "timeout": BASH_TIMEOUT}}}}
