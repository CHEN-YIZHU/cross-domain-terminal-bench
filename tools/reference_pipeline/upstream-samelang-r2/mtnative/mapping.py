"""Mapping and independent mapping review, as in the full100 mechanism pipeline, on a target of the
seed's own language (prompts parameterized by language; evidence checks unchanged)."""
from __future__ import annotations

import json
import pathlib
import re
from typing import Any

from .catalogue import catalogue, inventory, safe_rel, supplement
from .common import ROOT, bug_dir, item_id, quality_policy, read, save, seed_bugs, sha, sha256_file, target_dir, transferable_cards
from .langs import Lang, lang_of
from .llm import ask

MAPPING = '''Perform cross-repository causal mechanism transfer: donor class/function names and domain-specific literals are incidental, not target requirements. The target does not need to already exhibit the donor bug. Use the independently reviewed transfer_blueprint to map behavioral roles, retaining every necessary trigger and invariant. Map ONE original SWE-sweep causal bug to the exact target repository evidence. The target repository is written in {language}; the original bug comes from a repository in the same language. Return {{status:"supported"|"unsupported"|"needs_investigation",reason,baseline_correct_for_trigger:true/false,healthy_baseline_evidence:[{{path,quote}}],requested_paths:[],requested_symbols:[],requested_ranges:[{{path:"relative/file{ext}",start_line:1,end_line:100}}],causal_mapping:{{trigger,faulty_decision,broken_invariant,observable_failure}},proposal:{{title,mechanism,public_entrypoints:[...],production_files:[...],contract_evidence:[{{path,quote}}],trigger,normal_control,expected,proposed_error,distinguishing_probe,search_difficulty,trigger_difficulty,repair_difficulty}}}}. A supported proposal must be a latent existing-public-API defect with exact contiguous quotes from unchanged target docs/doc comments/tests. Existing tests must continue passing. All causal roles must correspond to the original card; no arbitrary substitute defect, invented API, literal-special-case, padding or size-driven semantic changes. Use a descriptive mechanism label; the host binds its identity to the exact original source bug. Include baseline_correct_for_trigger:true/false and healthy_baseline_evidence with exact target source quotes. A failure already present in the baseline is not an injectable regression. If source is insufficient, return needs_investigation plus requested_paths, requested_symbols, requested_ranges; do not reject merely because an excerpt is incomplete. Respect atomic quality 17 changed production lines,16 functional lines,2 meaningful F2P: mark unsupported when a natural causal implementation cannot meet it. Do not edit or write patches. Evidence may be incomplete: needs_investigation is a valid explicit result.'''

MAP_REVIEW = '''Explicitly verify that the proposed trigger currently behaves correctly in the supplied target implementation. Reject an already-present fault or an unnecessary operation added solely to manufacture a failure. Different repository/class/API names are expected in a valid migration. Require corresponding causal roles from transfer_blueprint, not literal donor identifiers. Independently verify a claimed migration design against the ORIGINAL repair/test evidence and exact TARGET source. Return {approved:bool,source_mechanism_preserved:bool,target_contract_supported:bool,reason,causal_correspondence:{trigger,faulty_decision,broken_invariant,observable_failure}}. Require explicit correspondence of all four roles; a matching generic label is insufficient. Reject invented target requirements, unavailable inputs and arbitrary literal evasion. Size thresholds cannot justify unrelated code changes.'''

STOP = {"source", "original", "mechanism", "false", "true", "value", "return", "expected", "supported", "question", "evidence"}


def quote_in(quote: str, text: str) -> bool:
    """Exact evidence, tolerating only whitespace re-flow (line wrap, indentation, CRLF)."""
    if quote in text:
        return True
    flat = lambda v: " ".join(v.split())
    q = flat(quote)
    return len(q) >= 20 and q in flat(text)


def validate_mapping(checkout: pathlib.Path, mapped: dict[str, Any]) -> dict[str, Any] | None:
    if mapped.get("status") != "supported":
        return None
    proposal = mapped["proposal"]
    if not isinstance(proposal.get("mechanism"), str) or not proposal["mechanism"].strip():
        raise ValueError("Missing mechanism label")
    if mapped.get("baseline_correct_for_trigger") is not True:
        raise ValueError("Target baseline must already implement the required behavior")
    if not mapped.get("healthy_baseline_evidence"):
        raise ValueError("Missing healthy baseline source evidence")
    if not proposal.get("production_files") or not proposal.get("contract_evidence"):
        raise ValueError("Missing target evidence")
    for name in proposal["production_files"]:
        path = checkout / safe_rel(name)
        if not path.is_file() or not path.resolve().is_relative_to(checkout.resolve()):
            raise ValueError("Invalid target production path")
    for e in proposal["contract_evidence"] + mapped["healthy_baseline_evidence"]:
        path = checkout / safe_rel(e["path"])
        if not path.resolve().is_relative_to(checkout.resolve()) or len(e.get("quote", "")) < 20 or not path.is_file() \
                or not quote_in(e["quote"], path.read_text(errors="replace")):
            raise ValueError("Target quote mismatch")
    for k in ("trigger", "faulty_decision", "broken_invariant", "observable_failure"):
        if not mapped.get("causal_mapping", {}).get(k):
            raise ValueError("Missing causal mapping " + k)
    return proposal


