"""Package: a composed target as a task in the official SWE-sweep Harbor layout.

  task.toml, instruction.md, agent/mini_swe_agent.yaml   official files, container path substituted
  environment/Dockerfile   FROM the target's DeepSWE image (public endpoint, pinned by digest)
                           -> recorded eval.sh environment + offline settings -> the DeepSWE record's
                           test patch and reference repair (the healthy tree) -> the combined injected
                           bugs -> one fresh commit tagged `baseline`
  environment/mt-src/      those three patches (build context)
  solution/solve.sh        oracle marker (digest of the golds)
  tests/                   official test.sh, swesweep_eval.json, base_tests.json.gz, subtasks/<id>/test.patch,
                           oracle/<id>.patch, shared/ (official evaluator), Dockerfile (+ evaluator interpreter),
                           mt-src/ (same patches, its build context)
  provenance.json          seed, source bugs and mechanisms, target record and image
"""
from __future__ import annotations

import json
import pathlib
import shlex
import shutil
import tarfile
import time
from typing import Any

from paperpipe.common import CODE_DIR as PAPERPIPE_DIR
from paperpipe.stages.env import PBS_SHA, PBS_URL

from .common import ROOT, bug_dir, config, read, save, seed_question, target_dir, write_text
from .fixture import build as build_fixture
from .fixture import oracle_digest
from .images import pinned
from .session import git_layout

TEMPLATES = PAPERPIPE_DIR / "templates"
BUNDLE = ROOT / "resources" / "evaluator-bundle.tgz"
GIT_BOOTSTRAP = ("command -v git >/dev/null 2>&1 || (apt-get update -qq && apt-get install -y -qq git ca-certificates >/dev/null) "
                 "|| (apk add --no-cache git bash >/dev/null) || (yum install -y -q git >/dev/null)")
SRC = "mt-src"
BUILD_FOLD = ("git -c core.quotePath=false ls-files -o --exclude-standard --directory | sed -e 's/[][*?\\\\!#]/\\\\&/g' -e 's|^|/|' >> .git/info/exclude; "
              "git add -u && { git diff --cached --quiet || git commit -q --amend --no-edit --allow-empty; } && git tag -f baseline >/dev/null "
              "&& test -z \"$(git status --porcelain)\"")
SRC_FILES = ("upstream-test.diff", "upstream-fix.diff", "bugs.diff")


def task_name(tid: str) -> str:
    return f"swe-sweep-mt__{tid}"


def _env_line(key: str, value: str) -> str:
    if "$" in value or "\n" in value or "\0" in value:
        raise ValueError(f"environment value of {key} cannot be written as a literal Dockerfile ENV")
    return f"ENV {key}=\"" + value.replace("\\", "\\\\").replace('"', '\\"') + "\""


def _dockerfile_exports(exports: dict[str, str]) -> tuple[list[str], dict[str, str]]:
    """Literal ENV lines for safe runtime exports; shell-internal / multiline / `$`-carrying record
    script variables are omitted from Dockerfile ENV (and recorded for provenance)."""
    skip_re = ("F2P_", "P2P_", "OMNIGRIL_", "TEST_STATUS")
    lines, dropped = [], {}
    for k, v in sorted(exports.items()):
        if k.startswith(skip_re) or k in ("CTEST_REGEX", "GIT_RUN", "INSTALL_RUN", "EXIT_CODE") or "$" in v or "\n" in v or "\r" in v or "\0" in v:
            dropped[k] = f"len={len(v)}"
            continue
        lines.append(_env_line(k, v))
    return lines, dropped


def _env_sh_setup(exports: dict[str, str]) -> str:
    """Create `/env/env.sh` inside the packaged image with the same safe runtime exports so any
    `setup_cmd` or `build_cmd` that sources `/env/env.sh` works identically to construction sessions."""
    skip_re = ("F2P_", "P2P_", "OMNIGRIL_", "TEST_STATUS")
    script_lines = []
    for k, v in sorted(exports.items()):
        if k.startswith(skip_re) or k in ("CTEST_REGEX", "GIT_RUN", "INSTALL_RUN", "EXIT_CODE") or "$" in v or "\n" in v or "\r" in v or "\0" in v:
            continue
        script_lines.append(f"export {k}={shlex.quote(v)}")
    body = ("\n".join(script_lines) + "\n") if script_lines else ""
    import base64
    b64 = base64.b64encode(body.encode("utf-8")).decode("ascii")
    return f"mkdir -p /env && printf '%s' '{b64}' | base64 -d > /env/env.sh && chmod 0644 /env/env.sh"


