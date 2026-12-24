"""Target candidates: catalog identity, raw DeepSWE record, image."""
from __future__ import annotations

import gzip
import hashlib
import itertools
import json
import sqlite3
from pathlib import Path
from typing import Any

from .common import CATALOG, INDEX, ROOT, read, save, sha


def _aliases() -> dict[str, str]:
    return json.loads(Path(INDEX).read_text()).get("spool_root_aliases", {})


def raw_record(candidate_id: str) -> dict[str, Any]:
    """The candidate's raw DeepSWE row (hash-checked against the catalog), cached by raw sha."""
    with sqlite3.connect("file:" + CATALOG + "?mode=ro", uri=True) as c:
        row = c.execute("select repo,base_commit,source_json from records where candidate_id=?", (candidate_id,)).fetchone()
    if not row:
        raise ValueError("candidate not in catalog")
    pointer = json.loads(row[2])
    cache = ROOT / "records" / (pointer["raw_sha"] + ".json")
    if cache.exists():
        data = cache.read_bytes()
    else:
        path = Path(_aliases().get(pointer["spool_root"], pointer["spool_root"])) / pointer["spool_file"]
        with gzip.open(path, "rb") as stream:
            data = next(itertools.islice(stream, pointer["spool_line"] - 1, pointer["spool_line"]))
    if hashlib.sha256(data).hexdigest() != pointer["raw_sha"]:
        raise ValueError("raw record hash mismatch")
    if not cache.exists():
        cache.parent.mkdir(parents=True, exist_ok=True)
        tmp = cache.with_name(cache.name + ".tmp")
        tmp.write_bytes(data)
        tmp.replace(cache)
    value = json.loads(data)
    if value.get("repo", "").lower() != row[0].lower() or value.get("base_commit") != row[1]:
        raise ValueError("raw record identity mismatch")
    return value


def entry(candidate: dict[str, Any]) -> dict[str, Any]:
    """Catalog binding of a coarse candidate (as the mechanism pipeline's target_entry)."""
    doc = candidate["document"]
    with sqlite3.connect("file:" + CATALOG + "?mode=ro", uri=True) as c:
        row = c.execute("select repo,base_commit,raw_sha,image_ref,reuse_ref_image,image_saved from records where candidate_id=?",
                        (candidate["candidate_id"],)).fetchone()
    if not row or row[0] != doc["repo"] or row[1] != doc["base_commit"]:
        raise ValueError("candidate identity changed")
    saved = str(row[5]).lower() in ("true", "1")
    image = row[3] if saved else (row[4] or row[3])
    if not image:
        raise ValueError("no published candidate image")
    return {"candidate_id": candidate["candidate_id"], "repo": row[0], "base_commit": row[1], "raw_sha256": row[2], "image": image,
            "image_saved": saved, "instance_id": doc.get("instance_id"), "source_id": "dst-" + sha([candidate["candidate_id"], row[1], row[2]])[:24]}
