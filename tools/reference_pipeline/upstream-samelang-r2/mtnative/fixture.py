"""Official SWE-sweep `tests/` fixtures (swesweep_eval.json, base_tests.json.gz, subtasks/, oracle/)
built on D1, used for in-session grading and for packaged tasks."""
from __future__ import annotations

import gzip
import hashlib
import io
import json
import pathlib
import tarfile
from typing import Any


def new_file_patch(path: str, text: str) -> str:
    lines = text.splitlines(keepends=True)
    if lines and not lines[-1].endswith("\n"):
        lines[-1] += "\n\\ No newline at end of file\n"
    return f"diff --git a/{path} b/{path}\nnew file mode 100644\n--- /dev/null\n+++ b/{path}\n@@ -0,0 +1,{len(lines)} @@\n" + "".join("+" + x for x in lines)


def oracle_digest(task: str, golds: list[bytes]) -> str:
    return hashlib.sha256(b"".join(hashlib.sha256(g).digest() for g in golds) + task.encode()).hexdigest()


def build(dest: pathlib.Path, *, task: str, version: str, workdir: str, bundle: dict[str, Any], subtasks: list[dict[str, Any]],
          base: dict[str, Any], upstream_commit: str = "", shared: pathlib.Path | None = None) -> dict[str, Any]:
    """`subtasks`: [{id, test_patch (text), gold_patch (bytes|text), f2p, target_files}]."""
    (dest / "oracle").mkdir(parents=True, exist_ok=True)
    golds = []
    entries = []
    for s in subtasks:
        gold = s["gold_patch"] if isinstance(s["gold_patch"], bytes) else s["gold_patch"].encode("utf-8", "surrogateescape")
        golds.append(gold)
        (dest / "subtasks" / s["id"]).mkdir(parents=True, exist_ok=True)
        (dest / "subtasks" / s["id"] / "test.patch").write_text(s["test_patch"], encoding="utf-8", errors="surrogateescape")
        (dest / "oracle" / f"{s['id']}.patch").write_bytes(gold)
        entries.append({"id": s["id"], "f2p": sorted(s.get("f2p", [])), "target_files": sorted(s.get("target_files", []))})
    value = {"build_jobs": bundle.get("build_jobs", 4), "container_repo": workdir, "evaluation": bundle["evaluation"], "reproduction": bundle["reproduction"],
             "upstream_image": "", "n_base_passing": len(base["passing"]), "n_base_test_ignore": len(base.get("ignored", [])),
             "oracle_digest": oracle_digest(task, golds), "oracle_pristine_paths": [], "upstream_commit": upstream_commit,
             "schema": 2, "task": task, "version": version, "subtasks": entries}
    (dest / "swesweep_eval.json").write_text(json.dumps(value, indent=1, sort_keys=True) + "\n")
    with gzip.open(dest / "base_tests.json.gz", "wt") as f:
        json.dump({"passing": sorted(base["passing"]), "ignored": sorted(base.get("ignored", [])), "environment_failed": 0,
                   "environment_runs": base.get("n_runs", 3)}, f)
    if shared is not None:
        import shutil
        shutil.copytree(shared, dest / "shared", dirs_exist_ok=True)
    return value


def tar_bytes(src: pathlib.Path) -> bytes:
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w:gz") as t:
        for p in sorted(src.rglob("*")):
            if p.is_file():
                t.add(p, arcname=p.relative_to(src).as_posix())
    return buf.getvalue()
