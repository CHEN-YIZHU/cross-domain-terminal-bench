"""S8 (paper B.5): rebase candidates whose patches do not apply at the selected base.

mini-SWE-agent starts in the base environment with the repository at the base commit and
receives the original gold fix, the original test patch and the issue text; it writes a rebased
gold fix and a rebased test patch. Repaired candidates are checked again for R1 and R2 with the
official grader helpers (`driver.py repro`). Every rebased candidate that reproduces is then
compared against the original patches by two independent DeepSeek reviews; both must accept
(the paper uses a three-model panel with unanimous acceptance). The paper publishes no rebasing
prompt, so the agent instructions below are a local adaptation of the B.5 description.
"""
from __future__ import annotations

import asyncio
import concurrent.futures
import json
import pathlib
import shlex
import tempfile
import time
from typing import Any

from .. import model
from ..agent import run_agent
from ..cce import Session
from ..common import config, note_early_stop, read, record_stage, repo_dir, save, stage_result, write_text
from ..remote import scan_remote
from . import env as envstage

RULES = """You port a historical bug fix and its regression tests to an OLDER snapshot of the same repository.
The repository at {repo} is that older snapshot: a git repository whose only commit is tagged `baseline`.
Inputs in {work}:
  original_gold.diff  the upstream bug fix (non-test source files)
  original_test.diff  the upstream test changes (test files)
  issue.md            the issue / pull request text (context only)
  apply_check.txt     which of the two patches applies to this snapshot as-is
Produce two unified diffs relative to the repository root, with git-style a/ b/ paths:
  {work}/gold.diff    the fix, ported to this snapshot
  {work}/test.diff    the tests, ported to this snapshot
Rules:
- Keep both patches functionally identical to the originals: fix the same defect in the same way
  and keep the same test cases, inputs and expected values. Adapt only what the older code
  requires: moved lines, different surrounding code, renamed identifiers or changed signatures,
  context that does not exist yet. Drop a hunk only when it is unrelated to the bug and cannot
  be ported.
- gold.diff may touch only non-test source files; test.diff may touch only test files, the same
  kinds of files as in the originals. A patch that already applies must be copied unchanged.
- Do not add features, refactor, or weaken or remove assertions.
- Verify from the repository root on a clean tree (`git reset --hard baseline && git clean -fdq`):
  `git apply --check {work}/gold.diff` and `git apply --check {work}/test.diff` must succeed.
  If the tests can be run, the ported tests should fail without the fix and pass with it.
- Leave the working tree clean when you finish: `git reset --hard baseline && git clean -fdq`.
- If the snapshot differs so much that the patches cannot be ported while staying functionally
  equivalent (for example the buggy code does not exist yet), write a one-line reason to
  {work}/FAILED and do not write the diffs.
- Finish with `echo COMPLETE_TASK_AND_SUBMIT_FINAL_OUTPUT` as a command by itself."""

EQUIV_SYSTEM = """You compare a rebased patch pair against the original upstream patch pair for the same bug.
The rebased pair was adapted so that it applies to an older snapshot of the repository.
Accept only when BOTH hold:
1. The rebased gold fix repairs the same defect in the same way as the original gold fix.
   Acceptable differences: hunk positions, surrounding context, identifier or signature
   adaptations required by the older code, and dropped changes that are unrelated to the bug.
2. The rebased test patch still exercises that same defect: the same test cases with the same
   inputs and expected values. Tests that were weakened, removed, or replaced by tests of other
   behavior are not acceptable.
Reject when the rebased patches repair a different or only partial defect, add behavior that
the original does not have, or test something else."""

EQUIV_SCHEMA = {
    "type": "object",
    "properties": {
        "same_defect_repaired": {"type": "boolean"},
        "still_exercised_by_tests": {"type": "boolean"},
        "accept": {"type": "boolean"},
        "rationale": {"type": "string"},
    },
    "required": ["same_defect_repaired", "still_exercised_by_tests", "accept", "rationale"],
    "additionalProperties": False,
}


def issue_text(cand: dict[str, Any], limit: int = 30000) -> str:
    """Pull request + linked issue text from the candidate record (context for agents/reviews)."""
    pr = cand.get("pr_text") or {}
    parts = [f"Pull request #{pr.get('number', cand.get('pr'))}: {pr.get('title') or ''}\n{pr.get('body') or ''}".strip()]
    for issue in cand.get("issues") or []:
        parts.append(f"Issue #{issue.get('number')}: {issue.get('title') or ''}\n{issue.get('body') or ''}".strip())
    text = "\n\n".join(parts)
    return text if len(text) <= limit else text[:limit] + "\n[truncated]"


