"""Stage hash-locked binary dependencies on the host before offline runs."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import shutil
import urllib.request

ROOT = Path(__file__).resolve().parents[2]
LOCK = json.loads((ROOT / "harness/v3/wheels.json").read_text())
TASKS = {"cache": "fsspec-cache-recovery", "science": "nicer-crab-timing"}


def digest(path):
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def stage(root, online):
    for name, expected in LOCK.items():
        path = root / name
        if not path.exists() and online:
            path.parent.mkdir(parents=True, exist_ok=True)
            package, version = path.name.split("-")[:2]
            url = f"https://pypi.org/pypi/{package}/{version}/json"
            with urllib.request.urlopen(url, timeout=30) as reply:
                files = json.load(reply)["urls"]
            target = next(file for file in files if file["filename"] == path.name)
            if target["digests"]["sha256"] != expected:
                raise ValueError(f"PyPI digest drift: {name}")
            temporary = path.with_suffix(".part")
            with urllib.request.urlopen(target["url"], timeout=120) as reply, temporary.open("wb") as out:
                shutil.copyfileobj(reply, out)
            if digest(temporary) != expected:
                raise ValueError(f"download digest mismatch: {name}")
            temporary.replace(path)
        if not path.is_file() or digest(path) != expected:
            raise ValueError(f"missing or corrupt locked wheel: {path}")
    for group in TASKS:
        actual = {str(p.relative_to(root)) for p in (root / group).glob("*.whl")}
        wanted = {p for p in LOCK if p.startswith(group + "/")}
        if actual != wanted:
            raise ValueError(f"unexpected wheel inventory for {group}")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--online", action="store_true")
    parser.add_argument("--for-docker", action="store_true")
    args = parser.parse_args()
    root = Path(os.getenv("V3_WHEELS", ROOT / "vendor/v3-wheels")).resolve()
    stage(root, args.online)
    if args.for_docker:
        for group, task in TASKS.items():
            destination = ROOT / "tasks" / task / "environment/wheels"
            destination.mkdir(exist_ok=True)
            for path in (root / group).glob("*.whl"):
                copy = destination / path.name
                if not copy.exists() or digest(copy) != LOCK[group + "/" + path.name]:
                    shutil.copy2(path, copy)
            if {p.name for p in destination.glob("*.whl")} != {p.name for p in (root/group).glob("*.whl")}:
                raise ValueError(f"unexpected files under {destination}")
    print(f"{len(LOCK)} locked wheels verified in {root}")


if __name__ == "__main__":
    main()
