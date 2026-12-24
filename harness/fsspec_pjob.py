"""Package and submit only the original fsspec task to a dedicated Harbor PJob."""

import argparse
import asyncio
import hashlib
import json
import os
from pathlib import Path
import shutil
import sys

import yaml
from harbor.cli.remote.client import RemoteClient, RemoteClientSettings
from harbor.cli.remote.data import build_task_archive
from harbor.cli.remote.submit import build_passthrough_payload

from harness.fsspec_io import checked_wheels
from harness.fsspec_mini_gateway import SYSTEM
from harness.v3.rle import BASE_IMAGE

ROOT = Path(__file__).resolve().parents[1]
TASK = ROOT / "tasks/fsspec-io-contracts"
BUSINESS = "rle_code_ducc_online"
TOOL = "hb-cce-aboard"
MODELS = ("gpt-6.2-sol", "deepseek-v4.1-flash-1017")
SMOKE = """Run exactly this public setup check, report its result, and submit without editing any files:
Check that the current directory is /app and contains fsspec and .git. Check that
your UID is 65534, that new IPv4, IPv6 and Unix sockets raise PermissionError,
and that /solution/solve.sh and /tests/grade.py are absent and /logs/agent is
inaccessible. Check that there are
no credential variables by checking their names only. Do not print their values.
Finish using the mini-SWE-agent submission marker.
"""


def write(path, value):
    temp = path.with_suffix(".tmp")
    with temp.open("w", encoding="utf-8") as stream:
        json.dump(value, stream, indent=2)
        stream.write("\n")
    temp.replace(path)


def stage(destination, wheels, smoke):
    shutil.copytree(TASK, destination, ignore=shutil.ignore_patterns("__pycache__", "*.pyc"))
    preinstall = destination / "preinstall"
    preinstall.mkdir()
    files = ("setup.sh", "source.tar.gz", "network_guard.py", "collect.sh", "wheels.sha256")
    for directory in (preinstall / "bootstrap", destination / "tests/bootstrap"):
        (directory / "wheels").mkdir(parents=True)
        for name in files:
            shutil.copy2(TASK / "environment" / name, directory / name)
        for wheel in checked_wheels(TASK / "environment", wheels):
            shutil.copy2(wheel, directory / "wheels" / wheel.name)
    for name in ("fsspec_mini_gateway.py", "fsspec_pjob_runtime.py"):
        shutil.copy2(ROOT / "harness" / name, preinstall / name)
    (preinstall / "preinstall.sh").write_text("""#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$0")"
bash bootstrap/setup.sh
install -d -o root -g root -m 0700 /logs/agent /opt/fsspec-miniswe
install -m 0600 fsspec_mini_gateway.py fsspec_pjob_runtime.py /opt/fsspec-miniswe/
install -m 0600 mini.yaml /logs/agent/config.yaml
""")
    job_template = {"agent": {"system_template": SYSTEM, "instance_template": "{{task}}",
                               "step_limit": 1000, "wall_time_limit_seconds": 43200, "cost_limit": 0.0},
                    "environment": {"environment_class": "fsspec_pjob_runtime.CloudEnvironment",
                                    "cwd": "/app", "timeout": 120},
                    "model": {"model_class": "fsspec_pjob_runtime.CloudModel", "model_kwargs": {"max_tokens": 128000}}}
    if smoke:
        job_template["agent"]["step_limit"] = 5
        (destination / "instruction.md").write_text(SMOKE)
    (preinstall / "mini.yaml").write_text(yaml.safe_dump(job_template, sort_keys=False))
    spec = destination / "task.toml"
    spec.write_text(spec.read_text().replace('[environment]\n', f'[environment]\ndocker_image = "{BASE_IMAGE}"\n')
                    .replace("timeout_sec = 1800.0", "timeout_sec = 43260.0"))
    tests = destination / "tests/test.sh"
    tests.write_text(tests.read_text().replace("chmod 700 /logs/verifier",
                                               "bash /tests/bootstrap/setup.sh\nchmod 700 /logs/verifier"))
    return {str(p.relative_to(destination)): hashlib.sha256(p.read_bytes()).hexdigest()
            for p in sorted(destination.rglob("*")) if p.is_file()}


