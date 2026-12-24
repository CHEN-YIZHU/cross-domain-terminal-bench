"""Target environment: the DeepSWE image with its healthy tree, eval.sh contract check with the record's
own parser, the official evaluator suite, stable visible-suite results and the source checkout."""
from __future__ import annotations

import io
import json
import pathlib
import re
import shlex
import tarfile
import time
from typing import Any

from .common import read, save, target_dir
from .langs import Lang, item_rules, lang_of, suite_bundle
from .session import TOOL, WORK, DRIVE, CCEError, CCEUnknown, bootstrap, check, git_layout, open_session, put_json, put_text, record_patch_modes, setup_tree, tool, write_env
from .targets import raw_record

SUITE_RULES = """You are declaring how the official SWE-sweep evaluator runs the tests of the {language} repository at {workdir}. The environment is already prepared (dependencies installed, toolchain exported by /env/env.sh). Do not install, upgrade or remove anything unless a test runner is truly missing, and never edit, create or delete repository files.
IMPORTANT: Every later stage (mutation, hidden tests, grading and final Dockerfile build) runs in a FRESH container from the base image with ONLY the recorded `/env/env.sh` and your declared suite JSON (`setup_cmd` / `build_cmd`). NEVER manually edit `/env/env.sh`, NEVER source `/env/env.sh` inside `setup_cmd` or `build_cmd` (exported variables are already in `ENV`), and NEVER write one-off helper scripts/symlinks into `/opt`, `/usr` or site-packages outside `setup_cmd` — any change outside `setup_cmd` will NOT exist in later stages! If a setup action is needed, put it inside `"reproduction": {{"setup_cmd": "..."}}`.
The repository's own test command (its eval.sh) and the files of its reference test patch are in the task message.
Tools:
- `ftool suites` lists the official suite types and their parameters; each type's documentation is the class docstring in
  /opt/swesweep-eval/shared/swesweep_eval/eval/suites/concrete/<type>.py (read it there; never search the whole filesystem).
- `ftool suite '<json>'` declares the suite. The JSON has the official swesweep_eval sections, e.g.
  {{"reproduction": {{"needs_build": false, "suite": {{"type": "jest"}}}}, "evaluation": {{"suite": "reproduction", "test_timeout": 900, "visible_timeout": 3600}}}}
  Choose an EXTENSIBLE per-case suite type where new hidden test files/cases added later will be discovered and run WITHOUT hardcoded test-name filters!
  NEVER use `ctest-monolithic`, `ctest-data`, `cargo-snapshot`, `cargo-flat-snapshot`, `pytest-inline-case`, or hardcoded `doctest` `corpus_cases` unless no per-case suite is possible, and NEVER put `-Dtest=...`, `--tests`, `--filter`, `-k`, `--testNamePattern`, `--grep`, or explicit test file paths inside `mvn_args`/`gradle_args`/`phpunit_args`/`pytest_args`/`jest_args`/`vitest_args`/`mocha_args`.
  A repository that must be rebuilt after a source change sets "needs_build": true and "build_cmd".
  If the tests only run from a subdirectory (a package of a monorepo: eval.sh does `cd <subdir>` and the runner is installed there), add
  "root": "<subdir>" (relative to {workdir}); the task then treats that subdirectory as the repository and the suite runs there.
- `ftool check` runs the whole visible suite once and the reference test patch's tests through the suite's targeted mode, and reports "ok".
Known adaptations (official mechanisms, no repository edits):
- "reproduction": {{"setup_cmd": "<shell>"}} runs before every test run (in the suite's directory); use it for runner-side fixes outside the
  tracked tree (ALWAYS put temporary build scaffolds/wrappers under `/tmp/...`, NEVER inside `{workdir}`, because `git clean -fdq` runs on `{workdir}` between grading phases!), e.g. vitest >= 4 rejects the suite's legacy `--poolOptions.*` flags: make its CLI accept unknown options
  (sed on node_modules/vitest/dist/cli.js: `createCLI().parse()` -> `createCLI({{ allowUnknownOptions: true }}).parse()`).
- jest: "config" names the config file when jest does not find it by default; "spec_patterns" widens which files count as tests.
- pytest (Python): {{"reproduction": {{"needs_build": false, "suite": {{"type": "pytest"}}}}, "evaluation": {{"suite": "reproduction", "test_timeout": 900, "visible_timeout": 3600}}}}; if Cython/C-extension modules must be rebuilt in place after source edits, set "needs_build": true and "build_cmd" (e.g. `python setup.py build_ext --inplace` or `pip install --no-build-isolation --no-deps -e .`).
- maven: "mvn_args" for the repo's flags (e.g. skipping quality plugins), "reactor" when the root pom is in a subdirectory; gradle: "gradle_args".
- cargo: "cargo_args" (features), as a list or a {{crate: [flags]}} mapping. IMPORTANT for Rust: prefer `"type": "cargo"` whenever possible; NEVER put `--` test-name filters or `--test <single_target>` inside `cargo_args` (hidden tests are added as new `tests/mt_<id>.rs` integration test files and must be able to run without being filtered out!). Use `cargo-snapshot` ONLY for snapshot-fixture linters like ruff, and never pass `--` filters in its `cargo_args`.
- C/C++ with gtest: "gtest" with "binary_re" (regex over test source paths; its capture group, if any, names the module) and "binary_fmt"
  (or "binary_glob") mapping a test source to its test binary, "build_dir"/"bin_dir" of the existing build tree; set "needs_build": true and an
  incremental "build_cmd" (e.g. `cmake --build <build_dir> -j8`) so source changes are compiled before tests run. Hidden tests are added as
  new TEST cases in existing test sources, so the suite must report outcomes per test case (a CTest setup that only reports whole programs
  cannot be used unless each case is registered as its own CTest test).
Iterate (declare, check) until check reports "ok": true: the visible run is valid with most tests passing, and the reference tests are selected and pass.
Then finish with: echo COMPLETE_TASK_AND_SUBMIT_FINAL_OUTPUT
If no official suite type can run this repository's tests, write the reason to /env/unsupported.txt and finish the same way."""

