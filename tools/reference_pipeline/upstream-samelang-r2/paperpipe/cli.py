"""Command line entry points: scope building, stage runs over many repositories, status."""
from __future__ import annotations

import argparse
import collections
import concurrent.futures
import json
import os
import pathlib
import sys
import time
import traceback

from .common import ROOT, config, mtimes, note_session_lost, read, repo_dir, save


def build_scope(args) -> None:
    cfg = config()
    rows = read(cfg["deepswe_repo_counts"])
    counts: dict[str, list] = {}
    for repo, n in rows:
        key = repo.lower()
        entry = counts.setdefault(key, [repo, 0])
        entry[1] += n
    scope = sorted(([r, n] for r, n in counts.values() if n >= cfg["scope_min_records"]), key=lambda x: (-x[1], x[0].lower()))
    save(ROOT / "inputs" / "scope.json", {"min_records": cfg["scope_min_records"], "repositories": scope, "count": len(scope), "at": time.time()})
    print(json.dumps({"scope": len(scope), "min_records": cfg["scope_min_records"]}))


def _repos(args) -> list[str]:
    if args.repos:
        return args.repos
    scope = [r for r, _ in read(ROOT / "inputs" / "scope.json")["repositories"]]
    if getattr(args, "order", "scope") == "peak":
        # Expensive stages go to the repositories with the highest SZZ concurrency estimate first.
        ranked = []
        for repo in scope:
            path = repo_dir(repo) / "szz.json"
            if path.exists():
                szz = read(path)
                if szz.get("status") == "szz_done" and (szz.get("curve_peak") or 0) >= args.min_peak:
                    ranked.append((-(szz.get("curve_peak") or 0), repo))
        scope = [r for _, r in sorted(ranked)]
    return scope[args.offset: args.offset + args.limit]


def funnel(args) -> None:
    """Per-stage status counts and bug counts across all repositories of the batch."""
    stages = collections.defaultdict(collections.Counter)
    totals = collections.Counter()
    for d in sorted((ROOT / "repos").iterdir()):
        for name in STAGES:
            f = d / f"{name}.json"
            if f.exists():
                v = read(f)
                stages[name][v.get("status")] += 1
                if name == "candidates":
                    totals["accepted_candidates"] += len(v.get("accepted", []))
                if name == "migrate" and v.get("status") == "migrated":
                    totals["reproduced_original"] += len(v.get("reproduced_original", []))
                    totals["rebased_equivalent"] += len(v.get("equivalent", []))
                if name == "qc" and v.get("status") == "qc_done":
                    totals["qc_passed"] += len(v.get("passed", []))
                if name == "compat" and v.get("status") == "compat_done":
                    totals["compat_selected"] += len(v.get("selected", []))
                if name == "validate" and v.get("status") == "validated":
                    totals["validated_tasks"] += 1
                    totals["validated_bugs"] += v.get("n_subtasks", 0)
    print(json.dumps({"stages": {k: dict(v) for k, v in stages.items()}, "totals": dict(totals)}, indent=1, ensure_ascii=False))


STAGES = ("scan", "candidates", "bases", "migrate", "qc", "compat", "package", "validate", "publish")
# Status values that let a repository continue to the next stage.
CONTINUE = {"scan": {"szz_done"}, "candidates": {"candidates_done"}, "bases": {"base_selected"}, "migrate": {"migrated"},
            "qc": {"qc_done"}, "compat": {"compat_done"}, "package": {"packaged"}, "validate": {"validated"}, "publish": {"published"}}


def stage_fn(name: str):
    import importlib

    module = {"bases": "reproduce"}.get(name, name)
    return importlib.import_module(f".stages.{module}", __package__).run


def pipeline(repo: str, until: str = "publish") -> dict:
    """Run the stages in order for one repository, stopping at the first terminal status."""
    value: dict = {}
    for name in STAGES[: STAGES.index(until) + 1]:
        value = stage_fn(name)(repo) or {}
        if value.get("status") not in CONTINUE[name]:
            st_path = repo_dir(repo) / "status.json"
            cur = read(st_path, {}) if st_path.exists() else {}
            if (cur.get("stage"), cur.get("status")) != (name, value.get("status")):
                save(st_path, {"repo": repo, "stage": name, "status": value.get("status"), "at": value.get("finished_at") or time.time(), "code_version": value.get("code_version", "")})
            return {**value, "stopped_at": name}
    return value