def job(name, task_set, model, gateway_url, count, owner):
    return {
        "job_name": name, "n_attempts": count, "n_concurrent_trials": 1, "retry": {"max_retries": 0},
        "agents": [{"name": "rle-mini-swe-agent", "model_name": "anthropic/" + model,
                    "env": {"PYTHONPATH": "/opt/fsspec-miniswe", "ANTHROPIC_BASE_URL": gateway_url,
                            "DEFAULT_ANTHROPIC_CHAT_MAX_TOKENS": "128000"},
                    "kwargs": {"version": "2.4.6-hook"}}],
        "environment": {"override_cpus": 1, "override_memory_mb": 4096,
                        "override_cpus_limit": 4, "override_memory_mb_limit": 16384,
                        "kwargs": {"tool_type": TOOL, "task_set": task_set, "source": owner,
                                   "rle_host": "https://rlenv.baidu-int.com"}},
        "verifier": {"disable": False},
        "artifacts": ["/logs/agent/fsspec-model-events.jsonl", "/logs/agent/fsspec-tool-events.jsonl",
                      "/logs/agent/fsspec-thought-signatures.jsonl", "/logs/artifacts/model.patch",
                      "/logs/verifier/details.json"],
    }


async def submit(args):
    task_set = args.out.name
    archive_root = args.out / "tasks/fsspec-io-contracts"
    args.out.mkdir(mode=0o700, exist_ok=False)
    frozen = stage(archive_root, Path(os.environ["FSSPEC_IO_WHEELS"]), args.smoke)
    write(args.out / "manifest.json", frozen)
    if args.prepare_only:
        return
    runtime = json.loads(Path(os.environ["V3_RLE_CREDENTIALS"]).read_text())
    rle_token = runtime["RLE_API_KEY"]
    if rle_token.partition(":")[0] != BUSINESS:
        raise ValueError("Authorized RLE business does not match this job")
    model_key = os.environ[os.environ.get("BENCH_KEY_ENV", "DUCC_AUTH_TOKEN")]
    bos_path = os.getenv("FSSPEC_BOS_CONFIG")
    bos = json.loads(Path(bos_path).read_text()) if bos_path else {}
    gateway = os.environ["ANTHROPIC_BASE_URL"]
    models = (args.model,) if args.model else MODELS
    count = 1 if args.smoke else args.attempts
    async with RemoteClient(RemoteClientSettings.from_options(
            base_url=os.environ["FSSPEC_HARBOR_REMOTE"], api_prefix="/api/v1", read_timeout_s=60,
            retries=0)) as client:
        receipt = {"phase": "register_intent", "task_set": task_set, "smoke": args.smoke, "jobs": {}}
        write(args.out / "receipt.json", receipt)
        data = await client.register_data({"business_id": BUSINESS, "tool_type": TOOL, "operator": runtime["owner"],
                                           "task_set": task_set, "tasks": [], "seal": False})
        data_id = data["data_id"]
        receipt.update(phase="registered", data_id=data_id)
        write(args.out / "receipt.json", receipt)
        await client.upload_data_archive(build_task_archive(archive_root), business_id=BUSINESS, task_set=task_set,
                                         task_name=archive_root.name, data_id=data_id, task_index=0)
        await client.seal_data(data_id, business_id=BUSINESS)
        receipt["phase"] = "sealed"
        write(args.out / "receipt.json", receipt)
        for model in models:
            job_path = args.out / (model + ".yaml")
            job_path.write_text(yaml.safe_dump(job(task_set + "-" + model, task_set, model, gateway, count,
                                                   runtime["owner"]),
                                               sort_keys=False))
            payload = build_passthrough_payload(
                config_path=job_path, file_mapping={"business_id": BUSINESS, "tool_type": TOOL,
                                                   "operator": runtime["owner"]},
                llm_proxy_api_key=model_key, rle_auth_token=rle_token, priority=None, business_id=BUSINESS,
                tool_type=TOOL, operator=runtime["owner"], data_id=data_id, worker_tasks_nums=64,
                n_concurrent_trials=1, index_range_values=None, harbor_worker_image=None,
                ignored_flags={}, worker_timeout_hours=14,
                bos_key=f"{bos['bucket']}/{task_set}" if bos else None,
                bos_access_key=bos.get("access_key"), bos_secret_key=bos.get("secret_key"),
                bos_endpoint=bos.get("endpoint"))
            receipt["jobs"][model] = {"phase": "submit_intent", "attempts": count}
            write(args.out / "receipt.json", receipt)
            result = await client.submit_pjob(payload)
            receipt["jobs"][model].update(phase="submitted", pjob_id=result["pjob_id"])
            write(args.out / "receipt.json", receipt)
        receipt["phase"] = "submitted"
        write(args.out / "receipt.json", receipt)


def main():
    os.umask(0o077)
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out", required=True, type=Path)
    parser.add_argument("--model", choices=MODELS)
    parser.add_argument("--attempts", type=int, choices=(1, 2), default=2)
    parser.add_argument("--smoke", action="store_true")
    parser.add_argument("--prepare-only", action="store_true")
    try:
        asyncio.run(submit(parser.parse_args()))
    except Exception as error:
        # Remote validation errors can echo authenticated request fields.
        print(type(error).__name__, getattr(error, "status_code", None), file=sys.stderr)
        raise SystemExit(1) from None


if __name__ == "__main__":
    main()
