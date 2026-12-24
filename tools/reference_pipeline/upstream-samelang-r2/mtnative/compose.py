"""Compose: one task per target from its accepted bugs (the largest compatible subset found greedily),
checked on the combined tree with the official evaluator.

A round, in one fresh session of the target image:
  healthy tree -> injections applied in bug-id order (`ftool combine`: each kept injection stays
  individually reversible; gold_i = its reverse on the combined tree, gold-all = combined -> healthy)
  -> the combined tree becomes `baseline` -> visible suite x3 (no healthy-passing test may be lost)
  -> matrix (`ftool matrix`): every subtask's hidden tests with no patch, with each single gold and
     with all golds; a subtask must fail with no patch (>= 2 core tests), pass with its own gold or
     all golds, and keep failing when only another bug is fixed (no masking)
  -> official grader on a fixture: oracle resolves every subtask, the empty patch none, the all-gold
     patch every subtask without visible regressions.
Bugs flagged by a round are dropped and the round is repeated on the rest."""
from __future__ import annotations

import pathlib
import shlex
import tempfile
import time
from typing import Any

from .common import ROOT, bug_dir, read, save, target_dir
from .fixture import build as build_fixture
from .fixture import tar_bytes
from .langs import Lang, item_rules, lang_of
from .session import DRIVE, WORK, check, git_layout, open_session, prepare, put_json, tool


def accepted(tid: str) -> list[dict[str, Any]]:
    out = []
    for p in sorted((ROOT / "bugs").glob("*/accepted.json")):
        a = read(p, {})
        if a.get("tid") == tid and a.get("status") == "accepted":
            out.append(a)
    return out


def _top(test_id: str) -> str:
    return test_id.split("::")[-1].split("/")[0]


def _targets(gold: bytes) -> list[str]:
    return sorted({ln[6:] for ln in gold.decode("utf-8", "surrogateescape").splitlines() if ln.startswith("+++ b/")})


def analyze_matrix(rows: dict[str, Any], kept: list[str], lang: Lang) -> dict[str, str]:
    drop: dict[str, str] = {}
    none = rows.get("none", {})
    for k in kept:
        c = none.get(k, {})
        if c.get("error"):
            drop[k] = "hidden tests error on the combined tree: " + str(c["error"])[:240]
        elif c.get("resolved"):
            drop[k] = "masked: its hidden tests pass on the combined tree"
        elif len({lang.test_key(x) for x in c.get("failed", []) if lang.is_core(x)}) < 2:
            drop[k] = "fewer than 2 core tests fail on the combined tree"
    for i in kept:
        row = rows.get(i, {})
        cell = row.get(i, {})
        if not cell.get("resolved"):
            drop.setdefault(i, "its own gold does not resolve it on the combined tree: " + str(cell.get("error") or cell.get("failed"))[:240])
        for j in kept:
            if j != i and row.get(j, {}).get("resolved"):
                drop.setdefault(j, f"its hidden tests pass once only {i} is fixed (masked)")
    for k in kept:
        if not rows.get("all", {}).get(k, {}).get("resolved"):
            drop.setdefault(k, "its hidden tests do not pass with every gold applied: " + str(rows.get("all", {}).get(k, {}).get("error") or "")[:200])
    return drop


def _grade_problems(kind: str, verdict: dict[str, Any], kept: list[str]) -> tuple[list[str], dict[str, str]]:
    problems, drop = [], {}
    if verdict.get("error"):
        problems.append(f"{kind}: grading error: {str(verdict['error'])[:300]}")
        return problems, drop
    if verdict.get("visible_ok") is False or verdict.get("n_regressions"):
        problems.append(f"{kind}: visible regressions: {verdict.get('regressions', [])[:8]}")
    subs = verdict.get("subtasks") or {}
    for k in kept:
        resolved = bool((subs.get(k) or {}).get("resolved"))
        if kind in ("oracle", "all-gold") and not resolved:
            drop[k] = f"{kind} does not resolve it: " + str((subs.get(k) or {}).get("error") or (subs.get(k) or {}).get("failed"))[:240]
        if kind == "empty" and resolved:
            drop[k] = "the empty patch resolves it"
    return problems, drop


