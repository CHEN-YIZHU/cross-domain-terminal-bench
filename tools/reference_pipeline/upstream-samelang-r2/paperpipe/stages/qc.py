"""S9 (paper B.6, E.2.2-E.2.5): quality control at the selected base.

1. Base tests 10x on the pristine tree; only tests passing in every run are base tests.
2. Hidden tests 10x with the gold fix applied (official `_grade_on_gold`); any miss drops it.
3. R5: gold fix alone, full visible suite vs the stable base tests (official
   `_apply_agent_patch` + `_compare_visible`); any broken base test drops the candidate.
4. LM annotation with the four official rubric prompts (single bug, discoverable, appropriate
   tests, preserves existing expectations), each judged twice by DeepSeek; all 8 must accept.
   Inputs are exactly the official template fields: issue text, gold patch, test patch.

The rubrics (4) run alongside 1-3 since r39 (2026-11-15); see `run`.
"""
from __future__ import annotations

import asyncio
import concurrent.futures
import json
import pathlib
import threading
import time
from typing import Any

from .. import model
from ..cce import Session
from ..common import config, note_early_stop, read, record_stage, repo_dir, save, stage_result
from ..official_prompts.official_prompts import messages as official_messages
from . import env as envstage
from .migrate import _put_text, issue_text

RUBRICS = ("is_single_bug", "is_discoverable_bug", "appropriate_tests", "preserves_existing_test_expectations")
# Asked first: the two rubrics that rejected most items so far (104 and 67 of 179 rejections).
STAGE_ONE = ("is_discoverable_bug", "appropriate_tests")
RUBRIC_SCHEMA = {"type": "object", "properties": {"accept": {"type": "boolean"}, "rationale": {"type": "string"}},
                 "required": ["accept", "rationale"], "additionalProperties": False}
PATCH_LIMIT = 120000


def effective_items(repo: str) -> list[dict[str, Any]]:
    """Candidates entering QC: reproduced originals plus equivalent rebased candidates."""
    out = repo_dir(repo)
    mig = read(out / "migrate.json")
    sha = mig["base"]
    items = []
    for pr in mig.get("reproduced_original", []):
        r2 = read(out / "bases" / sha / "r2" / f"{pr}.json")
        items.append({"pr": pr, "gold": str(out / "patches" / f"{pr}.gold.diff"), "test": str(out / "patches" / f"{pr}.test.diff"),
                      "f2p": r2.get("f2p", []), "rebased": False})
    for pr in mig.get("equivalent", []):
        folder = out / "bases" / sha / "rebase" / str(pr)
        res = read(folder / "result.json")
        items.append({"pr": pr, "gold": str(folder / "gold.diff"), "test": str(folder / "test.diff"), "f2p": res["repro"].get("f2p", []),
                      "rebased": True, "gold_changed": res.get("gold_changed"), "test_changed": res.get("test_changed")})
    return sorted(items, key=lambda x: x["pr"])


def _exec_one(s: Session, repo: str, sha: str, item: dict[str, Any], cfg: dict[str, Any]) -> dict[str, Any]:
    pr = item["pr"]
    work = f"/qc/{pr}"
    s.check(f"rm -rf {work} && mkdir -p {work}", 60)
    s.put(item["gold"], f"{work}/gold.diff")
    s.put(item["test"], f"{work}/test.diff")
    spec = {"id": f"{repo.split('/')[1]}-{pr}", "gold_patch": f"{work}/gold.diff", "test_patch": f"{work}/test.diff", "f2p": item["f2p"]}
    _put_text(s, json.dumps(spec), f"{work}/item.json")
    py = envstage.DRIVER
    r = s.run(f"{py} hidden --item {work}/item.json --runs {cfg.get('hidden_runs', 10)} --out {work}/hidden.json", timeout=cfg.get("hidden_timeout", 14400))
    if r["rc"] != 0:
        return {"pr": pr, "status": "driver_error_hidden", "stderr": r["stderr"][-3000:]}
    hidden = s.get_json(f"{work}/hidden.json")
    if hidden.get("status") != "hidden_stable":
        return {"pr": pr, "status": hidden.get("status", "hidden_error"), "hidden": hidden}
    r = s.run(f"{py} r5 --item {work}/item.json --out {work}/r5.json", timeout=cfg.get("r5_timeout", 14400))
    if r["rc"] != 0:
        return {"pr": pr, "status": "driver_error_r5", "stderr": r["stderr"][-3000:], "hidden": hidden}
    r5 = s.get_json(f"{work}/r5.json")
    return {"pr": pr, "status": "exec_ok" if r5.get("status") == "r5_ok" else r5.get("status", "r5_error"), "hidden": hidden, "r5": r5}