RUNNER = re.compile(r"(?:^|[;&|]\s*|\b(?:then|do|else)\s+)(?:\S*/)?(go\s+test|gotestsum|npm\s+(run\s+)?test|npx\s+(?:jest|vitest|mocha)|yarn\s+(run\s+)?test|pnpm\s+(run\s+)?test|"
                    r"jest|vitest|mocha|mvnw?\b|gradlew?\b|cargo\s+(test|nextest)|ctest|make\s+(test|check)|(?:vendor/bin/)?(?:phpunit|pest)|"
                    r"rspec|bundle\s+exec\s+(?:rspec|rake|ruby)|rake\s+test|python[23]?\s+-m\s+(?:pytest|unittest)|pytest)\b")
SETUP = re.compile(r"^\s*(export\s+|source\s+|\.\s+\S|unset\s+|conda\s+activate|[A-Za-z_][A-Za-z0-9_]*=)")
_SKIP_ASSIGN = re.compile(r"^\s*(?:export\s+)?(EXIT_CODE|OMNIGRIL_EXIT_CODE|rc|F2P_FILES|P2P_FILES|FILES|TEST_FILES|SELECTORS|EXACT_NAMES|CTEST_REGEX|GIT_RUN|INSTALL_RUN)=")
_DEFAULT_EXPORT = re.compile(r"^\s*(?:export\s+)?([A-Za-z_][A-Za-z0-9_]*)=([\"']?)\$\{\1:-([^}\"$`\n]+)\}\2\s*$")


