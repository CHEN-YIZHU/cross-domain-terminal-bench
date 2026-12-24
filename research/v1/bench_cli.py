"""Optional intake for evaluating a configured Codex CLI as the model under test.
The model receives only the public tree. Evaluate the resulting file via replay.
No copying of authorization files. Run on a dedicated Linux benchmark account.
"""

import argparse
import hashlib
import json
import os
import shutil
import subprocess
import tempfile
import time
from pathlib import Path


def trial(task, dest, model):
    dest.mkdir(parents=True, exist_ok=False)
    name = "plugin.py" if task.name == "notebook-rebase" else "settle.py"
    instruction = (task / "instruction.md").read_text()
    meta = {
        "task": task.name,
        "model": model or "CLI default",
        "public_prompt_sha256": hashlib.sha256(instruction.encode()).hexdigest(),
        "cli": subprocess.check_output(["codex", "--version"], text=True).strip(),
    }
    start = time.monotonic()
    with tempfile.TemporaryDirectory() as temp:
        public = Path(temp) / "app"
        shutil.copytree(
            task / "environment/app", public, ignore=shutil.ignore_patterns("__pycache__")
        )
        mounts = []
        for name_dir in ["/usr", "/bin", "/sbin", "/etc", "/opt", "/lib", "/lib64"]:
            if Path(name_dir).exists():
                mounts.extend(["--ro-bind", name_dir, name_dir])
        cli_home = Path(os.environ.get("CODEX_HOME", str(Path.home() / ".codex")))
        mounts.extend(["--tmpfs", str(cli_home)])
        for entry in ("config.toml", "auth.json"):
            original = cli_home / entry
            if original.is_file():
                mounts.extend(["--ro-bind", str(original), str(original)])
        cmd = [
            "bwrap",
            "--die-with-parent",
            "--new-session",
            "--unshare-pid",
            *mounts,
            "--dev",
            "/dev",
            "--proc",
            "/proc",
            "--tmpfs",
            "/tmp",
            "--tmpfs",
            "/workspace",
            "--bind",
            str(public),
            "/app",
            "--chdir",
            "/app",
            "--",
            "codex",
            "exec",
            "--ephemeral",
            "--skip-git-repo-check",
            "--json",
            "--sandbox",
            "workspace-write",
            "--cd",
            "/app",
        ]
        if os.getenv("CODEX_LEGACY_LANDLOCK") == "1":
            cmd += ["--enable", "use_legacy_landlock"]
        if model:
            cmd.extend(["--model", model])
        cmd.append("-")
        # Only public task data goes to the model. Keep raw CLI logs out of Git.
        with (dest / "events.jsonl").open("wb") as out, (dest / "stderr.log").open("wb") as err:
            try:
                res = subprocess.run(
                    cmd, input=instruction.encode(), stdout=out, stderr=err, timeout=1800, cwd="/"
                )
                meta["status"] = res.returncode
            except subprocess.TimeoutExpired:
                meta["status"] = "timeout"
        if (public / name).is_file() and not (public / name).is_symlink():
            shutil.copyfile(public / name, dest / name)
    meta["elapsed_sec"] = round(time.monotonic() - start, 2)
    (dest / "meta.json").write_text(json.dumps(meta, indent=2) + "\n")
    print(json.dumps(meta), flush=True)
    return meta["status"]


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("task", type=Path)
    ap.add_argument("dest", type=Path)
    ap.add_argument("--model")
    args = ap.parse_args()
    raise SystemExit(int(bool(trial(args.task.resolve(), args.dest.resolve(), args.model))))
