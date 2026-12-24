"""S3 candidates: bugs alive at a base candidate, accepted by is_bug_lm.

Text sources (no GitHub API): DeepSWE catalog (issue numbers + original issue text) first;
otherwise the public PR page (closing-issue sidebar, PR body closing keywords) and the linked
issue pages, fetched through a CCE session. A linked issue is optional (user decision,
2026-11-13): a PR that closes no issue is judged on its own text, through the "closes no issue"
branch of the official is_bug_lm template.
"""
from __future__ import annotations

import asyncio
import gzip
import json
import pathlib
import re
import shlex
import tempfile
import time
from typing import Any

from .. import catalog, model
from ..cce import Session
from ..common import CODE_DIR, config, read, record_stage, repo_dir, save, stage_result, top_bases
from ..official_prompts.official_prompts import messages as official_messages

WEB_REMOTE = CODE_DIR / "remote" / "web_remote.py"
WEB_PARSE = CODE_DIR / "remote" / "web_parse.py"
PARSER = CODE_DIR / "github_html.py"
ISSUE_REF = re.compile(r"\b(?:close[sd]?|fix(?:e[sd])?|resolve[sd]?)\s*:?\s+(?:([\w.-]+/[\w.-]+))?#(\d+)", re.I)
IS_BUG_SCHEMA = {"type": "object", "properties": {"is_bug": {"type": "boolean"}, "reason": {"type": "string"}}, "required": ["is_bug", "reason"], "additionalProperties": False}


def _alive(candidate: dict[str, Any], bases: list[dict[str, Any]]) -> list[str]:
    szz = candidate.get("szz")
    if not szz:
        return []
    return [b["sha"] for b in bases if szz["introduced_time"] <= b["time"] < szz["fixed_time"]]


ISSUE_URL_REF = re.compile(r"\b(?:close[sd]?|fix(?:e[sd])?|resolve[sd]?)\s*:?\s+https?://github\.com/([\w.-]+/[\w.-]+)/issues/(\d+)", re.I)


def _keyword_refs(text: str, repo: str) -> list[int]:
    """Closing-keyword references in short (`fixes #N`, `owner/name#N`) and URL form."""
    out = set()
    for other, number in ISSUE_REF.findall(text or "") + ISSUE_URL_REF.findall(text or ""):
        if not other or other.lower() == repo.lower():
            out.add(int(number))
    return sorted(out)


def _web_session(cfg: dict[str, Any]) -> Session:
    session = Session("web", cfg["images"]["bootstrap"], cfg.get("web_cpu", 4), cfg.get("web_memory_gib", 16), minutes=240, slot_pool="web").__enter__()
    session.put(WEB_REMOTE, "/tmp/web_remote.py")
    session.put(WEB_PARSE, "/tmp/web_parse.py")
    session.put(PARSER, "/tmp/github_html.py")
    return session


def _fetch(session: Session, urls: list[str], workdir: str, kind: str, repo: str, errors: list[str]) -> dict[str, dict[str, Any]]:
    """Fetch and parse pages in the session; return url -> parsed record (missing urls are absent).

    The pages are parsed in the session with paperpipe's own parser (remote/web_parse.py), so only
    the parsed records come back. Until 2026-11-13 the raw pages came back as one tar.gz and were
    read member by member in index order; gzip cannot seek backwards, so that read was quadratic
    in the page count and held repositories with thousands of PRs for an hour or more.
    """
    if not urls:
        return {}
    with tempfile.NamedTemporaryFile("w", suffix=".json", delete=False) as f:
        json.dump(urls, f)
        path = f.name
    session.put(path, f"{workdir}/urls.json")
    pathlib.Path(path).unlink()
    session.check(f"python3 /tmp/web_remote.py {workdir}/urls.json {workdir}/pages --threads {config().get('web_threads', 4)} "
                  f"&& python3 /tmp/web_parse.py {workdir}/pages {kind} {shlex.quote(repo)} {workdir}/parsed.json.gz", timeout=7200)
    parsed = json.loads(gzip.decompress(session.get_bytes(f"{workdir}/parsed.json.gz")))
    out = {}
    for url, record in parsed.items():
        if "parse_error" in record:
            errors.append(f"{url}: {record['parse_error']}")
        else:
            out[url] = record
    return out


