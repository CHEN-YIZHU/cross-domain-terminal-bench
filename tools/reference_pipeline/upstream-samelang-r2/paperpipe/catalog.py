"""DeepSWE catalog access (read-only): fix records, linked issue numbers and issue text."""
from __future__ import annotations

import gzip
import hashlib
import json
import pathlib
import sqlite3
import zlib
from typing import Any

from .common import config


def _connect() -> sqlite3.Connection:
    db = config()["catalog_database"]
    return sqlite3.connect(f"file:{db}?mode=ro&immutable=1", uri=True)


def fix_records(repo: str) -> dict[int, dict[str, Any]]:
    """PR number -> catalog fix record (task_type fix with both patch and test patch)."""
    out: dict[int, dict[str, Any]] = {}
    with _connect() as c:
        for (doc,) in c.execute("select document from records where repo=?", (repo,)):
            d = json.loads(zlib.decompress(doc))
            n = d.get("pull_number")
            flags = d.get("flags") or {}
            if d.get("task_type") != "fix" or not n or not flags.get("has_patch") or not flags.get("has_test_patch"):
                continue
            fields = d.get("fields") or {}
            meta = (d.get("field_metadata") or {}).get("issue_original") or {}
            out.setdefault(int(n), {
                "pr": int(n),
                "issue_numbers": [int(x) for x in (d.get("issue_numbers") or []) if str(x).isdigit()],
                "issue_original": fields.get("issue_original") or "",
                "issue_truncated": bool(meta.get("truncated")),
                "source": d.get("source"),
                "created_at": d.get("created_at"),
                "base_commit": d.get("base_commit"),
            })
    return out


def raw_record(source: dict[str, Any]) -> dict[str, Any]:
    """Full original JSONL row for a catalog source pointer (used when issue text is truncated)."""
    cfg = config()
    aliases = cfg.get("catalog_spool_aliases", {})
    spool = pathlib.Path(aliases.get(source["spool_root"], source["spool_root"])) / source["spool_file"]
    opener = gzip.open if spool.suffix == ".gz" or _is_gzip(spool) else open
    with opener(spool, "rb") as f:
        for n, line in enumerate(f, 1):
            if n == source["spool_line"]:
                if hashlib.sha256(line).hexdigest() != source["raw_sha"]:
                    raise ValueError("catalog raw row hash differs")
                return json.loads(line)
    raise KeyError("catalog raw row not found")


def _is_gzip(path: pathlib.Path) -> bool:
    with open(path, "rb") as f:
        return f.read(2) == b"\x1f\x8b"


def issue_text(record: dict[str, Any]) -> str:
    """Original issue title + body; hydrate the raw row when the catalog copy is truncated."""
    text = record.get("issue_original") or ""
    if record.get("issue_truncated") and record.get("source"):
        raw = raw_record(record["source"])
        text = raw.get("issue_original") or raw.get("original_problem_statement") or text
    return text