def run_stage(args) -> None:
    fn = (lambda repo: pipeline(repo, args.until)) if args.stage == "pipeline" else stage_fn(args.stage)
    repos = _repos(args)
    log = ROOT / "logs" / f"{args.stage}-{time.strftime('%Y%m%d-%H%M%S')}.jsonl"
    log.parent.mkdir(parents=True, exist_ok=True)

    def one(repo: str):
        t = time.time()
        try:
            value = fn(repo)
            row = {"repo": repo, "status": (value or {}).get("status"), "seconds": round(time.time() - t, 1)}
        except Exception as error:  # recorded per repository, the batch continues
            row = {"repo": repo, "status": "exception", "type": type(error).__name__, "error": str(error)[-600:], "seconds": round(time.time() - t, 1)}
            save(repo_dir(repo) / f"{args.stage}-exception-{time.time_ns()}.json", {**row, "traceback": traceback.format_exc()})
            note_session_lost(repo, str(error))
        with log.open("a") as f:
            f.write(json.dumps(row, ensure_ascii=False) + "\n")
        print(json.dumps(row, ensure_ascii=False), flush=True)
        return row

    with concurrent.futures.ThreadPoolExecutor(max_workers=args.workers) as pool:
        rows = list(pool.map(one, repos))
    print(json.dumps({"stage": args.stage, "repos": len(rows), "statuses": collections.Counter(r["status"] for r in rows)}, ensure_ascii=False))


def _terminal(repo: str) -> bool:
    """True once the repository stopped at a non-continuing status or finished validation."""
    st = read(repo_dir(repo) / "status.json", {}) if (repo_dir(repo) / "status.json").exists() else {}
    stage, value = st.get("stage"), st.get("status")
    if stage == "publish":
        return value == "published"
    if stage == "validate":
        if value == "validation_failed": return True
        if value == "validated":
            d=read(repo_dir(repo)/"image-delivery.json",{})
            return d.get("status")=="published" and d.get("schema")=="harbor-scored-prebuilt-v2"
    records = {**CONTINUE, "scan": {"passed", "szz_done"}, "szz": {"szz_done"}}
    return stage in records and value not in records[stage]


def _pid_alive(pid, marker: str = "") -> bool:
    try:
        cmd = pathlib.Path(f"/proc/{int(pid)}/cmdline").read_bytes()
    except (OSError, ValueError, TypeError):
        return False
    return marker.encode() in cmd


def live_drives(exclude: int | None = None) -> dict[int, dict]:
    """State of every other live drive process (rolling upgrades run two drives side by side)."""
    out = {}
    paths = list((ROOT / "public" / "drives").glob("*.json")) + [ROOT / "public" / "drive-state.json"]  # the latter: pre-r16 drives
    for path in paths:
        value = read(path, {}) if path.exists() else {}
        pid = value.get("pid")
        if pid and pid != exclude and _pid_alive(pid, "'drive'"):
            out[pid] = value
    return out


def _preload() -> None:
    """Import every stage and the model/HTTP client stacks once, in the main thread.

    Worker threads importing the same modules for the first time at the same moment can be handed
    a partially initialised module (seen 2026-11-13 at drive start: `httpx` has no attribute
    `TimeoutException`), which failed those repositories once.
    """
    for name in STAGES:
        stage_fn(name)
    import httpx  # noqa: F401
    import openai  # noqa: F401
    # litellm fetches its model price table from GitHub at import unless told to use its local copy;
    # D1 makes no internet requests (the fetch timed out there).
    os.environ.setdefault("LITELLM_LOCAL_MODEL_COST_MAP", "True")
    try:
        import litellm  # type: ignore
        from minisweagent.agents.default import DefaultAgent  # type: ignore  # noqa: F401
        from minisweagent.models.litellm_model import LitellmModel  # type: ignore  # noqa: F401
    except ImportError:
        return
    # The agent's cost lookup (ignored by design) cannot map our model id to a provider and
    # printed litellm's provider-list banner on every agent step.
    litellm.suppress_debug_info = True