def _round(spec: dict[str, Any], lang: Lang, bugs: list[dict[str, Any]], work: pathlib.Path) -> dict[str, Any]:
    work.mkdir(parents=True, exist_ok=True)
    rules = {**item_rules(lang), "build_jobs": spec.get("bundle", {}).get("build_jobs", 4)}
    byid = {b["bug_id"]: b for b in bugs}
    wd = shlex.quote(spec["workdir"])
    res: dict[str, Any] = {"bugs": [b["bug_id"] for b in bugs]}
    with open_session("compose", spec["image"], "compose", minutes=600) as s:
        prepare(s, spec, item=rules)
        check(s, f"mkdir -p {WORK}/inj {WORK}/tests {WORK}/golds {WORK}/ct", 60)
        order = []
        for b in bugs:
            s.put(bug_dir(b["bug_id"]) / "inject.diff", f"{WORK}/inj/{b['bug_id']}.diff")
            s.put(bug_dir(b["bug_id"]) / "test.patch", f"{WORK}/tests/{b['bug_id']}.patch")
            order.append({"id": b["bug_id"], "path": f"{WORK}/inj/{b['bug_id']}.diff"})
        put_json(s, order, f"{WORK}/order.json")
        comb = tool(s, f"combine {WORK}/order.json {WORK}/golds", 1800)
        res["combine"] = comb
        kept = list(comb.get("kept", []))
        drop = dict(comb.get("skipped", {}))
        if not kept:
            return {**res, "ok": False, "drop": drop, "fatal": "no injection applies"}
        check(s, f"cd {wd} && {git_layout(spec)}", 1800)
        t0 = time.time()
        r = s.run(f"cd / && {DRIVE} base --runs 3 --out /env/combined-base.json", 3 * 3700 + 600)
        try:
            base = s.get_json("/env/combined-base.json")
        except Exception as error:  # noqa: BLE001
            return {**res, "ok": False, "drop": drop, "fatal": f"visible suite gave no result on the combined tree rc={r['rc']}: {str(error)[-200:]}"}
        res["base"] = {k: v for k, v in base.items() if k not in ("passing", "ignored", "ever_passing")}
        res["base"]["seconds"] = round(time.time() - t0, 1)
        if base.get("error") or not base.get("complete"):
            return {**res, "ok": False, "drop": drop, "fatal": "visible suite did not run cleanly on the combined tree"}
        healthy = read(pathlib.Path(spec["target_dir"]) / "base_tests.json")
        # Tests unstable on the healthy tree stay ignored on the combined one (more runs there).
        unstable = set(healthy.get("ignored", [])) | {t for b in bugs for t in b.get("flaky", [])}
        base = {**base, "passing": sorted(set(base["passing"]) - unstable), "ignored": sorted(set(base.get("ignored", [])) | unstable)}
        lost = sorted(set(healthy["passing"]) - set(base["passing"]) - unstable)
        if lost:
            # Tests that fail on the healthy tree in this fresh session as well were in the env base only
            # through state eval.sh left behind: unstable for the task, not lost to the injections.
            check(s, f"cd {wd} && git apply --whitespace=nowarn {WORK}/golds/gold-all.diff", 600)
            s.run(f"cd / && {DRIVE} base --runs 1 --out /env/healthy-fresh.json", 3700 + 600)
            try:
                fresh = s.get_json("/env/healthy-fresh.json")
            except Exception:  # noqa: BLE001
                fresh = {}
            check(s, f"cd {wd} && git reset -q --hard baseline && git clean -fdq", 600)
            if fresh.get("complete"):
                fresh_ok = set(fresh.get("ever_passing") or fresh.get("passing") or [])
                contaminated = {t for t in lost if t not in fresh_ok}
                if contaminated:
                    res["contaminated"] = len(contaminated)
                    base = {**base, "passing": sorted(set(base["passing"]) - contaminated), "ignored": sorted(set(base.get("ignored", [])) | contaminated)}
                    lost = [t for t in lost if t in fresh_ok]
        if lost:
            res["lost"] = lost[:30]
            if len(kept) == 1:
                # Re-verify once more against the combined tree (3 runs can drop a rare flaky test once)
                r2 = s.run(f"cd / && {DRIVE} base --runs 1 --out /env/combined-recheck.json", 3700 + 600)
                try:
                    re_b = s.get_json("/env/combined-recheck.json")
                except Exception:  # noqa: BLE001
                    re_b = {}
                re_ok = set(re_b.get("ever_passing") or re_b.get("passing") or []) if re_b.get("complete") else set()
                flaky_now = {t for t in lost if t in re_ok}
                if flaky_now:
                    unstable |= flaky_now
                    base = {**base, "passing": sorted(set(base["passing"]) - flaky_now), "ignored": sorted(set(base.get("ignored", [])) | flaky_now)}
                    lost = [t for t in lost if t not in flaky_now]
            if lost:
                if len(kept) == 1:
                    return {**res, "ok": False, "drop": {**drop, kept[0]: f"loses {len(lost)} visible tests"}, "fatal": "single bug loses visible tests"}
                # an interaction between injections: drop the last one added and try again
                return {**res, "ok": False, "drop": {**drop, kept[-1]: f"combined tree loses {len(lost)} healthy-passing visible tests: {lost[:5]}"}}
        put_json(s, {"passing": base["passing"], "ignored": base.get("ignored", [])}, "/env/base_tests.json")
        matrix = {"subtasks": [{"id": k, "test": f"{WORK}/tests/{k}.patch", "f2p": byid[k].get("core", [])} for k in kept],
                  "rows": [{"label": "none", "patches": []}] + [{"label": k, "patches": [f"{WORK}/golds/gold-{k}.diff"]} for k in kept]
                  + [{"label": "all", "patches": [f"{WORK}/golds/gold-all.diff"]}]}
        put_json(s, matrix, f"{WORK}/matrix.json")
        mat = tool(s, f"matrix {WORK}/matrix.json --out {WORK}/matrix-out.json", 6 * 3600)
        save(work / "matrix.json", mat)
        if not mat.get("ok"):
            return {**res, "ok": False, "drop": drop, "fatal": "matrix: " + str(mat.get("error"))[:300]}
        # With one bug there is nothing to mask: the official grades below (oracle resolves it, the empty
        # patch does not) decide, as in its verify. The matrix's own runs differ (golds applied before the
        # hidden tests, setup once) and dropped single bugs the grader resolves (2026-11-23: 6 targets).
        mdrop = analyze_matrix(mat["rows"], kept, lang) if len(kept) > 1 else {}
        if mdrop:
            res["matrix_drop"] = mdrop
            return {**res, "ok": False, "drop": {**drop, **mdrop}}
        golds = {k: s.get_bytes(f"{WORK}/golds/gold-{k}.diff") for k in kept}
        all_gold = s.get_bytes(f"{WORK}/golds/gold-all.diff")
        combined = s.get_bytes(f"{WORK}/golds/combined.diff")
        fixture = work / "tests"
        subtasks = [{"id": k, "test_patch": (bug_dir(k) / "test.patch").read_text(encoding="utf-8", errors="surrogateescape"), "gold_patch": golds[k],
                     "f2p": byid[k].get("core", []), "target_files": _targets(golds[k])} for k in kept]

        def put_fixture() -> None:
            import shutil
            shutil.rmtree(fixture, ignore_errors=True)
            build_fixture(fixture, task="mt-compose", version="v", workdir=spec["workdir"], bundle=spec["bundle"], subtasks=subtasks,
                          base={"passing": base["passing"], "ignored": base.get("ignored", []), "n_runs": 3})
            with tempfile.NamedTemporaryFile(delete=False, suffix=".tgz") as f:
                f.write(tar_bytes(fixture))
                tgz = f.name
            try:
                s.put(tgz, f"{WORK}/ct.tgz")
            finally:
                pathlib.Path(tgz).unlink(missing_ok=True)
            check(s, f"rm -rf {WORK}/ct && mkdir -p {WORK}/ct && tar -xzf {WORK}/ct.tgz -C {WORK}/ct && : > {WORK}/empty.patch", 300)

        put_fixture()
        oracle = tool(s, f"grade {WORK}/ct --oracle", 6 * 3600)
        if oracle.get("error") and "sentinel" in str(oracle["error"]) and oracle.get("regressions"):
            # Visible tests failing on the untouched tree are unstable: ignored for the task, graded again.
            newly = set(oracle["regressions"])
            base = {**base, "passing": sorted(set(base["passing"]) - newly), "ignored": sorted(set(base.get("ignored", [])) | newly)}
            res["unstable_from_oracle"] = sorted(newly)[:30]
            put_fixture()
            oracle = tool(s, f"grade {WORK}/ct --oracle", 6 * 3600)
        grades = {"oracle": oracle,
                  "empty": tool(s, f"grade {WORK}/ct --patch {WORK}/empty.patch", 6 * 3600),
                  "all-gold": tool(s, f"grade {WORK}/ct --patch {WORK}/golds/gold-all.diff", 6 * 3600)}
        cmd_of = {"empty": f"grade {WORK}/ct --patch {WORK}/empty.patch", "all-gold": f"grade {WORK}/ct --patch {WORK}/golds/gold-all.diff"}
        changed_fixture = False
        for gkind in ("empty", "all-gold"):
            gv = grades[gkind]
            if gv.get("visible_ok") is False and not gv.get("regressions"):
                # No regression listed: the visible run itself timed out or reported nothing. Grade once more.
                grades[gkind] = tool(s, cmd_of[gkind], 6 * 3600)
                gv = grades[gkind]
            if not (gv.get("visible_ok") is False and gv.get("regressions")):
                continue
            # Re-test on untouched baseline once: if the same test fails without all-gold too, it is flaky/stateful.
            re_o = tool(s, f"grade {WORK}/ct --oracle", 6 * 3600)
            newly = set(re_o.get("regressions") or [])
            # Run the same grade again: a visible test that regresses in only one of two identical runs is unstable
            # (2026-11-21, benkruger/flow: one different test of 4,912 regressed in each run).
            again = tool(s, cmd_of[gkind], 6 * 3600)
            first, second = set(gv.get("regressions") or []), set(again.get("regressions") or [])
            complete = (gv.get("n_regressions") or 0) <= 20 and (again.get("n_regressions") or 0) <= 20
            if complete:
                newly |= first ^ second
            if newly:
                base = {**base, "passing": sorted(set(base["passing"]) - newly), "ignored": sorted(set(base.get("ignored", [])) | newly)}
                res.setdefault("unstable_from_oracle", []).extend(sorted(newly)[:20])
                changed_fixture = True
            else:
                grades[gkind] = again
        if changed_fixture:
            put_fixture()
            grades["oracle"] = tool(s, f"grade {WORK}/ct --oracle", 6 * 3600)
            grades["empty"] = tool(s, cmd_of["empty"], 6 * 3600)
            grades["all-gold"] = tool(s, cmd_of["all-gold"], 6 * 3600)
        ag = grades["all-gold"]
        if len(kept) == 1 and ag.get("visible_ok") is False and all_gold == golds[kept[0]] and not grades["oracle"].get("error") \
                and grades["oracle"].get("visible_ok") and ((grades["oracle"].get("subtasks") or {}).get(kept[0]) or {}).get("resolved"):
            # One subtask: the all-gold patch is byte-identical to its gold, which the oracle grade has just accepted
            # with a clean visible suite. A third consecutive run of a database-backed suite (pg-differ, antragsgruen)
            # failing every visible test is the service's state, not the patch.
            res["all_gold_from_oracle"] = {"n_regressions": ag.get("n_regressions")}
            grades["all-gold"] = {**grades["oracle"], "note": "single subtask: all-gold identical to its gold; oracle verdict reused"}
    save(work / "grades.json", grades)
    problems, gdrop = [], {}
    for kind, verdict in grades.items():
        p, dd = _grade_problems(kind, verdict, kept)
        problems += p
        for k, v in dd.items():
            gdrop.setdefault(k, v)
    res["grades"] = {kind: {"error": v.get("error"), "visible_ok": v.get("visible_ok"), "n_regressions": v.get("n_regressions"),
                            "resolved": sorted(k for k, x in (v.get("subtasks") or {}).items() if x.get("resolved")), "seconds": v.get("seconds")}
                     for kind, v in grades.items()}
    if gdrop:
        return {**res, "ok": False, "drop": {**drop, **gdrop}, "problems": problems}
    if problems:
        return {**res, "ok": False, "drop": drop, "fatal": "; ".join(problems)[:800]}
    final = pathlib.Path(spec["target_dir"]) / "compose" / "final"
    final.mkdir(parents=True, exist_ok=True)
    (final / "combined.diff").write_bytes(combined)
    (final / "gold-all.diff").write_bytes(all_gold)
    for k in kept:
        (final / f"gold-{k}.diff").write_bytes(golds[k])
    save(final / "base_tests.json", {"passing": base["passing"], "ignored": base.get("ignored", []), "n_runs": 3})
    save(final / "subtasks.json", [{"id": k, "f2p": byid[k].get("core", []), "control": byid[k].get("control", []), "target_files": _targets(golds[k]),
                                    "source_swe_sweep_bug_id": read(bug_dir(k) / "design.json", {}).get("source_swe_sweep_bug_id"),
                                    "mechanism_label": byid[k].get("mechanism_label"), "size": byid[k].get("size")} for k in kept])
    return {**res, "ok": True, "kept": kept, "drop": drop}


