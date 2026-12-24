"""Seed level: blueprint abstraction/review (when missing in full100), strict same-language coarse
retrieval over the DeepSWE catalog (Top-300 excluding prior Top-50), and fine screening (Top-100).
"""
from __future__ import annotations

import asyncio
from typing import Any

from .catalog_retrieval import canonical_language, retrieve
from .common import (
    CATALOG,
    FULL100,
    INDEX,
    MISLABELED_SEEDS,
    MULTILANG_R1,
    ROOT,
    item_id,
    read,
    save,
    seed_bugs,
    seed_question,
    seed_result,
    supported_cards,
    transferable_cards,
)
from .llm import ask

BLUEPRINT_ABSTRACT = """Extract transferable causal blueprints for every supplied original bug card. Return {blueprints:[{source_bug_id,mechanism_name,trigger_roles:[...],faulty_operation,violated_invariant,observable_failure,required_target_capabilities:[...],valid_cross_repository_analogy,invalid_overgeneralization,source_specific_names_not_required:[...]}]}. Preserve the ORIGINAL cause, activation conditions and invariant. Replace incidental repository/class/function names by behavioral roles, not by a vague category. Example: an optional flag lost on one dispatch branch can transfer to a different wrapper's optional argument lost on one dispatch branch; it does not require the donor's class name. Filtering symlinks through a bypass path requires two candidate paths sharing an exclusion contract, not any unrelated symlink bug. Never invent a second fault or pad implementation. Include exactly one blueprint for every source bug."""

BLUEPRINT_REVIEW = """Independently review all proposed causal blueprints against their original bug cards AND original repair/test evidence. Return {reviews:[{source_bug_id,approved:bool,reason}]}, one row per original bug. Approve only if trigger roles, faulty decision, broken invariant and observable failure retain the original mechanism while allowing different target identifiers and domain data. Reject an abstraction that removes a necessary trigger or substitutes another bug. Lack of identical source class names in another repository is not a rejection reason."""

FINE = """Rank a target repository version for CROSS-REPOSITORY MECHANISM TRANSFER of the supplied source-question bug blueprints. The target is correct now; we will CREATE the analogous fault. It is NOT required to already contain the donor bug, donor repository, donor classes, methods, fixtures or dependencies. Match behavioral ROLES and causal topology: e.g. destructive list replacement loses accumulated fallback candidates in any fallback system; shallow copy aliases mutable values in any config/environment object. Use the candidate issue/tests as evidence of target capabilities. Never score zero solely because Conan/Xarray/Black-specific names are absent. For unavailable implementation details use needs_investigation; capability evidence can still give a positive retrieval estimate. Distinguish unsupported if the necessary capability itself is absent. Return {behavior:0..5,mechanism:0..5,construction:0..5,reason,bug_matrix:[{source_bug_id,status:'promising'|'unsupported'|'needs_investigation',target_capability,evidence_quote,role_correspondence,reason}]}, exactly one row per supplied blueprint. This is retrieval, not final code approval. No original candidate solution is provided."""


async def ensure_blueprints(seed: str) -> tuple:
    cards = transferable_cards(seed)
    if cards:
        return cards
    supp = [dict(c) for c in supported_cards(seed)]
    if not supp:
        return ()
    bp_out = ROOT / "seed_artifacts" / "blueprints" / seed / "result.json"
    br_out = ROOT / "seed_artifacts" / "blueprint_review" / seed / "result.json"
    if not bp_out.exists():
        blueprints = []
        for idx in range(0, len(supp), 20):
            chunk = supp[idx:idx + 20]
            res = await ask(BLUEPRINT_ABSTRACT, {"original_cards": chunk},
                            ROOT / "seed_artifacts" / "blueprints" / seed / f"abstract-{idx // 20}", "blueprints")
            blueprints.extend(res.get("blueprints") or [])
        save(bp_out, {"blueprints": blueprints})
    if not br_out.exists():
        bp_map = {b["source_bug_id"]: b for b in read(bp_out, {}).get("blueprints", []) if isinstance(b, dict) and b.get("source_bug_id")}
        bugs_by_id = {b["bug_id"]: b for b in seed_bugs(seed)}
        reviews = []
        for idx in range(0, len(supp), 20):
            chunk = [c for c in supp[idx:idx + 20] if c["source_bug_id"] in bp_map]
            if not chunk:
                continue
            payload = {
                "cards": chunk,
                "original_bugs": [bugs_by_id[c["source_bug_id"]] for c in chunk if c["source_bug_id"] in bugs_by_id],
                "blueprints": [bp_map[c["source_bug_id"]] for c in chunk],
            }
            res = await ask(BLUEPRINT_REVIEW, payload,
                            ROOT / "seed_artifacts" / "blueprint_review" / seed / f"review-{idx // 20}", "blueprint_review")
            reviews.extend(res.get("reviews") or [])
        save(br_out, {"reviews": reviews})
    transferable_cards.cache_clear()
    return transferable_cards(seed)


