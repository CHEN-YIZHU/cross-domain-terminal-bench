"""mtnative command line: stage entry points for development and the batch driver.

  targets SEEDS...              same-language retrieval + fine screening (30 targets per seed)
  env SEED [--n --skip]         target environments
  map TID [--limit]             mapping + mapping review of every transferable card
  bug TID [--limit]             bug stage for the target's approved designs
  compose|package|validate TID  task assembly stages
  seeds [--language L]          seeds of a language that have transferable cards
  run SEEDS... | --language L   the whole chain for every target of the seeds (resumable)
  status                        board of the batch (state/board.json)
"""
from __future__ import annotations

import argparse
import asyncio
import concurrent.futures
import json
import os
import pathlib
import sys
import time
import traceback
from collections import Counter
from typing import Any

from .common import FULL100, MISLABELED_SEEDS, ROOT, bug_dir, config, has_blueprints, read, save, seed_question, supported_cards, target_dir, transferable_cards
from .langs import LANGS


def _loop_setup() -> None:
    asyncio.get_running_loop().set_default_executor(concurrent.futures.ThreadPoolExecutor(max_workers=512))


def language_seeds(language: str | None) -> list[str]:
    out = []
    for q in sorted((FULL100 / "seeds").glob("*/question.json")):
        seed = q.parent.name
        if seed in MISLABELED_SEEDS:
            continue
        raw_lang = (read(q, {}) or {}).get("language")
        canon = "C++" if raw_lang == "C/C++" else raw_lang
        if canon not in LANGS:
            continue
        if (language is None or raw_lang == language or canon == language) and (has_blueprints(seed) or seed == "netty" or bool(supported_cards(seed))):
            out.append(seed)
    return out


async def cmd_blueprints(a) -> None:
    from .seedstage import ensure_blueprints
    _loop_setup()
    for seed in a.seeds:
        cards = await ensure_blueprints(seed)
        print(json.dumps({"seed": seed, "transferable_cards": len(cards)}, ensure_ascii=False), flush=True)


async def cmd_targets(a) -> None:
    from .seedstage import select_targets
    _loop_setup()
    sem = asyncio.Semaphore(int(getattr(a, "workers", 4) or 4))

    async def one(seed: str) -> None:
        async with sem:
            t = await select_targets(seed, top_k=a.top_k, keep=a.keep)
            print(json.dumps({"seed": seed, "targets": len(t), "top": [(x["repo"], round(x["weighted_score"], 2)) for x in t[:8]]}, ensure_ascii=False), flush=True)

    await asyncio.gather(*(one(seed) for seed in a.seeds))


async def cmd_env(a) -> None:
    from . import env
    _loop_setup()
    targets = read(ROOT / "seeds" / a.seed / "targets.json")[a.skip:a.skip + a.n]
    results = await asyncio.gather(*(asyncio.to_thread(env.run, t) for t in targets), return_exceptions=True)
    for t, r in zip(targets, results):
        if isinstance(r, BaseException):
            print(json.dumps({"tid": t["tid"], "repo": t["repo"], "error": f"{type(r).__name__}: {str(r)[:600]}"}), flush=True)
        else:
            print(json.dumps({"tid": t["tid"], "repo": t["repo"], "status": r.get("status"), "reason": r.get("reason"), "passing": r.get("n_base_passing"),
                              "cert": {k: (r.get("eval_cert") or {}).get(k) for k in ("f2p", "f2p_passed", "p2p", "p2p_passed")}, "seconds": r.get("seconds"),
                              "base": r.get("base_runs") and {k: r["base_runs"].get(k) for k in ("n_valid_runs", "seconds")}}), flush=True)