def split_check(text: str, kind: str) -> list[str]:
    """Files of a rebased patch whose path class does not match `kind` ("source" or "test")."""
    bad = []
    for a, b, _ in scan_remote.split_patch(text):
        path = b if b != "/dev/null" else a
        if scan_remote.classify(path) != kind:
            bad.append(path)
    return bad


def _put_text(s: Session, text: str, remote: str) -> None:
    with tempfile.NamedTemporaryFile("w", suffix=".txt", delete=False, errors="surrogateescape") as f:
        f.write(text)
        local = f.name
    s.put(local, remote)
    pathlib.Path(local).unlink()


def _rebase_one(s: Session, repo: str, sha: str, container_repo: str, pr: int, r2: dict[str, Any], cfg: dict[str, Any]) -> dict[str, Any]:
    out = repo_dir(repo)
    folder = out / "bases" / sha / "rebase" / str(pr)
    work = f"/rebase/{pr}"
    cand = read(out / "candidates" / f"{pr}.json")
    gold = (out / "patches" / f"{pr}.gold.diff").read_text(errors="surrogateescape")
    test = (out / "patches" / f"{pr}.test.diff").read_text(errors="surrogateescape")
    s.check(f"rm -rf {work} && mkdir -p {work} && cd {shlex.quote(container_repo)} && git reset --hard baseline -q && git clean -fdq", 300)
    _put_text(s, gold, f"{work}/original_gold.diff")
    _put_text(s, test, f"{work}/original_test.diff")
    _put_text(s, issue_text(cand), f"{work}/issue.md")
    _put_text(s, f"original_gold.diff applies as-is: {bool(r2.get('gold_applies'))}\noriginal_test.diff applies as-is: {bool(r2.get('test_applies'))}\n", f"{work}/apply_check.txt")
    task = (f"Port the bug fix and its tests for pull request #{pr} of {repo} to the snapshot at {container_repo}. "
            f"The inputs are in {work}; follow the rules in the system message.")
    outcome = run_agent(s, folder / "agent", container_repo, RULES.format(repo=container_repo, work=work), task,
                        cfg.get("rebase_agent_steps", 80), cfg.get("rebase_agent_wall_seconds", 2700))
    listing = s.run(f"cd {work} && ls -1 && (test -f FAILED && head -c 2000 FAILED || true)", 120)["stdout"]
    files = set(listing.split())
    result: dict[str, Any] = {"pr": pr, "agent": outcome}
    s.run(f"cd {shlex.quote(container_repo)} && git reset --hard baseline -q && git clean -fdq", 300)
    if "FAILED" in files:
        return {**result, "status": "agent_gave_up", "reason": listing.split("FAILED", 1)[-1].strip()[-2000:]}
    if not {"gold.diff", "test.diff"} <= files:
        return {**result, "status": "no_rebased_patches"}
    new_gold = s.get_bytes(f"{work}/gold.diff").decode("utf-8", "surrogateescape")
    new_test = s.get_bytes(f"{work}/test.diff").decode("utf-8", "surrogateescape")
    write_text(folder / "gold.diff", new_gold)
    write_text(folder / "test.diff", new_test)
    if not scan_remote.split_patch(new_gold) or not scan_remote.split_patch(new_test):
        return {**result, "status": "empty_rebased_patch"}
    misplaced = {"gold": split_check(new_gold, "source"), "test": split_check(new_test, "test")}
    if misplaced["gold"] or misplaced["test"]:
        return {**result, "status": "rebased_patch_wrong_file_kind", "misplaced": misplaced}
    spec = {"id": f"{repo.split('/')[1]}-{pr}", "gold_patch": f"{work}/gold.diff", "test_patch": f"{work}/test.diff"}
    _put_text(s, json.dumps(spec), f"{work}/item.json")
    r = s.run(f"{envstage.DRIVER} repro --item {work}/item.json --out {work}/repro.json", timeout=cfg.get("repro_timeout", 7200))
    if r["rc"] != 0:
        return {**result, "status": "driver_error", "stderr": r["stderr"][-3000:]}
    repro = s.get_json(f"{work}/repro.json")
    return {**result, "status": "rebased_" + repro.get("status", "unknown"), "repro": repro,
            "gold_changed": new_gold != gold, "test_changed": new_test != test,
            "changed_lines_identical": {"gold": scan_remote.fingerprint([x for _, _, x in scan_remote.split_patch(new_gold)]) == scan_remote.fingerprint([x for _, _, x in scan_remote.split_patch(gold)]),
                                        "test": scan_remote.fingerprint([x for _, _, x in scan_remote.split_patch(new_test)]) == scan_remote.fingerprint([x for _, _, x in scan_remote.split_patch(test)])}}