async def _rubrics(repo: str, item: dict[str, Any], sem: asyncio.Semaphore, kind: str = "rubrics", skip=None) -> dict[str, Any] | None:
    """The 8 rubric verdicts of one item (official prompts, unanimous).

    `skip()` true means the item no longer needs verdicts (its execution checks failed meanwhile):
    calls not yet sent are not sent and None is returned (nothing to cache).
    """
    out = repo_dir(repo)
    cand = read(out / "candidates" / f"{item['pr']}.json")
    context = {"issue_text": issue_text(cand),
               "gold_patch": pathlib.Path(item["gold"]).read_text(errors="replace")[:PATCH_LIMIT],
               "test_patch": pathlib.Path(item["test"]).read_text(errors="replace")[:PATCH_LIMIT]}
    folder = out / "qc" / kind / str(item["pr"])
    verdicts: dict[str, list[dict[str, Any]]] = {}

    async def one(name: str, sample: str):
        rendered, receipt = official_messages(name, context)
        async with sem:
            if skip is not None and skip():
                return name, None
            verdict, info = await model.complete_json(rendered, folder / name / sample, schema=RUBRIC_SCHEMA, schema_name=name, purpose=f"rubric:{name}", independent_id=sample)
        if verdict is None:  # no usable verdict: the rubric is not passed
            verdict = {"accept": False, "invalid_model_output": info}
        elif info["invalid"]:
            verdict = {**verdict, "resampled": info}
        return name, {**verdict, "sample": sample, "official_prompt_receipt": receipt}

    # 8/8 unanimous: the item is rejected as soon as one verdict rejects, so the rubrics are asked
    # in two rounds (2026-11-15): first the two that reject most often, then the other two only if
    # all four answers so far accept. The accepted set is the same as asking all eight at once; a
    # rejected item usually costs four calls.
    for stage in (STAGE_ONE, tuple(n for n in RUBRICS if n not in STAGE_ONE)):
        if skip is not None and skip():
            return None
        answers = await asyncio.gather(*(one(n, s) for n in stage for s in ("a", "b")))
        if any(v is None for _, v in answers):
            return None
        for name, verdict in answers:
            verdicts.setdefault(name, []).append(verdict)
        if not all(v["accept"] for vs in verdicts.values() for v in vs):
            break
    accept = all(v["accept"] for vs in verdicts.values() for v in vs) and all(len(verdicts.get(n, [])) == 2 for n in RUBRICS)
    rejected_by = sorted(n for n, vs in verdicts.items() if not all(v["accept"] for v in vs))
    return {"pr": item["pr"], "accept": accept, "rejected_by": rejected_by, "verdicts": verdicts}