async def cmd_map(a) -> None:
    from .mapping import run_mapping, run_review
    _loop_setup()
    spec = read(target_dir(a.tid) / "env.json")
    cards = [dict(c) for c in transferable_cards(spec["seed"])]
    if a.limit:
        cards = cards[:a.limit]
    mapped = await asyncio.gather(*(run_mapping(spec, c) for c in cards))
    reviews = await asyncio.gather(*(run_review(spec, m) for m in mapped if m.get("status") == "supported"))
    print(json.dumps({"tid": a.tid, "cards": len(cards), "mapping": dict(Counter(m.get("status") for m in mapped)),
                      "invalid": [m.get("error") for m in mapped if m.get("status") == "invalid"][:5],
                      "review": dict(Counter(r.get("status") for r in reviews)), "approved": [r.get("bug_id") for r in reviews if r.get("status") == "approved"]}), flush=True)


def approved_designs(tid: str) -> list[dict[str, Any]]:
    from .mapping import mapping_dir
    from .common import item_id
    spec = read(target_dir(tid) / "env.json")
    out = []
    for c in transferable_cards(spec["seed"]):
        mid = item_id("m", tid, c["source_bug_id"])
        r = read(mapping_dir(mid) / "review.json", {})
        if r.get("status") == "approved" and r.get("bug_id") and (bug_dir(r["bug_id"]) / "design.json").exists():
            out.append(read(bug_dir(r["bug_id"]) / "design.json"))
    return out


async def cmd_bug(a) -> None:
    from . import bug
    _loop_setup()
    spec = read(target_dir(a.tid) / "env.json")
    designs = approved_designs(a.tid)
    designs = designs[:a.limit] if a.limit else designs
    results = await asyncio.gather(*(bug.run(spec, x) for x in designs), return_exceptions=True)
    for x, r in zip(designs, results):
        if isinstance(r, BaseException):
            print(json.dumps({"bug": x["id"], "error": f"{type(r).__name__}: {str(r)[:800]}"}), flush=True)
        else:
            print(json.dumps({"bug": x["id"], **{k: r.get(k) for k in ("status", "phase", "reason", "core", "control", "size", "seconds")}}, ensure_ascii=False), flush=True)


async def cmd_stage(a) -> None:
    from . import compose, package, validate
    _loop_setup()
    spec = read(target_dir(a.tid) / "env.json")
    fn = {"compose": compose.run, "package": package.run, "validate": validate.run}[a.cmd]
    r = await asyncio.to_thread(fn, spec)
    print(json.dumps({k: v for k, v in r.items() if k not in ("log",)}, ensure_ascii=False)[:6000], flush=True)


# --- batch driver -------------------------------------------------------------------------------
class Gates:
    """Bounds on concurrent blocking stages (each holds a worker thread and a CCE session)."""

    def __init__(self) -> None:
        slots = config().get("cce_slots", {})
        self.env = asyncio.Semaphore(int(slots.get("env", 24)))
        self.author = asyncio.Semaphore(int(slots.get("mut", 24)))
        self.verify = asyncio.Semaphore(int(slots.get("verify", 24)))
        self.compose = asyncio.Semaphore(int(slots.get("compose", 12)))
        self.validate = asyncio.Semaphore(int(slots.get("validate", 12)))


def _log(event: dict[str, Any]) -> None:
    event = {"at": round(time.time(), 1), **event}
    path = ROOT / "state" / "events.jsonl"
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "a", encoding="utf-8") as f:
        f.write(json.dumps(event, ensure_ascii=False) + "\n")


async def _guarded(label: str, tid: str, coro):
    try:
        return await coro
    except Exception as error:  # noqa: BLE001
        _log({"tid": tid, "stage": label, "error": f"{type(error).__name__}: {str(error)[-600:]}", "trace": traceback.format_exc()[-1500:]})
        return error


