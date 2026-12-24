"""Export the report's score tables from verifier records (no transcripts or credentials)."""

import argparse
import json
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SITE = ROOT / "report/site"
PILOT_IDS = ("sCaXujN", "pkZQCiB", "RpNJi2n")
LABELS = {"gpt-6.2-sol": "GPT-6.2 Sol", "gpt-6.1-sol": "GPT-6.1 Sol",
          "deepseek-v4.1-flash-1017": "DeepSeek 1017"}
SCIENCE_COHORTS = {
    "matched-v3-fixed": ("nicer-matched", "NICER · 同条件对照"),
    "matched-v3-oversub": ("nicer-later", "NICER · 后续 GPT-6.2 批次"),
    "matched-v3-primary": ("nicer-primary", "NICER · 初版排查"),
    "ernie-v3-supplement": ("nicer-ernie", "NICER · Ernie 补充"),
}


def read(path):
    return json.loads(path.read_text())


def elapsed(path):
    with path.open() as trace:
        for line in trace:
            event = json.loads(line)
            if event["event"] == "finish":
                return event["seconds"]
    raise ValueError("A scored trial needs a recorded normal agent finish")


def label(model):
    return LABELS.get(model, "Ernie 5.5 Flash" if model.lower().startswith("ernie") else model)


def software(trial, model, detail, seconds, note=""):
    return {"id": trial.split("__")[-1], "model": label(model), "reward": int(detail["reward"]),
            "passed": detail["f2p_passed"], "expected": detail["f2p_expected"],
            "p2p": detail["native_p2p_passed"] + detail["hidden_p2p_passed"],
            "p2pExpected": detail["native_p2p_expected"] + detail["hidden_p2p_expected"],
            "seconds": round(seconds) if seconds is not None else None, "groups": detail["groups"], "note": note}


def pilot_rows(directory, revised):
    trials = {p.parent.name.split("__")[-1]: p.parent for p in directory.glob("models/*/*/result.json")}
    rows = []
    for identifier in PILOT_IDS:
        path = trials[identifier]
        events = [json.loads(line) for line in (path / "agent/observable.jsonl").read_text().splitlines()]
        finished = next(event for event in events if event["event"] == "finish")
        served = {event["model"] for event in events if event["event"] == "assistant"}
        assert len(served) == 1 and read(path / "result.json")["reward_valid"]
        detail = read(path / "verifier/details.json")
        note = ""
        if identifier == "sCaXujN":
            note = f"旧版 F2P {detail['f2p_passed']}/39，表内为原补丁在修订版的复判"
            detail = read(revised)
        rows.append(software(identifier, served.pop(), detail, finished["seconds"], note))
    return rows


def science_rows():
    source = read(ROOT / "runs/evidence/v3/model-summary.json")
    results = {}
    for cohort, (key, title) in SCIENCE_COHORTS.items():
        saved = [row for row in source if row["task"] == "nicer-crab-timing" and row["cohort"] == cohort]
        rows = []
        for row in sorted(saved, key=lambda item: (item["served_models"], item["started_at"])):
            if not row["model_trial_valid"]:
                continue
            d = row["diagnostics"]
            rows.append({"id": row["trial"].split("__")[-1], "model": label(row["served_models"][0]),
                         "reward": int(row["reward"]), "passed": d["checks_passed"] if d["submission_present"] else None,
                         "expected": 18, "p2p": None, "p2pExpected": None, "groups": row["groups"],
                         "seconds": round(row["agent_wall_seconds"]),
                         "note": "" if d["submission_present"] else "未交付，未执行科学检查"})
        invalid = sum(not row["model_trial_valid"] for row in saved)
        if cohort == "matched-v3-oversub":
            invalid += sum(row["cohort"] == "matched-v3-oversub-recovery" and not row["model_trial_valid"]
                           and row["task"] == "nicer-crab-timing" for row in source)
        results[key] = {"title": title, "rows": rows, "invalid": invalid, "software": False}
    phase = read(ROOT / "runs/evidence/nicer-phase-controls/model-checkpoint.json")
    phase_rows = [{"id": row["trial"].split("__")[-1], "model": label(row["model"]),
                   "reward": row["reward"], "passed": row["checks_passed"] if row["submitted"] else None,
                   "expected": 39, "groups": row["groups"], "seconds": round(row["seconds"]),
                   "note": "" if row["submitted"] else "未交付，未执行科学检查"}
                  for row in phase["runs"]]
    results["nicer-phase"] = {"title": "NICER · 多观测候选 mini-SWE", "rows": phase_rows,
                              "invalid": len(phase["infrastructure_failures"]),
                              "complete": phase["batch_complete"], "software": False}
    return results


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--pilot", type=Path, required=True)
    parser.add_argument("--regrade", type=Path, required=True)
    parser.add_argument("--matched", type=Path, help="Final mini-SWE-agent summary.json")
    args = parser.parse_args()
    groups = science_rows()
    groups["fsspec-pilot"] = {"title": "fsspec · 64 轮预算基线", "rows": pilot_rows(args.pilot, args.regrade),
                             "invalid": 2, "software": True}
    rows = []
    invalid = 0
    complete = False
    if args.matched:
        summary = read(args.matched)
        assert summary["profile"] == "miniswe" and summary["mode"] == "model"
        complete = summary["complete"]
        for job in summary["jobs"]:
            for trial in job["trials"]:
                if trial["valid"]:
                    trace = args.matched.parent / job["name"] / trial["trial"] / "agent/observable.jsonl"
                    seconds = trial.get("agent_wall_seconds")
                    metadata = (trial.get("agent_result") or {}).get("metadata") or {}
                    stop = metadata.get("stop")
                    note = "已用尽 1,000 步预算" if stop == "LimitsExceeded" else ""
                    rows.append(software(trial["trial"], trial["served_models"][0], trial["details"],
                                         elapsed(trace) if seconds is None else seconds, note))
                else:
                    invalid += 1
    groups["fsspec-matched"] = {"title": "fsspec · mini-SWE-agent", "rows": rows, "invalid": invalid, "software": True}
    (SITE / "data.js").write_text("window.benchmarkData = " + json.dumps(
        {"matchedComplete": complete, "cohorts": groups}, ensure_ascii=False, indent=2) + ";\n")


if __name__ == "__main__":
    main()
