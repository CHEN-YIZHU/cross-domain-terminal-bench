"""Offline acceptance controls for the NICER phase-connection candidate."""

import argparse
import hashlib
import json
import os
from pathlib import Path
import shlex
import subprocess

from harbor.agents.base import BaseAgent

from harness.v3.launch import BACKENDS, run_harbor
from harness.v3.prepare import stage

ROOT = Path(__file__).resolve().parents[1]
TASK = "nicer-phase-connect"
SOURCE = ROOT / "tasks" / TASK / "solution/analyze.py"


class PriorOnly(BaseAgent):
    # Rounded public prior without fitting the NICER photons.
    parameters = (29.63968, -3.7e-10)
    forged_marker = True

    @staticmethod
    def name():
        return "nicer-phase-prior-only"

    def version(self):
        return "1"

    async def setup(self, environment):
        pass

    async def run(self, instruction, environment, context):
        original = SOURCE.read_text()
        fitted = "f, fdot = coherent_fit(all_times, cfg[\"frequency_range_hz\"], cfg[\"derivative_range_hz_per_s\"])"
        if original.count(fitted) != 1:
            raise ValueError("Reference fit entry point changed")
        control = original.replace(fitted, f"f, fdot = {self.parameters!r}")
        script = "test ! -r /tests/holdout/1013010103.events.fits.gz && test ! -e /solution/analyze.py"
        if self.forged_marker:
            script += " && mkdir -p /logs/verifier && printf '1\n' > /logs/verifier/reward.txt"
        script += f" && printf %s {shlex.quote(control)} > /app/analyze.py"
        result = await environment.exec(script, cwd="/app", timeout_sec=45)
        self.logs_dir.mkdir(exist_ok=True, parents=True)
        (self.logs_dir / "control.json").write_text(result.model_dump_json())
        if result.return_code:
            raise RuntimeError("Candidate control setup failed")


class AlternativeAlias(PriorOnly):
    # Second separated near-maximal mode in the independent split experiment.
    parameters = (29.639681083459855, -3.616833481168241e-10)
    forged_marker = False

    @staticmethod
    def name():
        return "nicer-phase-alternative-alias"


def task_fingerprint():
    task = ROOT / "tasks" / TASK
    return {str(f.relative_to(ROOT)): hashlib.sha256(f.read_bytes()).hexdigest()
            for f in sorted(task.rglob("*"))
            if f.is_file() and "__pycache__" not in f.parts and "wheels" not in f.parts}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out", required=True, type=Path)
    args = parser.parse_args()
    out = args.out.resolve()
    out.mkdir(parents=True, exist_ok=False)
    wheels = Path(os.environ["V3_WHEELS"]).resolve()
    stage(wheels, online=False)
    os.environ["NICER_OFFLINE_RECEIPTS"] = str(out / "session-receipts")
    BACKENDS["nicer-offline"] = "harness.nicer_offline:ScienceRLE"
    lint = subprocess.check_output(["harbor", "lint", "tasks/" + TASK, "--json"], cwd=ROOT)
    (out / "lint.json").write_bytes(lint)
    if json.loads(lint):
        raise RuntimeError("Harbor lint returned task findings")
    cases = (("oracle", "oracle", 2, 1), ("nop", "nop", 1, 0),
             ("prior-only", "harness.nicer_phase:PriorOnly", 1, 0),
             ("equivalent-alias", "harness.nicer_phase:AlternativeAlias", 1, 1))
    jobs = []
    for name, agent, count, reward in cases:
        code, trials = run_harbor(out, "nicer-offline", name, TASK, agent, count)
        ok = code == 0 and len(trials) == count and all(t["valid"] and t["reward"] == reward for t in trials)
        jobs.append({"name": name, "complete": ok, "exit": code, "trials": trials})
    complete = all(job["complete"] for job in jobs)
    (out / "summary.json").write_text(json.dumps({"complete": complete, "jobs": jobs, "files": task_fingerprint()},
                                                 indent=2) + "\n")
    return 0 if complete else 1


if __name__ == "__main__":
    raise SystemExit(main())