async def _equivalence(repo: str, sha: str, pr: int) -> dict[str, Any]:
    out = repo_dir(repo)
    folder = out / "bases" / sha / "rebase" / str(pr)
    cand = read(out / "candidates" / f"{pr}.json")
    original = {k: (out / "patches" / f"{pr}.{k}.diff").read_text(errors="replace") for k in ("gold", "test")}
    rebased = {k: (folder / f"{k}.diff").read_text(errors="replace") for k in ("gold", "test")}
    user = (f"<issue_text>\n{issue_text(cand)}\n</issue_text>\n"
            f"<original_gold_patch>\n{original['gold'][:60000]}\n</original_gold_patch>\n<rebased_gold_patch>\n{rebased['gold'][:60000]}\n</rebased_gold_patch>\n"
            f"<original_test_patch>\n{original['test'][:60000]}\n</original_test_patch>\n<rebased_test_patch>\n{rebased['test'][:60000]}\n</rebased_test_patch>\n"
            "Decide whether the rebased pair is equivalent to the original pair as defined above.")
    messages = [{"role": "system", "content": EQUIV_SYSTEM}, {"role": "user", "content": user}]
    votes = []
    for sample in ("a", "b"):
        vote, info = await model.complete_json(messages, folder / "equivalence" / sample, schema=EQUIV_SCHEMA, schema_name="rebase_equivalence", purpose="rebase_equivalence", independent_id=sample)
        if vote is None:  # no usable verdict: the rebased pair is not accepted
            vote = {"accept": False, "same_defect_repaired": False, "still_exercised_by_tests": False, "invalid_model_output": info}
        elif info["invalid"]:
            vote = {**vote, "resampled": info}
        votes.append(vote)
    accept = all(v.get("accept") and v.get("same_defect_repaired") and v.get("still_exercised_by_tests") for v in votes)
    return {"pr": pr, "accept": accept, "votes": votes}


def _shards(items: list[int], n: int) -> list[list[int]]:
    n = max(1, min(n, len(items)))
    return [items[i::n] for i in range(n)]


