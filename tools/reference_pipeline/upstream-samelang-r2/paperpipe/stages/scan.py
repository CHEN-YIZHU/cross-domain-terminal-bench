"""S1 scan + S2 SZZ for one repository, inside one CCE session.

Threshold (decided 2026-11-13 from the repository profile): a repository continues only when
|DeepSWE fix PRs ∪ mainline PRs that change source and tests and carry fix words| >= min_fix_prs.
"""
from __future__ import annotations

import io
import json
import pathlib
import tarfile
import tempfile
import time

from .. import catalog
from ..cce import CCEError, CCEUnknown, Session
from ..common import CODE_DIR, config, read, record_stage, repo_dir, save, stage_result

REMOTE = CODE_DIR / "remote" / "scan_remote.py"


def run(repo: str) -> dict:
    cfg = config()
    out = repo_dir(repo)
    done = stage_result(repo, "szz") or stage_result(repo, "scan")
    if done and done.get("status") in {"below_threshold", "szz_done", "clone_failed", "history_fetch_timeout"}:
        return done
    started = time.time()
    fixes = catalog.fix_records(repo)
    save(out / "catalog-fixes.json", {"repo": repo, "prs": {str(k): v for k, v in fixes.items()}})
    # A repository whose earlier scan lost its session (very large histories) gets the retry size.
    retry = any(out.glob("scan-exception-*.json"))
    cpu, mem = (cfg.get("retry_cpu", cfg["scan_cpu"]), cfg.get("retry_memory_gib", cfg["scan_memory_gib"])) if retry else (cfg["scan_cpu"], cfg["scan_memory_gib"])
    with Session("scan", cfg["images"]["bootstrap"], cpu, mem, minutes=cfg["scan_session_minutes"], slot_pool="scan") as s:
        s.put(REMOTE, "/tmp/scan_remote.py")
        r = s.run(f"python3 /tmp/scan_remote.py phase-a {repo} /work /work/a.json", timeout=cfg["scan_timeout_seconds"])
        if r["rc"] != 0:
            return record_stage(repo, "scan", {"status": "scan_error", "stderr": r["stderr"][-2000:], "wall_seconds": time.time() - started}) and read(out / "scan.json")
        a = s.get_json("/work/a.json")
        save(out / "scan-a.json", a)
        if a["status"] != "scanned":
            record_stage(repo, "scan", {"status": a["status"], "error": a.get("error"), "wall_seconds": time.time() - started})
            return read(out / "scan.json")
        mapped = {p["pr"]: p for p in a["prs"]}
        fixlike = {p["pr"] for p in a["prs"] if p["n_source"] and p["n_test"] and p["fixlike"]}
        union = fixlike | set(fixes)
        summary = {
            "first_parent_commits": a["first_parent_commits"], "pr_refs": a["pr_refs"], "merged_prs": a["merged_prs"],
            "test_bearing": a["test_bearing"], "fixlike_test_bearing": len(fixlike), "catalog_fix_prs": len(fixes),
            "catalog_fix_on_mainline": len(set(fixes) & set(mapped)), "fix_prs_union": len(union), "methods": a["methods"],
            "phase_a_seconds": a.get("wall_seconds"), "threshold": cfg["min_fix_prs"], "history": a.get("history"),
            "off_first_parent_prs": a.get("off_first_parent_prs"),
        }
        if len(union) < cfg["min_fix_prs"]:
            record_stage(repo, "scan", {**summary, "status": "below_threshold", "wall_seconds": time.time() - started})
            return read(out / "scan.json")
        record_stage(repo, "scan", {**summary, "status": "passed", "wall_seconds": time.time() - started})
        keep = {
            "prs": [p for p in a["prs"] if (p["n_source"] and p["n_test"]) or p["pr"] in fixes],
            "curve_prs": sorted(union & set(mapped)),
            "mainline": a["mainline"],
            "tags": a["tags"],
        }
        with tempfile.NamedTemporaryFile("w", suffix=".json", delete=False) as f:
            json.dump(keep, f)
            keep_path = f.name
        s.put(keep_path, "/work/keep.json")
        pathlib.Path(keep_path).unlink()
        r = s.run(f"python3 /tmp/scan_remote.py phase-b {repo} /work /work/keep.json /work/b.json --threads {cfg['szz_threads']}", timeout=cfg["szz_timeout_seconds"])
        if r["rc"] != 0:
            record_stage(repo, "szz", {"status": "szz_error", "stderr": r["stderr"][-2000:]})
            return read(out / "szz.json")
        b = s.get_json("/work/b.json")
        if b.get("status") == "szz_done":
            blob = s.get_bytes("/work/patches.tar.gz")
            with tarfile.open(fileobj=io.BytesIO(blob), mode="r:gz") as t:
                for member in t.getmembers():
                    name = pathlib.PurePosixPath(member.name)
                    if member.isfile() and len(name.parts) == 2 and name.parts[0] == "patches" and name.name.endswith(".diff"):
                        (out / "patches").mkdir(parents=True, exist_ok=True)
                        (out / "patches" / name.name).write_bytes(t.extractfile(member).read())
    save(out / "szz-detail.json", b)
    record_stage(repo, "szz", {"status": b["status"], "candidates": len(b.get("candidates", [])), "szz_intervals": b.get("szz_intervals"),
                               "curve_peak": b.get("curve_peak"), "base_candidates": b.get("base_candidates", []),
                               "prefilter_rejections": b.get("prefilter_rejections"), "timings": b.get("timings"), "wall_seconds": time.time() - started})
    return read(out / "szz.json")
