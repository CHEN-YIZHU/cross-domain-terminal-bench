"""S11: write the task in the official SWE-sweep Harbor format (gradable by `sweep eval`).

Layout (as facebookresearch/swe-sweep tasks/swe-sweep__<task>/):
  task.toml, instruction.md, agent/mini_swe_agent.yaml, environment/Dockerfile,
  solution/solve.sh, tests/{Dockerfile, test.sh, swesweep_eval.json, base_tests.json.gz,
  subtasks/<id>/test.patch, oracle/<id>.patch, shared/}
`tests/shared` is the official evaluator (union of the official tasks' shared trees, identical
files); `instruction.md`, the agent config and `test.sh` are the official files with the
container path substituted. The Dockerfile replays the recorded environment recipe in the order
it was validated in CCE: base image (docker.io, pinned by digest) -> env -> pre steps -> source
at /<name> -> post steps -> `baseline` commit and tag.
"""
from __future__ import annotations

import gzip
import hashlib
import io
import json
import pathlib
import shutil
import sys
import tarfile
import time
from typing import Any

from ..common import CODE_DIR, ROOT, config, read, record_stage, repo_dir, save, session_size, stage_result, write_text
from ..remote import scan_remote
from .env import PBS_SHA, PBS_URL
from .qc import effective_items

TEMPLATES = CODE_DIR / "templates"
GIT_BOOTSTRAP = ("command -v git >/dev/null 2>&1 || (apt-get update -qq && apt-get install -y -qq git curl ca-certificates >/dev/null) "
                 "|| (apk add --no-cache git curl bash >/dev/null)")


def _clone_stage(repo: str, sha: str) -> str:
    # Depth-1 fetch of the commit (retried), as in the CCE sessions; only the snapshot is kept.
    # Submodules exactly as the session bootstrap fetches them: a failing submodule update is
    # tolerated there (2026-11-15, ubugeeei/vize: a broken nested submodule in a test fixture),
    # so it is here too, or the image could not be built from the tree the tests were measured on.
    return f"""FROM docker.io/library/alpine:3.20 AS swesweep-src
RUN for i in 1 2 3 4 5; do apk add --no-cache git && break; sleep $((i * 10)); done; command -v git
RUN set -eu \\
 && mkdir -p /src && cd /src && git init -q && git remote add origin https://github.com/{repo}.git \\
 && for i in 1 2 3; do git fetch --quiet --depth 1 origin {sha} && break; sleep $((i * 15)); done \\
 && git checkout --quiet FETCH_HEAD \\
 && (git submodule update --init --recursive --depth 1 --quiet || git submodule update --init --recursive --quiet || true) \\
 && test "$(git rev-parse HEAD)" = "{sha}" \\
 && echo "swesweep-src: $(git rev-parse HEAD)" \\
 && find /src -name .git -prune -exec rm -rf {{}} +
"""


def uses_bootstrap_python(recipe: dict[str, Any]) -> bool:
    """The recorded steps call the interpreter every CCE session is bootstrapped with
    (python-build-standalone at /opt/swesweep/python): the image must contain it before them.

    Seen 2026-11-15: microsoft/onnxruntime's recipe pip-installed cmake into it and linked it as
    `python`; the task Dockerfile only added it for the verifier, after the recorded steps, so
    the image could not be built (also in the recipes of discourse and sutando).
    """
    return any("/opt/swesweep/python" in c for c in (recipe.get("pre") or []) + (recipe.get("post") or []))


