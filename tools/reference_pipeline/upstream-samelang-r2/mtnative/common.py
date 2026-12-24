"""Paths, seed-side evidence (read-only from full100) and small helpers."""
from __future__ import annotations

import hashlib
import json
import os
import pathlib
from functools import lru_cache
from typing import Any

from paperpipe.common import ROOT, config, objhash, read, save, sha256_bytes, sha256_file, write_text  # noqa: F401

FULL100 = pathlib.Path(os.environ.get("MTNATIVE_SEED_ROOT", "/root/paddlejob/pfsl3space/sunyuxuan03/swe-seed-mechanism-transfer-20261114-full100-r1"))
MULTILANG_R1 = pathlib.Path(os.environ.get("MTNATIVE_PRIOR_MULTILANG_ROOT", "/root/paddlejob/pfsl3space/sunyuxuan03/swe-seed-mechanism-transfer-20261115-multilang-r1"))
CATALOG = os.environ.get("MTNATIVE_CATALOG", "/opt/podman/users/sunyuxuan03/taskgen-shared-20261030/catalog-cache/catalog.sqlite")
INDEX = os.environ.get("MTNATIVE_INDEX", "/root/paddlejob/pfsl3space/sunyuxuan03/deepswe-index-expansion-20261028/migration-shared-20261029/catalog.index.json")
CODE_DIR = pathlib.Path(__file__).resolve().parent
# Seeds whose upstream `question.json` said C/C++ due to small header shims, while the real codebase
# and gold patches are D (`dmd`) and Lean 4 (`lean4`). Excluded under strict same-language policy.
MISLABELED_SEEDS = frozenset({"dmd", "lean4"})


def sha(value: Any) -> str:
    """The mechanism pipeline's identity hash (sorted keys, ensure_ascii=False)."""
    if not isinstance(value, bytes):
        value = json.dumps(value, sort_keys=True, ensure_ascii=False).encode()
    return hashlib.sha256(value).hexdigest()


def item_id(prefix: str, *parts: Any) -> str:
    return prefix + "-" + sha(list(parts))[:24]


def json_object(text: str) -> dict[str, Any]:
    """One JSON object from a model reply (fenced or bare); literal control characters tolerated."""
    text = (text or "").strip()
    if text.startswith("```"):
        text = text.split("\n", 1)[1].rsplit("```", 1)[0]
    try:
        value = json.loads(text)
    except json.JSONDecodeError as e:
        if "Invalid control character" not in str(e):
            raise ValueError(str(e)) from e
        value = json.loads(text, strict=False)
    if not isinstance(value, dict):
        raise ValueError("not a JSON object")
    return value


# --- seed side (full100, read-only) ------------------------------------------------------------
def seed_question(seed: str) -> dict[str, Any]:
    return read(FULL100 / "seeds" / seed / "question.json")


def seed_bugs(seed: str) -> list[dict[str, Any]]:
    return read(FULL100 / "seeds" / seed / "bugs.json")


def seed_result(stage: str, key: str) -> dict[str, Any]:
    local = ROOT / "seed_artifacts" / stage / key / "result.json"
    if local.exists():
        return read(local, {})
    return read(FULL100 / "artifacts" / stage / key / "result.json", {})


def has_blueprints(seed: str) -> bool:
    """Fast check (~2 metadata reads instead of per-bug FUSE reads) for whether approved blueprints exist."""
    blueprints = seed_result("blueprints", seed).get("blueprints", [])
    reviews = seed_result("blueprint_review", seed).get("reviews", [])
    approved = {r["source_bug_id"] for r in reviews if isinstance(r, dict) and r.get("approved") is True}
    return any(isinstance(b, dict) and b.get("source_bug_id") in approved for b in blueprints)


@lru_cache(maxsize=512)
def supported_cards(seed: str) -> tuple:
    out = []
    for bug in seed_bugs(seed):
        key = item_id("a", seed, bug["bug_id"])
        a = seed_result("analyze", key)
        r = seed_result("analyze_review", key + "-review")
        if a.get("supported") and all(r.get(k) is True for k in ("approved", "direction_correct", "causal_evidence_sufficient")):
            out.append({"source_bug_id": bug["bug_id"], "card": a, "analysis_id": key, "original_evidence_sha256": sha(bug)})
    return tuple(out)


@lru_cache(maxsize=512)
def transferable_cards(seed: str) -> tuple:
    blueprints = seed_result("blueprints", seed).get("blueprints", [])
    reviews = seed_result("blueprint_review", seed).get("reviews", [])
    approved = {r["source_bug_id"] for r in reviews if r.get("approved") is True}
    byid = {b["source_bug_id"]: b for b in blueprints}
    return tuple({**c, "transfer_blueprint": byid[c["source_bug_id"]]} for c in supported_cards(seed)
                 if c["source_bug_id"] in approved and c["source_bug_id"] in byid)


def quality_policy() -> dict[str, Any]:
    return read(FULL100 / "config" / "atomic-quality-policy.json")


def target_dir(tid: str) -> pathlib.Path:
    return ROOT / "targets" / tid


def bug_dir(bid: str) -> pathlib.Path:
    return ROOT / "bugs" / bid
