"""S10 (paper B.9 "Compatibility of all bug instances within a repository", prompt E.3.3).

One agent per repository (mini-SWE-agent, DeepSeek) inspects the parentless base snapshot at
/repo and every selected test patch listed in /input/index.json, and reports pairs of tests that
require mutually exclusive behavior, quoting both patches. We verify that every bug id is
covered, then keep the largest compatible subset (maximum independent set of the conflict
graph). Conflicting bugs are dropped; the repository is not dropped.

Since 2026-11-15 the agent's step budget grows with the number of bugs, a third attempt gets a
larger one, and if no attempt covers every bug the largest set one attempt did review is kept
(the unreviewed bugs are dropped like conflicting ones).
"""
from __future__ import annotations

import hashlib
import json
import time
from typing import Any

from ..agent import run_agent
from ..cce import Session
from ..common import config, objhash, read, record_stage, repo_dir, save, stage_result
from ..official_prompts.official_prompts import messages as official_messages
from . import env as envstage
from .migrate import _put_text
from .qc import effective_items

RESPONSE_SCHEMA = {
    "type": "object",
    "properties": {
        "reviewed_bug_ids": {"type": "array", "items": {"type": "string"}},
        "conflicts": {"type": "array", "items": {"type": "object", "properties": {
            "bug_a": {"type": "string"}, "bug_b": {"type": "string"},
            "quote_a": {"type": "string"}, "quote_b": {"type": "string"},
            "explanation": {"type": "string"}},
            "required": ["bug_a", "bug_b", "quote_a", "quote_b", "explanation"], "additionalProperties": False}},
    },
    "required": ["reviewed_bug_ids", "conflicts"],
    "additionalProperties": False,
}


def subtask_id(task: str, gold: bytes, test: bytes) -> str:
    """Opaque id in the official style: `<task>-<12 hex>`."""
    digest = hashlib.sha256(gold + b"\0" + test).hexdigest()[:12]
    return f"{task}-{digest}"


def task_name(repo: str) -> str:
    owner, name = repo.split("/")
    return f"{owner}__{name}".lower().replace(".", "-")


def max_compatible(ids: list[str], conflicts: list[tuple[str, str]]) -> list[str]:
    """Largest subset with no conflicting pair (exact maximum independent set)."""
    adj: dict[str, set[str]] = {i: set() for i in ids}
    for a, b in conflicts:
        if a in adj and b in adj and a != b:
            adj[a].add(b)
            adj[b].add(a)

    def mis(nodes: frozenset[str]) -> frozenset[str]:
        free = frozenset(n for n in nodes if not (adj[n] & nodes))
        rest = nodes - free
        if not rest:
            return free
        v = max(rest, key=lambda n: (len(adj[n] & rest), n))
        without = mis(rest - {v})
        with_v = mis(rest - {v} - adj[v]) | {v}
        return free | (with_v if len(with_v) > len(without) else without)

    return sorted(mis(frozenset(ids)))