def _python_stage() -> str:
    return f"""FROM docker.io/library/alpine:3.20 AS swesweep-python
RUN for i in 1 2 3 4 5; do apk add --no-cache curl && break; sleep $((i * 10)); done \\
 && for i in 1 2 3 4 5 6; do curl -fsSL --retry 5 --retry-delay 5 --retry-all-errors -o /pbs.tgz "{PBS_URL}" && echo "{PBS_SHA}  /pbs.tgz" | sha256sum -c - && break; rm -f /pbs.tgz; sleep $((i * 8)); done \\
 && echo "{PBS_SHA}  /pbs.tgz" | sha256sum -c - \\
 && mkdir -p /opt/swesweep && tar -xzf /pbs.tgz -C /opt/swesweep && rm /pbs.tgz
"""


def _main_stage(spec: dict[str, Any], pin: dict[str, str], present: list[str]) -> str:
    workdir = spec["workdir"]
    lines = [f"FROM {pin['pinned']}", (TEMPLATES / "eol_apt.dockerfile").read_text().rstrip()]
    lines.append("# Environment of the DeepSWE record's eval.sh.")
    env_lines, _ = _dockerfile_exports(spec.get("exports", {}))
    lines.extend(env_lines)
    lines.append("WORKDIR /")
    lines.append("RUN " + json.dumps(["bash", "-c", _env_sh_setup(spec.get("exports", {}))]))
    lines.append("RUN " + json.dumps(["bash", "-c", GIT_BOOTSTRAP]))
    # Repository files may belong to another uid than the one running git (grading resets the tree).
    lines.append("RUN " + json.dumps(["bash", "-c", "git config --system --add safe.directory '*' || git config --global --add safe.directory '*'"]))
    lines.append("# The DeepSWE record's test patch and reference repair (the healthy tree), then the injected bugs.")
    lines.append(f"COPY {SRC} /tmp/{SRC}")
    record_wd = spec.get("record_workdir") or workdir
    steps = [f"cd {shlex.quote(record_wd)}"] + [f"git apply --whitespace=nowarn /tmp/{SRC}/{n}" for n in present if n != "bugs.diff"]
    if record_wd != workdir:
        steps.append(f"find {shlex.quote(record_wd)} -name .git -prune -exec rm -rf {{}} + 2>/dev/null || true")
    steps.append(f"cd {shlex.quote(workdir)}")
    steps += [f"git apply --whitespace=nowarn /tmp/{SRC}/{n}" for n in present if n == "bugs.diff"]
    lines.append("RUN " + json.dumps(["bash", "-c", "set -e; " + "; ".join(steps) + f"; rm -rf /tmp/{SRC}"]))
    lines.append(f"WORKDIR {workdir}")
    lines.append("# The tree becomes a git repository with one commit tagged `baseline` (official layout).")
    lines.append("RUN " + json.dumps(["bash", "-c", git_layout(spec)]))
    repro = spec["bundle"].get("reproduction", {})
    if repro.get("needs_build") and repro.get("build_cmd"):
        # Build outputs must come from the buggy tree: outputs of the healthy source would show the fixes.
        # The suite's setup command runs first, as before every grading run (it may create the build helpers).
        lines.append("# Build outputs from this (buggy) tree; outputs left in the base image came from the healthy source.")
        jobs = "export SWESWEEP_BUILD_JOBS=${SWESWEEP_BUILD_JOBS:-4}; "
        if repro.get("setup_cmd"):
            lines.append("RUN " + json.dumps(["bash", "-c", jobs + str(repro["setup_cmd"])]))
        lines.append("RUN " + json.dumps(["bash", "-c", jobs + str(repro["build_cmd"])]))
        # The build may rewrite tracked files (flatpak's po/*.po, htslib's aclocal.m4) or leave files that are
        # not ignored (config.guess). The agent's change set is `git add -A; git diff --cached baseline`, so those
        # would land in every model patch and the verifier image (which has them too) could not apply it
        # (2026-11-24: 28 validated tasks). The built tree is the task's baseline: fold the rewritten tracked
        # files into the baseline commit and exclude the new untracked ones.
        lines.append("RUN " + json.dumps(["bash", "-c", BUILD_FOLD]))
    lines.append('ENTRYPOINT []\nCMD ["sleep", "infinity"]')
    return "\n".join(lines) + "\n"