def prelude(eval_script: str) -> str:
    """eval.sh's environment lines (exports, sourced files, plain assignments) before its test command.
    Skips multiline bash array/string assignments (`=(`, unclosed quotes) and cleanup `rm` lines."""
    keep = []
    lines = eval_script.splitlines()
    i = 0
    while i < len(lines):
        line = lines[i]
        code = line.split("#", 1)[0] if not line.lstrip().startswith("#") else ""
        stripped = code.strip()
        if not stripped:
            i += 1
            continue
        if not stripped.startswith(("rm ", "mkdir ", "touch ", "echo ")) and RUNNER.search(code):
            break
        if SETUP.match(code) and not _SKIP_ASSIGN.match(code):
            m_def = _DEFAULT_EXPORT.match(code)
            if m_def:
                k, val = m_def.group(1), m_def.group(3)
                keep.append(f'export {k}="${{{k}:-{val}}}"')
                i += 1
                continue
            # Skip bash array assignments `VAR=( ... )` and unclosed multiline quotes
            if re.match(r"^\s*(?:export\s+)?[A-Za-z_][A-Za-z0-9_]*=\s*\(", code):
                while i < len(lines) and ")" not in lines[i]:
                    i += 1
                i += 1
                continue
            dq = code.count('"') - code.count('\\"')
            sq = code.count("'")
            if dq % 2 == 1 or sq % 2 == 1:
                quote_ch = '"' if dq % 2 == 1 else "'"
                i += 1
                while i < len(lines) and quote_ch not in lines[i]:
                    i += 1
                i += 1
                continue
            keep.append(code.rstrip())
        i += 1
    return "\n".join(keep) + "\n"


_GIT_MUTATE = re.compile(r"\bgit\s+(checkout|apply|reset|stash|clean|am|cherry-pick|revert|rebase|merge|pull|fetch|clone|switch|restore|commit|add|rm|mv)\b")
_PKG_MUTATE = re.compile(r"\bgo\s+(mod\s+(tidy|vendor|edit)|get|work)\b|\b(npm|pnpm|yarn)\s+(install|i|ci|add|update|upgrade)\b|\bpip3?\s+install\b|"
                         r"\bcargo\s+(update|add)\b|\bcomposer\s+(install|update|require)\b|\bbundle\s+(install|update)\b|\bpatch\s+-p")
_SHELL_OPT = re.compile(r"^\s*set\s+[-+][a-zA-Z]+(\s+\w+)?\s*$")
_SECTION = re.compile(r"^\s*#\s*[─━—=-]*\s*Section\s+(\d+)\s*:\s*(.*?)[─━—=\s-]*$", re.I)
_HEREDOC = re.compile(r"<<-?\s*['\"]?([A-Za-z_][A-Za-z0-9_]*)['\"]?")
_TRIVIAL = re.compile(r"^\s*(#.*|export\s+.*|[A-Za-z_][A-Za-z0-9_]*=.*|echo\b.*|cd\s+\S+\s*|true|:)?\s*$")


def pre_test_block(eval_script: str) -> str:
    """The "pre-test service/infrastructure setup" section of a DeepSWE eval.sh (generated from a
    sectioned template), as a suite setup command: generated placeholders, helper files, services.
    Statements (a heredoc counts as one) that would change the git state or the dependency files
    become `:`. "" when there is no such section or it only sets variables."""
    body, cur = [], None
    for line in eval_script.splitlines():
        m = _SECTION.match(line)
        if m:
            cur = m.group(2).lower()
            continue
        if cur is not None and re.search(r"pre-test|service|infrastructure", cur):
            body.append(line.rstrip())
    out, i = [], 0
    while i < len(body):
        line = body[i]
        m = _HEREDOC.search(line.split("#", 1)[0])
        if m:
            j = i + 1
            while j < len(body) and body[j].strip() != m.group(1):
                j += 1
            stmt = body[i:j + 1]
            i = j + 1
        else:
            stmt = [line]
            i += 1
        head = stmt[0].split("#", 1)[0]
        if _GIT_MUTATE.search(head) or _PKG_MUTATE.search(head) or _SHELL_OPT.match(head):
            out.append(re.match(r"^\s*", stmt[0]).group(0) + ":")
        elif re.match(r"^\s*pkill\s+-f\s+(\S+)", head):
            pat = re.match(r"^\s*pkill\s+-f\s+(\S+)", head).group(1).strip("'\"")
            safe_pat = "[" + pat[0] + "]" + pat[1:] if len(pat) >= 2 and not pat.startswith("[") else pat
            out.append(f"pkill -f {shlex.quote(safe_pat)} 2>/dev/null || true")
        else:
            out.extend(stmt)
    if all(_TRIVIAL.match(x) for x in out):
        return ""
    block = "\n".join(out).strip() + "\ntrue\n"
    return f"bash -c {shlex.quote(block)}"