async def _is_bug(folder: pathlib.Path, pr: dict[str, Any], issues: list[dict[str, Any]]) -> dict[str, Any]:
    context = {"pr": pr, "commit": None, "issues": issues}
    rendered, receipt = official_messages("is_bug_lm", context)
    verdict, info = await model.complete_json(rendered, folder, schema=IS_BUG_SCHEMA, schema_name="is_bug_lm", purpose="is_bug_lm", independent_id=str(pr["number"]))
    if verdict is None:
        verdict = {"is_bug": False, "reason": "no parseable model output after resampling", "invalid_model_output": info}
    elif info["invalid"]:
        verdict = {**verdict, "resampled": info}
    return {**verdict, "official_prompt_receipt": receipt}


def run(repo: str) -> dict:
    cfg = config()
    out = repo_dir(repo)
    done = stage_result(repo, "candidates")
    if done and done.get("status") == "candidates_done":
        return done
    szz = read(out / "szz-detail.json")
    scan_a = read(out / "scan-a.json")
    git_prs = {p["pr"]: p for p in scan_a["prs"]}
    fixes = {int(k): v for k, v in read(out / "catalog-fixes.json")["prs"].items()}
    bases = szz["base_candidates"]
    started = time.time()
    # Only candidates alive at the `screen_bases` bases with the most alive candidates are judged;
    # base selection then measures the best `max_bases` of those by accepted count (user decision
    # 2026-11-14; before, every candidate alive at any of up to 10 bases). On 48 measured
    # repositories, screening 5 and measuring 3 kept 96.3% of the bugs; screening only 3 kept 92.5%.
    screen = int(cfg.get("screen_bases", 10))
    kept_bases = top_bases(szz, screen)
    kept = set(kept_bases)
    alive = []
    alive_all = 0
    for c in szz["candidates"]:
        at = _alive(c, bases)
        if at:
            alive_all += 1
            if kept & set(at):
                alive.append({**c, "alive_at": at})
    # Texts: catalog first, web pages for the rest. Parsed pages are cached per repository, so a
    # rerun never scrapes the same page twice.
    web = out / "web"
    need_pr_page = [c["pr"] for c in alive if not (fixes.get(c["pr"]) or {}).get("issue_numbers")]
    pr_meta: dict[int, dict[str, Any]] = {n: read(web / "pr" / f"{n}.json") for n in need_pr_page if (web / "pr" / f"{n}.json").exists()}
    pr_urls = [f"https://github.com/{repo}/pull/{n}" for n in need_pr_page if n not in pr_meta]
    issue_numbers: dict[int, list[int]] = {}
    issue_info: dict[int, dict[str, Any]] = {}
    issue_urls: list[str] = []
    session = None
    parse_errors: list[str] = []
    try:
        if pr_urls:
            session = _web_session(cfg)
            for url, meta in _fetch(session, pr_urls, "/w1", "pr", repo, parse_errors).items():
                n = int(url.rsplit("/", 1)[1])
                meta["labels"] = [x for x in meta["labels"] if x]
                save(web / "pr" / f"{n}.json", meta)
                pr_meta[n] = meta
        for n in need_pr_page:
            meta = pr_meta.get(n)
            if meta is None:
                continue
            refs = set(meta["closing_issues"]) | set(_keyword_refs(meta["body"], repo)) | set(_keyword_refs(git_prs.get(n, {}).get("body", ""), repo))
            refs.discard(n)
            issue_numbers[n] = sorted(refs)[: cfg.get("max_issues_per_pr", 3)]
        wanted = sorted({i for nums in issue_numbers.values() for i in nums})
        issue_info = {i: read(web / "issue" / f"{i}.json") for i in wanted if (web / "issue" / f"{i}.json").exists()}
        issue_urls = [f"https://github.com/{repo}/issues/{i}" for i in wanted if i not in issue_info]
        if issue_urls:
            if session is None:
                session = _web_session(cfg)
            for url, info in _fetch(session, issue_urls, "/w2", "issue", repo, parse_errors).items():
                i = int(url.rsplit("/", 1)[1])
                issue_info[i] = info
                save(web / "issue" / f"{i}.json", info)
    finally:
        if session is not None:
            session.__exit__(None, None, None)
    accepted, rows = [], []

    async def judge_all():
        sem = asyncio.Semaphore(cfg.get("model_concurrency", 16))

        async def one(c):
            n = c["pr"]
            record = fixes.get(n)
            issues: list[dict[str, Any]] = []
            if record and record.get("issue_numbers"):
                text = catalog.issue_text(record)
                title, _, body = text.partition("\n")
                issues = [{"kind": "issue", "number": i, "title": title if k == 0 else "", "labels": [], "body": body if k == 0 else "", "comments": []} for k, i in enumerate(record["issue_numbers"])]
                pr = {"number": n, "title": git_prs.get(n, {}).get("title") or "", "labels": [], "body": git_prs.get(n, {}).get("body") or "", "comments": []}
                source = "deepswe_catalog"
            else:
                meta = pr_meta.get(n)
                for i in issue_numbers.get(n, []):
                    info = issue_info.get(i)
                    if not info or info.get("is_pull_request"):
                        continue
                    issues.append({"kind": "issue", "number": i, "title": info["title"], "labels": info["labels"], "body": info["body"], "comments": [{"author": x.get("author") or "unknown", "created_at": None, "body": x["body"]} for x in info.get("comments", [])]})
                if meta is not None:
                    pr = {"number": n, "title": meta["title"] or git_prs.get(n, {}).get("title", ""), "labels": meta["labels"], "body": meta["body"], "comments": [{"author": x.get("author") or "unknown", "created_at": None, "body": x["body"]} for x in meta["comments"]]}
                    source = "github_pages"
                else:
                    # PR page unavailable: the merge/squash commit message is the PR text we have.
                    pr = {"number": n, "title": git_prs.get(n, {}).get("title") or "", "labels": [], "body": git_prs.get(n, {}).get("body") or "", "comments": []}
                    source = "git_commit"
            # A PR that closes no issue is judged on its own text (the official template's
            # "closes no issue" branch); decided by the user on 2026-11-13.
            async with sem:
                verdict = await _is_bug(out / "llm" / "is_bug_lm" / str(n), pr, issues)
            row = {"pr": n, "status": "is_bug" if verdict["is_bug"] else "not_bug", "text_source": source, "linked_issue": bool(issues),
                   "issues": [i["number"] for i in issues], "reason": verdict["reason"]}
            save(out / "candidates" / f"{n}.json", {**c, "pr_text": pr, "issues": issues, "is_bug_lm": verdict, "text_source": source, "linked_issue": bool(issues)})
            return row

        return await asyncio.gather(*(one(c) for c in alive))

    rows = model.run(judge_all())
    accepted = [r["pr"] for r in rows if r["status"] == "is_bug"]
    counts: dict[str, int] = {}
    for r in rows:
        counts[r["status"]] = counts.get(r["status"], 0) + 1
    per_base = {b["sha"]: sum(1 for c in alive if c["pr"] in set(accepted) and b["sha"] in c["alive_at"]) for b in bases}
    save(out / "candidates-summary.json", {"rows": rows, "per_base_accepted": per_base})
    linked = {"accepted_with_issue": sum(1 for r in rows if r["status"] == "is_bug" and r.get("linked_issue")),
              "accepted_without_issue": sum(1 for r in rows if r["status"] == "is_bug" and not r.get("linked_issue"))}
    return record_stage(repo, "candidates", {"status": "candidates_done", "alive": len(alive), "web_pr_pages": len(pr_urls), "web_issue_pages": len(issue_urls),
                                            "web_parse_errors": parse_errors[:20], "web_parsed_in_session": True,
                                            "kept_bases": kept_bases, "screen_bases": screen, "alive_all_bases": alive_all,
                                            "counts": counts, **linked, "accepted": accepted, "per_base_accepted": per_base, "rule": "linked issue optional (2026-11-13)",
                                            "wall_seconds": time.time() - started}) and read(out / "candidates.json")
