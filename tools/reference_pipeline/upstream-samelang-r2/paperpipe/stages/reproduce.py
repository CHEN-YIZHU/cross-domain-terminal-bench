"""S6/S7: per-base reproduction (R1 + R2) with branch-and-bound base selection (SWE-sweep B.4).

Bases are visited in order of their upper bound (accepted candidates alive at the base). A base
whose upper bound cannot beat the best measured count is skipped. Within a ready environment,
each candidate runs through the official grader helpers via `driver.py repro`.

Sampled selection (user decision 2026-11-16, `base_sampling`): the first runnable base (highest
upper bound) is measured completely; every other kept base is first measured on a sample of
`base_sample_size` (50) candidates, and completely only if the sample projects more reproduced
candidates than the best complete measurement so far (x `base_sample_margin`). The selected base
is always one measured completely. Replayed on 164 finished selections: 62% of the R1/R2 runs,
99.1% of the reproduced candidates kept. Candidates already measured count towards the sample;
the others are taken in a fixed pseudo-random order.
"""
from __future__ import annotations

import concurrent.futures
import hashlib
import json
import pathlib
import shlex
import tempfile
import threading
import time
from typing import Any

from ..cce import Session
from ..common import config, note_early_stop, read, record_stage, repo_dir, save, stage_result
from . import env as envstage


def _items(repo: str, base_sha: str, prs: list[int]) -> list[dict[str, Any]]:
    out = repo_dir(repo)
    rows = []
    for n in prs:
        rows.append({"id": f"{repo.split('/')[1]}-{n}", "pr": n, "gold_local": str(out / "patches" / f"{n}.gold.diff"), "test_local": str(out / "patches" / f"{n}.test.diff")})
    return rows


def _measure(repo: str, base: dict, prs: list[int], gate=None, gate_after: int = 0):
    """Returns a `within` callback that uploads patches and runs driver repro for each PR.

    With `gate`: once `gate_after` PRs have results, `gate(results)` is asked once whether to go
    on; False stops the measurement there (the decision is kept across fresh sessions).
    """
    key_dir = repo_dir(repo) / "bases" / base["sha"]
    results: dict[int, dict] = {}
    decision: dict[str, bool] = {}

    def within(s: Session, env_result: dict):
        s.check("mkdir -p /items", 60)
        for item in _items(repo, base["sha"], prs):
            n = item["pr"]
            if gate is not None and "go" not in decision and len(results) >= gate_after:
                decision["go"] = bool(gate(results))
            if decision.get("go") is False:
                return None
            done = key_dir / "r2" / f"{n}.json"
            if done.exists():
                results[n] = read(done)
                continue
            if envstage.rotate_due(s):
                return envstage.ROTATE  # continue in a fresh session (session lifetime)
            s.put(item["gold_local"], f"/items/{n}.gold.diff")
            s.put(item["test_local"], f"/items/{n}.test.diff")
            spec = {"id": item["id"], "gold_patch": f"/items/{n}.gold.diff", "test_patch": f"/items/{n}.test.diff"}
            with tempfile.NamedTemporaryFile("w", suffix=".json", delete=False) as f:
                json.dump(spec, f)
                local = f.name
            s.put(local, f"/items/{n}.json")
            pathlib.Path(local).unlink()
            r = s.run(f"{envstage.DRIVER} repro --item /items/{n}.json --out /items/{n}.out.json", timeout=config().get("repro_timeout", 7200))
            if r["rc"] != 0:
                value = {"pr": n, "status": "driver_error", "stderr": r["stderr"][-3000:]}
            else:
                value = {"pr": n, **s.get_json(f"/items/{n}.out.json")}
            save(done, value)
            results[n] = value

    return within, results


