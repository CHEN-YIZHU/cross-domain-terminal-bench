"""CCE session plumbing shared by every stage: evaluator bootstrap, the healthy baseline tree in the
official layout (one fresh commit tagged `baseline`), environment exports and the in-session tool."""
from __future__ import annotations

import json
import os
import pathlib
import shlex
import tempfile
from typing import Any

from paperpipe.cce import CCEError, CCEUnknown, Session, session_lost  # noqa: F401
from paperpipe.stages.env import PBS_SHA, PBS_URL

from .common import CODE_DIR, ROOT, config

BUNDLE = ROOT / "resources" / "evaluator-bundle.tgz"
DRIVER = CODE_DIR / "remote" / "driver.py"  # paperpipe's driver, network kept (see its offline())
FTOOL = CODE_DIR / "remote" / "ftool.py"
PY = "/opt/swesweep/python/bin/python3"
TOOL = f". /env/env.sh; {PY} -E /opt/swesweep-eval/ftool.py"
DRIVE = f". /env/env.sh; SWESWEEP_SHARED=/opt/swesweep-eval/shared {PY} -E /opt/swesweep-eval/driver.py"
WORK = "/tmp/mt"


def open_session(purpose: str, image: str, pool: str, minutes: int = 300, memory: int | None = None) -> Session:
    cfg = config()
    return Session(purpose, image, int(cfg.get("task_cpu", 4)), int(memory or cfg.get("task_memory_gib", 16)), minutes=minutes, slot_pool=pool)


def put_text(s: Session, text: str, remote: str) -> None:
    with tempfile.NamedTemporaryFile("w", delete=False, encoding="utf-8", errors="surrogateescape") as f:
        f.write(text)
        path = f.name
    try:
        s.put(path, remote)
    finally:
        os.unlink(path)


def put_json(s: Session, value: Any, remote: str) -> None:
    put_text(s, json.dumps(value, ensure_ascii=False), remote)


def check(s: Session, command: str, timeout: int = 600) -> str:
    r = s.run(command, timeout)
    if r["rc"] != 0:
        raise CCEError(f"remote command failed rc={r['rc']}: {(r['stderr'] or r['stdout'])[-1500:]}")
    return r["stdout"]


def local_pbs_archive() -> pathlib.Path | None:
    """Return a SHA256-verified D1 local copy of python-build-standalone if present or downloadable."""
    import fcntl
    import hashlib
    import subprocess
    candidates = [
        ROOT / "resources" / f"python-{PBS_SHA}.tgz",
        pathlib.Path("/root/paddlejob/pfsl3space/sunyuxuan03/delivery/prebuilt-image-delivery-20261117/cache") / f"python-{PBS_SHA}.tgz",
    ]
    for p in candidates:
        try:
            if p.is_file() and hashlib.sha256(p.read_bytes()).hexdigest() == PBS_SHA:
                return p
        except OSError:
            pass
    dest = candidates[0]
    dest.parent.mkdir(parents=True, exist_ok=True)
    try:
        with open(str(dest) + ".lock", "a") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            if dest.is_file() and hashlib.sha256(dest.read_bytes()).hexdigest() == PBS_SHA:
                return dest
            env = {k: v for k, v in os.environ.items() if k.lower() not in ("http_proxy", "https_proxy", "all_proxy")}
            tmp = dest.with_name(f"{dest.name}.{os.getpid()}.tmp")
            r = subprocess.run(["curl", "-fsSL", "--connect-timeout", "20", "--max-time", "600", "--retry", "4", "--retry-delay", "3", "-o", str(tmp), PBS_URL],
                               env=env, capture_output=True, timeout=700)
            if r.returncode == 0 and tmp.is_file() and hashlib.sha256(tmp.read_bytes()).hexdigest() == PBS_SHA:
                tmp.replace(dest)
                return dest
            tmp.unlink(missing_ok=True)
    except Exception:  # noqa: BLE001
        pass
    return None


