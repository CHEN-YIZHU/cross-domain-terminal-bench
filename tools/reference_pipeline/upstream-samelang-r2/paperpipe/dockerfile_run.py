"""Execute one of the generated task Dockerfiles inside a CCE session (CCE has no Docker daemon).

The package stage writes Dockerfiles of a fixed shape (stages/package.py):
  stage `swesweep-src`    (alpine)  install git; clone, checkout, strip .git into /src
  stage `swesweep-python` (alpine)  download python-build-standalone into /opt/swesweep   [tests/; environment/ when the recipe uses it]
  main stage `FROM docker.io/library/<image>@<digest>`: RUN / ENV / WORKDIR / COPY --from=... / COPY . /tests
The session runs the CCR copy of the main stage's base image, so the main stage executes as
written. A helper stage executes at the `COPY --from` that consumes it, with its alpine-only
`apk add` commands replaced by `true` (Debian-based images bring git and curl; the main stage's own
bootstrap step installs git before the source COPY). Continuation lines join as in Docker
(backslash-newline removed). Shell-form RUN runs under `/bin/sh -c`, exec-form RUN its argv.
"""
from __future__ import annotations

import io
import json
import pathlib
import re
import shlex
import tarfile
import tempfile
import time
from typing import Any

from .cce import CCEError, Session

HELPERS = ("swesweep-src", "swesweep-python")
APK_LOOP = re.compile(r"for i in [0-9 ]+; do apk add --no-cache [a-z0-9 -]+ && break; sleep \$\(\(i \* 10\)\); done")
APK_PLAIN = re.compile(r"apk add --no-cache [a-z0-9 -]+")


def logical_lines(text: str) -> list[str]:
    out, cur = [], None
    for raw in text.splitlines():
        line = raw.rstrip("\r")
        if cur is None and (not line.strip() or line.lstrip().startswith("#")):
            continue
        if cur is not None and line.lstrip().startswith("#"):
            continue  # comment lines inside a continued instruction are dropped, as in Docker
        cur = line if cur is None else cur + line
        if cur.endswith("\\"):
            cur = cur[:-1]
            continue
        out.append(cur)
        cur = None
    if cur:
        out.append(cur)
    return out


def parse(text: str) -> list[dict[str, Any]]:
    stages: list[dict[str, Any]] = []
    for line in logical_lines(text):
        op, _, arg = line.strip().partition(" ")
        op = op.upper()
        if op == "FROM":
            parts = arg.split()
            name = parts[2] if len(parts) >= 3 and parts[1].upper() == "AS" else None
            stages.append({"from": parts[0], "name": name, "steps": []})
        elif stages:
            stages[-1]["steps"].append((op, arg.strip()))
    return stages


def _env_value(arg: str) -> tuple[str, str]:
    key, _, raw = arg.partition("=")
    values = shlex.split(raw) if raw else [""]
    return key.strip(), values[0] if values else ""


# Docker's ENV substitution: $VAR, ${VAR}, ${VAR:-word}, ${VAR:+word}; \$ is a literal dollar.
_VAR = re.compile(r"\\\$|\$\{(\w+)(?::([-+])([^}]*))?\}|\$(\w+)")


def substitute(value: str, lookup) -> str:
    """Expand variable references the way `docker build` does for ENV (unset -> empty)."""
    def rep(m: re.Match) -> str:
        if m.group(0) == "\\$":
            return "$"
        current = lookup(m.group(1) or m.group(4))
        if m.group(2) == "-":
            return current if current else m.group(3)
        if m.group(2) == "+":
            return m.group(3) if current else ""
        return current
    return _VAR.sub(rep, value)


def _run_arg(arg: str) -> Any:
    arg = arg.strip()
    return json.loads(arg) if arg.startswith("[") else arg