def run(repo: str) -> dict:
    cfg = config()
    out = repo_dir(repo)
    done = stage_result(repo, "migrate")
    if done and done.get("status") in ("migrated", "insufficient_upper_bound", "insufficient_after_prescreen", "no_base"):
        return done
    bases = read(out / "bases.json")
    sel = bases.get("selected") or {}
    if not sel.get("sha"):
        return record_stage(repo, "migrate", {"status": "no_base"}) and read(out / "migrate.json")
    sha = sel["sha"]
    szz = read(out / "szz-detail.json")
    base = next(b for b in szz["base_candidates"] if b["sha"] == sha)
    env = read(out / "bases" / sha / "env.json")
    r2 = {int(p.stem): read(p) for p in (out / "bases" / sha / "r2").glob("*.json")}
    reproduced = sorted(n for n, v in r2.items() if v.get("status") == "reproduced")
    todo = sorted(n for n, v in r2.items() if v.get("status") == "r1_failed")
    started = time.time()
    if len(reproduced) + len(todo) < cfg.get("min_bugs_per_task", 4):
        return record_stage(repo, "migrate", {"status": "insufficient_upper_bound", "base": sha, "reproduced": reproduced, "r1_failed": todo}) and read(out / "migrate.json")
    results: dict[int, dict[str, Any]] = {}
    pending = []
    for n in todo:
        path = out / "bases" / sha / "rebase" / str(n) / "result.json"
        if path.exists():
            results[n] = read(path)
        else:
            pending.append(n)
    # Rubric pre-screen (`rebase_prescreen`, user decision 2026-11-15): the 4 official rubrics
    # (8 verdicts, unanimous, asked in two rounds) on the original patches before a rebase agent
    # runs; a bug they reject would have to pass the same rubrics after rebasing, which QC still
    # checks on the rebased patches. Replay of 150 migrated bugs: 49% of the migrations skipped,
    # 12% of the bugs that pass after migration lost (about 3% of all bugs). Only bugs not yet
    # migrated are screened: finished migrations are kept.
    prescreen: dict[str, Any] | None = None
    if cfg.get("rebase_prescreen") and pending:
        from . import qc  # imported here: qc imports this module

        async def screen():
            sem = asyncio.Semaphore(cfg.get("model_concurrency", 16))
            items = [{"pr": n, "gold": str(out / "patches" / f"{n}.gold.diff"), "test": str(out / "patches" / f"{n}.test.diff")} for n in pending]
            return await asyncio.gather(*(qc._rubrics(repo, i, sem, kind="rubrics-original") for i in items))

        verdicts = model.run(screen())
        keep = sorted(v["pr"] for v in verdicts if v["accept"])
        prescreen = {"checked": len(pending), "kept": len(keep), "skipped": sorted(set(pending) - set(keep)), "already_migrated": len(results),
                     "rejected_by": {n: sum(1 for v in verdicts if n in v["rejected_by"]) for n in sorted({n for v in verdicts for n in v["rejected_by"]})}}
        pending = keep
        todo = sorted(set(results) | set(keep))
        # The QC cut-off (`min_items_for_qc`) counts reproduced originals plus equivalent rebased
        # bugs; if even every remaining migration succeeded the repository could not reach it,
        # no migration is run.
        possible = len(reproduced) + sum(1 for v in results.values() if v.get("status") == "rebased_reproduced") + len(keep)
        cutoff = max(int(cfg.get("min_bugs_per_task", 4)), int(cfg.get("min_items_for_qc", 4)))
        if possible < cutoff:
            note_early_stop(repo, "migrate", {"after": "prescreen", "possible": possible, "cutoff": cutoff, "prescreen": prescreen})
            return record_stage(repo, "migrate", {"status": "insufficient_after_prescreen", "base": sha, "reproduced": reproduced, "possible": possible,
                                                  "cutoff": cutoff, "prescreen": prescreen, "wall_seconds": time.time() - started}) and read(out / "migrate.json")

    def shard(prs: list[int]) -> None:
        def within(s: Session, env_result: dict):
            s.check("mkdir -p /rebase", 60)
            for n in prs:
                if n in results:
                    continue  # done in an earlier session of this shard
                if envstage.rotate_due(s):
                    return envstage.ROTATE  # continue in a fresh session (session lifetime)
                value = _rebase_one(s, repo, sha, env_result["container_repo"], n, r2[n], cfg)
                save(out / "bases" / sha / "rebase" / str(n) / "result.json", value)
                results[n] = value

        envstage.build(repo, base, szz.get("base_hints", {}).get(sha, {}), None, within=within, slot_pool="late")

    if pending:
        with concurrent.futures.ThreadPoolExecutor(max_workers=cfg.get("migrate_sessions", 4)) as pool:
            for future in [pool.submit(shard, chunk) for chunk in _shards(pending, cfg.get("migrate_sessions", 4))]:
                future.result()
    rebased_ok = sorted(n for n, v in results.items() if v.get("status") == "rebased_reproduced")

    async def review():
        sem = asyncio.Semaphore(cfg.get("model_concurrency", 16))

        async def one(n):
            path = out / "bases" / sha / "rebase" / str(n) / "equivalence.json"
            if path.exists():
                return read(path)
            async with sem:
                value = await _equivalence(repo, sha, n)
            save(path, value)
            return value

        return await asyncio.gather(*(one(n) for n in rebased_ok))

    reviews = model.run(review()) if rebased_ok else []
    equivalent = sorted(v["pr"] for v in reviews if v["accept"])
    counts: dict[str, int] = {}
    for v in results.values():
        counts[v.get("status", "?")] = counts.get(v.get("status", "?"), 0) + 1
    return record_stage(repo, "migrate", {"status": "migrated", "base": sha, "container_repo": env.get("container_repo"),
                                          "reproduced_original": reproduced, "attempted": len(todo), "rebase_counts": counts,
                                          "rebased_reproduced": rebased_ok, "equivalent": equivalent,
                                          "not_equivalent": sorted(set(rebased_ok) - set(equivalent)),
                                          "candidates_after_migration": len(reproduced) + len(equivalent), "prescreen": prescreen,
                                          "wall_seconds": time.time() - started}) and read(out / "migrate.json")