def prior_top50_exclusions(seed: str, language: str) -> tuple[set[str], set[str], str]:
    """Candidate IDs and repository names present in the prior same-language Top-50 recall:
    - Python seeds: full100-r1/artifacts/coarse_r2/<seed>/result.json
    - Non-Python seeds: multilang-r1/seeds/<seed>/coarse.json
    """
    canon = canonical_language(language)
    if canon == "Python":
        src = FULL100 / "artifacts" / "coarse_r2" / seed / "result.json"
    else:
        src = MULTILANG_R1 / "seeds" / seed / "coarse.json"
    cids: set[str] = set()
    repos: set[str] = set()
    if src.exists():
        data = read(src, {}) or {}
        for item in (data.get("selected") or []):
            cid = item.get("candidate_id")
            if cid:
                cids.add(str(cid))
            doc = item.get("document") or {}
            repo = doc.get("repo") or (item.get("identity") or [None])[0]
            if repo:
                repos.add(str(repo).lower())
    return cids, repos, str(src) if src.exists() else ""


def _compact_candidate(c: dict[str, Any]) -> dict[str, Any]:
    doc = c.get("document") or {}
    td = c.get("test_document") or {}
    return {
        "candidate_id": c["candidate_id"],
        "identity": c.get("identity"),
        "coarse_rrf": c.get("coarse_rrf"),
        "hits": (c.get("hits") or [])[:12],
        "language_evidence": {"status": (c.get("language_evidence") or {}).get("status"), "verified": (c.get("language_evidence") or {}).get("verified")},
        "document": {
            "repo": doc.get("repo"),
            "base_commit": doc.get("base_commit"),
            "instance_id": doc.get("instance_id"),
            "language": doc.get("language"),
            "title": doc.get("title"),
            "requirements": doc.get("requirements"),
            "behavior": doc.get("behavior"),
            "test_summary": doc.get("test_summary"),
            "fields": {k: v for k, v in (doc.get("fields") or {}).items() if k in ("problem_statement", "issue_original", "issue_title", "issue_body")},
        },
        "test_document": {
            "fragments": [{"text": f["text"][:14000], "source_field": f.get("source_field"), "partial": f.get("partial")} for f in (td.get("fragments") or [])[:5]],
        },
    }


def coarse(seed: str, top_k: int = 300) -> dict[str, Any]:
    if seed in MISLABELED_SEEDS:
        raise ValueError(f"seed {seed} is excluded under strict same-language policy")
    path = ROOT / "seeds" / seed / "coarse.json"
    if path.exists():
        return read(path)
    q = seed_question(seed)
    profile = seed_result("profile", seed)
    if not profile.get("query_groups"):
        raise ValueError("seed has no retrieval profile")
    excl_cids, excl_repos, prior_source = prior_top50_exclusions(seed, q["language"])
    answer = retrieve(
        {"language": q["language"], "source_instance_id": seed},
        profile,
        {"repo": q["repo"]},
        db_path=CATALOG,
        manifest=INDEX,
        top_k=top_k,
        max_per_repo=1,
        per_query=max(1200, top_k * 4),
        exclude_candidate_ids=excl_cids,
        exclude_repos=excl_repos,
    )
    answer["selected"] = [_compact_candidate(c) for c in (answer.get("selected") or [])]
    answer["language_rejected_count"] = len(answer.pop("language_rejected", []) or [])
    answer["prior_top50_source"] = prior_source
    answer["prior_top50_excluded_candidate_count"] = len(excl_cids)
    answer["prior_top50_excluded_repo_count"] = len(excl_repos)
    save(path, answer)
    return answer


