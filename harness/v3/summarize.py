"""Join Harbor verdicts, file artifacts, and observable model trace events."""
import argparse
from collections import Counter
from datetime import datetime
from hashlib import sha256
import json
from pathlib import Path


def read(path):
    return json.loads(path.read_text())


def passed_checks(details):
    return {row["name"] for row in details["checks"]
            if row["group"] not in {"native", "submission"} and row["passed"] is True}


def passed_native(path):
    return {name for name, status in read(path).items() if status == "passed"}


def trial(path, cache_baseline=None):
    record = read(path)
    trace = path.parent / "agent/observable.jsonl"
    messages = [json.loads(line) for line in trace.read_text().splitlines()] if trace.exists() else []
    forms = Counter(x["event"] for x in messages)
    served = sorted({x["model"] for x in messages if x["event"] == "assistant"})
    start = next((x for x in messages if x["event"] == "start"), None)
    finish = next((x for x in reversed(messages) if x["event"] == "finish"), None)
    usage = Counter()
    for message in messages:
        if message["event"] == "assistant":
            usage.update(message["usage"])
    when = record.get("agent_execution") or {}
    def elapsed(window):
        if window.get("started_at") and window.get("finished_at"):
            return (datetime.fromisoformat(window["finished_at"].replace("Z", "+00:00")) -
                    datetime.fromisoformat(window["started_at"].replace("Z", "+00:00"))).total_seconds()
        return None
    detail = path.parent / "verifier/details.json"
    candidate = path.parent / "artifacts/app"
    error = (record.get("exception_info") or {}).get("exception_type")
    reward = ((record.get("verifier_result") or {}).get("rewards") or {}).get("reward")
    details = read(detail) if detail.exists() else {}
    groups = details.get("groups", {})
    wanted = start.get("served_model") if start is not None else None
    valid = not error and record.get("reward_valid") is True
    valid_model = valid and bool(finish) and served == [wanted]
    diagnostics = None
    if valid and details and record["task_name"] == "nicer-crab-timing":
        diagnostics = {
            "submission_present": "submission" not in groups,
            "checks_passed": len(passed_checks(details)),
            "checks_run": sum(row["group"] != "submission" for row in details["checks"]),
        }
    if valid and details and cache_baseline and record["task_name"] == "fsspec-cache-recovery":
        base_witnesses, base_native = cache_baseline
        candidate_native = detail.with_name("native.json")
        behavior = passed_checks(details)
        native = passed_native(candidate_native) if candidate_native.exists() else set()
        diagnostics = {
            "f2p_passed": len(behavior - base_witnesses),
            "hidden_p2p_passed": len(behavior & base_witnesses),
            "native_p2p_passed": len(native & base_native),
            "native_p2p_not_preserved": sorted(base_native - native),
        }
    return {
        "trial": path.parent.name, "job": path.parent.parent.name,
        "cohort": path.parent.parent.parent.name, "task": record["task_name"],
        "reward": reward if valid else None, "harbor_valid": valid,
        "model_trial_valid": valid_model, "served_models": served,
        "stop": finish.get("stop") if finish else None, "exception": error,
        "groups": groups, "trace_events": dict(forms), "agent_wall_seconds": elapsed(when),
        "diagnostics": diagnostics,
        "trial_wall_seconds": elapsed(record), "verifier_wall_seconds": elapsed(record.get("verifier") or {}),
        "started_at": record.get("started_at"), "finished_at": record.get("finished_at"),
        "usage": dict(usage), "cost_usd": (record.get("agent_result") or {}).get("cost_usd"),
        "artifacts": {str(p.relative_to(candidate)): sha256(p.read_bytes()).hexdigest()
                      for p in candidate.rglob("*.py") if p.is_file() and not p.is_symlink()},
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("runs", type=Path, nargs="+")
    parser.add_argument("--cache-nop", type=Path, help="Verifier details.json from a valid fsspec NOP run")
    args = parser.parse_args()
    paths = sorted(p for root in args.runs for p in root.rglob("result.json")
                   if (p.parent / "trial.log").is_file())
    baseline = None
    if args.cache_nop is not None:
        baseline = (passed_checks(read(args.cache_nop)),
                    passed_native(args.cache_nop.with_name("native.json")))
    print(json.dumps([trial(path, baseline) for path in paths], indent=2))


if __name__ == "__main__":
    main()