async def _staged(label: str, tid: str, gate, fn, *args, attempts: int = 4):
    """One blocking stage with retries: a stage that raised (CCE/DNS/model-gateway outage, agent killed by
    infrastructure) is run again after a pause instead of ending the target's chain until the next restart
    (2026-11-21: 588 environments, 26 compositions and 29 packagings ended that way)."""
    result = None
    for attempt in range(attempts):
        if gate is not None:
            async with gate:
                result = await _guarded(label, tid, asyncio.to_thread(fn, *args))
        else:
            result = await _guarded(label, tid, asyncio.to_thread(fn, *args))
        if not isinstance(result, BaseException) and not (isinstance(result, dict) and result.get("status") == "validation_infra_error"):
            return result
        await asyncio.sleep(min(600, 30 * 2 ** attempt))
    return result


async def chain(target: dict[str, Any], gates: Gates) -> None:
    from . import bug, compose, env, package, validate
    from .mapping import run_mapping, run_review
    tid = target["tid"]
    spec = await _staged("env", tid, gates.env, env.run, target)
    if not isinstance(spec, dict) or spec.get("status") != "ready":
        return
    assembled = read(target_dir(tid) / "compose" / "result.json", {})
    if assembled.get("status") == "rejected":
        return
    if assembled.get("status") == "composed":
        # The task is assembled from its bug results already: only packaging, validation and export remain.
        await _deliver(spec, gates)
        return
    cards = [dict(c) for c in transferable_cards(spec["seed"])]
    mapped = await asyncio.gather(*(_guarded("mapping", tid, run_mapping(spec, c)) for c in cards))
    supported = [m for m in mapped if isinstance(m, dict) and m.get("status") == "supported"]
    await asyncio.gather(*(_guarded("mapping_review", tid, run_review(spec, m)) for m in supported))
    designs = approved_designs(tid)

    async def one_bug(design):
        last_err = None
        for attempt in range(3):
            r = await _guarded("bug", tid, bug.run(spec, design, gates=gates))
            if isinstance(r, dict):
                return r
            last_err = r
            if attempt < 2:
                await asyncio.sleep(5 * (attempt + 1))
        out_path = bug_dir(design["id"]) / "result.json"
        if not out_path.exists():
            failure = {"status": "rejected", "phase": "infra_error", "bug_id": design["id"], "tid": tid,
                       "reason": f"three bug attempts raised: {type(last_err).__name__}: {str(last_err)[-400:]}"}
            save(out_path, failure)
            return failure
        return read(out_path, None)

    results = await asyncio.gather(*(one_bug(x) for x in designs))
    if not any(isinstance(r, dict) and r.get("status") == "accepted" for r in results):
        return
    comp = await _staged("compose", tid, gates.compose, compose.run, spec)
    if not isinstance(comp, dict) or comp.get("status") != "composed":
        return
    await _deliver(spec, gates)


def _sentinel_repair(tid: str, val: Any) -> list[str] | None:
    """Validation failed only on the environment sentinel: the oracle resolved every subtask and a few stored
    base-passing tests (<= 2% of them, at most 20) failed on the untouched tree of the rebuilt image. Those tests
    are unstable for this task: move them to `ignored` once and let the caller re-package and re-validate
    (the paper-v1 rule `flaky_repair_rounds`; 2026-11-21: cortex, NumKong, ERDDAP, weapp-vite, nats-server)."""
    if not isinstance(val, dict) or val.get("status") != "validation_failed":
        return None
    oracle = val.get("oracle") or {}
    reward = oracle.get("reward") or {}
    regs = list(oracle.get("regressions") or [])
    subs = oracle.get("subtasks") or {}
    if "sentinel" not in str(oracle.get("error") or "") or not subs or not all(subs.values()):
        return None
    final = target_dir(tid) / "compose" / "final" / "base_tests.json"
    base = read(final, {})
    rounds = base.get("sentinel_rounds") or ([base["sentinel_repaired"]] if base.get("sentinel_repaired") else [])
    if len(rounds) >= 2 or not regs or int(reward.get("n_regressions") or 0) != len(regs):
        return None
    if len(regs) > 20 or len(regs) > max(1, int(0.02 * len(base.get("passing", [])))):
        return None
    base = {**base, "passing": sorted(set(base.get("passing", [])) - set(regs)), "ignored": sorted(set(base.get("ignored", [])) | set(regs)),
            "sentinel_repaired": {"tests": regs, "at": time.time()}, "sentinel_rounds": rounds + [{"tests": regs, "at": time.time()}]}
    save(final, base)
    _log({"tid": tid, "stage": "sentinel_repair", "tests": regs})
    return regs