def strip_binary(diff: str) -> tuple[str, list[str]]:
    """The patch without its binary-file sections (records often carry them without the full index
    line `git apply` needs; images and docs do not take part in the tests)."""
    if not diff:
        return diff, []
    parts = re.split(r"(?m)^(?=diff --git )", diff)
    kept, dropped = [], []
    for part in parts:
        if part.startswith("diff --git ") and ("\nGIT binary patch" in part or re.search(r"(?m)^Binary files .* differ$", part)):
            m = re.match(r"diff --git a/(\S+)", part)
            dropped.append(m.group(1) if m else part.split("\n", 1)[0][:200])
            continue
        kept.append(part)
    return "".join(kept), dropped


def record_files(tid: str, raw: dict[str, Any]) -> pathlib.Path:
    rec = target_dir(tid) / "record"
    rec.mkdir(parents=True, exist_ok=True)
    test, dropped_test = strip_binary(raw.get("test_patch") or "")
    gold, dropped_gold = strip_binary(raw.get("patch") or "")
    (rec / "test.diff").write_text(test, encoding="utf-8", errors="surrogateescape")
    (rec / "gold.diff").write_text(gold, encoding="utf-8", errors="surrogateescape")
    save(rec / "binary-dropped.json", {"test": dropped_test, "gold": dropped_gold})
    (rec / "eval.sh").write_text(raw.get("eval_script") or "", encoding="utf-8", errors="surrogateescape")
    (rec / "log_parser.py").write_text(raw.get("log_parser_py") or "", encoding="utf-8", errors="surrogateescape")
    save(rec / "test_status.json", raw.get("test_status") or {})
    return rec


def _extract(data: bytes, dest: pathlib.Path) -> int:
    dest.mkdir(parents=True, exist_ok=True)
    n = 0
    with tarfile.open(fileobj=io.BytesIO(data), mode="r:gz") as t:
        for m in t.getmembers():
            parts = pathlib.PurePosixPath(m.name).parts
            if not m.isfile() or not parts or ".." in parts or m.name.startswith("/"):
                continue
            target = dest.joinpath(*parts)
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(t.extractfile(m).read())
            n += 1
    return n


def declare_suite(s, lang: Lang, workdir: str, raw: dict[str, Any], folder: pathlib.Path) -> tuple[dict[str, Any] | None, str, dict[str, Any]]:
    """Suite declaration agent (non-Go): returns (bundle sections, reason, check report)."""
    from .agentrun import run_agent
    put_json(s, {"workdir": workdir, **item_rules(lang)}, "/env/item.json")
    env_before = s.run("cat /env/env.sh 2>/dev/null || true", 30)["stdout"]
    files = sorted({ln[6:] for ln in (raw.get("test_patch") or "").splitlines() if ln.startswith("+++ b/")})
    task = (f"Language: {lang.name}\nRepository: {workdir}\n\neval.sh of the repository's DeepSWE record:\n```\n{(raw.get('eval_script') or '')[:8000]}\n```\n\n"
            f"Files of the reference test patch (already applied in the tree; also at /tmp/mt/test.diff): {files[:40]}\n")
    agent = run_agent(s, folder / "suite-agent", workdir, SUITE_RULES.format(language=lang.name, workdir=workdir), task, 150, 7200)
    unsupported = s.run("cat /env/unsupported.txt 2>/dev/null", 60)["stdout"].strip()
    if unsupported:
        return None, "suite agent: unsupported: " + unsupported[:500], {"agent": agent}
    env_after = s.run("cat /env/env.sh 2>/dev/null || true", 30)["stdout"]
    try:
        bundle = s.get_json("/env/bundle.json")
        report = s.get_json("/env/check.json")
    except Exception:  # noqa: BLE001
        return None, "suite agent declared no checked suite", {"agent": agent}
    if not report.get("ok"):
        return None, "suite check not ok: " + json.dumps({k: report.get(k) for k in ("valid", "n_passed", "n_total", "error")})[:400], {"agent": agent, "check": report}
    if env_after != env_before:
        put_text(s, env_before, "/env/env.sh")
        recheck = tool(s, "check --timeout 3600", 4200)
        if not recheck.get("ok"):
            return None, "suite check failed with clean /env/env.sh (do not rely on manual /env/env.sh edits): " + json.dumps({k: recheck.get(k) for k in ("valid", "n_passed", "n_total", "error")})[:400], {"agent": agent, "check": recheck}
        report = recheck
    report = {k: v for k, v in report.items() if k not in ("output_tail",)}
    return {k: bundle[k] for k in ("reproduction", "evaluation", "build_jobs", "mt_root") if k in bundle}, "", {"agent": agent, "check": report}


