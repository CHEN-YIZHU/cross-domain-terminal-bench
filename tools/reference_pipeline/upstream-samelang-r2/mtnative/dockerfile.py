"""Replay of a packaged task Dockerfile inside a CCE session of its base image (CCE has no Docker
daemon). paperpipe.dockerfile_run's rules, plus `COPY <context path> <dest>` for the task's own
source patches."""
from __future__ import annotations

import io
import pathlib
import shlex
import tarfile
import tempfile
from typing import Any

from paperpipe.cce import CCEError, Session
from paperpipe.dockerfile_run import HELPERS, Runner, _env_value, _helper_command, _run_arg, parse, substitute
from paperpipe.stages.env import PBS_SHA

from .session import local_pbs_archive


def _put_tree(session: Session, src: pathlib.Path, dst: str) -> None:
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w:gz") as t:
        if src.is_dir():
            t.add(str(src), arcname=".")
        else:
            t.add(str(src), arcname=src.name)
    with tempfile.NamedTemporaryFile(suffix=".tgz", delete=False) as f:
        f.write(buf.getvalue())
        local = f.name
    try:
        session.put(local, "/tmp/__ctx.tgz")
    finally:
        pathlib.Path(local).unlink(missing_ok=True)
    if src.is_dir():
        session.check(f"mkdir -p {shlex.quote(dst)} && tar -xzf /tmp/__ctx.tgz -C {shlex.quote(dst)} && rm -f /tmp/__ctx.tgz", 600)
    else:
        session.check(f"mkdir -p \"$(dirname {shlex.quote(dst)})\" && tar -xzf /tmp/__ctx.tgz -C /tmp && mv /tmp/{shlex.quote(src.name)} {shlex.quote(dst)} "
                      f"&& rm -f /tmp/__ctx.tgz", 600)


def execute(session: Session, dockerfile: pathlib.Path, context: pathlib.Path, step_timeout: int = 7200) -> dict[str, Any]:
    stages = parse(dockerfile.read_text())
    helpers = {s["name"]: s for s in stages if s["name"] in HELPERS}
    mains = [s for s in stages if s["name"] not in HELPERS]
    if len(mains) != 1:
        raise CCEError(f"expected one main stage, found {len(mains)}")
    log: list[dict[str, Any]] = []
    runner = Runner(session, log)
    env: dict[str, str] = {}
    cwd = "/"
    image_env: dict[str, str] = {}

    def lookup(name: str) -> str:
        if name in env:
            return env[name]
        if name not in image_env:
            image_env[name] = session.check(f'printf %s "${{{name}:-}}"', 60)
        return image_env[name]

    def run_helper(name: str) -> None:
        stage = helpers.get(name)
        if stage is None:
            raise CCEError(f"COPY from unknown stage {name}")
        materialize = getattr(session, "materialize_helper", None)
        if materialize and materialize(name, helpers[name]):
            return
        if name == "swesweep-python":
            cached = local_pbs_archive()
            if cached is not None:
                session.put(cached, "/tmp/__pbs.tgz")
                session.check(f"echo '{PBS_SHA}  /tmp/__pbs.tgz' | sha256sum -c - >/dev/null && mkdir -p /opt/swesweep && tar -xzf /tmp/__pbs.tgz -C /opt/swesweep && rm -f /tmp/__pbs.tgz", 900)
                return
            session.check("command -v curl >/dev/null 2>&1 || (apt-get update -qq && apt-get install -y -qq curl ca-certificates >/dev/null)", 1800)
        for op, arg in stage["steps"]:
            if op == "RUN":
                runner.run(_helper_command(_run_arg(arg)), {}, "/", step_timeout)
            elif op not in ("WORKDIR",):
                raise CCEError(f"unsupported instruction in helper stage: {op}")

    for op, arg in mains[0]["steps"]:
        if op == "RUN":
            runner.run(_run_arg(arg), env, cwd, step_timeout)
        elif op == "ENV":
            key, value = _env_value(arg)
            env[key] = substitute(value, lookup)
        elif op == "WORKDIR":
            cwd = arg
        elif op == "COPY":
            parts = shlex.split(arg)
            if parts and parts[0].startswith("--from="):
                name, src, dst = parts[0].split("=", 1)[1], parts[1], parts[2]
                run_helper(name)
                if src.rstrip("/") != dst.rstrip("/"):
                    session.check(f"rm -rf {shlex.quote(dst)} && mkdir -p \"$(dirname {shlex.quote(dst)})\" && cp -a {shlex.quote(src)} {shlex.quote(dst)} "
                                  f"&& rm -rf {shlex.quote(src)}", 3600)
                log.append({"step": f"COPY --from={name} {src} {dst}", "rc": 0})
            elif parts[:2] == [".", "/tests"]:
                session.check("rm -rf /tests", 300)
                _put_tree(session, context, "/tests")
                log.append({"step": "COPY . /tests", "rc": 0})
            elif len(parts) == 2 and not parts[0].startswith(("/", "-")) and ".." not in pathlib.PurePosixPath(parts[0]).parts:
                src = context / parts[0]
                if not src.exists():
                    raise CCEError(f"COPY source missing from the build context: {parts[0]}")
                _put_tree(session, src, parts[1])
                log.append({"step": f"COPY {parts[0]} {parts[1]}", "rc": 0})
            else:
                raise CCEError(f"unsupported COPY: {arg}")
        elif op in ("ENTRYPOINT", "CMD", "LABEL", "EXPOSE"):
            continue
        else:
            raise CCEError(f"unsupported Dockerfile instruction {op}")
    return {"log": log, "env": env, "workdir": cwd, "from": mains[0]["from"]}