def _drop_unresolved(tid: str, val: Any) -> list[str] | None:
    """Validation: the oracle left some subtasks unresolved with a clean visible suite while others resolved
    (2026-11-23: rdf4cpp 2/3). Drop those bugs (accepted.json kept as accepted.dropped.json) and recompose."""
    if not isinstance(val, dict) or val.get("status") != "validation_failed":
        return None
    oracle = val.get("oracle") or {}
    reward = oracle.get("reward") or {}
    subs = oracle.get("subtasks") or {}
    bad = sorted(k for k, v in subs.items() if not v)
    if not bad or len(bad) == len(subs) or (reward.get("n_regressions") or 0) or reward.get("grader_failed"):
        return None
    for b in bad:
        acc = bug_dir(b) / "accepted.json"
        if acc.exists():
            acc.rename(acc.with_name("accepted.dropped.json"))
        res = read(bug_dir(b) / "result.json", {})
        save(bug_dir(b) / "result.json", {**res, "status": "rejected", "phase": "validate_oracle",
                                           "reason": "the oracle did not resolve this subtask in the packaged task (validate)"})
    import shutil
    dest = target_dir(tid) / f"retired-{int(time.time())}"
    dest.mkdir(parents=True, exist_ok=True)
    for name in ("compose", "package.json", "validate.json", "validate-build-log.json"):
        src = target_dir(tid) / name
        if src.exists():
            shutil.move(str(src), str(dest / name))
    _log({"tid": tid, "stage": "drop_unresolved", "bugs": bad})
    return bad


def _publish_sentinel_repair(tid: str) -> list[str] | None:
    """Publication: the fresh-image check failed only on the environment sentinel (every subtask resolved,
    a few stored base-passing tests failed on the untouched tree): treat as `_sentinel_repair`."""
    import glob
    err = read(target_dir(tid) / "image-delivery-error.json", {})
    if not err:
        return None
    for f in glob.glob(str(ROOT / "resources" / "prebuilt" / tid / "*" / "verifier-fresh-check.json")):
        fc = read(pathlib.Path(f), {})
        o = fc.get("oracle") or {}
        r = o.get("reward") or {}
        n = r.get("n_subtasks") or 0
        if not n or r.get("n_resolved") != n or not r.get("n_regressions"):
            continue
        import re as _re
        m = _re.search(r"pristine tree fails (\d+) reference test\(s\) \(passed in every recorded base run\): (.*)", o.get("log_tail") or "")
        if not m or "..." in m.group(2)[-6:]:
            continue
        regs = [x.strip() for x in m.group(2).strip().split(", ") if x.strip()]
        if len(regs) != int(r.get("n_regressions")):
            continue
        fake = {"status": "validation_failed", "oracle": {"error": "environment sentinel", "regressions": regs,
                                                          "reward": r, "subtasks": {f"s{i}": True for i in range(n)}}}
        return _sentinel_repair(tid, fake)
    return None


