"""Verify the only collected source file in a clean copy of the upstream package."""
import ast
import json
import os
from pathlib import Path
import shutil
import tempfile
import xml.etree.ElementTree as ET

from common import child, result, submission

APP = Path("/app")
SOURCE = APP / "fsspec/implementations/cached.py"
NATIVE = [
    "fsspec/implementations/tests/test_cached.py",
    "fsspec/tests/test_core.py",
    "fsspec/tests/test_api.py",
]
# Fixed identities, so absent/duplicate cases cannot become a passing group.
EXPECTED = {
    **{f"failed-refresh-{mode}": "refresh" for mode in ("cat", "cat_file")},
    "failed-batch-metadata-preparation": "refresh",
    **{f"exclusive-create-{tx}": "create" for tx in (False, True)},
}
for protocol in ("simplecache", "filecache"):
    EXPECTED[f"{protocol}-mixed-text"] = "text"
    for warm in (False, True):
        for kind in ("encoding", "errors", "newline", "binary"):
            EXPECTED[f"{protocol}-{kind}-{warm}"] = "text"
        EXPECTED[f"{protocol}-entry-{warm}"] = "cleanup"


def grade():
    raw = submission(SOURCE)
    if raw is None:
        return [{"name": "source artifact", "group": "submission", "passed": False}]
    try:
        ast.parse(raw)
    except (SyntaxError, ValueError):
        return [{"name": "valid Python source", "group": "submission", "passed": False}]

    with tempfile.TemporaryDirectory(prefix="fsspec-v3-") as temp:
        root = Path(temp)
        root.chmod(0o755)
        scratch = root / "scratch"
        scratch.mkdir()
        os.chown(scratch, 65534, 65534)
        checkout = root / "repo"
        checkout.mkdir()
        shutil.copytree(APP / "fsspec", checkout / "fsspec")
        runner = (
            "import sys;sys.path.insert(0,sys.argv[1]);"
            "import pytest;raise SystemExit(pytest.main(sys.argv[2:]))"
        )
        options = ["-q", "-p", "pytest_mock", "-p", "pytest_asyncio",
                   "-o", "asyncio_default_fixture_loop_scope=function", *NATIVE]
        baseline_file = Path("/tests/native-expected.json")
        statuses = json.loads(baseline_file.read_text()) if baseline_file.exists() else None
        rel = SOURCE.relative_to(APP)
        (checkout / rel).write_bytes(raw)
        rc, out, err = child(["-", "--source", str(checkout)], cwd=checkout, scratch=scratch,
                             code=Path("/tests/witnesses.py").read_bytes())
        try:
            response = json.loads(out)
            rows = response["results"]
            if rc or len(rows) != len(EXPECTED) or {x["name"]:x["group"] for x in rows} != EXPECTED:
                raise ValueError("incomplete witness set")
            checks = [{"name": x["name"], "group": x["group"], "passed": x["passed"] is True,
                        **({"detail":x.get("detail", "")[:300]} if x["passed"] is False else {})} for x in rows]
        except (ValueError, TypeError, KeyError):
            checks = [{"name": n, "group": g, "passed": False} for n, g in EXPECTED.items()]
        junit = scratch / "native.xml"
        rc, out, err = child(["-c", runner, str(checkout), *options, "--junitxml", str(junit)],
                             cwd=checkout, scratch=scratch)
        observed = {}
        duplicate = False
        try:
            for node in ET.fromstring(submission(junit) or b"").iter("testcase"):
                key = node.attrib["classname"] + "::" + node.attrib["name"]
                duplicate |= key in observed
                status = next((str(ch.attrib.get("type", ch.tag)) for ch in node
                               if ch.tag in {"failure", "error", "skipped"}), "passed")
                observed[key] = status
        except (ET.ParseError, KeyError):
            observed = {}
        Path("/logs/verifier/native.json").write_text(json.dumps(observed, indent=2) + "\n")
        native_pass = rc == 0 and not duplicate and bool(observed) and observed == statuses
        checks.append({"name": "admitted upstream cases and statuses", "group": "native",
                       "passed": native_pass, "observed_cases": len(observed), "exit": rc,
                       "tail": out.decode(errors="replace")[-1200:]})
        return checks


if __name__ == "__main__":
    result(grade())
