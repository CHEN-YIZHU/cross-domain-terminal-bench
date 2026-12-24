"""Sample an additional Messages-compatible model on the frozen V3 tasks."""
import argparse
import asyncio
from concurrent.futures import ThreadPoolExecutor
import json
import os
from pathlib import Path

import httpx

from harness.messages_agent import SYSTEM, TOOL, completion, connection
from harness.v3.launch import TASKS, fingerprint, run_harbor
from harness.v3.prepare import stage
from harness.v3.summarize import trial


async def identity_probe(model):
    url, headers = connection()

    def log(event, **details):
        print(event, details.get("kind"), details.get("status"), flush=True)

    prompt = "Call the terminal tool with the command printf hello."
    payload = dict(model=model, max_tokens=160, tools=[TOOL], system=SYSTEM,
                   messages=[dict(role="user", content=prompt)])
    async with httpx.AsyncClient(timeout=30, trust_env=False) as client:
        served, usage, content, stop = await completion(client, url, headers, payload, log, 1)
    if served != model or stop != "tool_use" or not any(
            b["type"] == "tool_use" and b["name"] == "terminal" for b in content):
        raise RuntimeError("additional model did not expose the expected identity and tool protocol")
    return {"served": served, "usage": usage, "stop": stop, "native_tool_use": True}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--model", required=True)
    parser.add_argument("--anonymous-base-url")
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--repeats", type=int, default=2)
    args = parser.parse_args()
    if args.repeats < 1:
        parser.error("repeats must be positive")
    backend = os.getenv("BENCH_BACKEND", "rle")
    if backend != "rle":
        parser.error("the supplemental recorded workflow requires the configured RLE profile")
    if args.anonymous_base_url:
        os.environ.update(ANTHROPIC_BASE_URL=args.anonymous_base_url,
                          BENCH_KEY_ENV="V3_ANONYMOUS_ENDPOINT", V3_ANONYMOUS_ENDPOINT="anonymous")
        os.environ.pop("ANTHROPIC_CUSTOM_HEADERS", None)
    stage(Path(os.environ["V3_WHEELS"]), online=False)
    os.environ.update(BENCH_V3="1", BENCH_MAX_TOKENS="65536",
                      HARBOR_TELEMETRY="0", PYTHONDONTWRITEBYTECODE="1")
    freeze = json.loads(Path("research/v3/FREEZE.json").read_text())
    if fingerprint() != freeze["files"]:
        raise RuntimeError("task and runner files differ from the recorded freeze")
    actual = {
        "cpus": float(os.getenv("V3_RLE_CPU_REQUEST", "1")),
        "memory_mb": int(os.getenv("V3_RLE_MEMORY_REQUEST_MB", "4096")),
        "cpus_limit": float(os.getenv("V3_RLE_CPU_LIMIT", "4")),
        "memory_mb_limit": int(os.getenv("V3_RLE_MEMORY_LIMIT_MB", "16384")),
    }
    if freeze.get("rle_resources") != actual:
        raise RuntimeError("additional sampling must keep the frozen resource profile")
    out = args.out.resolve()
    out.mkdir(parents=True, exist_ok=False)
    result = asyncio.run(identity_probe(args.model))
    result["freeze"] = freeze["freeze"]
    (out / "identity-and-tool-probe.json").write_text(json.dumps(result, indent=2) + "\n")
    with ThreadPoolExecutor(max_workers=2) as pool:
        futures = [pool.submit(run_harbor, out, backend, task + "-supplement", task,
                               "harness.messages_agent:Terminal", args.repeats, args.model)
                   for task in TASKS]
        for future in futures:
            future.result()
    rows = [trial(p) for p in sorted(out.glob("*/*/result.json"))]
    (out / "samples.json").write_text(json.dumps(rows, indent=2) + "\n")
    if len(rows) != len(TASKS) * args.repeats or not all(r["model_trial_valid"] for r in rows):
        raise SystemExit(3)


if __name__ == "__main__":
    main()