def _run(target: dict[str, Any], runs: int = 0, memory: int | None = None, evalcert_timeout: int = 3600) -> dict[str, Any]:
    tid = target["tid"]
    d = target_dir(tid)
    out = d / "env.json"
    done = read(out, {})
    if done.get("status") in ("ready", "rejected"):
        return done
    lang = lang_of(target["language"])
    started = time.time()

    def reject(reason: str, **extra) -> dict[str, Any]:
        value = {"status": "rejected", "reason": reason, "tid": tid, "seconds": round(time.time() - started, 1), **extra}
        save(out, value)
        return value

    raw = raw_record(target["candidate_id"])
    workdir = raw.get("workdir")
    bad = ("/", "/root", "/tmp", "/usr", "/opt", "/home")
    workdir_source = "record"
    if not isinstance(workdir, str) or not workdir.startswith("/") or workdir.rstrip("/") in bad:
        # Records of some image families carry no workdir field; their eval.sh changes into it.
        cds = [c.rstrip("/") for c in re.findall(r"(?m)^\s*cd\s+[\"']?(/[^\s\"';&|)]+)", raw.get("eval_script") or "")]
        cds = [c for c in cds if c and c not in bad]
        workdir = cds[0] if cds else None
        workdir_source = "eval.sh"
    if not workdir:
        return reject("record has no usable workdir")
    if not (raw.get("patch") or "").strip() or not (raw.get("eval_script") or "").strip():
        return reject("record lacks the reference repair or eval.sh")
    status = raw.get("test_status") or {}
    rec = record_files(tid, raw)
    spec: dict[str, Any] = {"tid": tid, "seed": target["seed"], "language": lang.name, "repo": raw["repo"], "instance_id": raw.get("instance_id"),
                            "candidate_id": target["candidate_id"], "image": target["image"], "workdir": workdir, "record_dir": str(rec),
                            "target_dir": str(d), "base_commit": raw.get("base_commit"), "workdir_source": workdir_source}
    with open_session("env", target["image"], "env", memory=memory) as s:
        bootstrap(s)
        if workdir_source == "eval.sh":
            top = s.run(f"git -C {shlex.quote(workdir)} rev-parse --show-toplevel 2>/dev/null || true", 120)["stdout"].strip()
            if top.startswith("/") and top.rstrip("/") not in bad:
                workdir = spec["workdir"] = top.rstrip("/")
            if s.run(f"test -d {shlex.quote(workdir)}", 60)["rc"] != 0:
                return reject(f"workdir {workdir} (from eval.sh) does not exist in the image")
        put_text(s, prelude(raw["eval_script"]), f"{WORK}/prelude.sh")
        ex = tool(s, f"exports {WORK}/prelude.sh", 900)
        spec["exports"] = {**ex.get("exports", {}), **lang.offline_env}
        spec["offline_env"] = dict(lang.offline_env)
        write_env(s, spec["exports"])
        spec["record_patch_mode"] = record_patch_modes(s, spec)
        if "conflict" in spec["record_patch_mode"].values():
            return reject("the record's test patch or reference repair does not apply: " + json.dumps(spec["record_patch_mode"]),
                          workdir=workdir, workdir_source=workdir_source)
        try:
            setup_tree(s, spec)
        except CCEError as error:
            if isinstance(error, CCEUnknown) or "remote command failed" not in str(error):
                raise
            return reject("the record's test patch or reference repair does not apply: " + str(error)[-600:])
        cert = None
        if (raw.get("log_parser_py") or "").strip() and (status.get("f2p") or status.get("p2p")):
            s.put(rec / "eval.sh", f"{WORK}/eval.sh")
            s.put(rec / "log_parser.py", f"{WORK}/log_parser.py")
            s.put(rec / "test_status.json", f"{WORK}/status.json")
            cert = tool(s, f"evalcert {WORK}/eval.sh {WORK}/log_parser.py {WORK}/status.json --workdir {shlex.quote(workdir)} --timeout {evalcert_timeout}", evalcert_timeout + 600)
            spec["eval_cert"] = cert
            f2p, p2p = cert.get("f2p", 0), cert.get("p2p", 0)
            if f2p and cert.get("f2p_passed", 0) < 0.8 * f2p:
                return reject("record F2P tests do not pass on the healthy tree", eval_cert=cert)
            # Every F2P test passing already shows the tree and toolchain are healthy; a P2P shortfall then is
            # usually the record's id spelling or a few unstable tests, which the visible-suite base runs below
            # exclude anyway (2026-11-22: 156/156 F2P with 0/9 P2P ids matched; 6/6 F2P with 3/4 P2P).
            if p2p and cert.get("p2p_passed", 0) < 0.9 * p2p and not (f2p and cert.get("f2p_passed", 0) == f2p):
                return reject("record P2P tests do not pass on the healthy tree", eval_cert=cert)
        else:
            spec["eval_cert"] = {"skipped": "record has no log parser or test status"}
    # eval.sh leaves state behind (generated files, ignored build outputs, services) that a fresh
    # container lacks; the suite, its base and the checkout come from a fresh session, as every later
    # stage and the final grading use.
    with open_session("env", target["image"], "env", memory=memory) as s:
        bootstrap(s)
        write_env(s, spec["exports"])
        setup_tree(s, spec)
        if (rec / "test.diff").exists():
            s.put(rec / "test.diff", f"{WORK}/test.diff")
        if lang.name == "Go":
            roots = tool(s, f"roots --workdir {shlex.quote(workdir)}", 600).get("roots", [])
            if not roots:
                r_init = s.run(f"cd {shlex.quote(workdir)} && go mod init mt-legacy-repo >/dev/null 2>&1 || true", 120)
                roots = tool(s, f"roots --workdir {shlex.quote(workdir)}", 600).get("roots", [])
                if roots:
                    check(s, f"cd {shlex.quote(workdir)} && {git_layout(spec)}", 1800)
            if not roots:
                return reject("no go.mod in the repository")
            spec["go_roots_all"] = roots
            spec["bundle"] = suite_bundle(lang, roots[:8], raw["eval_script"])
            setup = pre_test_block(raw["eval_script"])
            if setup:
                # eval.sh prepares the tree before testing; the suite runs that before every run, as grading will.
                spec["bundle"]["reproduction"]["setup_cmd"] = setup
        else:
            bundle, why, info = declare_suite(s, lang, workdir, raw, d)
            spec["suite_declaration"] = info
            if bundle is None:
                return reject(why, suite_declaration=info)
            root = bundle.pop("mt_root", "")
            if root:
                # The task repository is that subdirectory; the record's patches still apply at the original root.
                spec["record_workdir"] = workdir
                workdir = spec["workdir"] = workdir.rstrip("/") + "/" + root
                spec["task_root"] = root
                check(s, f"find {shlex.quote(spec['record_workdir'])} -name .git -prune -exec rm -rf {{}} + 2>/dev/null || true; "
                         f"cd {shlex.quote(workdir)} && {git_layout(spec)}", 1800)
            spec["bundle"] = bundle
        put_json(s, {"container_repo": workdir, **spec["bundle"]}, "/env/bundle.json")
        # One probe run sizes the stability check: 10 runs for a quick suite, fewer for slow ones.
        r = s.run(f"cd / && {DRIVE} base --runs 1 --out /env/base-probe.json", 3700 + 600)
        try:
            probe = s.get_json("/env/base-probe.json")
        except Exception as error:  # noqa: BLE001
            return reject("visible suite probe run gave no result", base_rc=r["rc"], base_err=(r["stderr"] or r["stdout"])[-1500:], error=str(error)[-300:])
        first = (probe.get("runs") or [{}])[0]
        if probe.get("error") or not first.get("valid") or first.get("timed_out"):
            return reject("visible suite probe run invalid: " + str(probe.get("error") or first.get("output_tail", ""))[-400:])
        secs = float(first.get("seconds") or 0)
        runs = runs or (10 if secs < 120 else 5 if secs < 600 else 3)
        spec["base_probe_seconds"] = secs
        t0 = time.time()
        r = s.run(f"cd / && {DRIVE} base --runs {runs} --out /env/base.json", runs * 3700 + 600)
        try:
            base = s.get_json("/env/base.json")
        except Exception as error:  # noqa: BLE001
            return reject("visible suite base runs gave no result", base_rc=r["rc"], base_err=(r["stderr"] or r["stdout"])[-1500:], error=str(error)[-300:])
        spec["base_runs"] = {k: v for k, v in base.items() if k not in ("passing", "ignored")}
        spec["base_runs"]["seconds"] = round(time.time() - t0, 1)
        if base.get("error"):
            return reject("visible suite setup failed: " + str(base["error"])[:400], base=spec["base_runs"])
        if not base.get("complete"):
            return reject("visible suite runs invalid or timed out", base=spec["base_runs"])
        if len(base.get("passing", [])) < 5:
            return reject("fewer than 5 stable passing visible tests", base=spec["base_runs"])
        save(d / "base_tests.json", {"passing": base["passing"], "ignored": base.get("ignored", []), "n_runs": runs})
        spec["n_base_passing"] = len(base["passing"])
        spec["n_base_ignored"] = len(base.get("ignored", []))
        extra = {"Python": (".toml", ".cfg", ".ini"), "Go": (".mod",), "Rust": (".toml",), "Java": (".xml", ".gradle", ".kts"), "PHP": (".json",), "JavaScript": (".json",),
                 "TypeScript": (".json",)}.get(lang.name, ())
        exts = ",".join(lang.ext + lang.doc_exts + extra)
        ck = tool(s, f"checkout {WORK}/checkout.tgz --workdir {shlex.quote(workdir)} --skip {','.join(sorted(lang.skip_dirs))} --exts {exts}", 1800)
        data = s.get_bytes(f"{WORK}/checkout.tgz")
        spec["checkout"] = {**ck, "extracted": _extract(data, d / "checkout")}
    from .catalogue import catalogue_entries
    try:
        entries = catalogue_entries(d / "checkout", lang)
    except ValueError as err:
        return reject(str(err))
    save(d / "catalogue.json", entries)
    spec["status"] = "ready"
    spec["seconds"] = round(time.time() - started, 1)
    save(out, spec)
    return spec


