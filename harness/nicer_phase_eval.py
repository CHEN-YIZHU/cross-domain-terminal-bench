"""Run the matched mini-SWE cohort on an audited NICER phase task."""

import argparse
from concurrent.futures import ThreadPoolExecutor
import hashlib
import json
import os
from pathlib import Path
import shlex
import subprocess

from harness.fsspec_io_eval import MODELS, parse_trial
from harness.fsspec_miniswe import BASH_TIMEOUT, MAX_TOKENS, STEPS, WALL, MiniSWE
from harness.nicer_offline import GUARD, PROBE, ScienceRLE
from harness.nicer_phase import ROOT, TASK, task_fingerprint
from harness.v3.prepare import stage

SYSTEM = """You are a helpful assistant working in an isolated Bash terminal.
Build the scientific analysis requested in the task using the supplied data,
dependencies and public requirements. Verify your analysis on the supplied
observations. The terminal is offline. Return the requested artifact.
Every response must include a Bash tool call. When the work is complete, issue
the standalone command `echo COMPLETE_TASK_AND_SUBMIT_FINAL_OUTPUT`.
"""


class ScienceWorker:
    def __init__(self, environment):
        self.environment = environment

    async def exec(self, command, timeout_sec):
        worker = ("env -i HOME=/app PATH=/usr/local/bin:/usr/bin:/bin LANG=C.UTF-8 "
                  "PIP_NO_INDEX=1 OPENBLAS_NUM_THREADS=1 OMP_NUM_THREADS=1 "
                  f"python3 -I {GUARD} --worker-uid 65534 -- /bin/bash -c {shlex.quote(command)}")
        return await self.environment.exec(worker, cwd="/app", timeout_sec=timeout_sec)


class ScienceMiniSWE(MiniSWE):
    system_template = SYSTEM
    command_environment = ScienceWorker

    @staticmethod
    def name():
        return "offline-nicer-mini-swe"

    async def setup(self, environment):
        await super().setup(environment)
        setup = await environment.exec("chown 65534:65534 /app", timeout_sec=15)
        if setup.return_code:
            raise RuntimeError("Could not give the science worker write access")
        probe = "import os\nassert os.getuid() == 65534\n" + PROBE
        probe += '\nassert os.access("/app", os.W_OK)\nassert not os.path.exists("/tests/holdout")'
        result = await ScienceWorker(environment).exec("python3 -I -c " + shlex.quote(probe), timeout_sec=20)
        if result.return_code:
            raise RuntimeError("Offline science worker failed its setup probe")
        self.logs_dir.mkdir(parents=True, exist_ok=True)
        (self.logs_dir / "worker-probe.json").write_text(result.model_dump_json())


class ExtendedScienceRLE(ScienceRLE):
    @staticmethod
    def type():
        return "owned-extended-nicer-offline-rle"

    async def _call(self, action, *args):
        if action == "start" and "__verifier__" not in self.session_id:
            index = args.index("--minutes")
            args = (*args[:index + 1], "745", *args[index + 2:])
        return await super()._call(action, *args)


def evaluate(out, model):
    jobs = []
    needed = 2
    for wave in range(3):
        name = f"{model}-wave-{wave}"
        command = ["harbor", "run", "-p", f"tasks/{TASK}",
                   "-e", "harness.nicer_phase_eval:ExtendedScienceRLE",
                   "-a", "harness.nicer_phase_eval:ScienceMiniSWE", "-m", model,
                   "-k", str(needed), "-n", "1", "-r", "0", "-o", str(out), "--job-name", name,
                   "--agent-timeout-multiplier", "24.1"]
        print("Starting", name, flush=True)
        with (out / f"{name}.log").open("w") as log:
            exit_code = subprocess.run(command, cwd=ROOT, stdout=log, stderr=subprocess.STDOUT).returncode
        trials = [parse_trial(path, MODELS[model]) for path in sorted((out / name).glob("*/result.json"))]
        jobs.append({"name": name, "exit": exit_code, "model": model, "trials": trials})
        needed -= sum(trial["valid"] for trial in trials)
        print("Finished", name, [(trial["reward"], trial["exception"]) for trial in trials], flush=True)
        if needed == 0:
            break
    return jobs, needed == 0


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--prior-controls", required=True, type=Path)
    parser.add_argument("--out", required=True, type=Path)
    args = parser.parse_args()
    controls = json.loads(args.prior_controls.read_text())
    files = task_fingerprint()
    if not controls.get("complete") or controls.get("files") != files:
        raise SystemExit("A successful offline gate for the exact task is required")
    stage(Path(os.environ["V3_WHEELS"]).resolve(), online=False)
    os.environ.update(BENCH_V3="1", NICER_OFFLINE_RECEIPTS=str(args.out.resolve() / "session-receipts"))
    out = args.out.resolve()
    out.mkdir(parents=True, exist_ok=False)
    runtime = ["harness/fsspec_miniswe.py", "harness/fsspec_mini_gateway.py",
               "harness/nicer_phase_eval.py", "harness/nicer_offline.py",
               "harness/messages_agent.py", "harness/v3/prepare.py", "harness/v3/rle.py",
               "harness/v3/wheels.json", "tools/rle/owned_session.py",
               "tasks/fsspec-io-contracts/environment/network_guard.py"]
    summary = {"complete": False, "task": TASK, "models": MODELS, "task_files": files,
               "runtime_files": {name: hashlib.sha256((ROOT / name).read_bytes()).hexdigest() for name in runtime},
               "agent": "mini-SWE-agent 2.4.6", "budget": {"turns": STEPS, "wall_seconds": WALL,
                                                           "response_max_tokens": MAX_TOKENS,
                                                           "tool_timeout_seconds": BASH_TIMEOUT, "sdk_retries": 0}}
    summary_path = out / "summary.json"
    summary_path.write_text(json.dumps(summary, indent=2) + "\n")
    with ThreadPoolExecutor(max_workers=2) as executor:
        results = list(executor.map(lambda model: evaluate(out, model), MODELS))
    summary["jobs"] = [job for jobs, _ in results for job in jobs]
    summary["complete"] = all(complete for _, complete in results)
    summary_path.write_text(json.dumps(summary, indent=2) + "\n")
    return 0 if summary["complete"] else 2


if __name__ == "__main__":
    raise SystemExit(main())