async def _deliver(spec: dict[str, Any], gates: Gates, depth: int = 0) -> None:
    import fcntl
    from . import package, validate, publish
    tid = spec["tid"]
    # One delivery per target at a time across processes (a sweep may meet a run process's delivery).
    with open(target_dir(tid) / "deliver.lock", "a") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            return
        pkg = await _staged("package", tid, None, package.run, spec)
        if not isinstance(pkg, dict) or pkg.get("status") != "packaged":
            return
        val = await _staged("validate", tid, gates.validate, validate.run, spec, attempts=3)
        for _round in range(2):
            if not _sentinel_repair(tid, val):
                break
            pkg = await _staged("package", tid, None, package.run, spec, True)
            if not (isinstance(pkg, dict) and pkg.get("status") == "packaged"):
                return
            val = await _staged("validate", tid, gates.validate, validate.run, spec, True, attempts=3)
        if depth == 0 and _drop_unresolved(tid, val):
            from . import compose
            lock.close()
            comp = await _staged("compose", tid, gates.compose, compose.run, spec)
            if isinstance(comp, dict) and comp.get("status") == "composed":
                await _deliver(spec, gates, depth + 1)
            return
        if isinstance(val, dict) and val.get("status") == "validated":
            async with gates.validate:
                await _guarded("publish", tid, asyncio.to_thread(publish.run, spec))
            if depth == 0 and _publish_sentinel_repair(tid):
                for f in ("image-delivery-error.json", "publication-retries.json", "export.json"):
                    (target_dir(tid) / f).unlink(missing_ok=True)
                pkg = await _staged("package", tid, None, package.run, spec, True)
                if isinstance(pkg, dict) and pkg.get("status") == "packaged":
                    val = await _staged("validate", tid, gates.validate, validate.run, spec, True, attempts=3)
                    if isinstance(val, dict) and val.get("status") == "validated":
                        async with gates.validate:
                            await _guarded("publish", tid, asyncio.to_thread(publish.run, spec))


async def seed_flow(seed: str, gates: Gates) -> None:
    from .seedstage import select_targets
    targets = await _guarded("targets", seed, select_targets(seed))
    if not isinstance(targets, list):
        return
    await asyncio.gather(*(chain(t, gates) for t in targets))
    _log({"seed": seed, "stage": "seed_done"})


async def cmd_run(a) -> None:
    """Every target of the seeds; chains start round-robin across seeds, so each seed (and language)
    gets environment and bug slots from the start instead of after the seeds listed before it."""
    from .seedstage import select_targets
    _loop_setup()
    seeds = list(a.seeds) or language_seeds(a.language)
    gates = Gates()
    _log({"stage": "run_start", "seeds": seeds})
    board_task = asyncio.create_task(_board_loop())
    try:
        lists = await asyncio.gather(*(_guarded("targets", s, select_targets(s)) for s in seeds))
        per_seed = [x if isinstance(x, list) else [] for x in lists]
        order = [t for i in range(max((len(x) for x in per_seed), default=0)) for x in per_seed if i < len(x) for t in [x[i]]]
        tasks = []
        for t in order:
            tasks.append(asyncio.create_task(chain(t, gates)))
            await asyncio.sleep(0)  # let each chain queue on the gates in this order
        await asyncio.gather(*tasks)
    finally:
        board_task.cancel()
        await asyncio.to_thread(board)
    _log({"stage": "run_done", "seeds": seeds})


async def _board_loop() -> None:
    """One board refresh every few minutes across all run processes (the board scans the whole batch)."""
    path = ROOT / "state" / "board.json"
    while True:
        try:
            age = time.time() - path.stat().st_mtime if path.exists() else 1e9
            if age > 300:
                await asyncio.to_thread(board)
        except Exception as error:  # noqa: BLE001
            _log({"stage": "board", "error": str(error)[-300:]})
        await asyncio.sleep(120 + 60 * (os.getpid() % 5))


