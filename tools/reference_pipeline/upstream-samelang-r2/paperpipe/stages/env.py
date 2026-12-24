"""S5 environment per base candidate: agent-built recipe in CCE, replayed fresh, base tests x10.

Order follows the official Dockerfiles: base image -> `pre` steps -> source at /<name> ->
`post` steps -> `git init` + baseline commit/tag. Tests run offline (proxy variables removed).
The first base of a repository is built by the agent; later bases first try replaying the
previous recipe and only fall back to an agent repair round when replay fails.
"""
from __future__ import annotations

import hashlib
import io
import json
import os
import re
import pathlib
import shlex
import tarfile
import tempfile
import time
from typing import Any

from .. import images, model
from ..agent import run_agent
from ..cce import CCEError, CCEExpired, CCEUnknown, Session, session_lost
from ..common import CODE_DIR, ROOT, config, note_session_lost, read, repo_dir, save, session_size, write_text

REMOTE = CODE_DIR / "remote"
TEMPLATES = CODE_DIR / "templates"
# Every evaluator call sources the recorded environment, as Dockerfile ENV does for the image.
DRIVER = ". /env/env.sh; /opt/swesweep/python/bin/python3 /opt/swesweep-eval/driver.py"


def eol_apt_script() -> str:
    """The official Harbor port's EOL-Debian apt fix (same RUN as in the generated Dockerfile)."""
    text = (TEMPLATES / "eol_apt.dockerfile").read_text()
    body = "\n".join(line for line in text.splitlines() if not line.startswith("#"))
    return body.removeprefix("RUN ").strip()
PBS_URL = "https://github.com/astral-sh/python-build-standalone/releases/download/20260924/cpython-3.12.14%2B20260924-x86_64-unknown-linux-gnu-install_only_stripped.tar.gz"
PBS_SHA = "269b2c99e4db15b242bf01832f4fea1e8f1a664f273cff519393f296e9820b41"

SYSTEM_EXTRA = """You are setting up a reproducible test environment for a historical snapshot of a repository.
Rules:
- Record EVERY environment change with the `envtool` command (see `envtool --help`):
  `envtool pre "<cmd>"` for system packages/toolchains (runs in /), `envtool post "<cmd>"` for
  repository dependency installation or builds (runs in the repository directory),
  `envtool env KEY=VALUE` for environment variables. Commands not run through envtool are lost.
- Do NOT edit, delete or create tracked files of the repository. Only install dependencies,
  toolchains and build artifacts. Pin versions that match the snapshot's era/lockfiles.
- Tests must run OFFLINE: everything needed at test time must be installed by recorded steps.
- Declare how to run the tests with `envtool suite '<json>'` using one of the official suite
  types listed by `envtool suites`. The JSON has the official swesweep_eval sections, e.g.
  {"reproduction": {"needs_build": false, "suite": {"type": "go", "eval_roots": ["."]}},
   "evaluation": {"suite": "reproduction", "test_timeout": 900, "visible_timeout": 3600}}
  or for pytest {"reproduction": {"needs_build": false}, "evaluation": {"paths": "tests"}}.
  If the project must be rebuilt after a source change, set "needs_build": true and "build_cmd".
- The base image may lack the project's toolchain (for example a JDK, Rust, PHP, Ruby, .NET, or
  C/C++ build tools such as cmake/meson). Install what is needed with `envtool pre` (apt-get,
  rustup, official release tarballs), choosing versions that match the snapshot.
- Never search the whole filesystem (`find /`, `grep -r /`): search the repository, /usr or the
  toolchain directories you need. Commands are killed after 30 minutes.
- Run `envtool check` to execute the full visible suite once (offline) and see counts. Iterate
  until the run is valid and most tests pass. Some failing tests are acceptable.
- Finish with `echo COMPLETE_TASK_AND_SUBMIT_FINAL_OUTPUT` once `envtool check` is good."""


