"""mini-swe-agent (2.4.6) inside a CCE session, with the batch's model retry policy."""
from __future__ import annotations

import copy
import json
import pathlib
import platform
import shlex
import time
from typing import Any

from .cce import Session
from .common import config, env_file, objhash, read, save

SUBMIT = "echo COMPLETE_TASK_AND_SUBMIT_FINAL_OUTPUT"


def bounded_messages(messages: list[dict[str, Any]], limit: int = 700000):
    original = len(json.dumps(messages, ensure_ascii=False))
    projected = copy.deepcopy(messages)
    removed = 0
    while len(json.dumps(projected, ensure_ascii=False)) > limit and len(projected) > 6:
        index = next((i for i in range(3, len(projected)) if projected[i].get("role") == "assistant"), None)
        if index is None:
            break
        removed += index - 2
        projected = projected[:2] + projected[index:]
    return projected, {"original_chars": original, "wire_chars": len(json.dumps(projected, ensure_ascii=False)), "removed_complete_messages": removed}


def make_model(request_dir: pathlib.Path):
    import openai  # type: ignore
    from minisweagent.models.litellm_model import LitellmModel  # type: ignore
    from minisweagent.models.utils.actions_toolcall import BASH_TOOL  # type: ignore

    cfg = config()

    class AgentModel(LitellmModel):
        abort_exceptions = [Exception]

        def __init__(self, **kwargs):
            super().__init__(**kwargs)
            self.request_dir = pathlib.Path(request_dir)
            self.logical = 0
            env = env_file(cfg["model_env"])
            key = env.get("OPENAI_API_KEY") or env["LLM_API_KEY"]
            self.client = openai.OpenAI(api_key=key, base_url=env.get("OPENAI_BASE_URL") or env["LLM_BASE_URL"], max_retries=0, timeout=1800,
                                        default_headers={"x-api-key": key}, http_client=openai.DefaultHttpxClient(trust_env=False, timeout=1800))

        def _query(self, messages, **kwargs):
            self.logical += 1
            folder = self.request_dir / str(self.logical)
            messages, policy = bounded_messages(messages)
            payload = {"model": cfg["model"], "messages": messages, "tools": [BASH_TOOL], "reasoning_effort": cfg.get("model_reasoning_effort", "max")}
            save(folder / "request.json", {"binding": objhash(payload), "context_policy": policy, "at": time.time()})
            done = read(folder / "attempts.json", {"attempts": 0})["attempts"]
            from .limiter import LIMITER

            # Agent steps hold CCE sessions while they wait: they are served before batch
            # annotation requests (is_bug_lm, rubrics) in the shared limiter.
            LIMITER.acquire("agent")
            try:
                return self._attempts(payload, folder, done)
            finally:
                LIMITER.release()

        def _attempts(self, payload, folder, done):
            for n in range(done + 1, 202):
                save(folder / "attempts.json", {"attempts": n, "at": time.time()})
                attempt_started = time.time()
                try:
                    response = self.client.chat.completions.create(**payload)
                except Exception as error:
                    from .limiter import LIMITER

                    status = getattr(error, "status_code", None)
                    temporary = isinstance(error, (openai.APIConnectionError, openai.APITimeoutError)) or status in (408, 429) or (isinstance(status, int) and 500 <= status <= 599)
                    LIMITER.failure(isinstance(error, (openai.APIConnectionError, openai.APITimeoutError)))
                    cause = error.__cause__ or error.__context__
                    save(folder / f"error-{n}.json", {"type": type(error).__name__, "cause": type(cause).__name__ if cause else None, "status": status,
                                                     "temporary": temporary, "attempt_started": attempt_started, "at": time.time()})
                    if not temporary or n == 201:
                        raise
                    time.sleep(1)
                    continue
                from .limiter import LIMITER

                LIMITER.success()
                save(folder / "response.json", {"response": response.model_dump(mode="json"), "at": time.time()})
                return response
            raise RuntimeError("logical model request budget exhausted")

    return AgentModel(model_name="openai/" + cfg["model"], cost_tracking="ignore_errors", model_kwargs={"extra_body": {"reasoning_effort": cfg.get("model_reasoning_effort", "max")}})