def _main_stage(repo: str, env: dict[str, Any], header: str) -> str:
    recipe = env["recipe"]
    image = env["image_ref"]
    container_repo = env["container_repo"]
    name = container_repo.strip("/")
    lines = [f"FROM {image['docker_ref']}@{image['docker_digest']}", (TEMPLATES / "eol_apt.dockerfile").read_text().rstrip()]
    for key, value in recipe.get("env", {}).items():
        lines.append(f"ENV {key}={json.dumps(value)}")
    lines.append("# Recorded steps ran from / in CCE; base images may set their own WORKDIR (golang: /go).")
    lines.append("WORKDIR /")
    lines.append("# git is needed in-container to reset/apply/clean between instances")
    lines.append("RUN " + json.dumps(["bash", "-c", GIT_BOOTSTRAP]))
    if uses_bootstrap_python(recipe):
        lines.append("# The recorded steps use the interpreter CCE sessions provide (python-build-standalone).")
        lines.append("COPY --from=swesweep-python /opt/swesweep/python /opt/swesweep/python")
    if recipe.get("pre"):
        lines.append("# --- recorded environment steps (before the source tree exists) ---")
        lines.extend("RUN " + json.dumps(["bash", "-c", c]) for c in recipe["pre"])
    lines.append(f"COPY --from=swesweep-src /src {container_repo}")
    lines.append(f"WORKDIR {container_repo}")
    if recipe.get("post"):
        lines.append("# --- recorded dependency/build steps (in the repository) ---")
        lines.extend("RUN " + json.dumps(["bash", "-c", c]) for c in recipe["post"])
    lines.append("# The tree becomes a git repository with one commit tagged `baseline` (official layout).")
    lines.append(f"RUN rm -rf .git && git init -q \\\n    && git config user.email v@x && git config user.name v \\\n    && git add -A && git commit -q --allow-empty -m \"{name} maxbug source\" && git tag -f baseline")
    lines.append('ENTRYPOINT []\nCMD ["sleep", "infinity"]')
    return header + "\n".join(lines) + "\n"


def _python_stage() -> str:
    return f"""FROM docker.io/library/alpine:3.20 AS swesweep-python
RUN for i in 1 2 3 4 5; do apk add --no-cache curl && break; sleep $((i * 10)); done \\
 && curl -fsSL --retry 5 --retry-delay 10 -o /pbs.tgz "{PBS_URL}" \\
 && echo "{PBS_SHA}  /pbs.tgz" | sha256sum -c - \\
 && mkdir -p /opt/swesweep && tar -xzf /pbs.tgz -C /opt/swesweep && rm /pbs.tgz
"""


def _substitute(template: str, container_repo: str, expected: int) -> str:
    if template.count("/dateutil") != expected:
        raise ValueError("official template changed: unexpected number of container paths")
    return template.replace("/dateutil", container_repo)


def _extract_shared(dest: pathlib.Path) -> None:
    with tarfile.open(ROOT / "resources" / "evaluator-bundle.tgz") as t:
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


def _test_dirs(shared: pathlib.Path, test_paths: set[str], declared: list[str]) -> tuple[list[str], list[str]]:
    """Directory names the official `is_test_file` must also treat as tests (agent edits reverted)."""
    sys.path.insert(0, str(shared))
    try:
        from swesweep_eval.eval.suites.utils.evaluation import is_test_file  # type: ignore
    finally:
        sys.path.remove(str(shared))
    dirs = list(declared)
    unprotected = []
    for path in sorted(test_paths):
        if is_test_file(path, dirs):
            continue
        segments = path.split("/")[:-1]
        hit = next((s for s in segments if scan_remote.TEST_DIR.search(s + "/") or s.lower().endswith((".tests", "-tests", "_tests", ".test", "-test", "_test", "specs", "spec"))), None)
        if hit:
            dirs.append(hit)
        else:
            unprotected.append(path)
    return sorted(set(dirs)), unprotected