# The source tree at one commit: a depth-1 fetch of that commit (GitHub serves any reachable
# commit), retried; a full clone only if that keeps failing. Full clones of large repositories
# through the session proxy broke off mid-transfer ("early EOF", 2026-11-13) and re-downloaded the
# whole history for every session; only the snapshot is ever used (`.git` is removed below).
SOURCE_FETCH = """fetch_src() {{ rm -rf /tmp/src && mkdir -p /tmp/src && cd /tmp/src && git init -q && git remote add origin {url} && git fetch --quiet --depth 1 origin {sha} && git checkout --quiet FETCH_HEAD; }}
clone_src() {{ cd / && rm -rf /tmp/src && git clone --quiet --no-checkout {url} /tmp/src && git -C /tmp/src checkout --quiet {sha}; }}
src_ok=0
for i in 1 2 3; do if fetch_src; then src_ok=1; break; fi; sleep $((i * 15)); done
if [ $src_ok = 0 ]; then for i in 1 2; do if clone_src; then src_ok=1; break; fi; sleep $((i * 30)); done; fi
[ $src_ok = 1 ] || {{ echo "source fetch failed: {url} {sha}" >&2; exit 1; }}
[ "$(git -C /tmp/src rev-parse HEAD)" = "{sha}" ] || {{ echo "source at the wrong commit" >&2; exit 1; }}"""


def _bootstrap(s: Session, repo: str, base: str, container_repo: str, image_name: str) -> None:
    """Evaluator interpreter, evaluator code, tools, and the source tree at the base commit."""
    bundle = ROOT / "resources" / "evaluator-bundle.tgz"
    s.put(bundle, "/tmp/evaluator-bundle.tgz")
    s.check(eol_apt_script(), timeout=300)
    d1_src_ok = False
    try:
        from ..prebuilt_delivery import helper_archive
        pbs_res = helper_archive("swesweep-python", {"steps": []})
        if pbs_res is not None:
            pbs_local, _ = pbs_res
            s.put(pbs_local, "/tmp/pbs-cached.tgz")
        src_step = f"git remote add origin https://github.com/{repo}.git && git fetch --quiet --depth 1 origin {base} && (git submodule update --init --recursive --quiet || true)"
        src_res = helper_archive("swesweep-src", {"steps": [("RUN", src_step)]})
        if src_res is not None:
            src_local, _ = src_res
            src_sha256 = hashlib.sha256(src_local.read_bytes()).hexdigest()
            s.put(src_local, "/tmp/__d1_src.tgz")
            s.check(
                f"echo {shlex.quote(src_sha256 + '  /tmp/__d1_src.tgz')} | sha256sum -c - >/dev/null && "
                f"rm -rf {shlex.quote(container_repo)} && mkdir -p {shlex.quote(container_repo)} && "
                f"tar -xzf /tmp/__d1_src.tgz -C {shlex.quote(container_repo)} && rm -f /tmp/__d1_src.tgz && "
                f"find {shlex.quote(container_repo)} -type d -exec chmod go+rx {{}} + && "
                f"find {shlex.quote(container_repo)} -type f -exec chmod go+rX {{}} +",
                900,
            )
            d1_src_ok = True
    except Exception:
        d1_src_ok = False
    src_block = "" if d1_src_ok else f"""rm -rf {shlex.quote(container_repo)}
{SOURCE_FETCH.format(url=f"https://github.com/{repo}.git", sha=base)}
cd /
git -C /tmp/src submodule update --init --recursive --depth 1 --quiet || git -C /tmp/src submodule update --init --recursive --quiet || true
find /tmp/src -name .git -prune -exec rm -rf {{}} +
cp -a /tmp/src {shlex.quote(container_repo)} && rm -rf /tmp/src"""
    script = f"""set -e
command -v git >/dev/null 2>&1 || (apt-get update -qq && apt-get install -y -qq git curl ca-certificates >/dev/null) || (apk add --no-cache git curl bash >/dev/null)
mkdir -p /env /opt/swesweep /opt/swesweep-eval
if [ -f /tmp/pbs-cached.tgz ] && echo "{PBS_SHA}  /tmp/pbs-cached.tgz" | sha256sum -c - >/dev/null 2>&1; then tar -xzf /tmp/pbs-cached.tgz -C /opt/swesweep; rm -f /tmp/pbs-cached.tgz; fi
for i in 1 2 3; do [ -x /opt/swesweep/python/bin/python3 ] && break; curl -fsSL --retry 3 --retry-delay 10 -o /tmp/pbs.tgz {shlex.quote(PBS_URL)} && echo "{PBS_SHA}  /tmp/pbs.tgz" | sha256sum -c - >/dev/null && tar -xzf /tmp/pbs.tgz -C /opt/swesweep; rm -f /tmp/pbs.tgz; [ -x /opt/swesweep/python/bin/python3 ] || sleep $((i * 15)); done
[ -x /opt/swesweep/python/bin/python3 ] || {{ echo "evaluator interpreter missing: python-build-standalone download failed" >&2; exit 1; }}
tar -xzf /tmp/evaluator-bundle.tgz -C /opt/swesweep-eval
install -m 0755 /opt/swesweep-eval/envtool.py /usr/local/bin/envtool
{src_block}
"""
    # Normally a few minutes; a run that hangs (stalled download) is cut off and tried once more.
    for attempt in (1, 2):
        r = s.run(script, timeout=1500)
        if r["rc"] == 0:
            return
        if attempt == 2:
            raise CCEError(f"remote command failed rc={r['rc']}: {r['stderr'][-600:] or r['stdout'][-600:]}")
        time.sleep(30)