def board() -> dict[str, Any]:
    from .common import item_id
    from .mapping import mapping_dir
    seeds = sorted(p.name for p in (ROOT / "seeds").glob("*") if (p / "targets.json").exists())
    rows = []
    totals: Counter = Counter()
    for seed in seeds:
        q = seed_question(seed)
        cards = transferable_cards(seed)
        c: Counter = Counter()
        for t in read(ROOT / "seeds" / seed / "targets.json"):
            tid = t["tid"]
            c["targets"] += 1
            e = read(target_dir(tid) / "env.json", {})
            if not e:
                continue
            c["env_" + str(e.get("status"))] += 1
            if e.get("status") != "ready":
                continue
            for card in cards:
                mid = item_id("m", tid, card["source_bug_id"])
                m = read(mapping_dir(mid) / "result.json", {})
                if m:
                    c["map_" + str(m.get("status"))] += 1
                rv = read(mapping_dir(mid) / "review.json", {})
                if rv.get("status"):
                    c["review_" + rv["status"]] += 1
                if rv.get("status") == "approved":
                    b = read(bug_dir(rv["bug_id"]) / "result.json", {})
                    if b:
                        c["bug_" + str(b.get("status")) + ("" if b.get("status") == "accepted" else "@" + str(b.get("phase")))] += 1
            comp = read(target_dir(tid) / "compose" / "result.json", {})
            if comp:
                c["compose_" + str(comp.get("status"))] += 1
                if comp.get("status") == "composed":
                    c["subtasks_composed"] += comp.get("n_bugs", 0)
            if read(target_dir(tid) / "package.json", {}).get("status") == "packaged":
                c["packaged"] += 1
            v = read(target_dir(tid) / "validate.json", {})
            if v:
                c["validate_" + str(v.get("status"))] += 1
            if (target_dir(tid) / "export.json").exists():
                c["exported"] += 1
        rows.append({"seed": seed, "language": q.get("language"), "repo": q.get("repo"), "cards": len(cards), **dict(c)})
        totals.update(c)
    by_language: dict[str, Counter] = {}
    for r in rows:
        by_language.setdefault(str(r.get("language")), Counter()).update({k: v for k, v in r.items() if isinstance(v, int) and k != "cards"})
    value = {"at": time.time(), "seeds": rows, "totals": dict(totals), "by_language": {k: dict(v) for k, v in by_language.items()}}
    save(ROOT / "state" / "board.json", value)
    exported = [read(p) for p in sorted((ROOT / "targets").glob("*/export.json"))]
    save(ROOT / "exports" / "overview.json", {"at": time.time(), "n_tasks": len(exported), "n_subtasks": sum(e.get("n_subtasks", 0) for e in exported),
                                              "by_language": dict(Counter(e.get("language") for e in exported)),
                                              "tasks": [{k: e.get(k) for k in ("task", "path", "sha256", "n_subtasks", "language", "seed", "repo")} for e in exported]})
    return value


async def cmd_chain(a) -> None:
    """The whole chain for the given targets (e.g. ones whose earlier result was superseded)."""
    _loop_setup()
    targets = {}
    for f in (ROOT / "seeds").glob("*/targets.json"):
        for t in read(f, []) or []:
            targets[t["tid"]] = t
    chosen = [targets[x] for x in a.tids if x in targets]
    gates = Gates()
    _log({"stage": "chain_start", "tids": [t["tid"] for t in chosen]})
    await asyncio.gather(*(chain(t, gates) for t in chosen))
    _log({"stage": "chain_done", "tids": [t["tid"] for t in chosen]})


def stuck_deliveries(min_age: float = 900) -> list[str]:
    """Composed targets whose delivery stopped: no package (composed more than `min_age` s ago), a
    validation that ended in an infrastructure error, or a validated task without an export."""
    out = []
    now = time.time()
    for d in sorted((ROOT / "targets").iterdir()):
        comp = d / "compose" / "result.json"
        if not comp.exists() or (d / "export.json").exists():
            continue
        if read(comp, {}).get("status") != "composed":
            continue
        pkg = read(d / "package.json", {}) if (d / "package.json").exists() else {}
        val = read(d / "validate.json", {}) if (d / "validate.json").exists() else {}
        if pkg.get("status") == "package_failed":
            continue
        if pkg.get("status") != "packaged":
            if now - comp.stat().st_mtime >= min_age:
                out.append(d.name)
        elif val.get("status") in ("validation_infra_error", "validated"):
            out.append(d.name)
    return out