class _Outcomes:
    """Rubric and execution outcomes shared by the rubric thread and the execution sessions."""

    def __init__(self, prs: list[int]) -> None:
        self.lock = threading.Lock()
        self.prs = list(prs)
        self.rubric: dict[int, bool] = {}
        self.exec: dict[int, bool] = {}
        self.rubrics_done = threading.Event()
        self.stop = threading.Event()

    def set_rubric(self, pr: int, accept: bool) -> None:
        with self.lock:
            self.rubric[pr] = accept

    def set_exec(self, pr: int, ok: bool) -> None:
        with self.lock:
            self.exec[pr] = ok

    def rubric_rejected(self, pr: int) -> bool:
        with self.lock:
            return self.rubric.get(pr) is False

    def exec_failed(self, pr: int) -> bool:
        with self.lock:
            return self.exec.get(pr) is False

    def accepted(self) -> int:
        with self.lock:
            return sum(1 for pr in self.prs if self.rubric.get(pr) is True and self.exec.get(pr) is not False)

    def upper_bound(self) -> int:
        """Items that can still pass both: not rejected by a rubric, not failed in execution."""
        with self.lock:
            return sum(1 for pr in self.prs if self.rubric.get(pr) is not False and self.exec.get(pr) is not False)

    def first_accepted(self, items: list[dict[str, Any]]) -> dict[str, Any] | None:
        with self.lock:
            return next((i for i in items if self.rubric.get(i["pr"]) is True), None)


class _ExecQueue:
    """Items left for execution checks, taken one at a time by the QC sessions.

    Rubric-rejected items are dropped, items already accepted by the rubrics go first, and nothing
    is handed out once fewer than `min_bugs` items can still pass.
    """

    def __init__(self, items: list[dict[str, Any]], outcomes: _Outcomes, min_bugs: int) -> None:
        self.items = list(items)
        self.outcomes = outcomes
        self.min_bugs = min_bugs
        self.lock = threading.Lock()
        self.skipped = 0

    def next(self) -> dict[str, Any] | None:
        with self.lock:
            if self.outcomes.upper_bound() < self.min_bugs:
                self.items = []
                return None
            kept = [i for i in self.items if not self.outcomes.rubric_rejected(i["pr"])]
            self.skipped += len(self.items) - len(kept)
            self.items = kept
            if not kept:
                return None
            # Rubric-accepted items first; otherwise the last item, since the rubrics work from
            # the front of the list: the two meet in the middle and each skips what the other
            # rejected.
            pick = self.outcomes.first_accepted(kept) or kept[-1]
            kept.remove(pick)
            return pick

    def left(self) -> int:
        with self.lock:
            return sum(1 for i in self.items if not self.outcomes.rubric_rejected(i["pr"]))