class CCEAgentEnvironment:
    """mini-swe-agent environment protocol over a CCE session."""

    def __init__(self, session: Session, folder: pathlib.Path, workdir: str, command_timeout: int = 1800):
        self.session = session
        self.folder = pathlib.Path(folder)
        self.work = workdir
        self.timeout = command_timeout
        self.commands = 0

    def execute(self, action, cwd: str = "", timeout: int | None = None):
        from minisweagent.exceptions import Submitted  # type: ignore

        command = action.get("command", "") if isinstance(action, dict) else str(action)
        self.commands += 1
        folder = self.folder / "commands" / str(self.commands)
        deadline = int(timeout or self.timeout)
        save(folder / "request.json", {"command": command, "cwd": cwd or self.work, "at": time.time()})
        wrapped = f"cd {shlex.quote(cwd or self.work)} && [ -f /env/env.sh ] && . /env/env.sh; timeout --signal=TERM --kill-after=10s {deadline}s bash -c {shlex.quote(command)} 2>&1"
        result = self.session.run(wrapped, timeout=deadline + 60)
        output = result["stdout"] + result["stderr"]
        timed_out = result["rc"] in (124, 137)
        if len(output) > 12000:
            output = output[:6000] + "\n[output shortened]\n" + output[-6000:]
        value = {"output": output, "returncode": result["rc"], "exception_info": "command deadline reached" if timed_out else ""}
        save(folder / "response.json", {**value, "seconds": result["seconds"]})
        # mini-swe-agent's own rule: a successful command whose first output line is the marker
        # submits (covers `echo ...` and the official `printf '...\n'; cat response.json` form).
        lines = (result["stdout"] + result["stderr"]).lstrip().splitlines()
        if result["rc"] == 0 and lines and "COMPLETE_TASK_AND_SUBMIT_FINAL_OUTPUT" in lines[0]:
            raise Submitted({"role": "exit", "content": "", "extra": {"exit_status": "Submitted", "submission": "\n".join(lines[1:])[-20000:]}})
        return value

    def get_template_vars(self, **kwargs):
        return {"cwd": self.work, "container_repo": self.work, "system": "Linux", "release": platform.release(), "version": "", "machine": "x86_64", **kwargs}

    def serialize(self):
        return {"info": {"config": {"environment": {"cwd": self.work, "backend": "cce"}, "environment_type": "CCE session adapter"}}}


def run_agent(session: Session, folder: pathlib.Path, workdir: str, system_extra: str, task: str, step_limit: int, wall_seconds: int) -> dict[str, Any]:
    import minisweagent  # type: ignore
    import yaml  # type: ignore
    from minisweagent.agents.default import DefaultAgent  # type: ignore

    folder = pathlib.Path(folder)
    if (folder / "model").exists() or (folder / "commands").exists():
        # An interrupted earlier run owns this folder; a new run never reuses its request records.
        folder = folder.parent / f"{folder.name}.rerun-{time.time_ns()}"
    native = yaml.safe_load((pathlib.Path(minisweagent.__file__).parent / "config/mini.yaml").read_text())["agent"]
    kwargs = {"system_template": native["system_template"] + "\n" + system_extra, "instance_template": "{{task}}", "step_limit": step_limit,
              "cost_limit": 0.0, "wall_time_limit_seconds": wall_seconds, "output_path": pathlib.Path(folder) / "trajectory.json"}
    model = make_model(pathlib.Path(folder) / "model")
    env = CCEAgentEnvironment(session, pathlib.Path(folder), workdir)
    agent = DefaultAgent(model, env, **kwargs)
    started = time.time()
    try:
        status = agent.run(task)
    except Exception as error:  # recorded; the caller decides
        status = {"error": f"{type(error).__name__}: {str(error)[-500:]}"}
    try:
        agent.save(pathlib.Path(folder) / "trajectory.json")
    except Exception:
        pass
    try:
        model.client.close()
    except Exception:
        pass
    return {"status": str(status)[:2000], "commands": env.commands, "seconds": round(time.time() - started, 1)}
