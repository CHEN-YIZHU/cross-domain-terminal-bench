"""Target source catalogue, inventory and bounded supplements for mapping (language-generic)."""
from __future__ import annotations

import hashlib
import json
import pathlib
import re
from typing import Any

from .common import read, save
from .langs import Lang, functions

_GO_TYPE = re.compile(r"^type\s+([A-Za-z_][A-Za-z0-9_]*)\b")


def _sources(checkout: pathlib.Path, lang: Lang):
    for p in sorted(checkout.rglob("*")):
        rel = p.relative_to(checkout).as_posix()
        if p.is_file() and not p.is_symlink() and lang.is_source(rel) and p.stat().st_size <= 1_000_000:
            yield rel, p


def catalogue_entries(checkout: pathlib.Path, lang: Lang) -> list[dict[str, Any]]:
    documented, signature_only = [], []
    for rel, p in _sources(checkout, lang):
        text = p.read_text(errors="replace").removeprefix("\ufeff")
        lines = text.splitlines()
        for f in functions(text, lang, rel):
            body = lines[f["sig_end"]: f["end"] - 1]
            count = sum(1 for x in body if x.strip() and not x.strip().startswith(lang.line_comment))
            doc = "\n".join(lines[f["doc_start"] - 1: f["start"] - 1])
            if f.get("docstring"):
                doc = (doc + "\n" + f["docstring"]).strip() if doc.strip() else f["docstring"]
            signature = "\n".join(lines[f["start"] - 1: f["sig_end"]])
            implementation = "\n".join(lines[f["start"] - 1: f["end"]])
            excerpt = implementation if len(implementation) <= 4800 else implementation[:3600] + "\n[bounded implementation excerpt]\n" + implementation[-1200:]
            row = {"path": rel, "symbol": f["symbol"], "quote": doc[:1000], "signature": signature[:700], "implementation_lines": count,
                   "source_excerpt": excerpt, "exported": f["exported"], "start_line": f["start"], "end_line": f["end"]}
            if len(doc) >= 20:
                documented.append(row)
            elif f["exported"] and count >= 3:
                signature_only.append({**row, "quote": signature[:1000], "quote_scope": "signature_only", "requires_specific_contract_evidence": True})
    catalogue = documented or signature_only
    if not catalogue:
        raise ValueError("No source contracts in the target checkout")
    substantial = [x for x in catalogue if x["implementation_lines"] >= 16]
    if len(substantial) >= 12:
        catalogue = substantial
    return catalogue


def catalogue(target_dir: pathlib.Path, lang: Lang) -> list[dict[str, Any]]:
    path = target_dir / "catalogue.json"
    value = read(path, None) if path.exists() else None
    if value is None:
        value = catalogue_entries(target_dir / "checkout", lang)
        save(path, value)
    return value


