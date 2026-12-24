"""Read-only dashboard snapshot for the 8795 panel (`/mechanism?batch=swe-sweep`).

`paperpipe board --loop 60` rewrites `public/board.json` atomically. Per-repository records are
re-read only when that repository's `status.json` changed, so a loop over thousands of
repositories on PFS stays cheap. Nothing here writes outside `public/`.
"""
from __future__ import annotations

import collections
import concurrent.futures
import fcntl
import json
import os
import pathlib
import statistics
import time
from typing import Any

from .common import ROOT, config, mtimes, read, save

STAGES = ("scan", "candidates", "bases", "migrate", "qc", "compat", "package", "validate", "publish")
CONTINUE = {"scan": {"passed", "szz_done"}, "szz": {"szz_done"}, "candidates": {"candidates_done"}, "bases": {"base_selected"},
            "migrate": {"migrated"}, "qc": {"qc_done"}, "compat": {"compat_done"}, "package": {"packaged"}, "validate": {"validated"}, "publish": {"published"}}
LABELS = {"scan": "Git 历史扫描与 SZZ", "candidates": "候选筛选（is_bug_lm）", "bases": "选 base（R1+R2 实测）", "migrate": "B.5 补丁迁移",
          "qc": "质检（十轮 hidden · R5 · rubric）", "compat": "E.3.3 兼容审查", "package": "官方格式打包",
          "validate": "终验（CCE 按 Dockerfile 重建 + 官方评分器）", "publish": "预构建双镜像交付（Harbor v2）"}
STATUS_LABELS = {"validation_infra_error": "终验构建或运行受网络影响（会重试）", "below_threshold": "修复 PR 不足 50", "clone_failed": "克隆失败", "history_fetch_timeout": "历史拉取超时", "scan_error": "扫描出错",
                 "szz_error": "SZZ 出错", "refetch_failed": "补全对象失败", "no_runnable_base": "没有能运行的 base",
                 "insufficient_upper_bound": "迁移后上界不足 4", "insufficient_after_prescreen": "迁移前 rubric 预筛后缺陷不足质检门槛", "insufficient_before_qc": "迁移后缺陷不足（少于 4 个或质检门槛）",
                 "upper_bound_below_cutoff": "最优 base 上被接受的候选不足门槛（提前止损）", "insufficient_after_qc": "质检或兼容审查后不足 4",
                 "base_runs_unstable": "base 测试十次不稳定", "compat_unverified": "兼容审查未覆盖全部缺陷", "validation_failed": "终验未通过",
                 "exception": "执行异常"}
RECORDS = ("scan", "szz", "candidates", "bases", "migrate", "qc", "compat", "package", "validate", "publish")


def _current_stage(stage: str | None, status: str | None) -> str:
    """The stage a repository is working on, from its last recorded stage and status."""
    if stage in (None, "scan"):
        return "scan"
    if stage == "szz":
        return "candidates" if status == "szz_done" else "scan"
    if stage in CONTINUE and status in CONTINUE[stage] and stage != "publish":
        return STAGES[STAGES.index(stage) + 1]
    return stage