def drive(args) -> None:
    """Keep `workers` repositories in the pipeline, highest SZZ peak first, until `target` tasks validate.

    Only repositories whose scan already finished are considered; the scope scan runs in its own
    process. A repository whose run raised is retried once; a second exception parks it.

    Rolling upgrade: every drive publishes `public/drives/<pid>.json`. A new drive skips the
    repositories other live drives are running and only fills the remaining capacity; a drive
    whose `public/drives/<pid>.drain` exists launches nothing new and exits once its own
    repositories finish (`paperpipe drain --pid N`).
    """
    me = os.getpid()
    _preload()
    state_path = ROOT / "logs" / "drive-state.json"
    log = ROOT / "logs" / f"drive-{time.strftime('%Y%m%d-%H%M%S')}-{me}.jsonl"
    mine = ROOT / "public" / "drives" / f"{me}.json"
    drain = ROOT / "public" / "drives" / f"{me}.drain"
    release = pathlib.Path.cwd().name
    running: dict[str, concurrent.futures.Future] = {}
    started_at: dict[str, float] = {}
    peaks: dict[str, tuple] = {}
    terminal: dict[str, tuple] = {}
    last_scan = 0.0

    def validated() -> int:
        dirs = list((ROOT / "repos").iterdir())
        stamps = mtimes([d / "validate.json" for d in dirs])
        return sum(1 for p, m in stamps.items() if m is not None and read(p, {}).get("status") == "validated")

    def note_exception(repo: str) -> int:
        state = read(state_path, {"exceptions": {}})
        state.setdefault("exceptions", {})[repo] = state["exceptions"].get(repo, 0) + 1
        save(state_path, state)
        return state["exceptions"][repo]

    def refresh_peaks() -> None:
        dirs = list((ROOT / "repos").iterdir())
        stamps = mtimes([d / "szz.json" for d in dirs])
        changed = [d for d in dirs if stamps[d / "szz.json"] is not None and not (d.name in peaks and peaks[d.name][0] == stamps[d / "szz.json"])]
        with concurrent.futures.ThreadPoolExecutor(max_workers=32) as pool:
            values = list(pool.map(lambda d: read(d / "szz.json", {}), changed))
        for d, szz in zip(changed, values):
            ok = szz.get("status") == "szz_done" and szz.get("repo")
            peaks[d.name] = (stamps[d / "szz.json"], (szz.get("curve_peak") or 0) if ok else -1, szz.get("repo"))

    status_stamps: dict[pathlib.Path, int | None] = {}

    def is_terminal(repo: str) -> bool:
        path = repo_dir(repo) / "status.json"
        mtime = status_stamps.get(path) if path in status_stamps else (mtimes([path])[path])
        if mtime is None:
            return False
        hit = terminal.get(repo)
        if hit and hit[0] == mtime:
            return hit[1]
        value = _terminal(repo)
        terminal[repo] = (mtime, value)
        return value

    progress_cache: dict[str, tuple] = {}

    def progress(key: str) -> int:
        path = ROOT / "repos" / key / "status.json"
        mtime = status_stamps.get(path)
        if mtime is None:
            return 0
        hit = progress_cache.get(key)
        if hit and hit[0] == mtime:
            return hit[1]
        stage = read(path, {}).get("stage")
        value = STAGES.index(stage) if stage in STAGES and stage != "scan" else 0
        progress_cache[key] = (mtime, value)
        return value

    def one(repo: str) -> dict:
        t = time.time()
        try:
            value = pipeline(repo, args.until)
            row = {"repo": repo, "status": value.get("status"), "stopped_at": value.get("stopped_at"), "seconds": round(time.time() - t, 1)}
        except Exception as error:
            row = {"repo": repo, "status": "exception", "type": type(error).__name__, "error": str(error)[-600:], "seconds": round(time.time() - t, 1)}
            save(repo_dir(repo) / f"drive-exception-{time.time_ns()}.json", {**row, "traceback": traceback.format_exc()})
            note_session_lost(repo, str(error))
        with log.open("a") as f:
            f.write(json.dumps({**row, "release": release, "at": time.time()}, ensure_ascii=False) + "\n")
        return row

    with concurrent.futures.ThreadPoolExecutor(max_workers=args.workers) as pool:
        while True:
            for repo in [r for r, f in running.items() if f.done()]:
                row = running.pop(repo).result()
                started_at.pop(repo, None)
                if row["status"] == "exception":
                    note_exception(repo)
            draining = drain.exists()
            others = live_drives(exclude=me)
            busy_elsewhere = {k for v in others.values() for k in (v.get("running") or {})}
            done = validated()
            from .limiter import LIMITER

            save(mine, {"at": time.time(), "pid": me, "release": release, "workers": args.workers, "target": args.target, "validated": done,
                        "draining": draining, "running": {repo_dir(r).name: started_at.get(r) for r in running}, "model": LIMITER.snapshot()})
            if done >= args.target:
                print(json.dumps({"target_reached": done}), flush=True)
                break
            free = args.workers - len(running) - len(busy_elsewhere)
            if free > 0 and not draining:
                if time.time() - last_scan > args.rescan:
                    refresh_peaks()
                    last_scan = time.time()
                exceptions = read(state_path, {"exceptions": {}}).get("exceptions", {})
                # One parallel stat pass per round instead of one serial stat per repository.
                status_stamps.clear()
                status_stamps.update(mtimes([ROOT / "repos" / key / "status.json" for key, (_, peak, _) in peaks.items() if peak >= args.min_peak]))
                stale = [path for path, m in status_stamps.items() if m is not None and (progress_cache.get(path.parent.name) or (None,))[0] != m]
                with concurrent.futures.ThreadPoolExecutor(max_workers=32) as reader:
                    for path, value in zip(stale, reader.map(lambda p: read(p, {}), stale)):
                        stage = value.get("stage")
                        progress_cache[path.parent.name] = (status_stamps[path], STAGES.index(stage) if stage in STAGES and stage != "scan" else 0)
                # Repositories that already got past candidate screening resume first (their
                # environments and measurements exist); new ones follow by SZZ peak.
                order = sorted(peaks.items(), key=lambda kv: (-progress(kv[0]), -kv[1][1]))
                for key, (_, peak, repo) in order:
                    if free <= 0:
                        break
                    if peak < args.min_peak:
                        continue
                    if not repo or repo in running or key in busy_elsewhere or exceptions.get(repo, 0) >= 2 or is_terminal(repo):
                        continue
                    running[repo] = pool.submit(one, repo)
                    started_at[repo] = time.time()
                    free -= 1
            if not running and (draining or args.once):
                break
            time.sleep(args.poll)
    mine.unlink(missing_ok=True)
    drain.unlink(missing_ok=True)