def _git_snapshot(s: Session, container_repo: str, message: str, tag: str | None) -> None:
    # Recorded steps may leave a .git of their own (hooks, build scripts): the snapshot is always
    # one fresh commit of the whole tree, exactly as in the generated Dockerfile.
    tag_cmd = f" && git tag -f {tag}" if tag else ""
    # A process a recorded step left running can still be writing into that .git ("rm: cannot
    # remove '.git': Directory not empty", angular/angular 2026-11-15): try again, then move it
    # out of the tree (same file system, so the rename cannot fail the same way).
    clear = "{ rm -rf .git 2>/dev/null || { sleep 10; rm -rf .git 2>/dev/null; } || mv .git ../.paperpipe-stale-git-$$; }"
    s.check(f"cd {shlex.quote(container_repo)} && {clear} && git init -q && git config user.email v@x && git config user.name v && git add -A && git commit -q --allow-empty -m {shlex.quote(message)}{tag_cmd}", timeout=1800)


def _init_recipe(s: Session, container_repo: str, image_name: str, previous: dict | None) -> None:
    recipe = {"container_repo": container_repo, "image": image_name, "env": {}, "pre": [], "post": [], "suite": None}
    if previous:
        recipe.update({k: previous[k] for k in ("env", "pre", "post", "suite") if k in previous})
    with tempfile.NamedTemporaryFile("w", suffix=".json", delete=False) as f:
        json.dump(recipe, f)
        path = f.name
    s.put(path, "/env/recipe.json")
    pathlib.Path(path).unlink()
    if recipe.get("suite"):
        s.check("cd /env && /opt/swesweep/python/bin/python3 -c \"import json;r=json.load(open('recipe.json'));json.dump(r['suite'],open('bundle.json','w'))\"", 60)
    env_lines = "\n".join(f"export {k}={json.dumps(v)}" for k, v in recipe["env"].items())
    s.check(f"printf '%s\\n' {shlex.quote(env_lines)} > /env/env.sh", 60)


HOLD = "/tmp/__swesweep_source_hold"
NETWORK_ERROR = re.compile(r"Bad Gateway|Service Unavailable|Gateway Time-?out|ECONNRESET|ETIMEDOUT|ECONNREFUSED|EAI_AGAIN|ENOTFOUND|socket hang up|"
                           r"network timeout|i/o timeout|connection reset by peer|unexpected EOF|TLS handshake timeout|"
                           r"Could not resolve host|Connection (?:reset|refused|timed out)|Operation timed out|Failed to connect|"
                           r"Temporary failure in name resolution|early EOF|unexpected disconnect|Remote end closed|curl: \((?:6|7|18|28|35|52|56)\)|"
                           r"HTTP(?:/[0-9.]+)? (?:429|500|502|503|504)|error: RPC failed|ReadTimeout|ConnectTimeout|Network is unreachable|TLS handshake|"
                           # 2026-11-15 (babel/babel): yarn's download of a GitHub tarball broke off
                           r"unexpected end of file|ESOCKETTIMEDOUT|ERR_SOCKET_TIMEOUT|EPIPE|premature close|trouble with your network connection|"
                           # 2026-11-15 (agentUniverse): nltk's downloader; pip / requests read errors
                           r"Error downloading|Read timed out|Connection broken|IncompleteRead|Could not fetch URL", re.I)