def _substitute(template: str, container_repo: str, expected: int) -> str:
    if template.count("/dateutil") != expected:
        raise ValueError("official template changed: unexpected number of container paths")
    return template.replace("/dateutil", container_repo)


def _extract_shared(dest: pathlib.Path) -> None:
    with tarfile.open(BUNDLE) as t:
        for m in t.getmembers():
            parts = pathlib.PurePosixPath(m.name).parts
            if not parts or parts[0] != "shared" or ".." in parts or not (m.isfile() or m.isdir()):
                continue
            target = dest.joinpath(*parts)
            if m.isdir():
                target.mkdir(parents=True, exist_ok=True)
            else:
                target.parent.mkdir(parents=True, exist_ok=True)
                target.write_bytes(t.extractfile(m).read())


def _write_src(folder: pathlib.Path, spec: dict[str, Any], combined: bytes) -> list[str]:
    folder.mkdir(parents=True, exist_ok=True)
    rec = pathlib.Path(spec["record_dir"])
    modes = spec.get("record_patch_mode") or {}
    present = []
    for name, data in (("upstream-test.diff", b"" if modes.get("test.diff") == "present" else (rec / "test.diff").read_bytes()),
                       ("upstream-fix.diff", b"" if modes.get("gold.diff") == "present" else (rec / "gold.diff").read_bytes()),
                       ("bugs.diff", combined)):
        if data.strip():
            (folder / name).write_bytes(data)
            present.append(name)
    return present