def run(spec: dict[str, Any], max_rounds: int = 5) -> dict[str, Any]:
    tid = spec["tid"]
    d = target_dir(tid) / "compose"
    done = read(d / "result.json", {})
    if done.get("status") in ("composed", "rejected"):
        return done
    started = time.time()

    def finish(value: dict[str, Any]) -> dict[str, Any]:
        value = {**value, "tid": tid, "seconds": round(time.time() - started, 1)}
        save(d / "result.json", value)
        return value

    bugs = accepted(tid)
    if not bugs:
        return finish({"status": "rejected", "reason": "no accepted bugs"})
    lang = lang_of(spec["language"])
    candidates = [b["bug_id"] for b in bugs]
    byid = {b["bug_id"]: b for b in bugs}
    dropped: dict[str, str] = {}
    rounds = []
    for n in range(max_rounds):
        res = _round(spec, lang, [byid[x] for x in candidates], d / f"round-{n}")
        rounds.append({k: v for k, v in res.items() if k not in ("combine",)} | {"skipped": (res.get("combine") or {}).get("skipped")})
        save(d / "rounds.json", rounds)
        if res.get("ok"):
            dropped.update(res.get("drop", {}))
            return finish({"status": "composed", "bugs": res["kept"], "n_bugs": len(res["kept"]), "dropped": dropped, "rounds": len(rounds),
                           "base": res.get("base"), "grades": res.get("grades")})
        dropped.update(res.get("drop", {}))
        if res.get("fatal"):
            return finish({"status": "rejected", "reason": res["fatal"], "dropped": dropped, "rounds": len(rounds)})
        candidates = [x for x in candidates if x not in res.get("drop", {})]
        if not candidates and len(byid) > 1 and res.get("matrix_drop") and not any("combined tree:" not in str(v) and "masked" not in str(v)
                                                                                  for v in res["matrix_drop"].values()):
            # Every bug was dropped only because they interfere on the combined tree (one's gold does not
            # resolve it while the others are injected, or one masks another): each still passed alone in
            # its own verify. Keep the best single bug instead of rejecting the target (2026-11-21, go-gorp/gorp).
            single = sorted(byid, key=lambda b: (-len(byid[b].get("core") or []), b))
            for b in single[:3]:
                res = _round(spec, lang, [byid[b]], d / f"round-single-{b}")
                rounds.append({k: v for k, v in res.items() if k not in ("combine",)} | {"single": b})
                save(d / "rounds.json", rounds)
                if res.get("ok"):
                    dropped.update({x: dropped.get(x, "interferes with " + b) for x in byid if x != b})
                    return finish({"status": "composed", "bugs": res["kept"], "n_bugs": len(res["kept"]), "dropped": dropped, "rounds": len(rounds),
                                   "base": res.get("base"), "grades": res.get("grades"), "fallback": "single bug"})
            return finish({"status": "rejected", "reason": "every bug dropped: incompatible (single-bug fallback failed)", "dropped": dropped, "rounds": len(rounds)})
        if not candidates:
            return finish({"status": "rejected", "reason": "every bug dropped: " + (res.get("fatal") or "incompatible"), "dropped": dropped, "rounds": len(rounds)})
    return finish({"status": "rejected", "reason": f"no compatible subset within {max_rounds} rounds", "dropped": dropped, "rounds": len(rounds)})