def run(target: dict[str, Any], runs: int = 0) -> dict[str, Any]:
    """`_run` with a per-target record of infrastructure failures (2026-11-24: seven targets were retried 21-38 times
    each, every attempt failing the same way, so their chains never finished):
      * the session vanished ("session not running": the 16 GB container killed while the suite runs): the next
        attempt runs at 32 GB; lost twice at 32 GB -> rejected (paper-v1 rule: one 32 GB retry for OOM);
      * the record's eval.sh did not finish within the evalcert limit: one more attempt with 3 hours, then rejected;
      * CCE cannot pull the target image: rejected after three such answers."""
    tid = target["tid"]
    d = target_dir(tid)
    done = read(d / "env.json", {})
    if done.get("status") in ("ready", "rejected"):
        return done
    marks = read(d / "env-infra.json", {})
    memory = 32 if marks.get("lost") else None
    evalcert_timeout = 10800 if marks.get("evalcert_timeout") else 3600
    try:
        return _run(target, runs, memory=memory, evalcert_timeout=evalcert_timeout)
    except Exception as error:  # noqa: BLE001
        text = str(error)
        kind = None
        if "session not running" in text:
            kind = "lost_32" if memory else "lost"
        elif "evalcert gave no report rc=124" in text:
            kind = "evalcert_timeout"
        elif "image not found" in text or "pull failed" in text:
            kind = "image_missing"
        if kind is None:
            raise
        marks[kind] = marks.get(kind, 0) + 1
        save(d / "env-infra.json", marks)
        reason = None
        if marks.get("lost_32", 0) >= 2:
            reason = "CCE session lost twice at 32 GB while setting up the environment (out of memory)"
        elif marks.get("evalcert_timeout", 0) >= 2:
            reason = f"the record's eval.sh did not finish within {evalcert_timeout} s"
        elif marks.get("image_missing", 0) >= 3:
            reason = "CCE cannot pull the target image (image not found)"
        if reason:
            value = {"status": "rejected", "reason": reason, "tid": tid, "infra": marks}
            save(d / "env.json", value)
            return value
        raise
