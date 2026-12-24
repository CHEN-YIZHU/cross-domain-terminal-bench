"""Check recorded terminal-agent runs without executing any candidate code."""
import hashlib
import json
import sys
from collections import Counter
from datetime import datetime
from pathlib import Path


def seconds(phase):
    end, start = (datetime.fromisoformat(phase[k]) for k in ("finished_at", "started_at"))
    return round((end-start).total_seconds(), 3)


def verify(folder):
    summary = json.loads((folder / "summary.json").read_text())
    for name, digest in summary["task_files"].items():
        assert hashlib.sha256(Path(name).read_bytes()).hexdigest() == digest, name
    assert json.loads((folder / "lint.json").read_text()) == []
    rows = {s["trial"]:s for s in summary["samples"]}
    assert len(rows) == len(summary["samples"])
    assert len(rows) == len(list(folder.glob("*/*/result.json")))
    counts = Counter()
    for trial, row in rows.items():
        job, task = row["job"], row["task"]
        d = folder / job / trial
        r = json.loads((d / "result.json").read_text())
        assert r["trial_name"] == trial and r["task_name"] == task
        assert r["agent_info"] == row["agent_info"]
        if job != "evaluated":
            assert row["valid"] and row["reward"] == int(job=="oracle")
        else:
            trace = [json.loads(s) for s in (d / "agent/observable.jsonl").read_text().splitlines()]
            assert trace[0]["event"] == "start" and trace[1]["event"] == "files"
            root = Path("tasks", task)
            assert (root / "instruction.md").read_text() == trace[0]["instruction"]
            base = root/"environment/app"
            public = {"/app/"+str(p.relative_to(base)):p.read_bytes().decode()
                      for p in base.rglob("*") if p.is_file() and "__pycache__" not in p.parts}
            assert trace[1]["changes"] == public
            model = trace[0]["model"]
            served = trace[0].get("served_model",model)
            assert r["agent_info"]["model_info"]["name"] == model
            assert r["agent_info"]["version"] == trace[0]["version"]
            replies = [x for x in trace if x["event"]=="assistant"]
            assert (replies or not row["valid"]) and all(x["model"]==served for x in replies)
            calls = [b["id"] for x in replies for b in x["content"] if b["type"]=="tool_use"]
            returned = [x["tool_use_id"] for x in trace if x["event"]=="terminal"]
            if row.get("error")=="AgentTimeoutError" and len(calls)>len(returned):
                assert calls[:len(returned)]==returned
                assert trace[-1]["event"]=="assistant"
                pending=[b["id"] for b in trace[-1]["content"] if b["type"]=="tool_use"]
                assert calls[len(returned):]==pending
            else:
                assert calls==returned
            usage = sum((Counter(x["usage"]) for x in replies),Counter())
            cached = usage["cache_read_input_tokens"]
            inp = usage["input_tokens"] + cached + usage["cache_creation_input_tokens"]
            tokens = (inp,cached,usage["output_tokens"])
            a = r["agent_result"] or {"n_input_tokens":0,"n_cache_tokens":0,"n_output_tokens":0,"cost_usd":None}
            assert tokens == (a["n_input_tokens"],a["n_cache_tokens"],a["n_output_tokens"])
            package = "inkbook" if task=="notebook-rebase" else "desk"
            latest = {}
            for event in trace:
                if event["event"]=="files":
                    latest.update(event["changes"])
            code = bytearray()
            src = d/"artifacts/app"/package
            for path in sorted(src.glob("*.py")):
                raw = path.read_bytes()
                assert latest["/app/"+package+"/"+path.name].encode() == raw
                code.extend(path.name.encode()+b"\0"+raw+b"\0")
            assert code or not row["valid"]
            if row["valid"]:
                assert not r["exception_info"] and trace[-1]["event"] == "finish"
                assert trace[-1]["turns"] == len(replies) and trace[-1]["tool_calls"] == len(calls)
                assert tokens[2] > 0 and trace[-1]["model"] == model
            elif row.get("error") == "AgentTimeoutError":
                # Validate the interrupted trace, never turn it into a valid score.
                assert r["exception_info"]["exception_type"] == row["error"]
                assert trace[-1]["event"] in {"files","assistant","terminal"}
                assert not any(e["event"] in ("finish","service_error") for e in trace)
                assert seconds(r["agent_execution"]) >= 1800
                assert summary["status"] == "failed"
            else:
                assert r["exception_info"] and trace[-1]["event"] == "service_error"
            print(json.dumps(dict(run=folder.name,trial=trial,model=served,valid=row["valid"],
                score=row["reward"] if row["valid"] else None,
                **({} if row["valid"] else dict(error=row.get("error"),raw_reward=row["reward"])),
                **(dict(pending_tool_calls=len(calls)-len(returned)) if len(calls)>len(returned) else {}),
                seconds=seconds(r),agent_seconds=seconds(r["agent_execution"]),
                turns=len(replies),calls=len(calls),input=inp,cache=cached,
                output=tokens[2],cost_usd=a["cost_usd"],sha256=hashlib.sha256(code).hexdigest())))
        if row["valid"] or row.get("error") == "AgentTimeoutError":
            assert r["reward_valid"] is True
            if row["valid"]:
                assert not r["exception_info"]
            assert r["verifier_environment_mode"] == "separate"
            value = int((d/"verifier/reward.txt").read_text())
            log = (d/"verifier/test-stdout.txt").read_text()
            assert value in (0,1) and log.startswith("PASS " if value else "FAIL ")
            assert row["reward"] == value == r["verifier_result"]["rewards"]["reward"]
            if row["valid"]:
                counts[task,job] += 1
    for task in ("notebook-rebase", "settlement-desk"):
        assert [counts[task,k] for k in ("oracle","nop","isolation")] == [5,1,1]
        if summary["status"]=="ok" and summary["frontier_status"]!="not configured":
            if task in summary.get("evaluated_tasks", ["notebook-rebase", "settlement-desk"]):
                assert counts[task,"evaluated"] >= 2
            else:
                assert counts[task,"evaluated"] == 0


if __name__ == "__main__":
    if not __debug__ or len(sys.argv)<2:
        raise SystemExit("Use python3 -I harness/verify_records.py RUN_DIR ...")
    for folder in sys.argv[1:]:
        verify(Path(folder))
