"""mini-swe-agent in a CCE session (paperpipe's harness) with D1-side command interception."""
from __future__ import annotations

import pathlib
import platform
import shlex
import time
from typing import Any, Callable

from paperpipe.agent import make_model
from paperpipe.cce import Session

from .common import save


class Env:
    def __init__(self, session: Session, folder: pathlib.Path, workdir: str, intercept: Callable[[str], str | None] | None, command_timeout: int = 1800):
        self.session = session
        self.folder = pathlib.Path(folder)
        self.work = workdir
        self.timeout = command_timeout
        self.commands = 0
        self.intercept = intercept

    def execute(self, action, cwd: str = "", timeout: int | None = None):
        from minisweagent.exceptions import Submitted  # type: ignore

        command = action.get("command", "") if isinstance(action, dict) else str(action)
        self.commands += 1
        folder = self.folder / "commands" / str(self.commands)
        deadline = int(timeout or self.timeout)
        save(folder / "request.json", {"command": command, "cwd": cwd or self.work, "at": time.time()})
        handled = self.intercept(command) if self.intercept else None
        if handled is not None:
            value = {"output": handled[:12000], "returncode": 0, "exception_info": ""}
            save(folder / "response.json", {**value, "intercepted": True})
            return value
        wrapped = f"cd {shlex.quote(cwd or self.work)} && [ -f /env/env.sh ] && . /env/env.sh; timeout --signal=TERM --kill-after=10s {deadline}s bash -c {shlex.quote(command)} 2>&1"
        result = self.session.run(wrapped, timeout=deadline + 60)
        output = result["stdout"] + result["stderr"]
        timed_out = result["rc"] in (124, 137)
        if len(output) > 12000:
            output = output[:6000] + "\n[output shortened]\n" + output[-6000:]
        value = {"output": output, "returncode": result["rc"], "exception_info": "command deadline reached" if timed_out else ""}
        save(folder / "response.json", {**value, "seconds": result["seconds"]})
        lines = (result["stdout"] + result["stderr"]).lstrip().splitlines()
        if result["rc"] == 0 and lines and "COMPLETE_TASK_AND_SUBMIT_FINAL_OUTPUT" in lines[0]:
            raise Submitted({"role": "exit", "content": "", "extra": {"exit_status": "Submitted", "submission": "\n".join(lines[1:])[-20000:]}})
        return value

    def get_template_vars(self, **kwargs):
        return {"cwd": self.work, "container_repo": self.work, "system": "Linux", "release": platform.release(), "version": "", "machine": "x86_64", **kwargs}

    def serialize(self):
        return {"info": {"config": {"environment": {"cwd": self.work, "backend": "cce"}, "environment_type": "CCE session adapter (mtnative)"}}}


def run_agent(session: Session, folder: pathlib.Path, workdir: str, system_extra: str, task: str, step_limit: int, wall_seconds: int,
              intercept: Callable[[str], str | None] | None = None) -> dict[str, Any]:
    import minisweagent  # type: ignore
    import yaml  # type: ignore
    from minisweagent.agents.default import DefaultAgent  # type: ignore

    folder = pathlib.Path(folder)
    if (folder / "model").exists() or (folder / "commands").exists():
        folder = folder.parent / f"{folder.name}.rerun-{time.time_ns()}"
    native = yaml.safe_load((pathlib.Path(minisweagent.__file__).parent / "config/mini.yaml").read_text())["agent"]
    kwargs = {"system_template": native["system_template"] + "\n" + system_extra, "instance_template": "{{task}}", "step_limit": step_limit,
              "cost_limit": 0.0, "wall_time_limit_seconds": wall_seconds, "output_path": folder / "trajectory.json"}
    model = make_model(folder / "model")
    env = Env(session, folder, workdir, intercept)
    agent = DefaultAgent(model, env, **kwargs)
    started = time.time()
    try:
        status = agent.run(task)
    except Exception as error:  # recorded; the caller decides
        status = {"error": f"{type(error).__name__}: {str(error)[-500:]}"}
    try:
        agent.save(folder / "trajectory.json")
    except Exception:
        pass
    text = str(status)
    if isinstance(status, dict):
        exit_text = str(status.get("exit_status") or status.get("error") or "")
    elif isinstance(status, (tuple, list)) and status:
        exit_text = str(status[0])
    else:
        exit_text = text
    if any(k in exit_text for k in INFRA_EXITS):
        # The agent stopped because CCE or the model gateway failed, not because of the task: the stage
        # must be retried, never judged on the half-finished work (2026-11-21: 383 environments and ~370
        # bugs were rejected as "no suite" / "no change" after a DNS outage killed their agents).
        raise AgentInfraError(f"agent stopped by infrastructure error after {env.commands} commands: {text[:400]}")
    return {"status": text[:2000], "commands": env.commands, "seconds": round(time.time() - started, 1), "folder": str(folder)}


INFRA_EXITS = ("CCEUnknown", "CCEExpired", "APIConnectionError", "RateLimitError", "APITimeoutError", "InternalServerError",
               "ServiceUnavailableError", "session not running", "NameResolutionError", "Temporary failure in name resolution")


class AgentInfraError(RuntimeError):
    pass