def run(repo: str) -> dict:
    cfg = config()
    out = repo_dir(repo)
    done = stage_result(repo, "compat")
    if done and done.get("status") in ("compat_done", "insufficient_after_qc", "compat_unverified"):
        return done
    qc = read(out / "qc.json")
    sha = qc["base"]
    min_bugs = cfg.get("min_bugs_per_task", 4)
    passed = set(qc.get("passed", []))
    items = [i for i in effective_items(repo) if i["pr"] in passed]
    if len(items) < min_bugs:
        return record_stage(repo, "compat", {"status": "insufficient_after_qc", "passed": len(items)}) and read(out / "compat.json")
    task = task_name(repo)
    for item in items:
        item["id"] = subtask_id(task, open(item["gold"], "rb").read(), open(item["test"], "rb").read())
    ids = [i["id"] for i in items]
    by_id = {i["id"]: i for i in items}
    szz = read(out / "szz-detail.json")
    base = next(b for b in szz["base_candidates"] if b["sha"] == sha)
    started = time.time()
    attempts: list[dict[str, Any]] = []
    response: dict[str, Any] | None = None
    group = out / "compat" / f"{sha[:12]}-{objhash(sorted(ids))[:12]}"  # one review per base and bug set
    # The agent reads every test patch, so its step budget grows with the number of bugs, and a
    # repeated attempt gets more (2026-11-15: qwen-code with 124 and assistant-ui with 159 bugs ran
    # out of the fixed 250 steps twice without writing a response and were dropped).
    n_bugs = len(ids)
    partial: list[dict[str, Any]] = []
    for attempt in range(cfg.get("compat_attempts", 3)):
        steps = min(int(cfg.get("compat_agent_steps_max", 1200)),
                    max(int(cfg.get("compat_agent_steps", 250)), int(cfg.get("compat_steps_per_bug", 3)) * n_bugs + 100) * (attempt + 1))
        wall = min(int(cfg.get("compat_agent_wall_max", 5 * 3600)),
                   max(int(cfg.get("compat_agent_wall_seconds", 7200)), int(cfg.get("compat_wall_per_bug_seconds", 60)) * n_bugs) * (attempt + 1))
        folder = group / f"attempt-{attempt}"
        if (folder / "response.json").exists():
            value = read(folder / "response.json")
        else:
            holder: dict[str, Any] = {}

            def within(s: Session, env_result: dict) -> None:
                repo_path = env_result["container_repo"]
                s.check(f"rm -rf /repo /input /output && mkdir -p /repo /input/tests /output && git -C {repo_path} archive baseline | tar -x -C /repo", 1800)
                index = {"bugs": [{"id": i, "test_patch": f"/input/tests/{i}.patch"} for i in ids]}
                for i in ids:
                    s.put(by_id[i]["test"], f"/input/tests/{i}.patch")
                _put_text(s, json.dumps(index, indent=1), "/input/index.json")
                rendered, receipt = official_messages("repository_compatibility", {"index_path": "/input/index.json", "response_schema": json.dumps(RESPONSE_SCHEMA, indent=1), "response_path": "/output/compat.json"})
                system, user = rendered[0]["content"], rendered[1]["content"]
                outcome = run_agent(s, folder / "agent", "/repo", system, user, steps, wall)
                exists = s.run("test -s /output/compat.json && echo yes || echo no", 60)["stdout"].strip() == "yes"
                holder["value"] = {"agent": outcome, "official_prompt_receipt": receipt,
                                   "response": json.loads(s.get_bytes("/output/compat.json").decode()) if exists else None}

            envstage.build(repo, base, szz.get("base_hints", {}).get(sha, {}), None, within=within, base_tests=out / "bases" / sha / "base_tests_final.json", slot_pool="late")
            value = holder.get("value", {"response": None})
            save(folder / "response.json", value)
        body = value.get("response") or {}
        reviewed = set(body.get("reviewed_bug_ids") or []) & set(ids)
        missing = sorted(set(ids) - reviewed)
        attempts.append({"attempt": attempt, "missing": missing, "has_response": bool(body), "steps": steps, "wall_seconds": wall})
        if body and not missing:
            response = body
            break
        if body and reviewed:
            partial.append({"attempt": attempt, "reviewed": sorted(reviewed), "body": body})
    unreviewed: list[str] = []
    if response is None and partial:
        # No attempt covered every bug: keep the bugs that one review covered together (the
        # largest such set) and drop the others, as conflicting bugs are dropped. Their mutual
        # compatibility was reviewed; the dropped ones were not.
        best = max(partial, key=lambda p: len(p["reviewed"]))
        if len(best["reviewed"]) >= min_bugs:
            response = best["body"]
            unreviewed = sorted(set(ids) - set(best["reviewed"]))
            ids = best["reviewed"]
    if response is None:
        return record_stage(repo, "compat", {"status": "compat_unverified", "attempts": attempts, "items": len(ids)}) and read(out / "compat.json")
    pairs, checked = [], []
    for c in response.get("conflicts") or []:
        a, b = c.get("bug_a"), c.get("bug_b")
        if a in by_id and b in by_id and a != b:
            ta = open(by_id[a]["test"], errors="replace").read()
            tb = open(by_id[b]["test"], errors="replace").read()
            checked.append({**c, "quote_a_found": (c.get("quote_a") or "").strip() in ta, "quote_b_found": (c.get("quote_b") or "").strip() in tb})
            pairs.append((a, b))
    keep = max_compatible(ids, pairs)
    selected = [{"id": i, "pr": by_id[i]["pr"]} for i in keep]
    status = "compat_done" if len(keep) >= min_bugs else "insufficient_after_qc"
    return record_stage(repo, "compat", {"status": status, "base": sha, "task": task, "items": len(ids) + len(unreviewed), "conflicts": checked,
                                         "dropped": sorted(set(ids) - set(keep)), "unreviewed_dropped": unreviewed, "selected": selected, "attempts": attempts,
                                         "wall_seconds": time.time() - started}) and read(out / "compat.json")