def run(spec: dict[str, Any], force: bool = False) -> dict[str, Any]:
    tid = spec["tid"]
    out = target_dir(tid) / "package.json"
    done = read(out, {})
    if done.get("status") == "packaged" and not force:
        return done
    comp = read(target_dir(tid) / "compose" / "result.json", {})
    if comp.get("status") != "composed":
        raise ValueError("target is not composed")
    final = target_dir(tid) / "compose" / "final"
    subtasks_meta = read(final / "subtasks.json")
    base = read(final / "base_tests.json")
    combined = (final / "combined.diff").read_bytes()
    try:
        pin = pinned(spec["image"])
    except Exception as error:  # noqa: BLE001
        from .mirror import MirrorError
        if isinstance(error, MirrorError) and "attempts" in str(error):
            # The base image could not be copied after repeated snapshots: final for this target.
            value = {"status": "package_failed", "reason": f"base image not available: {str(error)[:300]}", "at": time.time()}
            save(out, value)
            return value
        raise
    workdir = spec["workdir"]
    name = task_name(tid)
    version = (spec.get("base_commit") or "")[:12] or "v1"
    dest = ROOT / "tasks" / name
    staging = dest.with_name(dest.name + f".staging-{time.time_ns()}")
    tests = staging / "tests"
    tests.mkdir(parents=True)
    _extract_shared(tests)
    subtasks = []
    golds = []
    for st in subtasks_meta:
        gold = (final / f"gold-{st['id']}.diff").read_bytes()
        golds.append(gold)
        subtasks.append({"id": st["id"], "test_patch": (bug_dir(st["id"]) / "test.patch").read_text(encoding="utf-8", errors="surrogateescape"),
                         "gold_patch": gold, "f2p": st["f2p"], "target_files": st["target_files"]})
    bundle = build_fixture(tests, task=tid, version=version, workdir=workdir, bundle=spec["bundle"], subtasks=subtasks, base=base,
                           upstream_commit=spec.get("base_commit") or "")
    bundle["upstream_image"] = pin["pinned"]
    (tests / "swesweep_eval.json").write_text(json.dumps(bundle, indent=1, sort_keys=True) + "\n")
    digest = oracle_digest(tid, golds)
    assert digest == bundle["oracle_digest"]
    # `-E`: the record's exports may set PYTHONHOME/PYTHONPATH for the repository's own interpreter (duckdb's
    # PYTHONHOME=/usr/local/python37); the grader's interpreter must not pick them up. Its subprocesses keep them.
    (tests / "test.sh").write_text((TEMPLATES / "test.sh").read_text().replace('exec "$PY" /tests/shared/swesweep_grade.py', 'exec "$PY" -E /tests/shared/swesweep_grade.py'))
    (tests / "test.sh").chmod(0o755)
    present = _write_src(staging / "environment" / SRC, spec, combined)
    _write_src(tests / SRC, spec, combined)
    q = seed_question(spec["seed"])
    header = (f"# {spec['repo']} (DeepSWE instance {spec.get('instance_id')}, commit {spec.get('base_commit')}) with {len(subtasks)} bug(s) transferred\n"
              f"# from SWE-sweep seed {spec['seed']} ({q.get('repo')}, {spec['language']}); built by mtnative and replayed in CCE before delivery.\n")
    if pin.get("mirrored_from"):
        header += (f"# Base image: copy of the DeepSWE image {pin['mirrored_from'].replace('-vpc.', '-pub.', 1)} in the batch's CCR2 repository\n"
                   f"# (that registry is not readable with the batch credential), pinned by digest.\n")
    main = _main_stage(spec, pin, present)
    write_text(staging / "environment" / "Dockerfile", header + main)
    write_text(tests / "Dockerfile", header + _python_stage() + "\n" + main
               + "# --- SWE-sweep verifier: the evaluator's interpreter and the test fixture ---\n"
                 "COPY --from=swesweep-python /opt/swesweep/python /opt/swesweep/python\nCOPY . /tests\nRUN chmod +x /tests/test.sh\n")
    write_text(staging / "instruction.md", _substitute((TEMPLATES / "instruction.dateutil.md").read_text(), workdir, 2))
    write_text(staging / "agent" / "mini_swe_agent.yaml", _substitute((TEMPLATES / "mini_swe_agent.dateutil.yaml").read_text(), workdir, 2))
    write_text(staging / "solution" / "solve.sh", f"""#!/bin/bash
# The gold fixes were validated one at a time on the combined tree. This marker (the golds' digest,
# which only this file and the hidden tests carry) makes tests/shared/swesweep_grade.py grade each
# subtask on its own gold patch.
set -e
cd {workdir}
echo {digest} > .swesweep_oracle
git add -f .swesweep_oracle
""")
    (staging / "solution" / "solve.sh").chmod(0o755)
    evaluation = spec["bundle"]["evaluation"]
    test_timeout = int(evaluation.get("test_timeout", 900))
    visible_timeout = int(evaluation.get("visible_timeout", 3600))
    verifier_timeout = min(43200, 1800 + 2 * visible_timeout + len(subtasks) * test_timeout)
    cfg = config()
    cpus, mem = int(cfg.get("task_cpu", 4)), int(cfg.get("task_memory_gib", 16))
    write_text(staging / "task.toml", f'''name = "{name}"
# The agent's change set, captured by the [[verifier.collect]] hook below after the
# agent phase and handed to the separate verifier at the same path.
artifacts = ["/logs/artifacts/model.patch"]

[metadata]
benchmark = "swe-sweep-mt"
upstream_task = "{tid}"
version = "{version}"
language = "{spec['language']}"
target_repo = "{spec['repo']}"
deepswe_instance = "{spec.get('instance_id')}"
source_question = "{spec['seed']}"
source_repo = "{q.get('repo')}"
container_repo = "{workdir}"
n_subtasks = {len(subtasks)}
upstream_commit = "{spec.get('base_commit')}"
category = "software-engineering"
tags = ["debugging", "repository-level", "swe-sweep", "mechanism-transfer", "{spec['language'].lower()}"]

[environment]
# No prebuilt image: the sandbox is built from environment/Dockerfile.
workdir = "{workdir}"
cpus = {cpus}
memory_mb = {mem * 1024}
storage_mb = 102400
build_timeout_sec = 14400
# Public baseline so the harness can install its agent; the agent phase below is offline.
network_mode = "public"

[agent]
timeout_sec = 43200
network_mode = "no-network"

[verifier]
environment_mode = "separate"
# Grading keeps the network: some upstream test suites fetch data or modules; only the agent is offline.
network_mode = "public"
timeout_sec = {verifier_timeout}

# Patch extraction in the agent sandbox once the agent is done: stage everything (excluding
# ignored build artifacts like build/ or target/) and diff against the frozen `baseline` tag.
[[verifier.collect]]
command = "mkdir -p /logs/artifacts && cd {workdir} && git add -A && git diff --cached --binary baseline > /logs/artifacts/model.patch"
timeout_sec = 900
''')
    provenance = {"schema": "mtnative-provenance-1", "task": name, "tid": tid, "language": spec["language"],
                  "source_question": {"id": spec["seed"], "repo": q.get("repo"), "language": q.get("language")},
                  "target": {"repo": spec["repo"], "deepswe_instance": spec.get("instance_id"), "candidate_id": spec.get("candidate_id"),
                             "base_commit": spec.get("base_commit"), "image": pin["pinned"], "workdir": workdir,
                             "deepswe_image": spec["image"].replace("-vpc.", "-pub.", 1), "image_mirrored": bool(pin.get("mirrored_from"))},
                  "subtasks": [], "oracle_digest": digest, "n_base_passing": len(base["passing"]), "n_base_ignored": len(base.get("ignored", []))}
    for st in subtasks_meta:
        design = read(bug_dir(st["id"]) / "design.json", {})
        provenance["subtasks"].append({"id": st["id"], "source_swe_sweep_bug_id": design.get("source_swe_sweep_bug_id"), "mechanism": design.get("mechanism"),
                                       "mechanism_label": design.get("mechanism_label"), "title": design.get("title"),
                                       "production_files": design.get("production_files"), "f2p": st["f2p"], "control": st.get("control", []),
                                       "size": st.get("size"), "target_files": st["target_files"]})
    save(staging / "provenance.json", provenance)
    if dest.exists():
        shutil.rmtree(dest)
    staging.rename(dest)
    meta = {"status": "packaged", "task": name, "task_dir": str(dest), "n_subtasks": len(subtasks), "image": pin["pinned"], "image_ref": pin["ref"],
            "mirrored_from": pin.get("mirrored_from"), "oracle_digest": digest, "at": time.time()}
    save(out, meta)
    return meta