def inventory(target_dir: pathlib.Path, lang: Lang) -> dict[str, Any]:
    path = target_dir / "inventory.json"
    if path.exists():
        return read(path)
    checkout = target_dir / "checkout"
    paths, symbols = [], {}
    for rel, p in _sources(checkout, lang):
        paths.append(rel)
        text = p.read_text(errors="replace")
        for f in functions(text, lang, rel):
            symbols.setdefault(f["name"], []).append(rel)
            if f["receiver"]:
                symbols.setdefault(f["symbol"], []).append(rel)
        if lang.name == "Go":
            for line in text.splitlines():
                m = _GO_TYPE.match(line)
                if m:
                    symbols.setdefault(m.group(1), []).append(rel)
    symbols = {k: sorted(set(v))[:6] for k, v in symbols.items()}
    value = {"paths": paths[:4000], "path_count": len(paths), "symbol_paths": dict(list(symbols.items())[:3000]),
             "truncated": len(paths) > 4000 or len(symbols) > 3000, "language": lang.name}
    while len(json.dumps(value)) > 1_000_000 and (len(value["symbol_paths"]) > 200 or len(value["paths"]) > 200):
        value["symbol_paths"] = dict(list(value["symbol_paths"].items())[:max(200, len(value["symbol_paths"]) // 2)])
        value["paths"] = value["paths"][:max(200, len(value["paths"]) // 2)]
        value["truncated"] = True
    save(path, value)
    return value


def safe_rel(path: str) -> str:
    text = str(path).strip()
    while text.startswith("./"):
        text = text[2:]
    p = pathlib.PurePosixPath(text)
    if not text or p.is_absolute() or ".." in p.parts or ".git" in p.parts:
        raise ValueError("Unsafe repository path")
    return str(p)


def supplement(target_dir: pathlib.Path, lang: Lang, request: dict[str, Any]) -> dict[str, Any]:
    """Bounded excerpts for requested paths / symbols / ranges (mechanism pipeline's format)."""
    checkout = target_dir / "checkout"
    paths = request.get("requested_paths", []) or []
    ranges = request.get("requested_ranges", []) or []
    symbols = request.get("requested_symbols", []) or []
    if not all(isinstance(x, list) for x in (paths, ranges, symbols)):
        raise ValueError("Invalid bounded source request")
    counts = {"paths": len(paths), "ranges": len(ranges), "symbols": len(symbols)}
    paths, ranges, symbols = [x for x in paths[:24] if isinstance(x, str)], ranges[:12], [x for x in symbols[:24] if isinstance(x, str)]
    inv = inventory(target_dir, lang)
    for symbol in symbols:
        paths.extend(inv["symbol_paths"].get(symbol, inv["symbol_paths"].get(symbol.split(".")[-1], [])))
    bypath, ignored = {}, []
    for row in ranges:
        if isinstance(row, str):
            m = re.match(r"^([^: ]+\.\w+)(?::(\d+)(?:-(\d+))?)?", row)
            if not m:
                ignored.append(row[:200])
                continue
            row = {"path": m.group(1), "start_line": m.group(2), "end_line": m.group(3)}
        if not isinstance(row, dict) or not isinstance(row.get("path"), str):
            ignored.append(str(row)[:200])
            continue
        try:
            first = int(row["start_line"]) if row.get("start_line") not in (None, "") else None
            last = int(row["end_line"]) if row.get("end_line") not in (None, "") else None
        except (TypeError, ValueError):
            ignored.append(str(row)[:200])
            continue
        if first is None and last is None:
            first, last = 1, 1500
        if first is None:
            first = max(1, last - 1499)
        if last is None:
            last = first + 1499
        if last < first:
            first, last = last, first
        first = max(1, first)
        last = max(first, min(last, first + 1500))
        paths.append(row["path"])
        bypath[row["path"]] = (first, last)
    answer, total = {}, 0
    for value in list(dict.fromkeys(paths))[:24]:
        try:
            rel = safe_rel(value)
        except ValueError:
            answer[str(value)[:200]] = {"missing": True, "reason": "unsafe path"}
            continue
        path = checkout / rel
        if not path.is_file():
            answer[rel] = {"missing": True}
            continue
        if not path.resolve().is_relative_to(checkout.resolve()) or path.stat().st_size > 2_000_000:
            raise ValueError("Supplement is outside frozen source or too large")
        data = path.read_bytes()
        lines = data.decode("utf-8", errors="replace").splitlines(keepends=True)
        first, last = bypath.get(value, (1, min(len(lines), 1500)))
        excerpt = "".join(lines[first - 1:last])[:60000]
        if total + len(excerpt) > 240000:
            break
        total += len(excerpt)
        answer[rel] = {"text": excerpt, "start_line": first, "end_line": last, "file_sha256": hashlib.sha256(data).hexdigest(),
                       "truncated": first > 1 or last < len(lines) or len(excerpt) < len("".join(lines[first - 1:last]))}
    answer["__request_bounds__"] = {"requested_counts": counts, "max_paths": 24, "max_ranges": 12, "max_symbols": 24, "max_chars": 240000,
                                    "message": "Only bounded actual source excerpts returned; request additional paths or explicit ranges in the next turn if needed."}
    if ignored:
        answer["__request_bounds__"]["ignored_ranges"] = ignored[:12]
    return answer
