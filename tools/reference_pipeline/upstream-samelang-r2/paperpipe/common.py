"""Shared paths, configuration and durable file helpers for the paper-aligned pipeline."""
from __future__ import annotations

import concurrent.futures
import hashlib
import json
import os
import pathlib
import time
from typing import Any
from . import dns_cache as _dns_cache
_dns_cache.install()

ROOT = pathlib.Path(os.environ.get("PAPERPIPE_ROOT", "/root/paddlejob/pfsl3space/sunyuxuan03/deepswe-taskgen-scale-mechanism-20261028/batches/batch_20261113_swe_sweep_paper_v1"))
CODE_DIR = pathlib.Path(__file__).resolve().parent


def read(path: os.PathLike | str, default: Any = None) -> Any:
    try:
        return json.loads(pathlib.Path(path).read_text())
    except FileNotFoundError:
        if default is not None:
            return default
        raise


def save(path: os.PathLike | str, value: Any) -> pathlib.Path:
    """Atomic JSON write: unique temporary name, then rename."""
    path = pathlib.Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f"{path.name}.{os.getpid()}.{time.time_ns()}.tmp")
    tmp.write_text(json.dumps(value, ensure_ascii=False, indent=1, sort_keys=False))
    tmp.replace(path)
    return path


def write_text(path: os.PathLike | str, text: str) -> pathlib.Path:
    path = pathlib.Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f"{path.name}.{os.getpid()}.{time.time_ns()}.tmp")
    # Patches are decoded with surrogateescape: write their bytes back unchanged.
    tmp.write_text(text, encoding="utf-8", errors="surrogateescape")
    tmp.replace(path)
    return path


def sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def sha256_file(path: os.PathLike | str) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for block in iter(lambda: f.read(1 << 20), b""):
            h.update(block)
    return h.hexdigest()


def objhash(value: Any) -> str:
    return sha256_bytes(json.dumps(value, sort_keys=True, ensure_ascii=False).encode())


def repo_key(repo: str) -> str:
    """Stable directory key for `owner/name`."""
    owner, _, name = repo.partition("/")
    if not owner or not name or "/" in name:
        raise ValueError(f"not an owner/name repository: {repo!r}")
    return f"{owner}__{name}".lower()


def config() -> dict[str, Any]:
    return read(ROOT / "config.json")


def code_version() -> str:
    """Hash of every Python file in the release; recorded with every stage result."""
    h = hashlib.sha256()
    for path in sorted(CODE_DIR.rglob("*.py")):
        h.update(str(path.relative_to(CODE_DIR)).encode())
        h.update(path.read_bytes())
    return h.hexdigest()[:16]


def repo_dir(repo: str) -> pathlib.Path:
    return ROOT / "repos" / repo_key(repo)


def stage_result(repo: str, stage: str) -> dict[str, Any] | None:
    path = repo_dir(repo) / f"{stage}.json"
    return read(path) if path.exists() else None


def record_stage(repo: str, stage: str, value: dict[str, Any]) -> pathlib.Path:
    value = {**value, "repo": repo, "stage": stage, "code_version": code_version(), "finished_at": time.time()}
    path = save(repo_dir(repo) / f"{stage}.json", value)
    save(repo_dir(repo) / "status.json", {"repo": repo, "stage": stage, "status": value.get("status"), "at": time.time(), "code_version": value["code_version"]})
    return path


def env_file(path: os.PathLike | str) -> dict[str, str]:
    """Parse a KEY=VALUE file without exporting or printing secrets."""
    values: dict[str, str] = {}
    for line in pathlib.Path(path).read_text().splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, _, raw = line.removeprefix("export ").partition("=")
        values[key.strip()] = raw.strip().strip('"').strip("'")
    return values


def mtimes(paths: list[pathlib.Path], threads: int = 32) -> dict[pathlib.Path, int | None]:
    """st_mtime_ns of many files (None when missing), stat-ed in parallel.

    One stat on the batch PFS costs a few milliseconds, so a serial loop over every repository
    directory (tens of thousands once the full scope is scanned) took minutes.
    """
    def one(path: pathlib.Path):
        try:
            return path, path.stat().st_mtime_ns
        except OSError:
            return path, None

    with concurrent.futures.ThreadPoolExecutor(max_workers=threads) as pool:
        return dict(pool.map(one, paths))


SESSION_LOST_MARKERS = ("session not running", "status_code:500")


def note_session_lost(repo: str, error: str) -> None:
    """Remember that a session of this repository died mid-run (the sandbox stopped: memory)."""
    if any(m in error for m in SESSION_LOST_MARKERS):
        path = repo_dir(repo) / "session-lost.json"
        events = read(path, {"events": []}) if path.exists() else {"events": []}
        events["events"].append({"at": time.time(), "error": error[-300:]})
        save(path, events)


def session_size(repo: str) -> tuple[int, int]:
    """(cpu, memory GiB) for this repository's environment, test and validation sessions.

    All sessions use task_cpu / task_memory_gib (4 / 16 since 2026-11-13). A repository whose
    session already died once gets retry_cpu / retry_memory_gib, and its task.toml says so.
    """
    cfg = config()
    if (repo_dir(repo) / "session-lost.json").exists():
        return int(cfg.get("retry_cpu", cfg["task_cpu"])), int(cfg.get("retry_memory_gib", cfg["task_memory_gib"]))
    return int(cfg["task_cpu"]), int(cfg["task_memory_gib"])


def alive_bases(candidate: dict[str, Any], bases: list[dict[str, Any]]) -> set[str]:
    """Base candidates at which the bug (SZZ interval) is alive."""
    szz = candidate.get("szz")
    if not szz:
        return set()
    return {b["sha"] for b in bases if szz["introduced_time"] <= b["time"] < szz["fixed_time"]}


def top_bases(szz_detail: dict[str, Any], k: int) -> list[str]:
    """The k base candidates with the most alive candidates (release tags first on ties).

    User decision 2026-11-14: candidate screening and base selection only look at these k bases
    (the paper measures up to 10). On 47 measured repositories the top 3 held the best base in 34
    and kept 95.8% of the bugs.
    """
    bases = szz_detail["base_candidates"]
    counts = {b["sha"]: 0 for b in bases}
    for c in szz_detail["candidates"]:
        for sha in alive_bases(c, bases):
            counts[sha] += 1
    order = sorted(bases, key=lambda b: (-counts[b["sha"]], b["kind"] != "release_tag"))
    return [b["sha"] for b in order[:k]]


def note_early_stop(repo: str, stage: str, detail: dict[str, Any]) -> None:
    """Append one early stop (a yield cut-off, not a failure) to logs/early-stops.jsonl for review."""
    path = ROOT / "logs" / "early-stops.jsonl"
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a") as f:
        f.write(json.dumps({"repo": repo, "stage": stage, **detail, "at": time.time()}, ensure_ascii=False) + "\n")
