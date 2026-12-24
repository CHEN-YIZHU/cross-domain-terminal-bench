#!/opt/swesweep/python/bin/python3
"""Agent-facing environment tool, INSIDE a CCE session (task: make the repo's tests runnable).

Every environment change goes through this tool so it can be replayed into a Dockerfile:
  envtool pre  "<shell command>"   run as root in /, before the source is in place (the repository
                                   directory is moved away while it runs)
  envtool post "<shell command>"   run in the repository directory, after the source is in place
  envtool env KEY=VALUE            persistent environment variable (Dockerfile ENV)
  envtool suite '<json>'           test-suite declaration (official swesweep_eval sections)
  envtool suites                   list supported suite types and their parameters
  envtool check                    run the full visible suite once, offline, and summarize
  envtool show                     print the recorded recipe
"""
import inspect
import json
import os
import subprocess
import sys
from pathlib import Path

ENV_DIR = Path("/env")
RECIPE = ENV_DIR / "recipe.json"
SHARED = "/opt/swesweep-eval/shared"
PY = "/opt/swesweep/python/bin/python3"


def load():
    return json.loads(RECIPE.read_text())


def store(recipe):
    tmp = RECIPE.with_suffix(".tmp")
    tmp.write_text(json.dumps(recipe, indent=1))
    tmp.replace(RECIPE)
    lines = ["export %s=%s" % (k, json.dumps(v)) for k, v in recipe["env"].items()]
    (ENV_DIR / "env.sh").write_text("\n".join(lines) + "\n")


def run_step(kind, command):
    recipe = load()
    cwd = "/" if kind == "pre" else recipe["container_repo"]
    hold = "/tmp/__swesweep_source_hold"
    if kind == "pre":
        # `pre` steps run before the source tree exists (Dockerfile order): move it away.
        subprocess.run(["bash", "-c", "rm -rf %s && mv %s %s" % (hold, recipe["container_repo"], hold)], check=True)
    try:
        p = subprocess.run(["bash", "-c", ". /env/env.sh; " + command], cwd=cwd, capture_output=True, text=True, errors="replace")
    finally:
        if kind == "pre":
            subprocess.run(["bash", "-c", "if [ -d %s ]; then rm -rf %s && mv %s %s; fi" % (hold, recipe["container_repo"], hold, recipe["container_repo"])], check=True)
    out = (p.stdout + p.stderr)
    print(out[-6000:])
    if p.returncode == 0:
        recipe[kind].append(command)
        store(recipe)
        print("[envtool] recorded %s step #%d (rc=0)" % (kind, len(recipe[kind])))
    else:
        print("[envtool] NOT recorded: rc=%d. Fix the command and run it again through envtool." % p.returncode)
    return p.returncode


def suites():
    sys.path.insert(0, SHARED)
    from swesweep_eval.eval.suites.concrete import SUITE_TYPES
    for name, cls in sorted(SUITE_TYPES.items()):
        try:
            sig = str(inspect.signature(cls.__init__)).replace("(self, ", "(").replace("(self)", "()")
        except (TypeError, ValueError):
            sig = "(...)"
        doc = (inspect.getdoc(cls) or "").splitlines()[0:1]
        print("%-28s %s  %s" % (name, sig, doc[0] if doc else ""))


def set_suite(spec):
    data = json.loads(spec)
    recipe = load()
    bundle = {"container_repo": recipe["container_repo"], "build_jobs": data.pop("build_jobs", 8), "reproduction": data.get("reproduction", {}), "evaluation": data.get("evaluation", {})}
    sys.path.insert(0, SHARED)
    from swesweep_eval.eval.runner_config import load_eval_config
    config = load_eval_config(bundle["reproduction"], bundle["evaluation"], bundle["container_repo"])
    config.resolved_suite()
    (ENV_DIR / "bundle.json").write_text(json.dumps(bundle, indent=1))
    recipe["suite"] = bundle
    store(recipe)
    print("[envtool] suite recorded:", json.dumps(bundle)[:2000])


def check():
    if not (ENV_DIR / "bundle.json").exists():
        print("[envtool] declare the suite first: envtool suite '<json>'")
        return 2
    p = subprocess.run(["bash", "-c", ". /env/env.sh; exec %s /opt/swesweep-eval/driver.py base --runs 1 --out /env/check.json" % PY], capture_output=True, text=True, errors="replace")
    if p.returncode != 0:
        print(p.stdout[-3000:], p.stderr[-6000:])
        return p.returncode
    data = json.loads(Path("/env/check.json").read_text())
    run = data["runs"][0] if data.get("runs") else {}
    print(json.dumps({"valid": run.get("valid"), "timed_out": run.get("timed_out"), "n_total": run.get("n_total"), "n_passed": run.get("n_passed"), "seconds": run.get("seconds"),
                      "sample_failures": data.get("sample_failures", [])[:30], "output_tail": run.get("output_tail", "")[-3000:]}, indent=1))
    return 0


def main():
    if len(sys.argv) < 2:
        print(__doc__)
        return 2
    cmd, rest = sys.argv[1], sys.argv[2:]
    if cmd in ("pre", "post"):
        return run_step(cmd, " ".join(rest))
    if cmd == "env":
        recipe = load()
        for item in rest:
            k, _, v = item.partition("=")
            recipe["env"][k] = v
        store(recipe)
        print("[envtool] env:", recipe["env"])
        return 0
    if cmd == "suite":
        set_suite(" ".join(rest))
        return 0
    if cmd == "suites":
        suites()
        return 0
    if cmd == "check":
        return check()
    if cmd == "show":
        print(RECIPE.read_text())
        return 0
    print(__doc__)
    return 2


if __name__ == "__main__":
    sys.exit(main())