def run(repo: str) -> dict:
    cfg = config()
    out = repo_dir(repo)
    done = stage_result(repo, "bases")
    if done and done.get("status") in ("base_selected", "no_runnable_base", "upper_bound_below_cutoff"):
        return done
    szz = read(out / "szz-detail.json")
    cands = read(out / "candidates.json")
    accepted = set(cands["accepted"])
    alive_at: dict[int, list[str]] = {}
    for c in szz["candidates"]:
        if c["pr"] in accepted and c.get("szz"):
            alive_at[c["pr"]] = [b["sha"] for b in szz["base_candidates"] if c["szz"]["introduced_time"] <= b["time"] < c["szz"]["fixed_time"]]
    bases = sorted(szz["base_candidates"], key=lambda b: (-sum(1 for v in alive_at.values() if b["sha"] in v), b["kind"] != "release_tag"))
    # Only the `max_bases` bases with the highest upper bound are measured (user decision
    # 2026-11-14; the paper measures up to 10), chosen among the bases candidate screening judged
    # for (all bases for repositories screened before that). A base measured completely before
    # costs nothing and stays in the comparison.
    max_bases = int(cfg.get("max_bases", 10))
    screened = set(cands.get("kept_bases") or [b["sha"] for b in bases])
    keep = {b["sha"] for b in [b for b in bases if b["sha"] in screened][:max_bases]}

    def measured_before(b: dict) -> bool:
        key_dir = out / "bases" / b["sha"]
        env = read(key_dir / "env.json", {}) if (key_dir / "env.json").exists() else {}
        prs = [n for n, shas in alive_at.items() if b["sha"] in shas]
        return env.get("status") == "env_ready" and all((key_dir / "r2" / f"{n}.json").exists() for n in prs)

    keep |= {b["sha"] for b in bases if b["sha"] not in keep and measured_before(b)}
    bases = [b for b in bases if b["sha"] in keep]
    order = {b["sha"]: i for i, b in enumerate(bases)}
    min_bugs = cfg.get("min_bugs_per_task", 4)
    # Yield cut-off (user decision 2026-11-14): a repository whose best kept base holds fewer than
    # `min_upper_for_bases` accepted candidates rarely ends with min_bugs after QC; skip it.
    uppers = [sum(1 for v in alive_at.values() if b["sha"] in v) for b in bases]
    top_upper = max(uppers, default=0)
    min_upper = int(cfg.get("min_upper_for_bases", 0))
    if top_upper < min_upper:
        note_early_stop(repo, "bases", {"top_upper": top_upper, "cutoff": min_upper})
        return record_stage(repo, "bases", {"status": "upper_bound_below_cutoff", "top_upper": top_upper, "cutoff": min_upper,
                                            "kept_bases": [b["sha"] for b in bases], "selected": {"sha": None, "count": -1}, "measured": [],
                                            "wall_seconds": 0}) and read(out / "bases.json")
    lock = threading.Lock()
    rows: dict[str, dict] = {}
    best_count = [-1]
    started = time.time()

    sample_size = int(cfg.get("base_sample_size", 50))
    margin = float(cfg.get("base_sample_margin", 1.0))

    def measure(b: dict, previous: dict | None, sampled: bool = False) -> dict | None:
        prs = sorted(n for n, shas in alive_at.items() if b["sha"] in shas)
        upper = len(prs)
        with lock:
            if upper <= max(best_count[0], min_bugs - 1):
                rows[b["sha"]] = {"sha": b["sha"], "tag": b.get("tag"), "skipped": "upper_bound", "upper": upper}
                return None
        key_dir = out / "bases" / b["sha"]
        sample: dict[str, Any] = {}
        gate = None
        if sampled and upper > sample_size:
            # Candidates measured before first (they cost nothing), then a fixed pseudo-random order.
            done_before = [n for n in prs if (key_dir / "r2" / f"{n}.json").exists()]
            rest_order = sorted((n for n in prs if n not in set(done_before)), key=lambda n: hashlib.sha256(f"{b['sha']}:{n}".encode()).hexdigest())
            prs = done_before + rest_order

            def gate(results: dict[int, dict]) -> bool:
                k = len(results)
                hits = sum(1 for v in results.values() if v.get("status") == "reproduced")
                projected = hits / k * upper if k else 0.0
                with lock:
                    go = projected > best_count[0] * margin
                    sample.update({"sampled": k, "sample_reproduced": hits, "projected": round(projected, 1), "best_at_decision": best_count[0], "measured_fully": go})
                return go

            if len(done_before) >= sample_size:
                results_before = {n: read(key_dir / "r2" / f"{n}.json") for n in done_before}
                if not gate(results_before):  # decided from earlier results: no session needed
                    with lock:
                        rows[b["sha"]] = {"sha": b["sha"], "tag": b.get("tag"), "upper": upper, "skipped": "sample_projection", **sample}
                        save(out / "bases-progress.json", {"measured": [rows[x["sha"]] for x in bases if x["sha"] in rows]})
                    return None
                gate = None  # already decided: measure completely
        within, results = _measure(repo, b, prs, gate=gate, gate_after=sample_size)
        cached = read(key_dir / "env.json", {}) if (key_dir / "env.json").exists() else {}
        if cached.get("status") == "env_ready" and all((key_dir / "r2" / f"{n}.json").exists() for n in prs):
            results.update({n: read(key_dir / "r2" / f"{n}.json") for n in prs})  # measured before; no session needed
            env_result = cached
        else:
            env_result = envstage.build(repo, b, szz.get("base_hints", {}).get(b["sha"], {}), previous, within=within)
        if env_result.get("status") != "env_ready":
            with lock:
                rows[b["sha"]] = {"sha": b["sha"], "tag": b.get("tag"), "env": env_result.get("status"), "upper": upper}
            return None
        if sample and not sample.get("measured_fully"):
            with lock:
                rows[b["sha"]] = {"sha": b["sha"], "tag": b.get("tag"), "upper": upper, "skipped": "sample_projection", **sample,
                                  "n_passing_base": env_result.get("n_passing")}
                save(out / "bases-progress.json", {"measured": [rows[x["sha"]] for x in bases if x["sha"] in rows]})
            return env_result
        reproduced = sorted(n for n, v in results.items() if v.get("status") == "reproduced")
        statuses: dict[str, int] = {}
        for v in results.values():
            statuses[v.get("status", "?")] = statuses.get(v.get("status", "?"), 0) + 1
        with lock:
            rows[b["sha"]] = {"sha": b["sha"], "tag": b.get("tag"), "upper": upper, "reproduced": len(reproduced), "prs": reproduced,
                              "statuses": statuses, "n_passing_base": env_result.get("n_passing"), **({"sample": sample} if sample else {})}
            best_count[0] = max(best_count[0], len(reproduced))
            save(out / "bases-progress.json", {"measured": [rows[x["sha"]] for x in bases if x["sha"] in rows]})
        return env_result

    # The first runnable base is built by the environment agent; the others start from its recipe
    # (replayed, repaired by the agent only when replay fails) and are measured in parallel.
    recipe = None
    rest = list(bases)
    fresh = 0
    while rest and recipe is None and fresh < cfg.get("max_fresh_env_bases", 2):
        b = rest.pop(0)
        had_env = (out / "bases" / b["sha"] / "env.json").exists()
        env_result = measure(b, None)
        if env_result:
            recipe = {**env_result["recipe"], "image": env_result["image"]}
        elif b["sha"] in rows and "env" in rows[b["sha"]] and not had_env:
            fresh += 1  # a full agent build (all repair rounds) failed on this base
    if rest and recipe is not None:
        sampled = bool(cfg.get("base_sampling", False))
        with concurrent.futures.ThreadPoolExecutor(max_workers=cfg.get("base_parallel", 4)) as pool:
            for future in [pool.submit(measure, b, recipe, sampled) for b in rest]:
                future.result()
    measured = [rows[b["sha"]] for b in bases if b["sha"] in rows]
    scored = [r for r in measured if "reproduced" in r]
    top = max(scored, key=lambda r: (r["reproduced"], -order[r["sha"]]), default=None)
    best = {"sha": top["sha"], "count": top["reproduced"], "prs": top["prs"], "tag": top.get("tag")} if top else {"sha": None, "count": -1}
    # The minimum bug count is enforced after rebasing (B.5), QC and the compatibility review.
    status = "base_selected" if best["sha"] else "no_runnable_base"
    return record_stage(repo, "bases", {"status": status, "selected": best, "measured": measured, "kept_bases": [b["sha"] for b in bases],
                                        "max_bases": max_bases, "sampling": {"enabled": bool(cfg.get("base_sampling", False)), "size": sample_size, "margin": margin},
                                        "wall_seconds": time.time() - started}) and read(out / "bases.json")