def design_packet(spec: dict[str, Any], card: dict[str, Any], lang: Lang) -> dict[str, Any]:
    original = next(b for b in seed_bugs(spec["seed"]) if b["bug_id"] == card["source_bug_id"])
    rows = catalogue(pathlib.Path(spec["target_dir"]), lang)
    terms = set(re.findall(r"[a-z][a-z_]{3,}", json.dumps(card).lower())) - STOP
    indexed = [(row, json.dumps(row).lower()) for row in rows]
    ranked = [x[0] for x in sorted(indexed, key=lambda x: (-sum(w in x[1] for w in terms), x[0]["path"], x[0]["symbol"]))]
    selected, size = [], 0
    for row in ranked:
        length = len(json.dumps(row))
        if size + length > 140000 or len(selected) >= 60:
            break
        selected.append(row)
        size += length
    return {"source_question_id": spec["seed"], "original_bug": original, "source_mechanism": card, "transfer_blueprint": card["transfer_blueprint"],
            "target_repo": spec["repo"], "target_language": lang.name, "target_commit": spec.get("base_commit"),
            "target_source_contracts": {"selection": "per-bug lexical source capability ranking, full catalogue retained", "total_entries": len(rows),
                                        "selected_entries": selected, "excerpt_chars": size},
            "mechanism_identity": card["source_bug_id"], "atomic_quality_policy": quality_policy()}


def mapping_dir(mid: str) -> pathlib.Path:
    return ROOT / "mapping" / mid


async def run_mapping(spec: dict[str, Any], card: dict[str, Any]) -> dict[str, Any]:
    lang = lang_of(spec["language"])
    tid = spec["tid"]
    mid = item_id("m", tid, card["source_bug_id"])
    d = mapping_dir(mid)
    done = read(d / "result.json", {})
    if done.get("status"):
        return done
    tdir = pathlib.Path(spec["target_dir"])
    packet = design_packet(spec, card, lang)
    packet["source_inventory"] = inventory(tdir, lang)
    save(d / "input.json", packet)
    system = MAPPING.format(language=lang.name, ext=lang.ext[0])
    mapped: dict[str, Any] = {}
    try:
        for turn in range(3):
            mapped = await ask(system, packet, d / ("design" if turn == 0 else f"design-supplement-{turn}"), "mapping")
            save(d / f"assessment-{turn}.json", mapped)
            if mapped.get("status") != "needs_investigation":
                break
            more = supplement(tdir, lang, mapped)
            if not [k for k in more if not k.startswith("__")]:
                break
            packet = {**packet, "supplemental_source": {**packet.get("supplemental_source", {}), **more}, "prior_assessment": mapped}
            save(d / f"supplement-{turn}.json", more)
        save(d / "final-input.json", packet)
        validate_mapping(tdir / "checkout", mapped)
        value = {"status": mapped.get("status"), "mid": mid, "tid": tid, "source_bug_id": card["source_bug_id"], "mapping": mapped}
    except (ValueError, KeyError, TypeError) as e:
        if "No source contracts in the target checkout" in str(e):
            value = {"status": "unsupported", "mid": mid, "tid": tid, "source_bug_id": card["source_bug_id"], "reason": str(e)}
        else:
            value = {"status": "invalid", "mid": mid, "tid": tid, "source_bug_id": card["source_bug_id"], "error": f"{type(e).__name__}: {str(e)[:300]}", "mapping": mapped}
    save(d / "result.json", value)
    return value


async def run_review(spec: dict[str, Any], mapped_result: dict[str, Any]) -> dict[str, Any]:
    mid = mapped_result["mid"]
    d = mapping_dir(mid)
    done = read(d / "review.json", {})
    if done.get("status"):
        return done
    tdir = pathlib.Path(spec["target_dir"])
    mapped = mapped_result["mapping"]
    proposal = validate_mapping(tdir / "checkout", mapped)
    if not proposal:
        value = {"status": "unsupported"}
        save(d / "review.json", value)
        return value
    packet = read(d / "final-input.json")
    sources = {}
    for f in proposal["production_files"]:
        text = (tdir / "checkout" / safe_rel(f)).read_text(errors="replace")
        sources[f] = text if len(text) <= 200000 else text[:150000] + "\n[bounded excerpt]\n" + text[-50000:]
    packet = {**packet, "mapping": mapped, "target_production_sources": sources}
    review = await ask(MAP_REVIEW, packet, d / "independent-review", "mapping_review")
    if not all(review.get(k) is True for k in ("approved", "source_mechanism_preserved", "target_contract_supported")):
        value = {**review, "status": "rejected"}
        save(d / "review.json", value)
        return value
    bid = item_id("bug", spec["tid"], mapped_result["source_bug_id"])
    design = {**proposal, "mechanism": "swe-sweep:" + mapped_result["source_bug_id"], "mechanism_label": proposal["mechanism"], "id": bid, "task_id": spec["tid"],
              "repo": spec["repo"], "language": spec["language"], "source_question_id": spec["seed"], "source_swe_sweep_bug_id": mapped_result["source_bug_id"],
              "source_mechanism": packet["source_mechanism"], "migration_evidence": {"original_evidence_sha256": sha(packet["original_bug"]), "mapping_sha256": sha(mapped),
              "review": review, "causal_mapping": mapped["causal_mapping"], "mapping_input_sha256": sha256_file(d / "final-input.json")}}
    save(bug_dir(bid) / "design.json", design)
    value = {**review, "status": "approved", "bug_id": bid}
    save(d / "review.json", value)
    return value