def bootstrap(s: Session) -> None:
    """Evaluator interpreter (python-build-standalone 3.12), the official evaluator and our tools."""
    check(s, f"mkdir -p {WORK} /env /opt/swesweep /opt/swesweep-eval", 60)
    s.put(BUNDLE, f"{WORK}/evaluator-bundle.tgz")
    s.put(DRIVER, f"{WORK}/driver.py")
    s.put(FTOOL, f"{WORK}/ftool.py")
    cached_pbs = local_pbs_archive()
    if cached_pbs is not None:
        s.put(cached_pbs, f"{WORK}/pbs.tgz")
    fetch = (f"if command -v curl >/dev/null 2>&1; then curl -fsSL --retry 3 --retry-delay 10 -o {WORK}/pbs.tgz {shlex.quote(PBS_URL)}; "
             f"elif command -v wget >/dev/null 2>&1; then wget -q -O {WORK}/pbs.tgz {shlex.quote(PBS_URL)}; "
             f"else python3 -c 'import sys,urllib.request;urllib.request.urlretrieve(sys.argv[1],sys.argv[2])' {shlex.quote(PBS_URL)} {WORK}/pbs.tgz; fi")
    script = f"""set -e
if [ -f {WORK}/pbs.tgz ] && echo "{PBS_SHA}  {WORK}/pbs.tgz" | sha256sum -c - >/dev/null 2>&1; then
  tar -xzf {WORK}/pbs.tgz -C /opt/swesweep && rm -f {WORK}/pbs.tgz
fi
for i in 1 2 3; do [ -x {PY} ] && break; {fetch} && echo "{PBS_SHA}  {WORK}/pbs.tgz" | sha256sum -c - >/dev/null && tar -xzf {WORK}/pbs.tgz -C /opt/swesweep; rm -f {WORK}/pbs.tgz; [ -x {PY} ] || sleep $((i * 10)); done
[ -x {PY} ] || {{ echo "evaluator interpreter missing: python-build-standalone download failed" >&2; exit 1; }}
tar -xzf {WORK}/evaluator-bundle.tgz -C /opt/swesweep-eval 2>/dev/null
cp {WORK}/driver.py {WORK}/ftool.py /opt/swesweep-eval/
[ -f /env/env.sh ] || : > /env/env.sh
printf '%s\\n' '#!/bin/sh' '{TOOL} "$@"' > /usr/local/bin/ftool && chmod +x /usr/local/bin/ftool
git config --global --add safe.directory '*' 2>/dev/null || true
"""
    for attempt in (1, 2):
        r = s.run(script, 1500)
        if r["rc"] == 0:
            return
        if attempt == 2:
            raise CCEError(f"bootstrap failed rc={r['rc']}: {(r['stderr'] or r['stdout'])[-800:]}")


def env_script(exports: dict[str, str]) -> str:
    return "".join(f"export {k}={shlex.quote(v)}\n" for k, v in sorted(exports.items()))


def write_env(s: Session, exports: dict[str, str]) -> None:
    put_text(s, env_script(exports), "/env/env.sh")


def git_layout(spec: dict[str, Any] | None = None) -> str:
    """The tree (cwd) as a fresh repository with one commit tagged `baseline`. A task rooted in a
    subdirectory of the record's repository also takes over the repository's ignore rules."""
    rec, wd = (spec or {}).get("record_workdir"), (spec or {}).get("workdir")
    extra = ""
    if rec and wd and rec != wd:
        extra = f"{{ cat {shlex.quote(rec)}/.gitignore 2>/dev/null; echo node_modules/; }} >> .git/info/exclude && "
    return ("rm -rf ./secrets/kubernetes.io 2>/dev/null || true; "
            "find . -mindepth 2 -name .git -prune -exec rm -rf {} + 2>/dev/null || true; "
            "{ rm -rf .git 2>/dev/null || { sleep 5; rm -rf .git; }; } && git init -q && "
            "echo '/secrets/kubernetes.io/' >> .git/info/exclude && " + extra + "git config user.email f@x && git config user.name f "
            "&& git add -A && git commit -q --allow-empty -m baseline && git tag -f baseline >/dev/null")


GIT_LAYOUT = git_layout()


