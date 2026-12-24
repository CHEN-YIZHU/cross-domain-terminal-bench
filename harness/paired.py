"""Run unattended controls for the selected D1 and D4 benchmark tasks."""

import argparse
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys

from harness.fsspec_io import checked_wheels
from harness.v3.launch import BACKENDS, run_harbor
from harness.v3.prepare import stage

ROOT = Path(__file__).resolve().parents[1]
FSSPEC = "fsspec-io-contracts"
NICER = "nicer-crab-timing"
BACKENDS["nicer-offline"] = "harness.nicer_offline:ScienceRLE"
BACKENDS["reviewer-docker"] = "harness.reviewer_docker:OfflineDocker"


def save(path, data):
    path.write_text(json.dumps(data, indent=2) + "\n")


def stage_docker(tasks):
    wheels = Path(os.environ.get("V3_WHEELS", ROOT / "vendor/v3-wheels")).resolve()
    if NICER in tasks:
        stage(wheels, online=False)
    for task in tasks:
        environment = ROOT / "tasks" / task / "environment"
        base = (environment / "Dockerfile").read_text().splitlines()[0].split()[1]
        probe = subprocess.run(["docker", "image", "inspect", base, "--format", "{{.Architecture}}"],
                               capture_output=True, text=True)
        if probe.returncode or probe.stdout.strip() != "amd64":
            raise RuntimeError(f"Preload the locked Linux/amd64 Docker base {base}. See README.md.")
        if task == FSSPEC:
            directory = Path(os.environ.get("FSSPEC_IO_WHEELS", ROOT / "vendor/fsspec-wheels")).resolve()
            source = list(checked_wheels(environment, directory))
        else:
            source = sorted((wheels / "science").glob("*.whl"))
        destination = environment / "wheels"
        destination.mkdir(exist_ok=True)
        if {p.name for p in destination.glob("*.whl")} - {p.name for p in source}:
            raise RuntimeError(f"Unexpected wheel in {destination}")
        for path in source:
            shutil.copyfile(path, destination / path.name)


def task_controls(out, task, backend):
    out.mkdir()
    if backend == "rle":
        wheels = Path(os.environ.get("V3_WHEELS", ROOT / "vendor/v3-wheels")).resolve()
        stage(wheels, online=False)
        os.environ["V3_WHEELS"] = str(wheels)
        os.environ["NICER_OFFLINE_RECEIPTS"] = str(out / "session-receipts")
    else:
        os.environ["TB_DOCKER_RECEIPTS"] = str(out.parent / "session-receipts")
    key = "nicer-offline" if backend == "rle" else "reviewer-docker"
    lint = subprocess.check_output(["harbor", "lint", "tasks/" + task, "--json"], cwd=ROOT)
    (out / "lint.json").write_bytes(lint)
    if json.loads(lint):
        raise RuntimeError(f"Harbor lint found issues in {task}")
    negative = ("partial", "harness.fsspec_io:IncompleteControl") if task == FSSPEC else (
        "audit", "harness.v3.controls:Control")
    results = []
    for name, agent, repeat, expected in (("oracle", "oracle", 2, 1), ("nop", "nop", 1, 0),
                                         (*negative, 1, 0)):
        rc, trials = run_harbor(out, key, name, task, agent, repeat)
        valid = rc == 0 and len(trials) == repeat and all(t["valid"] and t["reward"] == expected for t in trials)
        results.append({"name": name, "complete": valid, "exit": rc, "trials": trials})
    files = (*sorted((ROOT / "tasks" / task).rglob("*")),
             ROOT / "harness/nicer_offline.py", ROOT / "harness/paired.py", ROOT / "harness/reviewer_docker.py",
             ROOT / "harness/offline-compose.yaml",
             ROOT / "tasks/fsspec-io-contracts/environment/network_guard.py")
    data = {"complete": all(item["complete"] for item in results), "jobs": results, "backend": backend,
            "inputs_sha256": {str(p.relative_to(ROOT)): hashlib.sha256(p.read_bytes()).hexdigest()
                              for p in files if p.is_file() and "__pycache__" not in p.parts and "wheels" not in p.parts}}
    save(out / "summary.json", data)
    return data["complete"]


def software(out):
    result = subprocess.run([sys.executable, "-m", "harness.fsspec_io_eval", "--mode", "controls",
                             "--out", str(out)], cwd=ROOT)
    return result.returncode == 0 and json.loads((out / "summary.json").read_text())["complete"]


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out", type=Path)
    parser.add_argument("--task", choices=(FSSPEC, NICER), action="append")
    parser.add_argument("--backend", choices=("docker", "rle"), default=os.getenv("BENCH_BACKEND", "docker"))
    args = parser.parse_args()
    tasks = list(dict.fromkeys(args.task or (FSSPEC, NICER)))
    if args.backend == "docker":
        # Use the preloaded image without a BuildKit registry resolution step.
        os.environ.setdefault("DOCKER_BUILDKIT", "0")
        stage_docker(tasks)
    out = (args.out or ROOT / "runs" / datetime.now(timezone.utc).strftime("paired-%Y%m%dT%H%M%SZ")).resolve()
    out.mkdir(parents=True, exist_ok=False)
    states = {}
    with ThreadPoolExecutor(max_workers=len(tasks)) as executor:
        pending = {name: executor.submit(software, out / name) if name == FSSPEC and args.backend == "rle"
                   else executor.submit(task_controls, out / name, name, args.backend) for name in tasks}
        for name, future in pending.items():
            try:
                states[name] = {"complete": future.result(), "summary": name + "/summary.json"}
            except Exception as error:
                states[name] = {"complete": False, "exception": type(error).__name__}
                print(name, type(error).__name__, str(error), file=sys.stderr)
    complete = all(state["complete"] for state in states.values())
    save(out / "summary.json", {"complete": complete, "backend": args.backend, "tasks": states})
    print("Summary", out / "summary.json", flush=True)
    return 0 if complete else 1


if __name__ == "__main__":
    raise SystemExit(main())