async def cmd_deliver(a) -> None:
    """Packaging, final validation and export of composed targets (`--stuck`: those whose delivery stopped)."""
    _loop_setup()
    tids = list(a.tids) + (await asyncio.to_thread(stuck_deliveries) if a.stuck else [])
    specs = [read(target_dir(t) / "env.json", {}) for t in dict.fromkeys(tids)]
    specs = [x for x in specs if x.get("status") == "ready" and read(target_dir(x["tid"]) / "compose" / "result.json", {}).get("status") == "composed"]
    gates = Gates()
    _log({"stage": "deliver_start", "tids": [x["tid"] for x in specs]})
    await asyncio.gather(*(_deliver(x, gates) for x in specs))
    done = {x["tid"]: (target_dir(x["tid"]) / "export.json").exists() for x in specs}
    _log({"stage": "deliver_done", "exported": [t for t, v in done.items() if v], "not_exported": [t for t, v in done.items() if not v]})
    print(json.dumps(done))


async def cmd_status(a) -> None:
    value = await asyncio.to_thread(board)
    print(json.dumps(value["totals"], ensure_ascii=False, sort_keys=True))
    for r in value["seeds"]:
        print(json.dumps(r, ensure_ascii=False, sort_keys=True))


async def cmd_seeds(a) -> None:
    for s in language_seeds(a.language):
        q = seed_question(s)
        print(json.dumps({"seed": s, "language": q.get("language"), "repo": q.get("repo"), "cards": len(transferable_cards(s))}, ensure_ascii=False))



async def cmd_publish(a):
    from .publish import run
    _loop_setup()
    gate=asyncio.Semaphore(a.workers)
    async def one(tid):
        async with gate:
            value=await _guarded("publish",tid,asyncio.to_thread(run,read(target_dir(tid)/"env.json")))
            print(json.dumps({"tid":tid,"status":value.get("status") if isinstance(value,dict) else "error"}),flush=True)
    await asyncio.gather(*(one(tid) for tid in a.tids))

def main(argv=None) -> None:
    p = argparse.ArgumentParser(prog="mtnative")
    sub = p.add_subparsers(dest="cmd", required=True)
    s = sub.add_parser("blueprints"); s.add_argument("seeds", nargs="+")
    s = sub.add_parser("targets"); s.add_argument("seeds", nargs="+"); s.add_argument("--top-k", type=int, default=300); s.add_argument("--keep", type=int, default=100); s.add_argument("--workers", type=int, default=4)
    s = sub.add_parser("env"); s.add_argument("seed"); s.add_argument("--n", type=int, default=2); s.add_argument("--skip", type=int, default=0)
    s = sub.add_parser("map"); s.add_argument("tid"); s.add_argument("--limit", type=int, default=0)
    s = sub.add_parser("bug"); s.add_argument("tid"); s.add_argument("--limit", type=int, default=0)
    for name in ("compose", "package", "validate"):
        s = sub.add_parser(name); s.add_argument("tid")
    s = sub.add_parser("seeds"); s.add_argument("--language", default=None)
    s = sub.add_parser("run"); s.add_argument("seeds", nargs="*"); s.add_argument("--language", default=None)
    sub.add_parser("status")
    s = sub.add_parser("chain"); s.add_argument("tids", nargs="+")
    s = sub.add_parser("deliver"); s.add_argument("tids", nargs="*"); s.add_argument("--stuck", action="store_true")
    s = sub.add_parser("publish"); s.add_argument("tids", nargs="+"); s.add_argument("--workers", type=int, default=4)
    a = p.parse_args(argv)
    from paperpipe import model
    handlers = {"blueprints": cmd_blueprints, "targets": cmd_targets, "env": cmd_env, "map": cmd_map, "bug": cmd_bug,
                "compose": cmd_stage, "package": cmd_stage, "validate": cmd_stage, "seeds": cmd_seeds, "run": cmd_run,
                "status": cmd_status, "chain": cmd_chain, "deliver": cmd_deliver, "publish": cmd_publish}
    model.run(handlers[a.cmd](a))


if __name__ == "__main__":
    main(sys.argv[1:])