def run(repo: str, force: bool = False) -> dict:
    cfg = config()
    out = repo_dir(repo)
    done = stage_result(repo, "package")
    if done and done.get("status") == "packaged" and not force:
        return done
    compat = read(out / "compat.json")
    sha = compat["base"]
    task = compat["task"]
    selected = {s["pr"]: s["id"] for s in compat["selected"]}
    # Subtasks the reference fix did not resolve in final validation are left out
    # (validate.py `_oracle_misses`, 2026-11-15).
    left_out = set(read(out / "validate-excluded-subtasks.json", {"subtasks": []}).get("subtasks", [])) if (out / "validate-excluded-subtasks.json").exists() else set()
    selected = {pr: sid for pr, sid in selected.items() if sid not in left_out}
    items = [i for i in effective_items(repo) if i["pr"] in selected]
    for i in items:
        i["id"] = selected[i["pr"]]
    items.sort(key=lambda i: i["id"])
    env = read(out / "bases" / sha / "env.json")
    base_tests = read(out / "bases" / sha / "base_tests_final.json")
    szz = read(out / "szz-detail.json")
    base = next(b for b in szz["base_candidates"] if b["sha"] == sha)
    container_repo = env["container_repo"]
    version = base.get("tag") or sha[:12]
    base_ref = base.get("tag") or sha
    suite = env["recipe"]["suite"]
    dest = ROOT / "tasks" / f"swe-sweep__{task}"
    staging = dest.with_name(dest.name + f".staging-{time.time_ns()}")
    tests = staging / "tests"
    (tests / "oracle").mkdir(parents=True)
    _extract_shared(tests)
    golds = []
    test_paths: set[str] = set()
    subtasks = []
    for i in items:
        gold = pathlib.Path(i["gold"]).read_bytes()
        test = pathlib.Path(i["test"]).read_bytes()
        golds.append(gold)
        (tests / "subtasks" / i["id"]).mkdir(parents=True)
        (tests / "subtasks" / i["id"] / "test.patch").write_bytes(test)
        (tests / "oracle" / f"{i['id']}.patch").write_bytes(gold)
        for a, b, _ in scan_remote.split_patch(test.decode("utf-8", "surrogateescape")):
            test_paths.add(b if b != "/dev/null" else a)
        targets = sorted({(b if b != "/dev/null" else a) for a, b, _ in scan_remote.split_patch(gold.decode("utf-8", "surrogateescape"))})
        subtasks.append({"f2p": sorted(i["f2p"]), "id": i["id"], "target_files": targets})
    digest = hashlib.sha256(b"".join(hashlib.sha256(g).digest() for g in golds) + task.encode()).hexdigest()
    evaluation = dict(suite.get("evaluation", {}))
    test_dirs, unprotected = _test_dirs(tests / "shared", test_paths, list(evaluation.get("test_dirs", [])))
    if test_dirs:
        evaluation["test_dirs"] = test_dirs
    bundle = {
        "build_jobs": suite.get("build_jobs", 4),
        "container_repo": container_repo,
        "evaluation": evaluation,
        "upstream_image": f"paperpipe-{task}:{version}",
        "n_base_passing": len(base_tests["passing"]),
        "n_base_test_ignore": len(base_tests["ignored"]),
        "oracle_digest": digest,
        "oracle_pristine_paths": [],
        "upstream_commit": sha,
        "reproduction": suite.get("reproduction", {}),
        "schema": 2,
        "task": task,
        "version": version,
        "subtasks": subtasks,
    }
    (tests / "swesweep_eval.json").write_text(json.dumps(bundle, indent=1, sort_keys=True) + "\n")
    with gzip.open(tests / "base_tests.json.gz", "wt") as f:
        json.dump({"passing": base_tests["passing"], "ignored": base_tests["ignored"], "environment_failed": 0,
                   "environment_runs": base_tests.get("n_runs", cfg.get("base_runs", 10))}, f)
    shutil.copy(TEMPLATES / "test.sh", tests / "test.sh")
    (tests / "test.sh").chmod(0o755)
    header = (f"# {repo} at {base_ref} ({sha}), built by paperpipe following the SWE-sweep construction method.\n"
              f"# Source tree from a clone stage; environment steps recorded by the environment agent and replayed\n"
              f"# from scratch in CCE before packaging.\n")
    early_python = uses_bootstrap_python(env["recipe"])
    env_dockerfile = _clone_stage(repo, sha) + "\n" + (_python_stage() + "\n" if early_python else "") + _main_stage(repo, env, "")
    write_text(staging / "environment" / "Dockerfile", header + env_dockerfile)
    # With the interpreter already in the image (and possibly extended by the recorded steps, as in
    # the CCE sessions the tests were measured in), the verifier does not copy it again.
    verifier_python = "" if early_python else "COPY --from=swesweep-python /opt/swesweep/python /opt/swesweep/python\n"
    write_text(tests / "Dockerfile", header + _clone_stage(repo, sha) + "\n" + _python_stage() + "\n" + _main_stage(repo, env, "")
               + "# --- SWE-sweep verifier: the evaluator's interpreter and the test fixture ---\n"
               + verifier_python + "COPY . /tests\nRUN chmod +x /tests/test.sh\n")
    write_text(staging / "instruction.md", _substitute((TEMPLATES / "instruction.dateutil.md").read_text(), container_repo, 2))
    write_text(staging / "agent" / "mini_swe_agent.yaml", _substitute((TEMPLATES / "mini_swe_agent.dateutil.yaml").read_text(), container_repo, 2))
    write_text(staging / "solution" / "solve.sh", f"""#!/bin/bash
# Every gold fix was validated on its own and some overlap, so they cannot be stacked into one
# patch. This marker (the golds' digest, which only this file and the hidden tests carry) makes
# tests/shared/swesweep_grade.py grade each subtask on its gold patch instead.
set -e
cd {container_repo}
echo {digest} > .swesweep_oracle
git add -f .swesweep_oracle
""")
    (staging / "solution" / "solve.sh").chmod(0o755)
    test_timeout = int(evaluation.get("test_timeout", 900))
    visible_timeout = int(evaluation.get("visible_timeout", 3600))
    verifier_timeout = min(43200, 1800 + 2 * visible_timeout + len(subtasks) * test_timeout)
    write_text(staging / "task.toml", f'''name = "swe-sweep__{task}"
# The agent's change set, captured by the [[verifier.collect]] hook below after the
# agent phase and handed to the separate verifier at the same path.
artifacts = ["/logs/artifacts/model.patch"]

[metadata]
benchmark = "swe-sweep"
upstream_task = "{task}"
version = "{version}"
base_ref = "{base_ref}"
clone_url = "https://github.com/{repo}.git"
container_repo = "{container_repo}"
n_subtasks = {len(subtasks)}
upstream_commit = "{sha}"
category = "software-engineering"
tags = ["debugging", "repository-level", "swe-sweep", "paperpipe"]

[environment]
# No prebuilt image: the sandbox is built from environment/Dockerfile.
workdir = "{container_repo}"
cpus = {session_size(repo)[0]}
memory_mb = {session_size(repo)[1] * 1024}
storage_mb = 102400
build_timeout_sec = 14400
# Public baseline so the harness can install its agent; the scored phases below are offline.
network_mode = "public"

[agent]
timeout_sec = 43200
network_mode = "no-network"

[verifier]
environment_mode = "separate"
network_mode = "no-network"
timeout_sec = {verifier_timeout}

# Patch extraction in the agent sandbox once the agent is done: stage everything and diff
# against the frozen `baseline` tag.
[[verifier.collect]]
command = "mkdir -p /logs/artifacts && cd {container_repo} && git add -A && git diff --cached --binary baseline > /logs/artifacts/model.patch"
timeout_sec = 900
''')
    if dest.exists():
        shutil.rmtree(dest)
    staging.rename(dest)
    meta = {"status": "packaged", "task_dir": str(dest), "task": task, "n_subtasks": len(subtasks), "version": version, "base": sha,
            "test_dirs": test_dirs, "unprotected_test_paths": unprotected, "oracle_digest": digest,
            "rebased_subtasks": sum(1 for i in items if i.get("rebased")), "image": env["image"]}
    save(out / "package-detail.json", {**meta, "subtasks": [{"id": i["id"], "pr": i["pr"], "rebased": i.get("rebased", False)} for i in items]})
    return record_stage(repo, "package", meta) and read(out / "package.json")