def run(repo: str) -> dict:
    cfg = config()
    out = repo_dir(repo)
    done = stage_result(repo, "qc")
    if done and done.get("status") in ("qc_done", "insufficient_before_qc", "base_runs_unstable"):
        return done
    mig = read(out / "migrate.json")
    sha = mig["base"]
    szz = read(out / "szz-detail.json")
    base = next(b for b in szz["base_candidates"] if b["sha"] == sha)
    hints = szz.get("base_hints", {}).get(sha, {})
    items = effective_items(repo)
    started = time.time()
    min_bugs = cfg.get("min_bugs_per_task", 4)
    # Yield cut-off (user decision 2026-11-14): with fewer than `min_items_for_qc` reproduced bugs
    # after B.5, a repository rarely keeps min_bugs through QC and the rubrics; stop before QC.
    min_items = max(min_bugs, int(cfg.get("min_items_for_qc", min_bugs)))
    if len(items) < min_items:
        if len(items) >= min_bugs:
            note_early_stop(repo, "qc", {"items": len(items), "cutoff": min_items})
        return record_stage(repo, "qc", {"status": "insufficient_before_qc", "items": len(items), "cutoff": min_items}) and read(out / "qc.json")
    # Order (2026-11-15, r39): rubrics and execution checks run at the same time. An item is
    # accepted only if it passes both, so whichever rejects it first spares the other's work on
    # it: execution sessions drop rubric-rejected items (and take rubric-accepted ones first),
    # rubric calls not yet sent are dropped for items whose execution failed. The 10 base runs
    # start once `min_bugs` items are rubric-accepted (or are cached already), so a repository
    # whose rubrics leave fewer than `min_bugs` items never spends them. CCE sessions are the
    # scarce resource now; the model gateway has room (r38's "rubrics only after execution"
    # assumed the opposite, from a throughput reading taken while hung requests from the r36
    # stall still held slots).
    outcomes = _Outcomes([i["pr"] for i in items])
    results: dict[int, dict[str, Any]] = {}
    for item in items:
        cached = out / "qc" / "rubrics" / f"{item['pr']}.json"
        if cached.exists():
            outcomes.set_rubric(item["pr"], bool(read(cached).get("accept")))
        path = out / "qc" / sha[:12] / "exec" / f"{item['pr']}.json"
        if path.exists():
            results[item["pr"]] = read(path)
            outcomes.set_exec(item["pr"], results[item["pr"]].get("status") == "exec_ok")
    cached_rubric_rejects = sum(1 for i in items if outcomes.rubric_rejected(i["pr"]))
    annotations: dict[int, dict[str, Any]] = {}
    skipped_rubrics: list[int] = []

    def annotate_all() -> None:
        async def main():
            sem = asyncio.Semaphore(cfg.get("model_concurrency", 16))
            # Items enter the rubrics a few at a time so that each finishes both rounds soon
            # (a FIFO semaphore alone would queue every round-two call behind all round-one calls).
            in_progress = asyncio.Semaphore(max(1, int(cfg.get("model_concurrency", 16)) // 4))

            def skip_for(pr: int):
                return lambda: outcomes.exec_failed(pr) or outcomes.stop.is_set() or outcomes.upper_bound() < min_bugs

            async def one(item):
                pr = item["pr"]
                cached = out / "qc" / "rubrics" / f"{pr}.json"
                if cached.exists():
                    a = read(cached)
                else:
                    async with in_progress:
                        a = None if skip_for(pr)() else await _rubrics(repo, item, sem, skip=skip_for(pr))
                    if a is None:
                        skipped_rubrics.append(pr)
                        return
                    save(cached, a)
                annotations[pr] = a
                outcomes.set_rubric(pr, bool(a["accept"]))

            await asyncio.gather(*(one(i) for i in items))

        try:
            model.run(main())
        finally:
            outcomes.rubrics_done.set()

    rubric_pool = concurrent.futures.ThreadPoolExecutor(max_workers=1)
    rubric_future = rubric_pool.submit(annotate_all)
    gate: dict[str, Any] = {}
    queue = _ExecQueue([i for i in items if i["pr"] not in results], outcomes, min_bugs)
    try:
        # 2. Base tests 10x on the selected base, once the rubrics make a task possible.
        final = out / "bases" / sha / "base_tests_final.json"
        if not final.exists():
            waited = time.time()
            limit = float(cfg.get("qc_gate_max_seconds", 1800))
            while (not outcomes.rubrics_done.is_set() and outcomes.accepted() < min_bugs and outcomes.upper_bound() >= min_bugs
                   and time.time() - waited < limit):
                outcomes.rubrics_done.wait(15)
            gate = {"waited_seconds": round(time.time() - waited), "rubric_accepted": outcomes.accepted(), "upper_bound": outcomes.upper_bound()}
            if outcomes.rubrics_done.is_set():
                rubric_future.result()  # a failed rubric thread fails the stage here
            if outcomes.upper_bound() < min_bugs:
                outcomes.stop.set()
                rubric_future.result()
                return _record(repo, out, sha, items, results, annotations, started, gate,
                               {"stopped": "fewer than min_bugs items left after the rubrics", "skipped_rubrics": len(skipped_rubrics),
                                "cached_rubric_rejects": cached_rubric_rejects})
            holder: dict[str, Any] = {}

            def base_runs(s: Session, env_result: dict) -> None:
                r = s.run(f"{envstage.DRIVER} base --runs {cfg.get('base_runs', 10)} --out /env/base10.json", timeout=cfg.get("base_runs_timeout", 6 * 3600))
                holder["value"] = s.get_json("/env/base10.json") if r["rc"] == 0 else {"error": r["stderr"][-3000:]}

            envstage.build(repo, base, hints, None, within=base_runs, slot_pool="late")
            value = holder.get("value", {})
            save(out / "bases" / sha / "base_runs_10.json", value)
            if not value.get("complete") or not value.get("passing"):
                outcomes.stop.set()
                return record_stage(repo, "qc", {"status": "base_runs_unstable", "detail": {k: value.get(k) for k in ("runs", "error", "n_valid_runs")}}) and read(out / "qc.json")
            save(final, {"passing": value["passing"], "ignored": value["ignored"], "n_runs": value["requested_runs"]})

        # 3. Hidden tests 10x and R5, in parallel sessions taking items from one queue.
        def session_worker() -> None:
            current = {"item": queue.next()}
            if current["item"] is None:
                return  # nothing left to check: no environment is built

            def within(s: Session, env_result: dict):
                # A session lost mid-way or close to its lifetime is replaced by envstage.build,
                # which calls this again: it resumes at the item that was in flight.
                s.check("mkdir -p /qc", 60)
                while current["item"] is not None:
                    if envstage.rotate_due(s):
                        return envstage.ROTATE
                    item = current["item"]
                    if not outcomes.rubric_rejected(item["pr"]) and outcomes.upper_bound() >= min_bugs:
                        value = _exec_one(s, repo, sha, item, cfg)
                        save(out / "qc" / sha[:12] / "exec" / f"{item['pr']}.json", value)
                        results[item["pr"]] = value
                        outcomes.set_exec(item["pr"], value.get("status") == "exec_ok")
                    current["item"] = queue.next()

            envstage.build(repo, base, hints, None, within=within, base_tests=final, slot_pool="late")

        sessions = min(int(cfg.get("qc_sessions", 4)), queue.left())
        if sessions > 0:
            with concurrent.futures.ThreadPoolExecutor(max_workers=sessions) as pool:
                for future in [pool.submit(session_worker) for _ in range(sessions)]:
                    future.result()
        rubric_future.result()
    finally:
        if not rubric_future.done():
            outcomes.stop.set()  # the stage failed: no further rubric calls
        rubric_pool.shutdown(wait=True)
    return _record(repo, out, sha, items, results, annotations, started, gate,
                   {"skipped_exec_rubric_reject": queue.skipped, "skipped_rubrics": len(skipped_rubrics), "cached_rubric_rejects": cached_rubric_rejects})


def _record(repo: str, out: pathlib.Path, sha: str, items: list[dict[str, Any]], results: dict[int, dict[str, Any]],
            annotations: dict[int, dict[str, Any]], started: float, gate: dict[str, Any], extra: dict[str, Any]) -> dict:
    base_tests = read(out / "bases" / sha / "base_tests_final.json", {"passing": [], "ignored": []})
    exec_counts: dict[str, int] = {}
    for i in items:
        status = results.get(i["pr"], {}).get("status", "not_run")
        exec_counts[status] = exec_counts.get(status, 0) + 1
    exec_ok = {pr for pr, v in results.items() if v.get("status") == "exec_ok"}
    rubric_rejects: dict[str, int] = {}
    for a in annotations.values():
        for n in a.get("rejected_by", []):
            rubric_rejects[n] = rubric_rejects.get(n, 0) + 1
    passed = sorted(pr for pr, a in annotations.items() if a.get("accept") and pr in exec_ok)
    return record_stage(repo, "qc", {"status": "qc_done", "base": sha, "items": len(items), "order": "parallel", "gate": gate,
                                     "n_base_passing": len(base_tests["passing"]), "n_base_ignored": len(base_tests["ignored"]),
                                     "exec_counts": exec_counts, "exec_ok": len(exec_ok), "rubric_annotated": len(annotations),
                                     "rubric_accepted": sum(1 for a in annotations.values() if a.get("accept")), "rubric_rejects": rubric_rejects,
                                     "passed": passed, **extra, "wall_seconds": time.time() - started}) and read(out / "qc.json")