def export(spec: dict[str, Any]) -> dict[str, Any]:
    """The validated task as exports/<tid>-<sha12>.tar.gz (directory `<task name>/` inside)."""
    import hashlib
    import io
    tid = spec["tid"]
    pkg = read(target_dir(tid) / "package.json")
    if config().get("require_prebuilt_delivery") and pkg.get("delivery_profile") != "harbor-scored-prebuilt-v2":
        raise ValueError("prebuilt image publication is required before export")
    val = read(target_dir(tid) / "validate.json", {})
    if val.get("status") != "validated":
        raise ValueError("task is not validated")
    task_dir = pathlib.Path(pkg["task_dir"])
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w:gz") as t:
        for p in sorted(task_dir.rglob("*")):
            if p.is_file():
                info = t.gettarinfo(str(p), arcname=f"{task_dir.name}/{p.relative_to(task_dir).as_posix()}")
                info.mtime, info.uid, info.gid, info.uname, info.gname = 0, 0, 0, "", ""
                with open(p, "rb") as f:
                    t.addfile(info, f)
    data = buf.getvalue()
    digest = hashlib.sha256(data).hexdigest()
    path = ROOT / "exports" / f"{tid}-{digest[:16]}.tar.gz"
    path.parent.mkdir(parents=True, exist_ok=True)
    # Preserve earlier export versions for provenance.
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_bytes(data)
    tmp.replace(path)
    value = {"status": "exported", "path": str(path), "sha256": digest, "bytes": len(data), "task": pkg["task"], "n_subtasks": pkg["n_subtasks"],
             "language": spec["language"], "seed": spec["seed"], "repo": spec["repo"], "oracle_reward": val.get("oracle_reward"),
             "empty_reward": val.get("empty_reward"), "at": time.time()}
    value.update({k: pkg[k] for k in ("delivery_profile", "agent_image", "verifier_image") if k in pkg})
    save(target_dir(tid) / "export.json", value)
    return value
