"""Run unattended controls for the selected D1 and D4 benchmark tasks."""

import argparse
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys

from harness.v3.launch import BACKENDS, run_harbor
from harness.v3.prepare import stage

ROOT = Path(__file__).resolve().parents[1]
NICER = "nicer-crab-timing"


def save(path, data):
    path.write_text(json.dumps(data, indent=2) + "\n")


def science(out):
    out.mkdir()
    wheels = Path(os.environ.get("V3_WHEELS", ROOT / "vendor/v3-wheels")).resolve()
    stage(wheels, online=False)
    os.environ["V3_WHEELS"] = str(wheels)
    os.environ["NICER_OFFLINE_RECEIPTS"] = str(out / "session-receipts")
    BACKENDS["nicer-offline"] = "harness.nicer_offline:ScienceRLE"
    lint = subprocess.check_output(["harbor", "lint", "tasks/" + NICER, "--json"], cwd=ROOT)
    (out / "lint.json").write_bytes(lint)
    if json.loads(lint):
        raise RuntimeError("Harbor lint found NICER issues")
    results = []
    for name, agent, repeat, expected in (("oracle", "oracle", 2, 1), ("nop", "nop", 1, 0),
                                         ("audit", "harness.v3.controls:Control", 1, 0)):
        rc, trials = run_harbor(out, "nicer-offline", name, NICER, agent, repeat)
        valid = rc == 0 and len(trials) == repeat and all(t["valid"] and t["reward"] == expected for t in trials)
        results.append({"name": name, "complete": valid, "exit": rc, "trials": trials})
    files = (*sorted((ROOT / "tasks" / NICER).rglob("*")),
             ROOT / "harness/nicer_offline.py", ROOT / "harness/paired.py",
             ROOT / "tasks/fsspec-io-contracts/environment/network_guard.py")
    data = {"complete": all(item["complete"] for item in results), "jobs": results,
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
    parser.add_argument("--task", choices=("fsspec-io-contracts", NICER), action="append")
    args = parser.parse_args()
    out = (args.out or ROOT / "runs" / datetime.now(timezone.utc).strftime("paired-%Y%m%dT%H%M%SZ")).resolve()
    out.mkdir(parents=True, exist_ok=False)
    runners = {"fsspec-io-contracts": software, NICER: science}
    jobs = {name: runners[name] for name in args.task or runners}
    states = {}
    with ThreadPoolExecutor(max_workers=len(jobs)) as executor:
        pending = {name: executor.submit(run, out / name) for name, run in jobs.items()}
        for name, future in pending.items():
            try:
                states[name] = {"complete": future.result(), "summary": name + "/summary.json"}
            except Exception as error:
                states[name] = {"complete": False, "exception": type(error).__name__}
                print(name, type(error).__name__, str(error), file=sys.stderr)
    complete = all(state["complete"] for state in states.values())
    save(out / "summary.json", {"complete": complete, "tasks": states})
    print("Summary", out / "summary.json", flush=True)
    return 0 if complete else 1


if __name__ == "__main__":
    raise SystemExit(main())