def _replay(s: Session, recipe: dict, container_repo: str) -> dict[str, Any]:
    """Replay recorded steps in a fresh session in Dockerfile order; return per-step status.

    `pre` steps run while the source tree is moved away, exactly as in the generated Dockerfile
    where they precede `COPY` of the source; `post` steps run in the repository directory.
    """
    repo_q = shlex.quote(container_repo)
    for kind in ("pre", "post"):
        cwd = "/" if kind == "pre" else container_repo
        if kind == "pre" and recipe[kind]:
            s.check(f"rm -rf {HOLD} && mv {repo_q} {HOLD}", 600)
        try:
            for i, command in enumerate(recipe[kind]):
                # Session commands run under /bin/sh: keep the wrapper POSIX.
                step = f"cd {shlex.quote(cwd)} && . /env/env.sh && bash -c {shlex.quote(command)} > /tmp/__step.log 2>&1; rc=$?; tail -c 4000 /tmp/__step.log; exit $rc"
                # Recorded steps each finished within the agent's 30-minute command limit.
                r = s.run(step, timeout=2700)
                for backoff in (15, 30, 60):
                    if r["rc"] != 0 and (r["rc"] == 124 or NETWORK_ERROR.search(r["stdout"] + r["stderr"])):
                        time.sleep(backoff)
                        r = s.run(step, timeout=2700)
                    else:
                        break
                if r["rc"] != 0:
                    return {"ok": False, "failed_step": [kind, i, command], "output": (r["stdout"] + r["stderr"])[-4000:],
                            "note": "pre steps run before the source tree exists" if kind == "pre" else ""}
        finally:
            if kind == "pre" and recipe[kind]:
                s.check(f"if [ -d {HOLD} ]; then rm -rf {repo_q} && mv {HOLD} {repo_q}; fi", 600)
    return {"ok": True}


def choose_image(repo: str, base: dict[str, Any], hints: dict[str, str], folder: pathlib.Path) -> str:
    """Ask the model to pick one mirrored official image for this snapshot."""
    import asyncio

    menu = sorted(images.available())
    schema = {"type": "object", "properties": {"image": {"type": "string", "enum": menu}, "reason": {"type": "string"}}, "required": ["image", "reason"], "additionalProperties": False}
    text = "\n\n".join(f"### {name}\n{content[:4000]}" for name, content in hints.items())
    messages = [{"role": "system", "content": "Pick the official Docker base image that best matches a historical repository snapshot for building it and running its test suite. Prefer the toolchain version the snapshot declares or the version current at its commit date. If no listed image carries the project's main toolchain, pick the Debian-based image whose bundled language the build or test tooling needs most (the toolchain itself will be installed on top of it)."},
                {"role": "user", "content": f"Repository: {repo}\nSnapshot commit: {base['sha']} (commit time {time.strftime('%Y-%m-%d', time.gmtime(base['time']))})\nAvailable images: {', '.join(menu)}\n\nManifest files at the snapshot:\n{text}"}]
    response = model.run(model.complete(messages, folder, schema=schema, schema_name="image_choice", purpose="image_choice"))
    return json.loads(model.content(response))["image"]


def _agent_run_seconds(folder: pathlib.Path) -> float:
    """Wall time of one environment-agent run folder, also of a run that was cut off: from its
    first to its last model request / command (directory mtimes; no file contents read)."""
    stamps = []
    for sub in ("model", "commands"):
        d = folder / sub
        try:
            numbers = [int(n) for n in os.listdir(d) if n.isdigit()]
        except OSError:
            continue
        for n in {min(numbers), max(numbers)} if numbers else ():
            try:
                stamps.append(os.stat(d / str(n)).st_mtime)
            except OSError:
                pass
    try:
        stamps.append(os.stat(folder / "trajectory.json").st_mtime)
    except OSError:
        pass
    return max(stamps) - min(stamps) if len(stamps) >= 2 else 0.0


def agent_hours(base_dir: pathlib.Path) -> float:
    """Environment-agent hours spent on one base: every round, including runs started again after
    an interruption (`agent-<round>.rerun-<ns>`)."""
    try:
        runs = [pathlib.Path(e.path) for e in os.scandir(base_dir) if e.is_dir() and e.name.startswith("agent-")]
    except OSError:
        return 0.0
    return sum(_agent_run_seconds(r) for r in runs) / 3600


ROTATE = "rotate-session"


def rotate_due(s: Session) -> bool:
    """True when `s` is too close to its lifetime to start another item of a long loop.

    Loops over many items in one session (base R1/R2, migration shards, QC execution queues)
    check this before each item and return ROTATE; `build` then continues in a fresh session.
    """
    return s.remaining() < 60 * float(config().get("session_rotate_reserve_minutes", 120))


def note_session_expired(repo: str, error: str) -> None:
    path = repo_dir(repo) / "session-expired.json"
    events = read(path, {"events": []}) if path.exists() else {"events": []}
    events["events"].append({"at": time.time(), "error": error[-300:]})
    save(path, events)