def _repo_summary(d: pathlib.Path) -> dict[str, Any]:
    rec = {name: read(d / f"{name}.json", {}) if (d / f"{name}.json").exists() else {} for name in RECORDS}
    st = read(d / "status.json", {}) if (d / "status.json").exists() else {}
    s, z, c, b, m, q, k, p, v, pub = (rec[n] for n in RECORDS)
    if "publish" not in rec or not pub:
        imd = read(d / "image-delivery.json", {}) if (d / "image-delivery.json").exists() else {}
        if imd.get("status") == "published" and imd.get("schema") == "harbor-scored-prebuilt-v2":
            rec["publish"] = {"status": "published", "finished_at": imd.get("published_at")}
    out: dict[str, Any] = {
        "repo": st.get("repo") or s.get("repo"), "stage": st.get("stage"), "status": st.get("status"), "at": st.get("at"),
        "union": s.get("fix_prs_union"), "peak": z.get("curve_peak"),
        "finished": {n: rec[n].get("finished_at") for n in RECORDS if rec[n].get("finished_at")},
        "walls": {n: rec[n].get("wall_seconds") for n in RECORDS if isinstance(rec[n].get("wall_seconds"), (int, float))},
        "statuses": {n: rec[n].get("status") for n in RECORDS if rec[n].get("status")},
    }
    if c:
        out["candidates"] = {"alive": c.get("alive", 0), "accepted": len(c.get("accepted", [])), "with_issue": c.get("accepted_with_issue"),
                             "without_issue": c.get("accepted_without_issue"), "not_bug": (c.get("counts") or {}).get("not_bug", 0)}
    if b:
        sel = b.get("selected") or {}
        out["bases"] = {"selected_count": max(0, sel.get("count", 0) or 0), "tag": sel.get("tag"), "sha": sel.get("sha"), "measured": len(b.get("measured", []))}
    if m:
        out["migrate"] = {"reproduced": len(m.get("reproduced_original", [])), "attempted": m.get("attempted", 0),
                          "rebased": len(m.get("rebased_reproduced", [])), "equivalent": len(m.get("equivalent", []))}
    if q:
        out["qc"] = {"items": q.get("items", 0), "exec_ok": q.get("exec_ok", 0), "passed": len(q.get("passed", [])), "rubric_rejects": q.get("rubric_rejects") or {},
                     "exec_counts": q.get("exec_counts") or {}}
    if k:
        out["compat"] = {"selected": len(k.get("selected", [])), "dropped": len(k.get("dropped", [])), "conflicts": len(k.get("conflicts", []))}
    if p:
        out["package"] = {"task": p.get("task"), "n_subtasks": p.get("n_subtasks"), "version": p.get("version"), "base": p.get("base"),
                          "image": p.get("image"), "rebased_subtasks": p.get("rebased_subtasks"), "test_dirs": p.get("test_dirs")}
    if v:
        out["validate"] = {"status": v.get("status"), "oracle": v.get("oracle_reward"), "empty": v.get("empty_reward"),
                           "n_subtasks": v.get("n_subtasks"), "at": v.get("finished_at"), "reason": v.get("reason")}
    return out


def _held(pool: str, n: int) -> int:
    """Slots of a pool currently held by some process (non-blocking probe, released at once)."""
    root = ROOT / "resources" / "slots" / pool
    busy = 0
    for i in range(n):
        path = root / f"{i}.lock"
        if not path.exists():
            continue
        with path.open("a") as f:
            try:
                fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)
                fcntl.flock(f, fcntl.LOCK_UN)
            except BlockingIOError:
                busy += 1
    return busy


def _processes() -> dict[str, Any]:
    kinds: dict[str, list] = collections.defaultdict(list)
    if not pathlib.Path("/proc").is_dir():
        return {}
    for proc in pathlib.Path("/proc").iterdir():
        if not proc.name.isdigit():
            continue
        try:
            cmd = (proc / "cmdline").read_bytes().replace(b"\0", b" ").decode("utf-8", "replace")
        except OSError:
            continue
        if "paperpipe.cli import main" not in cmd or "python" not in cmd.split(" ", 1)[0]:
            continue
        cwd = ""
        try:
            cwd = os.readlink(proc / "cwd")
        except OSError:
            pass
        release = pathlib.Path(cwd).name if "/releases/" in cwd else None
        for kind in ("drive", "scan", "mirror", "board", "pipeline"):
            if f"'{kind}'" in cmd:
                kinds[kind].append({"pid": int(proc.name), "release": release})
                break
    return dict(kinds)


