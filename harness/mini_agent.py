"""Run the upstream mini-SWE-agent loop against offline Harbor commands."""

import asyncio
from datetime import datetime, timezone
import importlib.metadata
import hashlib
import json
import shlex
import time

import httpx
from harbor.agents.base import BaseAgent
from minisweagent import package_dir
from minisweagent.agents.default import DefaultAgent
from minisweagent.exceptions import Submitted, TimeExceeded
import yaml

from harness.workers import SoftwareWorker as GuardedEnvironment
from harness.connection import connection

from harness.model_gateway import BASH_TIMEOUT, EXPECTED, GatewayModel, MAX_TOKENS, STEPS, SUBMIT, SYSTEM, WALL
from harness.gateway_retry import GPT_RETRIES


class MiniEnvironment:
    def __init__(self, environment, bridge, log):
        self.environment = environment
        self.bridge = bridge
        self.log = log
        self.commands = 0

    def execute(self, action):
        command = action["command"]
        self.commands += 1
        self.log("command", number=self.commands, command=command, timeout_seconds=BASH_TIMEOUT)
        started = time.monotonic()
        result = self.bridge(self.environment.exec(
            f"timeout --signal=TERM --kill-after=2s {BASH_TIMEOUT}s /bin/bash -c {shlex.quote(command)}",
            timeout_sec=BASH_TIMEOUT + 15))
        output = result.stdout + result.stderr
        self.log("terminal", number=self.commands, returncode=result.return_code, stdout=result.stdout,
                 stderr=result.stderr, seconds=round(time.monotonic()-started, 3))
        lines = result.stdout.lstrip().splitlines()
        if result.return_code == 0 and lines and lines[0].strip() == SUBMIT:
            raise Submitted({"role": "exit", "content": "", "extra": {
                "exit_status": "Submitted", "submission": "\n".join(lines[1:])}})
        return {"output": output, "returncode": result.return_code,
                "exception_info": "Bash command reached 120 seconds" if result.return_code in (124, 137) else ""}

    def get_template_vars(self):
        return {"system": "Linux", "release": "", "version": "", "machine": "x86_64"}

    def serialize(self):
        return {"info": {"config": {"environment": {"backend": "offline-rle", "cwd": self.environment.cwd,
                                                    "bash_timeout_seconds": BASH_TIMEOUT}}}}


class MiniSWE(BaseAgent):
    system_template = SYSTEM
    command_environment = GuardedEnvironment
    profile_path = None

    def make_worker(self, environment):
        worker = self.command_environment(environment)
        if self.profile_path:
            from harness.profiles import load_profile
            worker.extra_env = load_profile(self.profile_path)['environment']['env']
        return worker

    @staticmethod
    def name():
        return "offline-mini-swe-agent"

    def version(self):
        return importlib.metadata.version("mini-swe-agent")

    async def setup(self, environment):
        if self.version() != "2.4.6" or self.model_name not in EXPECTED:
            raise ValueError("Expected the pinned mini-SWE-agent and matched model IDs")
        connection()

    async def run(self, instruction, environment, context):
        self.logs_dir.mkdir(exist_ok=True, parents=True)
        trace = self.logs_dir / "observable.jsonl"
        start = time.monotonic()
        loop = asyncio.get_running_loop()
        deadline = loop.time() + WALL

        def log(event, **data):
            with trace.open("a", encoding="utf-8") as stream:
                print(json.dumps({"event": event, "utc": datetime.now(timezone.utc).isoformat(),
                                  "seconds": round(time.monotonic()-start, 3), **data}), file=stream)

        def signature_log(request, found):
            if found:
                with (self.logs_dir / "thought-signatures.jsonl").open("a", encoding="utf-8") as stream:
                    print(json.dumps({"request": request, "signatures": found}), file=stream)

        def transport_log(request, attempt, event):
            with (self.logs_dir / 'transport-events.jsonl').open('a', encoding='utf-8') as stream:
                print(json.dumps({'request': request, 'attempt': attempt, 'event': event}), file=stream)

        async def until_deadline(operation):
            async with asyncio.timeout_at(deadline):
                return await operation

        def bridge(operation):
            try:
                return asyncio.run_coroutine_threadsafe(until_deadline(operation), loop).result()
            except TimeoutError:
                if time.monotonic() - start < WALL - 1:
                    raise
                raise TimeExceeded({"role": "exit", "content": "TimeExceeded",
                                    "extra": {"exit_status": "TimeExceeded", "submission": ""}}) from None

        settings = yaml.safe_load((package_dir / "config/mini.yaml").read_text())
        agent_settings = dict(step_limit=STEPS, cost_limit=0.0, wall_time_limit_seconds=WALL,
                              system_template=self.system_template, instance_template="{{task}}")
        if self.profile_path:
            from harness.profiles import load_profile
            settings = load_profile(self.profile_path)
            agent_settings = dict(settings['agent'])
            log('profile', sha256=hashlib.sha256(self.profile_path.read_bytes()).hexdigest(),
                agent_fields=list(agent_settings), model_fields=list(settings['model']),
                environment=settings['environment'])
        log("start", harness="mini-swe-agent", version=self.version(), max_turns=STEPS, wall_budget_sec=WALL,
            max_tokens=MAX_TOKENS, tool_timeout_seconds=BASH_TIMEOUT, sdk_retries=0,
            request_retries=GPT_RETRIES if self.model_name == 'gpt-6.2-sol' else 0)
        async with httpx.AsyncClient(transport=httpx.AsyncHTTPTransport(retries=0), trust_env=False,
                                     timeout=httpx.Timeout(1800, connect=30)) as client:
            model = GatewayModel(self.model_name, client, bridge, log, signature_log, settings["model"], *connection(),
                                 transport_log=transport_log)
            executor = MiniEnvironment(self.make_worker(environment), bridge, log)
            agent = DefaultAgent(
                model, executor, **agent_settings,
                output_path=self.logs_dir / "mini-swe-trajectory.json",
            )
            result = await asyncio.to_thread(agent.run, instruction)
        context.n_input_tokens = model.usage["input"]
        context.n_cache_tokens = model.usage["cache"]
        context.n_output_tokens = model.usage["output"]
        context.metadata = {"turns": agent.n_calls, "tool_calls": executor.commands, "stop": result["exit_status"]}
        log("finish", **context.metadata, input_tokens=context.n_input_tokens,
            output_tokens=context.n_output_tokens, cache_read=context.n_cache_tokens, cost_usd=None)
