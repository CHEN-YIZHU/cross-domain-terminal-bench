"""Run protected offline verification against a clean fsspec checkout."""

import argparse
import json
import os
from pathlib import Path
import re
import stat
import subprocess
import sys
import tarfile
import tempfile
import xml.etree.ElementTree as ET

TESTS = Path(__file__).resolve().parent
ASSETS = Path("/opt/fsspec-task")
MAX_PATCH_BYTES = 2 * 1024 * 1024
MAX_REPORT_BYTES = 16 * 1024 * 1024
WORKER_UID = 65534
SOURCE_PATH = re.compile(r"fsspec/(?:[A-Za-z0-9_]+/)*[A-Za-z0-9_]+\.py")


def read_json(path):
    return json.loads(path.read_text())


def unpack(source, directory):
    directory.mkdir()
    with tarfile.open(source) as archive:
        archive.extractall(directory, filter="data")


def attach_patch(worktree, patch, scratch):
    if patch is None or not patch.exists():
        return "Missing candidate patch"
    info = patch.lstat()
    if not stat.S_ISREG(info.st_mode) or info.st_size > MAX_PATCH_BYTES:
        return "Invalid patch artifact"
    frozen = scratch / "patch.diff"
    frozen.write_bytes(patch.read_bytes())
    if not info.st_size:
        return None
    command = ["git", "-c", "apply.ignoreWhitespace=no", "apply"]
    paths = subprocess.run([*command, "--numstat", "-z", str(frozen)], cwd=worktree,
                           capture_output=True, timeout=15)
    if paths.returncode:
        return "Unparseable candidate patch"
    changed = []
    for row in paths.stdout.rstrip(b"\0").split(b"\0"):
        parts = row.decode(errors="replace").split("\t")
        if len(parts) != 3 or not all(x.isdecimal() for x in parts[:2]):
            return "Only text edits to fsspec production Python files are admitted"
        filename = parts[2]
        if not SOURCE_PATH.fullmatch(filename) or "tests" in Path(filename).parts:
            return "Patch edits a path outside the production source tree"
        changed.append(worktree / filename)
    if not changed:
        return "Patch contains no production source edits"
    applied = subprocess.run([*command, str(frozen)], cwd=worktree, capture_output=True, timeout=15)
    if applied.returncode:
        return "Candidate patch does not apply to the pinned checkout"
    for file in changed:
        if not file.is_file() or not stat.S_ISREG(file.lstat().st_mode):
            return "The submitted Python path must remain a regular file"
    return None


def read_report(path, *, hidden):
    if not path.is_file() or not stat.S_ISREG(path.lstat().st_mode) or path.stat().st_size > MAX_REPORT_BYTES:
        return {}
    try:
        doc = ET.parse(path)
    except ET.ParseError:
        return {}
    result = {}
    for case in doc.iter("testcase"):
        classname = case.get("classname", "")
        if hidden:
            classname = classname.rsplit(".", 1)[-1]
        name = classname + "::" + case.get("name", "")
        if name in result:
            return {}
        tags = {child.tag for child in case}
        result[name] = next((outcome for outcome in ("failure", "error", "skipped") if outcome in tags), "passed")
    return result


def run_suite(worktree, scratch, logs, label, targets, *, local=False, hidden=False):
    run_dir = scratch / label
    run_dir.mkdir()
    argv = [sys.executable, "-m", "pytest", "-q", "-p", "no:cacheprovider",
            "-o", "asyncio_default_fixture_loop_scope=function",
            "--junitxml", str(run_dir / "result.xml"), *targets]
    if not hidden:
        argv[3:3] = ["-p", "stable_time"]
    if local:
        prefix = ["/usr/bin/sandbox-exec", "-p", "(version 1)(allow default)(deny network*)"]
    else:
        os.chown(run_dir, WORKER_UID, WORKER_UID)
        prefix = [sys.executable, "-I", str(ASSETS / "network_guard.py"),
                  "--worker-uid", str(WORKER_UID), "--"]
    env = {"HOME": str(run_dir), "TMPDIR": str(run_dir), "PYTHONPATH": os.pathsep.join((str(worktree), str(TESTS))),
           "PYTHONDONTWRITEBYTECODE": "1", "PATH": os.environ.get("PATH", os.defpath),
           "PIP_NO_INDEX": "1", "LANG": "C.UTF-8", "OMP_NUM_THREADS": "1",
           "OPENBLAS_NUM_THREADS": "1"}
    with (logs / (label + ".log")).open("w") as stream:
        try:
            process = subprocess.run(prefix + argv, cwd=worktree, env=env, stdout=stream,
                                     stderr=subprocess.STDOUT, timeout=180)
            code = process.returncode
        except subprocess.TimeoutExpired:
            code = 124
    return code, read_report(run_dir / "result.xml", hidden=hidden)