def setup_tree(s: Session, spec: dict[str, Any], patches: list[tuple[str, str]] = ()) -> None:
    """Record test patch + reference repair (the healthy DeepSWE tree), then `patches` in order,
    committed as one fresh commit tagged `baseline` (the official task layout)."""
    rec = pathlib.Path(spec["record_dir"])
    wd = shlex.quote(spec["workdir"])
    rwd = shlex.quote(spec.get("record_workdir") or spec["workdir"])
    steps = [f"cd {rwd}"]
    modes = spec.get("record_patch_mode") or {}
    for name in ("test.diff", "gold.diff"):
        p = rec / name
        if modes.get(name) == "present":
            continue  # the image already carries this patch (decided once in the env stage)
        if p.exists() and p.read_text(errors="surrogateescape").strip():
            s.put(p, f"{WORK}/{name}")
            steps.append(f"git apply --whitespace=nowarn {WORK}/{name}")
    if rwd != wd:
        # The task is rooted in a subdirectory: no git metadata of the record's repository stays behind.
        steps.append(f"find {rwd} -name .git -prune -exec rm -rf {{}} + 2>/dev/null || true")
    steps.append(f"cd {wd}")
    for i, (label, text) in enumerate(patches):
        remote = f"{WORK}/extra-{i}.diff"
        put_text(s, text, remote)
        steps.append(f"git apply --whitespace=nowarn {remote} || {{ echo 'patch does not apply: {label}' >&2; exit 3; }}")
    script = "set -e\n" + "\n".join(steps) + "\n" + git_layout(spec) + "\n"
    check(s, script, 1800)


def prepare(s: Session, spec: dict[str, Any], patches: list[tuple[str, str]] = (), item: dict[str, Any] | None = None) -> None:
    """A ready session: tools, environment exports, the tree, the suite bundle and base results."""
    bootstrap(s)
    write_env(s, spec.get("exports", {}))
    setup_tree(s, spec, patches)
    if spec.get("bundle"):
        put_json(s, {"container_repo": spec["workdir"], **spec["bundle"]}, "/env/bundle.json")
    base = pathlib.Path(spec["target_dir"]) / "base_tests.json"
    if base.exists():
        s.put(base, "/env/base_tests.json")
    if item is not None:
        put_json(s, item, "/env/item.json")


REPORT_MARK = "@@MTREPORT@@ "


def tool(s: Session, args: str, timeout: int = 7200) -> dict[str, Any]:
    """Run the in-session tool. Its report is the stdout line marked REPORT_MARK (older tools: the last
    JSON line), and also the file named by MT_REPORT when stdout was cut or interleaved."""
    import uuid
    path = f"{WORK}/report-{uuid.uuid4().hex[:12]}.json"
    r = s.run(f"cd / && export MT_REPORT={path}; {TOOL} {args}", timeout)
    value = None
    try:
        value = s.get_json(path)
    except Exception:  # noqa: BLE001
        value = None
    if not isinstance(value, dict):
        lines = (r["stdout"] or "").splitlines()
        for line in reversed(lines):
            if line.startswith(REPORT_MARK):
                try:
                    value = json.loads(line[len(REPORT_MARK):])
                except ValueError:
                    value = None
                break
        if value is None:
            for line in reversed(lines):
                text = line.strip()
                if text.startswith("{"):
                    try:
                        candidate = json.loads(text)
                    except ValueError:
                        continue
                    if isinstance(candidate, dict):
                        value = candidate
                        break
    s.run(f"rm -f {path}", 60)
    if not isinstance(value, dict):
        raise CCEError(f"ftool {args.split()[0]} gave no report rc={r['rc']}: {(r['stderr'] or r['stdout'])[-1500:]}")
    return value


def record_patch_modes(s: Session, spec: dict[str, Any]) -> dict[str, str]:
    """For each record patch, in order: "apply" (applies to the image's tree), "present" (the image
    already carries it: it applies in reverse) or "conflict". Checked on a copy of the touched files,
    so the image's working tree (possibly with uncommitted changes) is left as it is."""
    rec = pathlib.Path(spec["record_dir"])
    rwd = spec.get("record_workdir") or spec["workdir"]
    staged = []
    for name in ("test.diff", "gold.diff"):
        p = rec / name
        if p.exists() and p.read_text(errors="surrogateescape").strip():
            s.put(p, f"{WORK}/{name}")
            staged.append(f"{WORK}/{name}")
    if not staged:
        return {}
    rep = tool(s, f"patchmodes --workdir {shlex.quote(rwd)} " + " ".join(staged), 600)
    return {k: v for k, v in (rep.get("modes") or {}).items()}