async def fine_one(seed: str, candidate: dict[str, Any]) -> dict[str, Any]:
    fid = item_id("f", seed, candidate["candidate_id"])
    d = ROOT / "fine" / seed / fid
    done = read(d / "result.json", {})
    if done.get("weighted_score") is not None or done.get("error"):
        return done
    doc, td = candidate["document"], candidate["test_document"]
    cards = [dict(c) for c in transferable_cards(seed)]
    evidence = {"identity": candidate["identity"],
                "issue": {k: v for k, v in doc.get("fields", {}).items() if k in ("problem_statement", "issue_original", "issue_title", "issue_body")},
                "document_fields": {k: v for k, v in doc.items() if k in ("title", "requirements", "behavior", "test_summary")},
                "tests": [{"text": f["text"][:14000], "source_field": f.get("source_field"), "partial": f.get("partial")} for f in td.get("fragments", [])[:5]],
                "source_bug_cards": cards}
    try:
        scored = await ask(FINE, evidence, d / "score", "fine")
        expected = {c["source_bug_id"] for c in cards}
        matrix = scored.get("bug_matrix", [])
        uncovered = expected - {x.get("source_bug_id") for x in matrix if isinstance(x, dict)} if isinstance(matrix, list) else expected
        if not isinstance(matrix, list) or len(uncovered) > max(1, len(expected) // 10):
            raise ValueError("Incomplete fine-screening compatibility matrix")
        for k in ("behavior", "mechanism", "construction"):
            if not isinstance(scored.get(k), (int, float)) or not 0 <= scored[k] <= 5:
                raise ValueError("Invalid fine score")
        value = {**scored, "weighted_score": .4 * scored["behavior"] + .35 * scored["mechanism"] + .25 * scored["construction"],
                 "candidate_id": candidate["candidate_id"], "seed": seed, "matrix_uncovered": sorted(uncovered)}
    except (ValueError, KeyError, TypeError) as e:
        value = {"error": f"{type(e).__name__}: {str(e)[:300]}", "candidate_id": candidate["candidate_id"], "seed": seed}
    save(d / "result.json", value)
    return value


async def select_targets(seed: str, top_k: int = 300, keep: int = 100) -> list[dict[str, Any]]:
    from .targets import entry
    path = ROOT / "seeds" / seed / "targets.json"
    if path.exists():
        return read(path)
    cards = await ensure_blueprints(seed)
    if not cards:
        save(path, [])
        return []
    answer = await asyncio.to_thread(coarse, seed, top_k)
    candidates = answer.get("selected", [])
    scores = await asyncio.gather(*(fine_one(seed, c) for c in candidates))
    ranked = sorted([s for s in scores if s.get("weighted_score") is not None], key=lambda s: (-s["weighted_score"], s["candidate_id"]))[:keep]
    byid = {c["candidate_id"]: c for c in candidates}
    raw_lang = seed_question(seed)["language"]
    language = canonical_language(raw_lang) or raw_lang
    targets = []
    for s in ranked:
        e = entry(byid[s["candidate_id"]])
        tid = item_id("q", seed, e["candidate_id"], "samelang-transfer-r2")
        targets.append({"tid": tid, "seed": seed, "language": language, "weighted_score": s["weighted_score"], **e})
    save(ROOT / "seeds" / seed / "selection.json", {
        "coarse_top_k": top_k,
        "fine_keep": keep,
        "coarse": len(candidates),
        "prior_top50_excluded_candidates": answer.get("prior_top50_excluded_candidate_count", 0),
        "prior_top50_excluded_repos": answer.get("prior_top50_excluded_repo_count", 0),
        "prior_top50_source": answer.get("prior_top50_source", ""),
        "scored": len([s for s in scores if s.get("weighted_score") is not None]),
        "failed": [s["candidate_id"] for s in scores if s.get("error")],
        "kept": len(targets),
    })
    save(path, targets)
    return targets