def drain(args) -> None:
    """Ask a drive to stop launching repositories and exit after its own finish."""
    targets = [args.pid] if args.pid else [pid for pid in live_drives() if pid != args.keep]
    for pid in targets:
        (ROOT / "public" / "drives" / f"{pid}.drain").parent.mkdir(parents=True, exist_ok=True)
        (ROOT / "public" / "drives" / f"{pid}.drain").write_text(str(time.time()))
    print(json.dumps({"draining": targets}))


def status(args) -> None:
    counter = collections.Counter()
    for path in (ROOT / "repos").glob("*/status.json"):
        s = read(path)
        counter[(s.get("stage"), s.get("status"))] += 1
    print(json.dumps({f"{k[0]}:{k[1]}": v for k, v in counter.most_common()}, indent=1))


def main(argv=None) -> None:
    p = argparse.ArgumentParser(prog="paperpipe")
    sub = p.add_subparsers(dest="cmd", required=True)
    sub.add_parser("scope").set_defaults(fn=build_scope)
    r = sub.add_parser("run")
    r.add_argument("stage", choices=[*STAGES, "pipeline"])
    r.add_argument("--until", default="publish", choices=STAGES)
    r.add_argument("--repos", nargs="*")
    r.add_argument("--offset", type=int, default=0)
    r.add_argument("--limit", type=int, default=10)
    r.add_argument("--workers", type=int, default=4)
    r.add_argument("--order", choices=["scope", "peak"], default="scope")
    r.add_argument("--min-peak", type=int, default=4)
    r.set_defaults(fn=run_stage)
    sub.add_parser("funnel").set_defaults(fn=funnel)
    bd = sub.add_parser("board")
    bd.add_argument("--loop", type=int, default=60)
    bd.add_argument("--once", action="store_true")
    bd.set_defaults(fn=lambda a: __import__("paperpipe.board", fromlist=["loop"]).loop(a.loop, a.once))
    d = sub.add_parser("drive")
    d.add_argument("--target", type=int, default=2000)
    d.add_argument("--workers", type=int, default=8)
    d.add_argument("--until", default="publish", choices=STAGES)
    d.add_argument("--min-peak", type=int, default=4)
    d.add_argument("--poll", type=int, default=60)
    d.add_argument("--once", action="store_true", help="exit when nothing is left to start")
    d.add_argument("--rescan", type=int, default=300, help="seconds between scans of repos/*/szz.json")
    d.set_defaults(fn=drive)
    dr = sub.add_parser("drain")
    dr.add_argument("--pid", type=int)
    dr.add_argument("--keep", type=int, help="drain every live drive except this pid")
    dr.set_defaults(fn=drain)
    sub.add_parser("status").set_defaults(fn=status)
    sub.add_parser("reap").set_defaults(fn=lambda a: print(json.dumps(__import__("paperpipe.cce", fromlist=["reap"]).reap(), indent=1)))
    m = sub.add_parser("mirror")
    m.add_argument("names", nargs="*")
    m.add_argument("--workers", type=int, default=4)
    m.add_argument("--via", choices=["cce", "d1"], default="cce")
    m.set_defaults(fn=lambda a: getattr(__import__("paperpipe.images", fromlist=["mirror"]), "mirror_cce" if a.via == "cce" else "mirror")(a.names or None, a.workers))
    args = p.parse_args(argv)
    args.fn(args)


if __name__ == "__main__":
    main(sys.argv[1:])