def grade(args):
    native = read_json(TESTS / "native-scope.json")
    witness = read_json(TESTS / "witnesses.json")
    all_witnesses = set(witness["f2p"]) | set(witness["p2p"])
    with tempfile.TemporaryDirectory(prefix="fsspec-grade-", dir="/tmp") as tmp:
        scratch = Path(tmp)
        scratch.chmod(0o755)
        baseline = scratch / "baseline"
        candidate = scratch / "candidate"
        unpack(args.source, baseline)
        unpack(args.source, candidate)
        files = native["paths"] + ["--deselect=" + node for node in native["deselected"]]
        base_code, base_outcomes = run_suite(baseline, scratch, args.logs, "pristine-p2p", files,
                                             local=args.local)
        native_expected = {n for n, outcome in base_outcomes.items() if outcome == "passed"}
        if base_code or not native_expected:
            raise RuntimeError("Native baseline did not complete. Inspect pristine-p2p.log")
        invalid = attach_patch(candidate, args.artifact, scratch)
        if invalid is None:
            test_paths = [str(TESTS / "test_contract.py"), str(TESTS / "test_ranges_and_lifetimes.py")]
            # The verifier container is isolated from the agent. Give the unprivileged
            # pytest process read-only access to tests, while keeping the reward root-owned.
            hidden_code, hidden = run_suite(candidate, scratch, args.logs, "hidden", test_paths,
                                            local=args.local, hidden=True)
            native_code, native_outcomes = run_suite(candidate, scratch, args.logs, "candidate-p2p", files,
                                                    local=args.local)
        else:
            hidden_code, native_code, hidden, native_outcomes = -1, -1, {}, {}
        passed = {name for name, outcome in hidden.items() if outcome == "passed"}
        preserved = {name for name in native_expected if native_outcomes.get(name) == "passed"}
        groups = {name: all(case in passed for case in cases)
                  for name, cases in witness["families"].items()}
        reward = int(invalid is None and hidden_code == native_code == 0 and
                     passed == all_witnesses and preserved == native_expected)
        return {
            "reward": reward, "artifact_error": invalid,
            "f2p_expected": len(witness["f2p"]), "f2p_passed": len(passed & set(witness["f2p"])),
            "hidden_p2p_expected": len(witness["p2p"]), "hidden_p2p_passed": len(passed & set(witness["p2p"])),
            "native_p2p_expected": len(native_expected), "native_p2p_passed": len(preserved),
            "native_p2p_not_preserved": sorted(native_expected - preserved),
            "groups": groups, "hidden": hidden, "hidden_exit": hidden_code, "native_exit": native_code,
        }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source", type=Path, default=ASSETS / "source.tar.gz")
    parser.add_argument("--artifact", type=Path, default=Path("/logs/artifacts/model.patch"))
    parser.add_argument("--logs", type=Path, default=Path("/logs/verifier"))
    parser.add_argument("--local", action="store_true", help="Use the macOS authoring sandbox.")
    args = parser.parse_args()
    args.logs.mkdir(parents=True, exist_ok=True)
    for name in ("reward.txt", "reward.json"):
        (args.logs / name).unlink(missing_ok=True)
    result = grade(args)
    (args.logs / "details.json").write_text(json.dumps(result, indent=2, sort_keys=True) + "\n")
    (args.logs / "reward.txt").write_text(str(result["reward"]) + "\n")


if __name__ == "__main__":
    main()