def build(repo: str, base: dict[str, Any], hints: dict[str, str], previous: dict | None = None, within=None, runs: int | None = None,
          base_tests: pathlib.Path | None = None, slot_pool: str = "env") -> dict[str, Any]:
    """`_build` in as many sessions as the work needs.

    - A session lost mid-way (crash, out of memory: 2026-11-14) marks the repository
      (`session-lost.json`), so the second try runs at the retry size (4 CPU / 32 GiB: the OOM
      rule). A second loss propagates to the drive as before.
    - A session that reached its lifetime (`CCEExpired`, 2026-11-15) is no crash: the work goes
      on in a new session of the same size, up to `session_expiry_retries` times, recorded in
      `session-expired.json` (which does not change the session size).
    - `within` returns ROTATE when it stopped early because its session is close to the end of
      its lifetime (`rotate_due`); it is called again in a fresh session.
    Everything finished before is cached on disk (per-item results, recipes), so a new session
    only redoes what was in flight.
    """
    lost = expired = 0
    while True:
        again = {"rotate": False}

        def wrapped(s: Session, env_result: dict) -> None:
            if within(s, env_result) == ROTATE:
                again["rotate"] = True

        try:
            result = _build(repo, base, hints, previous, wrapped if within is not None else None, runs, base_tests, slot_pool)
        except CCEExpired as error:
            expired += 1
            if expired > int(config().get("session_expiry_retries", 3)):
                raise
            note_session_expired(repo, str(error))
            continue
        except CCEUnknown as error:
            if lost >= 1 or not session_lost(error):
                raise
            lost += 1
            note_session_lost(repo, str(error))
            continue
        if not again["rotate"]:
            return result