class Runner:
    def __init__(self, session: Session, log: list[dict[str, Any]]):
        self.s = session
        self.log = log

    def run(self, cmd: Any, env: dict[str, str], cwd: str, timeout: int) -> None:
        exports = "".join(f"export {k}={shlex.quote(v)}; " for k, v in env.items())
        body = " ".join(shlex.quote(a) for a in cmd) if isinstance(cmd, list) else "/bin/sh -c " + shlex.quote(cmd)
        command = (f"mkdir -p {shlex.quote(cwd)} && cd {shlex.quote(cwd)} && {exports}{body} > /tmp/__df_step.log 2>&1; rc=$?; "
                   f"tail -c 3000 /tmp/__df_step.log; exit $rc")
        r = self.s.run(command, timeout=timeout)
        text = cmd if isinstance(cmd, str) else " ".join(cmd)
        if r["rc"] != 0:
            # A download that broke off or stalled gets one more try, as in environment replay
            # (2026-11-15, agentUniverse: nltk data download failed in both validation builds).
            from .stages.env import NETWORK_ERROR

            for backoff in (15, 30, 60):
                if r["rc"] != 0 and (r["rc"] == 124 or NETWORK_ERROR.search(r["stdout"] + r["stderr"])):
                    self.log.append({"cwd": cwd, "step": text[:300], "rc": r["rc"], "seconds": r["seconds"], "retried": True})
                    time.sleep(backoff)
                    r = self.s.run(command, timeout=timeout)
                else:
                    break
        self.log.append({"cwd": cwd, "step": text[:300], "rc": r["rc"], "seconds": r["seconds"]})
        if r["rc"] != 0:
            raise CCEError(f"Dockerfile step failed rc={r['rc']} ({text[:200]!r}): {(r['stdout'] + r['stderr'])[-1500:]}")


def _helper_command(cmd: Any) -> Any:
    if not isinstance(cmd, str):
        return cmd
    cmd = APK_LOOP.sub("true", cmd)
    return APK_PLAIN.sub("true", cmd)


def execute(session: Session, dockerfile: pathlib.Path, context: pathlib.Path | None = None, step_timeout: int = 7200) -> dict[str, Any]:
    """Run the Dockerfile in the session. Returns {"log": [...], "env": main-stage ENV}. Raises CCEError."""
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
        # Earlier ENV lines first, then the base image's own environment (as the session has it).
        if name in env:
            return env[name]
        if name not in image_env:
            image_env[name] = session.check(f'printf %s "${{{name}:-}}"', 60)
        return image_env[name]

    ran: set[str] = set()

    def run_helper(name: str) -> None:
        """A helper stage, run in this session. In `docker build` it is a separate image, so it
        must not see what the main stage changed so far: git runs without the system and global
        configuration (2026-11-15, OpenHands/software-agent-sdk: a recorded step set
        `git config --system http.proxy http://127.0.0.1:9` and the source fetch failed). A
        helper copied from twice (the interpreter) is run once."""
        if name in ran:
            return
        ran.add(name)
        stage = helpers.get(name)
        if stage is None:
            raise CCEError(f"COPY from unknown stage {name}")
        materialize = getattr(session, "materialize_helper", None)
        if materialize and materialize(name, helpers[name]):
            return
        if name == "swesweep-python":
            session.check("command -v curl >/dev/null 2>&1 || (apt-get update -qq && apt-get install -y -qq curl ca-certificates >/dev/null)", 1800)
        isolated = {"GIT_CONFIG_NOSYSTEM": "1", "HOME": "/tmp/swesweep-helper-home", "XDG_CONFIG_HOME": "/tmp/swesweep-helper-home"}
        for op, arg in stage["steps"]:
            if op == "RUN":
                runner.run(_helper_command(_run_arg(arg)), isolated, "/", step_timeout)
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
                    session.check(f"rm -rf {shlex.quote(dst)} && mkdir -p \"$(dirname {shlex.quote(dst)})\" && cp -a {shlex.quote(src)} {shlex.quote(dst)} && rm -rf {shlex.quote(src)}", 3600)
                log.append({"step": f"COPY --from={name} {src} {dst}", "rc": 0})
            elif parts[:2] == [".", "/tests"] and context is not None:
                buf = io.BytesIO()
                with tarfile.open(fileobj=buf, mode="w:gz") as t:
                    t.add(str(context), arcname=".")
                with tempfile.NamedTemporaryFile(suffix=".tgz", delete=False) as f:
                    f.write(buf.getvalue())
                    local = f.name
                session.put(local, "/tmp/__tests.tgz")
                pathlib.Path(local).unlink()
                session.check("rm -rf /tests && mkdir -p /tests && tar -xzf /tmp/__tests.tgz -C /tests && rm -f /tmp/__tests.tgz", 600)
                log.append({"step": "COPY . /tests", "rc": 0})
            else:
                raise CCEError(f"unsupported COPY: {arg}")
        elif op in ("ENTRYPOINT", "CMD", "LABEL", "EXPOSE"):
            continue
        else:
            raise CCEError(f"unsupported Dockerfile instruction {op}")
    return {"log": log, "env": env, "workdir": cwd}


def base_image(dockerfile: pathlib.Path) -> str:
    """`docker.io/library/<name>@sha256:...` of the main stage."""
    return [s for s in parse(dockerfile.read_text()) if s["name"] not in HELPERS][-1]["from"]