class Board:
    def __init__(self) -> None:
        self.cache: dict[str, tuple[int, dict]] = {}
        self.scope = None

    def repos(self) -> dict[str, dict]:
        current: dict[str, dict] = {}
        dirs = list((ROOT / "repos").iterdir())
        stamps = mtimes([d / "status.json" for d in dirs])
        todo = []
        for d in dirs:
            mtime = stamps[d / "status.json"]
            if mtime is None:
                continue
            hit = self.cache.get(d.name)
            if hit and hit[0] == mtime:
                current[d.name] = hit[1]
            else:
                todo.append((d, mtime, hit))

        def summary(d: pathlib.Path):
            try:
                return _repo_summary(d)
            except Exception:  # a half-written record is retried next round
                return None

        with concurrent.futures.ThreadPoolExecutor(max_workers=32) as pool:
            values = list(pool.map(lambda item: summary(item[0]), todo))
        for (d, mtime, hit), value in zip(todo, values):
            if value is None:
                if hit:
                    current[d.name] = hit[1]
                continue
            self.cache[d.name] = (mtime, value)
            current[d.name] = value
        return current

    def build(self) -> dict[str, Any]:
        cfg = config()
        now = time.time()
        if self.scope is None:
            self.scope = read(ROOT / "inputs" / "scope.json", {}).get("count")
        repos = self.repos()
        drives = []
        for path in list((ROOT / "public" / "drives").glob("*.json")) + [ROOT / "public" / "drive-state.json"]:
            value = read(path, {}) if path.exists() else {}
            pid = value.get("pid")
            try:
                if pid and b"'drive'" in pathlib.Path(f"/proc/{int(pid)}/cmdline").read_bytes():
                    drives.append(value)
            except (OSError, ValueError):
                pass
        running = {}
        for value in drives:
            running.update(value.get("running") or {})
        drive = {"at": max((v.get("at") or 0 for v in drives), default=None), "workers": sum(v.get("workers") or 0 for v in drives if not v.get("draining")),
                 "target": max((v.get("target") or 0 for v in drives), default=None),
                 "releases": sorted({v.get("release") or "?" for v in drives}), "draining": sum(1 for v in drives if v.get("draining"))}
        stage_running = collections.Counter()
        in_flight = []
        for key, started in running.items():
            r = repos.get(key, {})
            stage = _current_stage(r.get("stage"), r.get("status"))
            stage_running[stage] += 1
            in_flight.append({"repo": r.get("repo") or key, "stage": stage, "stage_label": LABELS.get(stage, stage), "since": started, "peak": r.get("peak")})
        in_flight.sort(key=lambda x: (STAGES.index(x["stage"]) if x["stage"] in STAGES else 0, x["since"] or 0), reverse=True)
        # Per-stage counts over repository records.
        rows = []
        for stage in STAGES:
            names = ("scan", "szz") if stage == "scan" else (stage,)
            finished, passed, stopped = 0, 0, collections.Counter()
            walls = []
            for r in repos.values():
                st = r["statuses"]
                last = None
                for n in names:
                    if n in st:
                        last = (n, st[n])
                if last is None:
                    continue
                if stage == "scan" and "szz" not in st and st.get("scan") == "passed":
                    continue  # phase-b still running
                finished += 1
                if last[1] in CONTINUE[last[0]]:
                    passed += 1
                else:
                    stopped[last[1]] += 1
                wall = sum(r["walls"].get(n, 0) for n in names if n in r["walls"])
                if wall:
                    walls.append(wall)
            walls.sort()
            rows.append({"id": stage, "label": LABELS[stage], "running": stage_running.get(stage, 0), "finished": finished, "passed": passed,
                         "stopped": {STATUS_LABELS.get(s, s): n for s, n in stopped.most_common()},
                         "median_seconds": statistics.median(walls) if walls else None,
                         "p90_seconds": walls[min(len(walls) - 1, int(0.9 * len(walls)))] if walls else None, "samples": len(walls)})
        scan_rows = {"scanned": sum(1 for r in repos.values() if "scan" in r["statuses"]),
                     "passed_threshold": sum(1 for r in repos.values() if r["statuses"].get("scan") in ("passed", "szz_done") or "szz" in r["statuses"]),
                     "szz_done": sum(1 for r in repos.values() if r["statuses"].get("szz") == "szz_done"),
                     "below_threshold": sum(1 for r in repos.values() if r["statuses"].get("scan") == "below_threshold")}
        # Bug funnel (sums over repositories that reached each stage).
        def total(section, field):
            return sum((r.get(section) or {}).get(field) or 0 for r in repos.values())
        validated = [r for r in repos.values() if (r.get("validate") or {}).get("status") == "validated"]
        bugs = {"alive_candidates": total("candidates", "alive"), "accepted": total("candidates", "accepted"),
                "accepted_with_issue": total("candidates", "with_issue"), "accepted_without_issue": total("candidates", "without_issue"),
                "selected_base_reproduced": total("bases", "selected_count"), "rebase_attempted": total("migrate", "attempted"),
                "rebased_reproduced": total("migrate", "rebased"), "rebase_equivalent": total("migrate", "equivalent"),
                "qc_items": total("qc", "items"), "qc_exec_ok": total("qc", "exec_ok"), "qc_passed": total("qc", "passed"),
                "compat_selected": total("compat", "selected"), "compat_dropped": total("compat", "dropped"),
                "packaged_bugs": total("package", "n_subtasks"), "validated_bugs": sum((r["validate"].get("n_subtasks") or 0) for r in validated)}
        rubric = collections.Counter()
        for r in repos.values():
            rubric.update((r.get("qc") or {}).get("rubric_rejects") or {})
        bugs["rubric_rejects"] = dict(rubric)
        # Cumulative validated tasks/bugs over time.
        events = sorted(((r["validate"]["at"], r["validate"].get("n_subtasks") or 0) for r in validated if r["validate"].get("at")))
        points, tasks_n, bugs_n = [], 0, 0
        for at, n in events:
            tasks_n += 1
            bugs_n += n
            points.append([at, tasks_n, bugs_n])
        scan_events = sorted(r["finished"]["scan"] for r in repos.values() if r["finished"].get("scan"))
        recent = sorted(validated, key=lambda r: r["validate"].get("at") or 0, reverse=True)
        task_index = {r["package"]["task"]: r["repo"] for r in validated if (r.get("package") or {}).get("task")}
        slots_cfg = cfg.get("cce_slots", {})
        pools = {name: {"limit": int(n), "busy": _held(name, int(n))} for name, n in slots_cfg.items() if name != "cce"}
        limiters = [v["model"] for v in drives if isinstance(v.get("model"), dict)]
        if limiters:  # r37+: one in-process limiter per drive (batch and agent requests); summed over the live drives
            pools["model"] = {key: sum(int(m.get(src) or 0) for m in limiters)
                              for key, src in (("limit", "limit"), ("busy", "in_use"), ("waiting", "waiting"), ("maximum", "maximum"))}
        else:
            pools["model"] = {"limit": int(cfg.get("model_slots", 24)), "busy": _held("model", int(cfg.get("model_slots", 24)))}
            pools["model-agent"] = {"limit": int(cfg.get("model_agent_slots", 32)), "busy": _held("model-agent", int(cfg.get("model_agent_slots", 32)))}
        pools["d1-validate"] = {"limit": int(cfg.get("d1_validate_slots", 4)), "busy": _held("d1-validate", int(cfg.get("d1_validate_slots", 4)))}
        day, hour = now - 86400, now - 3600
        sizes = {"env": [cfg.get("task_cpu"), cfg.get("task_memory_gib")], "late": [cfg.get("task_cpu"), cfg.get("task_memory_gib")], "validate": [cfg.get("task_cpu"), cfg.get("task_memory_gib")],
                 "scan": [cfg.get("scan_cpu"), cfg.get("scan_memory_gib")], "web": [cfg.get("web_cpu", 4), cfg.get("web_memory_gib", 16)]}
        cce_total = sum(int(n) for name, n in slots_cfg.items() if name != "cce")
        return {
            "schema": "swe-sweep-paper-board/v1", "batch": "swe-sweep", "served_at": now, "batch_root": str(ROOT),
            "title": "SWE-sweep · 论文对齐产线", "target": 2000, "minimum_bugs": cfg.get("min_bugs_per_task", 4),
            "threshold": cfg.get("min_fix_prs"), "model": cfg.get("model"), "reasoning": cfg.get("model_reasoning_effort"),
            "summary": {"validated_tasks": len(validated), "validated_bugs": bugs["validated_bugs"],
                        "packaged_tasks": sum(1 for r in repos.values() if (r.get("package") or {}).get("task")),
                        "repos_in_flight": len(running), "scope": self.scope, **scan_rows,
                        "new_tasks_24h": sum(1 for at, _ in events if at >= day), "new_tasks_1h": sum(1 for at, _ in events if at >= hour)},
            "drive": {**drive, "alive": bool(drives)},
            "stages": rows, "bugs": bugs, "pools": pools, "sessions": sizes, "processes": _processes(),
            "progress": {"points": points, "scan_points": [[t, i + 1] for i, t in enumerate(scan_events)][-2000:],
                         "started_at": min([p[0] for p in points] + scan_events[:1] + [now]), "as_of": now},
            "in_flight": in_flight[:60],
            "tasks": [{"id": r["package"].get("task"), "repo": r["repo"], "bug_count": r["validate"].get("n_subtasks"), "accepted_at": r["validate"].get("at"),
                       "version": r["package"].get("version"), "base": r["package"].get("base"), "image": r["package"].get("image"),
                       "rebased": r["package"].get("rebased_subtasks"), "oracle": r["validate"].get("oracle"), "empty": r["validate"].get("empty")} for r in recent[:10]],
            "task_index": task_index,
            "decisions": ["论文 B.3–B.9 方法；阈值：修复 PR ≥ 50；每任务 ≥ 4 个缺陷", "关联 issue 可选（官方 is_bug_lm 无 issue 分支）",
                          "rubric：官方 4 项 × DeepSeek 2 次，8/8 通过",
                          f"扫描范围：DeepSWE 全部 {self.scope or 0:,} 个仓库，记录数 ≥ 10 的先扫，其余按记录数从多到少",
                          f"CCE 会话统一 {cfg.get('task_cpu')} 核 / {cfg.get('task_memory_gib')} GB，各池上限合计 {cce_total}；外网上传下载全部在 CCE；终验在 CCE 按 Dockerfile 重建后用官方评分器",
                          *([f"会话中途消失（多为内存不足）的仓库再试一次，环境、测试与终验改用 {cfg.get('retry_cpu')} 核 / {cfg.get('retry_memory_gib')} GB，task.toml 按此填写"]
                            if (cfg.get("retry_memory_gib") or 0) > (cfg.get("task_memory_gib") or 0) else []),
                          "选 base 与后段（迁移、质检、兼容审查）分用两个 CCE 会话池，后段不被选 base 挤占",
                          f"is_bug_lm 只判存活候选最多的前 {cfg.get('screen_bases', 10)} 个 base 上的候选，选 base 在其中按被接受候选数只测前 {cfg.get('max_bases', 10)} 个（论文最多 10 个）；"
                          f"最优 base 上被接受的候选少于 {cfg.get('min_upper_for_bases', 0)} 个、或迁移后缺陷少于 {cfg.get('min_items_for_qc', 4)} 个的仓库提前止损（11-14 用户决定，记录在 logs/early-stops.jsonl）"],
        }


def loop(interval: int = 60, once: bool = False) -> None:
    board = Board()
    while True:
        started = time.time()
        try:
            value = board.build()
            value["build_seconds"] = round(time.time() - started, 2)
            save(ROOT / "public" / "board.json", value)
        except Exception as error:  # the last good snapshot stays in place
            save(ROOT / "public" / "board-error.json", {"error": f"{type(error).__name__}: {str(error)[-500:]}", "at": time.time()})
        if once:
            return
        time.sleep(max(5, interval - (time.time() - started)))