def _build(repo: str, base: dict[str, Any], hints: dict[str, str], previous: dict | None = None, within=None, runs: int | None = None,
           base_tests: pathlib.Path | None = None, slot_pool: str = "env") -> dict[str, Any]:
    """Build (or reuse) the environment; `within(session, env_result)` runs in the ready session.

    `runs` pristine visible-suite runs validate a new environment (base selection uses 1; the
    selected base gets its 10 runs in QC). `base_tests` overrides the stable-test file uploaded
    to a reused session. `slot_pool`: base selection uses `env`; migration, QC and the
    compatibility review use their own pool (`late`, 2026-11-13) so that repositories close to a
    task are never starved by the many repositories measuring candidate bases.
    """
    cfg = config()
    runs = runs or cfg.get("base_select_runs", 1)
    key_dir = repo_dir(repo) / "bases" / base["sha"]
    done = read(key_dir / "env.json", {}) if (key_dir / "env.json").exists() else {}
    if done.get("status") == "env_failed":
        return done
    if done.get("status") == "env_ready":
        if within is None:
            return done
        image = images.available()[done["image"]]
        with Session("env-reuse", image["ccr_ref"], *session_size(repo), minutes=cfg.get("env_session_minutes", 360), slot_pool=slot_pool) as s:
            _bootstrap(s, repo, base["sha"], done["container_repo"], done["image"])
            _init_recipe(s, done["container_repo"], done["image"], done["recipe"])
            replay = _replay(s, done["recipe"], done["container_repo"])
            if not replay["ok"]:
                raise CCEError(f"recorded environment no longer replays: {replay}")
            _git_snapshot(s, done["container_repo"], f"{repo.split('/')[1]} maxbug source", "baseline")
            s.put(base_tests or key_dir / "base_tests.json", "/env/base_tests.json")
            within(s, done)
        return done
    name = repo.split("/")[1]
    container_repo = "/" + name
    image_name = (previous or {}).get("image") or choose_image(repo, base, hints, key_dir / "llm" / "image")
    image = images.available()[image_name]
    attempts = []
    recipe = previous
    for round_no in range(cfg.get("env_repair_rounds", 3) + 1):
        need_agent = recipe is None or (attempts and not attempts[-1]["replay_ok"])
        if need_agent:
            # Time budget (2026-11-15): a run cut off by a restart or a lost session starts over in
            # a new folder and did not count as a round, so hard repositories rebuilt the same
            # environment for days (hashgraph-online/hol-guard: round 0 ran 13 times in 52 hours).
            # Every agent hour counts now, per base and per repository.
            base_hours = agent_hours(key_dir)
            repo_hours = sum(agent_hours(pathlib.Path(e.path)) for e in os.scandir(key_dir.parent) if e.is_dir())
            if base_hours >= float(cfg.get("env_agent_budget_hours", 12)) or repo_hours >= float(cfg.get("env_agent_repo_budget_hours", 18)):
                attempts.append({"round": round_no, "replay_ok": False, "failure": {"reason": "environment agent time budget used up",
                                                                                     "base_agent_hours": round(base_hours, 1), "repo_agent_hours": round(repo_hours, 1)}})
                break
            with Session(f"env-agent", image["ccr_ref"], *session_size(repo), minutes=cfg.get("env_session_minutes", 360), slot_pool=slot_pool) as s:
                _bootstrap(s, repo, base["sha"], container_repo, image_name)
                if recipe:
                    _init_recipe(s, container_repo, image_name, recipe)
                    replay = _replay(s, recipe, container_repo)
                else:
                    _init_recipe(s, container_repo, image_name, None)
                    replay = {"ok": True}
                _git_snapshot(s, container_repo, "pre-env snapshot", None)
                feedback = "" if not attempts else f"\nA previous recipe failed when replayed from scratch:\n{json.dumps(attempts[-1].get('failure'))[:6000]}\nFix the recipe (the recorded steps are already loaded; already-applied steps are in place)."
                task = (f"Repository {repo} is checked out at {container_repo} (commit {base['sha']}). Image: {image_name}.\n"
                        f"Make its full test suite runnable offline and declare it with envtool. Current recipe: `envtool show`.{feedback}")
                outcome = run_agent(s, key_dir / f"agent-{round_no}", container_repo, SYSTEM_EXTRA, task, cfg.get("env_agent_steps", 150), cfg.get("env_agent_wall_seconds", 10800))
                dirty = s.run(f"cd {shlex.quote(container_repo)} && git status --porcelain --untracked-files=no | head -20", 120)["stdout"].strip()
                recipe = json.loads(s.get_bytes("/env/recipe.json").decode())
                save(key_dir / f"recipe-{round_no}.json", {**recipe, "agent": outcome, "tracked_changes": dirty})
                if dirty:
                    attempts.append({"round": round_no, "replay_ok": False, "failure": {"reason": "tracked source files modified", "files": dirty}})
                    recipe = None
                    continue
                if not recipe.get("suite"):
                    attempts.append({"round": round_no, "replay_ok": False, "failure": {"reason": "no suite declared"}})
                    continue
        # Fresh replay + base runs x10.
        with Session("env-replay", image["ccr_ref"], *session_size(repo), minutes=cfg.get("env_session_minutes", 360), slot_pool=slot_pool) as s:
            _bootstrap(s, repo, base["sha"], container_repo, image_name)
            _init_recipe(s, container_repo, image_name, recipe)
            replay = _replay(s, recipe, container_repo)
            if not replay["ok"]:
                attempts.append({"round": round_no, "replay_ok": False, "failure": replay})
                continue
            _git_snapshot(s, container_repo, f"{name} maxbug source", "baseline")
            r = s.run(f"{DRIVER} base --runs {runs} --out /env/base_tests_full.json", timeout=cfg.get("base_runs_timeout", 6 * 3600))
            if r["rc"] != 0:
                attempts.append({"round": round_no, "replay_ok": False, "failure": {"reason": "driver base failed", "stderr": r["stderr"][-4000:]}})
                continue
            result_runs = s.get_json("/env/base_tests_full.json")
            if not result_runs.get("complete") or len(result_runs.get("passing", [])) < cfg.get("min_base_passing", 1):
                attempts.append({"round": round_no, "replay_ok": False, "failure": {"reason": "base runs incomplete or no stable passing tests", "runs": result_runs.get("runs"), "sample_failures": result_runs.get("sample_failures")}})
                continue
            result = {"status": "env_ready", "repo": repo, "base": base, "image": image_name, "image_ref": image, "recipe": recipe, "container_repo": container_repo,
                      "n_passing": len(result_runs["passing"]), "n_ignored": len(result_runs["ignored"]), "runs": result_runs["runs"], "attempts": attempts, "at": time.time()}
            save(key_dir / "base_tests.json", {"passing": result_runs["passing"], "ignored": result_runs["ignored"], "n_runs": runs})
            save(key_dir / "env.json", result)
            if within is not None:
                s.put(key_dir / "base_tests.json", "/env/base_tests.json")
                within(s, result)
            return result
    result = {"status": "env_failed", "repo": repo, "base": base, "image": image_name, "attempts": attempts, "at": time.time()}
    save(key_dir / "env.json", result)
    return result
