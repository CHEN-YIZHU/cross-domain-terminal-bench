"""Bug stage: design review, mutation agent, independent hidden-test agent (it never sees the
mutation; `ftool mutant-check` is answered from the mutation session), verification with the
official grader in a fresh session, and the final semantic review."""
from __future__ import annotations

import asyncio
import contextlib
import json
import pathlib
import re
import shlex
import tempfile
import time
from typing import Any

from .agentrun import run_agent
from .common import bug_dir, quality_policy, read, save, seed_bugs
from .fixture import build as build_fixture
from .fixture import new_file_patch, tar_bytes
from .langs import Lang, changed_line_counts, item_rules, lang_of
from .llm import ask
from .session import CCEError, DRIVE, WORK, check, open_session, prepare, put_text, tool

REVIEW_DESIGN = '''This is cross-repository mechanism transfer within one programming language. Donor identifiers are incidental; inspect design.source_mechanism.transfer_blueprint for required causal roles. Different target APIs are expected. Respect atomic_quality_policy. Assess whether a coherent substantial faulty implementation is feasible in the existing component, without new APIs, filler, duplicate logic or unrelated faults. Do not reject solely because you can imagine a shorter alternative repair: the host measures the actual authored production diff, and the final audit judges its necessity. F2P count means distinct test functions failing on the defect; meaningful inputs/types/state sequences for the SAME causal bug are valid, while repeating an identical assertion is not. It does not require two independent root causes or two APIs. Independently assess whether this proposed injected defect is a realistic repository-discoverable functional bug. You see exact baseline sources and cited contracts. Check that its existing public API supports the trigger, the expected behavior follows from repository evidence, the mutation can be localized without introducing a new feature, and the normal control distinguishes the trigger. Reject cosmetic faults, obvious syntax/build failures, unsupported input demands and speculative maintainer intent. Do not reject for having a small fix. Return {"approved":true/false,"reason":"...","contract_supported":true/false,"feasible":true/false}.'''

REVIEW_FINAL = '''This is cross-repository mechanism transfer within one programming language. Compare source_mechanism.transfer_blueprint causal roles, not literal donor names. Independently audit this newly created functional defect and its hidden tests against the unchanged repository contract. Check the mutation implements the approved mechanism, tests assert supported observable behavior through real APIs, the controls are meaningful, no extra fault or answer leak is introduced, and the runtime records demonstrate behavioral failures rather than build/compile/setup failures. Distinguish genuine concerns from speculative style preferences. Reject size padding and unrelated edits: every counted production change must be necessary for this one causal mechanism; F2P witnesses must test meaningful inputs; a shorter alternative repair alone is not evidence that this authored change is padding. The design.source_mechanism is a mandatory causal constraint: compare original trigger, faulty decision, broken invariant and resulting behavior with this target mutation and tests; source_mechanism_preserved:true only if all four causal roles map with explicit target evidence. Reject artificial literal/fixture-specific branches whose purpose is to evade existing tests. Return {"approved":true/false,"reason":"...","mechanism_preserved":true/false,"source_mechanism_preserved":true/false,"migration_reason":"...","tests_fair":true/false,"discoverable":true/false}.'''

MUTATION_RULES = '''You are preparing one task of a debugging benchmark by introducing ONE realistic, latent functional defect into this {language} repository, following an approved design (in the task message). The repository at {workdir} is the correct version; the git tag `baseline` marks it.
Rules:
- Change ONLY existing production source files (preferably those named in the design). Never create, delete or edit test files, test data, documentation, dependency or build files. Add no comment that points at the defect and leave no debug output.
- Keep every existing comment, doc comment and documentation that describes the intended behavior exactly as it is: the bug must stay discoverable from the repository, so never delete or reword the text that states the contract you break.
- Implement exactly the approved defect: its trigger, faulty decision, broken invariant and observable failure. It must read like a plausible general implementation mistake that affects a coherent class of inputs or states, never a special case on arbitrary literal values, test names or fixture data meant to dodge existing tests.
- The defect must be latent: every pre-existing passing test must still pass.
- Size: at least {min_changed} changed production lines in the diff, at least {min_functional} of them code (not comments or blank lines), every one necessary for this single mechanism. Do not pad with formatting, comments, duplicated or unrelated code.
- Check your work with `ftool latent`: it measures the size, rejects test-file edits and runs the existing test suite against your change. Iterate until it reports "ok": true.
- No network access is available or needed. Do not search the whole filesystem.
- When `ftool latent` reports "ok": true, finish with: echo COMPLETE_TASK_AND_SUBMIT_FINAL_OUTPUT
- If the design cannot be implemented as such a latent defect, write the reason to /env/unsupported.txt and finish the same way.'''

TEST_RULES = '''You are writing the hidden tests of one task of a debugging benchmark for this {language} repository. The defect described in the task message will be introduced into the production code of a copy of this repository; you do NOT see it. The repository at {workdir} is the correct version.
{file_rule}
It must contain:
- at least 2 core tests ({naming_core}): they pass on this correct repository and FAIL when the described defect is present, by checking observable behavior through the code's real API;
- at least 1 control test ({naming_control}): a similar normal case that passes on both versions.
{language_note}
Rules: assert behavior established by the repository itself (doc comments, documentation, existing tests); do not read source text at test time; no timing races, randomness, network, absolute host paths or reliance on other tests; fast and deterministic. {scope_rule}
Tools:
- `{hidden_cmd}` runs your tests on this correct repository through the official test suite: every test must pass.
- `{mutant_cmd}` (run it as a standalone command, not chained with others) runs your tests against the hidden defective version and reports each test: every core test must FAIL there with an assertion failure (not a build or load error) and every control test must pass.
When both hold, finish with: echo COMPLETE_TASK_AND_SUBMIT_FINAL_OUTPUT'''

DESIGN_KEYS = ("title", "mechanism_label", "public_entrypoints", "production_files", "contract_evidence", "trigger", "normal_control", "expected",
               "proposed_error", "distinguishing_probe")
MUTANT_CHECK = re.compile(r"^\s*(?:cd\s+(\S+)\s*&&\s*)?ftool\s+mutant-check(?:\s+(\S+))?\s*$")


def _design_text(design: dict[str, Any], with_origin: bool) -> str:
    value = {"design": {k: design.get(k) for k in DESIGN_KEYS if design.get(k) is not None},
             "target_causal_mapping": design.get("migration_evidence", {}).get("causal_mapping")}
    if with_origin:
        card = (design.get("source_mechanism") or {}).get("card", {})
        value["original_mechanism"] = {"transfer_blueprint": (design.get("source_mechanism") or {}).get("transfer_blueprint"),
                                       "original_card": {k: card.get(k) for k in ("title", "trigger", "faulty_decision", "broken_invariant", "observable_failure")}}
    return json.dumps(value, ensure_ascii=False, indent=1)


def _go_package(checkout: pathlib.Path, rel_dir: str) -> str:
    folder = checkout / rel_dir if rel_dir not in ("", ".") else checkout
    for p in sorted(folder.glob("*.go")):
        if p.name.endswith("_test.go"):
            continue
        m = re.search(r"^package\s+([A-Za-z_][A-Za-z0-9_]*)", p.read_text(errors="replace"), re.M)
        if m:
            return m.group(1)
    return ""


def _common_dirs(a: str, b: str) -> int:
    x, y = a.split("/")[:-1], b.split("/")[:-1]
    n = 0
    while n < min(len(x), len(y)) and x[n] == y[n]:
        n += 1
    return n


def _reference_test(lang: Lang, checkout: pathlib.Path, near: str, prefer: str = "") -> str | None:
    tests = []
    for p in checkout.rglob("*"):
        rel = p.relative_to(checkout).as_posix()
        if p.is_file() and rel.endswith(lang.ext) and lang.is_test(rel) and not any(x in lang.skip_dirs for x in rel.split("/")[:-1]) \
                and not re.search(r"(^|/)(__mocks__|fixtures?|__fixtures__|testdata|helpers?|support|utils?)/", rel):
            tests.append(rel)
    if prefer:
        tests = [t for t in tests if re.search(prefer, t)] or tests
    if not tests:
        return None
    return max(sorted(tests), key=lambda t: (_common_dirs(t, near), -t.count("/"), -len(t)))


def _crate_of(checkout: pathlib.Path, rel: str) -> tuple[str, str]:
    parts = rel.split("/")[:-1]
    while True:
        folder = "/".join(parts)
        toml = checkout / folder / "Cargo.toml" if folder else checkout / "Cargo.toml"
        if toml.is_file():
            m = re.search(r"^\[package\][^\[]*?^name\s*=\s*\"([^\"]+)\"", toml.read_text(errors="replace"), re.M | re.S)
            if m:
                return folder, m.group(1).replace("-", "_")
        if not parts:
            return "", ""
        parts.pop()


def hidden_location(design: dict[str, Any], spec: dict[str, Any]) -> dict[str, str]:
    """Where the hidden test file goes and how its tests are named, by language convention: next to
    the existing test file closest to the mutated production file, in that file's style."""
    lang = lang_of(spec["language"])
    checkout = pathlib.Path(spec["target_dir"]) / "checkout"
    first = design["production_files"][0]
    token = design["id"].split("-", 1)[1][:10]
    style = lang.hidden_style
    out = {"naming_core": f"names containing `{lang.core_prefix}`", "naming_control": f"names containing `{lang.control_prefix}`", "note": ""}
    if style == "go":
        rel_dir = str(pathlib.PurePosixPath(first).parent)
        pkg = _go_package(checkout, rel_dir)
        out.update(path=("" if rel_dir in (".", "") else rel_dir + "/") + f"mt_{token}_test.go",
                   naming_core=f"`func {lang.core_prefix}Xxx(t *testing.T)`", naming_control=f"`func {lang.control_prefix}Xxx(t *testing.T)`",
                   note=(f"Go: use `package {pkg}` (the package of that directory) or its external test package `package {pkg}_test`; use the standard "
                         "`testing` package and the module's own packages only (no new dependencies)."))
        return out
    if style == "python":
        ref = _reference_test(lang, checkout, first, prefer=r"(^|/)test_[^/]*\.py$")
        folder = str(pathlib.PurePosixPath(ref).parent) if ref else (
            "tests" if (checkout / "tests").is_dir() else ("test" if (checkout / "test").is_dir() else str(pathlib.PurePosixPath(first).parent))
        )
        out.update(
            path=("" if folder in (".", "") else folder + "/") + f"test_mt_{token}.py",
            naming_core="top-level synchronous pytest functions `def test_mtcore_<what>():` (never `async def` or class methods)",
            naming_control="a top-level synchronous pytest function `def test_mtcontrol_<what>():`",
            note=("Python: write top-level `def test_mtcore_...():` and `def test_mtcontrol_...():` functions only "
                  "(the evaluator selects top-level `def test_...` declarations; do not wrap tests inside classes or `async def`)."
                  + (f" Follow the import style and existing helpers of {ref}." if ref else " Import only packages already installed in the environment.")),
        )
        return out
    if style == "js":
        ref = _reference_test(lang, checkout, first, prefer=r"\.(test|spec)\.[cm]?[jt]sx?$")
        if ref:
            m = re.search(r"\.(test|spec)(\.[cm]?[jt]sx?)$", ref)
            ext = m.group(2) if m else pathlib.PurePosixPath(ref).suffix
            name = f"mt_{token}.{m.group(1)}{ext}" if m else f"mt_{token}{ext}"
            folder = str(pathlib.PurePosixPath(ref).parent)
        else:
            ext = pathlib.PurePosixPath(first).suffix
            name, folder = f"mt_{token}.test{ext}", str(pathlib.PurePosixPath(first).parent)
        out.update(path=("" if folder in (".", "") else folder + "/") + name,
                   naming_core="top-level `test('mtcore ...')` or `it('mtcore ...')` calls whose title starts with `mtcore`",
                   naming_control="a test whose title starts with `mtcontrol`",
                   note=(f"Use the same test framework, imports and module system as the existing test {ref}." if ref else
                         "Use the repository's own test framework and module system.")
                   + " Give every test a unique literal title; do not wrap them in describe blocks with other markers; no snapshot files.")
        return out
    if style == "java":
        ref = _reference_test(lang, checkout, first, prefer=r"(^|/)src/test/java/.*Test\.java$")
        cls = f"Mt{token.capitalize()}Test"
        if ref:
            folder = str(pathlib.PurePosixPath(ref).parent)
            m = re.search(r"^\s*package\s+([\w.]+)\s*;", (checkout / ref).read_text(errors="replace"), re.M)
            pkg = m.group(1) if m else ""
        else:
            folder = str(pathlib.PurePosixPath(first.replace("src/main/java", "src/test/java")).parent)
            pkg = ""
        out.update(path=f"{folder}/{cls}.java", naming_core="JUnit test methods named `mtcore_<what>`", naming_control="a JUnit test method named `mtcontrol_<what>`",
                   note=(f"Java: public class `{cls}`" + (f" in package `{pkg}`" if pkg else "") + (f", same JUnit version and annotations as {ref}" if ref else "")
                         + "; use only dependencies the module's tests already use."))
        return out
    if style == "rust":
        crate, name = _crate_of(checkout, first)
        out.update(path=(crate + "/" if crate else "") + f"tests/mt_{token}.rs", naming_core="`#[test] fn mtcore_<what>()` functions",
                   naming_control="a `#[test] fn mtcontrol_<what>()` function",
                   note=(f"Rust: an integration test of crate `{name}` (use its public API as `{name}::...`); only dependencies the crate already has "
                         "(dev-dependencies included); no new Cargo.toml entries."))
        return out
    if style == "php":
        ref = _reference_test(lang, checkout, first, prefer=r"Test\.php$")
        cls = f"Mt{token.capitalize()}Test"
        folder = str(pathlib.PurePosixPath(ref).parent) if ref else "tests"
        ns = ""
        if ref:
            m = re.search(r"^\s*namespace\s+([\w\\\\]+)\s*;", (checkout / ref).read_text(errors="replace"), re.M)
            ns = m.group(1) if m else ""
        out.update(path=f"{folder}/{cls}.php", naming_core="PHPUnit test methods named `test_mtcore_<what>`",
                   naming_control="a PHPUnit test method named `test_mtcontrol_<what>`",
                   note=f"PHP: class `{cls}`" + (f" in namespace `{ns}`" if ns else "") + (f", extending the same base test case as {ref}" if ref else "") + ".")
        return out
    if style == "ruby":
        ref = _reference_test(lang, checkout, first, prefer=r"_test\.rb$")
        folder = str(pathlib.PurePosixPath(ref).parent) if ref else "test"
        out.update(path=f"{folder}/mt_{token}_test.rb", naming_core="minitest methods named `test_mtcore_<what>`",
                   naming_control="a minitest method named `test_mtcontrol_<what>`",
                   note=f"Ruby: a minitest test class" + (f", requiring the same helper as {ref}" if ref else "") + ".")
        return out
    if style == "c":
        suite = (spec.get("bundle") or {}).get("reproduction", {}).get("suite", {})
        stype = suite.get("type") if isinstance(suite, dict) else str(suite)
        kinds = {stype} | ({m.get("type") for m in suite.get("suites", []) if isinstance(m, dict)} if isinstance(suite, dict) else set())
        rec = pathlib.Path(spec["record_dir"]) / "test.diff"
        refs = sorted({ln[6:] for ln in rec.read_text(errors="replace").splitlines() if ln.startswith("+++ b/")})[:12] if rec.exists() else []
        if kinds & {"gtest"}:
            naming = ("`TEST(MtCore_<Thing>, <Case>)` cases (the test suite name starts with MtCore_)", "a `TEST(MtControl_<Thing>, <Case>)` case")
            extra_c_note = (" IMPORTANT for `gtest`: ALWAYS append your `TEST(MtCore_..., ...)` and `TEST(MtControl_..., ...)` cases to an EXISTING test source file "
                            "already matched by `binary_re` (do NOT create a brand-new `.cpp` file, because `git reset` between grading phases removes new files while "
                            "leaving a stale binary behind in `bin_dir`!).")
        elif kinds & {"doctest"}:
            naming = ("`TEST_CASE(\"mtcore <what>\")` cases", "a `TEST_CASE(\"mtcontrol <what>\")` case")
            extra_c_note = ""
        elif any(k and k.startswith("pytest") for k in kinds):
            naming = ("pytest functions named `test_mtcore_<what>`", "a pytest function named `test_mtcontrol_<what>`")
            extra_c_note = ""
        else:
            naming = ("tests whose reported test ids contain `mtcore` (case, function or test-program names, e.g. a test program mtcore_<what>)",
                      "a test whose reported id contains `mtcontrol`")
            extra_c_note = (" IMPORTANT for `ctest-source-owner`: CMake `configure` is NOT re-run unless `CMakeLists.txt` was set up to glob or you append cases to an "
                            "EXISTING test source already owned by an existing CTest case — prefer appending to an existing test source under `source_roots`!")
        out.update(path="", mode="patch", naming_core=naming[0], naming_control=naming[1],
                   note=("C/C++: the hidden tests are your changes to the test tree, run by the repository's declared suite " + json.dumps(suite)[:1500]
                         + (f". Tests of this repository's own reference test patch live in: {refs}" if refs else "")
                         + ". Add them the way existing tests are organized: new test files and/or new cases in existing test sources, plus the "
                         "registration a new test needs in a test build file (for example a CMakeLists.txt or Makefile in a test directory). "
                         "Each core and control test must be reported separately by the suite (one case or one test program each)." + extra_c_note))
        return out
    raise ValueError(f"no hidden test convention for {lang.name} yet")


def _summary(rep: dict[str, Any]) -> str:
    rows = [f"{k.split('::')[-1]}: {v}" for k, v in sorted({**rep.get('core', {}), **rep.get('control', {}), **rep.get('other', {})}.items())]
    text = "\n".join(rows) or "(no test results)"
    if rep.get("error"):
        text = "error: " + rep["error"] + "\n" + text
    tail = rep.get("output_tail", "")
    return text + ("\n--- output tail ---\n" + tail[-2500:] if tail else "")


def _judge_hidden(clean: dict[str, Any], mutant: dict[str, Any], lang: Lang) -> list[str]:
    problems = []
    core_c, ctrl_c = clean.get("core", {}), clean.get("control", {})
    core_m, ctrl_m = mutant.get("core", {}), mutant.get("control", {})
    top = lambda ids: {lang.test_key(k) for k in ids}
    if len(top(core_c)) < 2:
        problems.append("fewer than 2 core tests")
    if not ctrl_c:
        problems.append("no control test")
    if any(v != "passed" for v in {**core_c, **ctrl_c}.values()):
        problems.append("tests do not all pass on the correct repository")
    failing = {k for k, v in core_m.items() if v == "failed"}
    if len(top(failing)) < 2:
        problems.append("fewer than 2 core tests fail on the mutant")
    if any(v not in ("failed",) for v in core_m.values()):
        problems.append("some core tests do not fail (or error) on the mutant: " + ", ".join(f"{k.split('::')[-1]}={v}" for k, v in core_m.items() if v != "failed")[:300])
    if any(v != "passed" for v in ctrl_m.values()) or not ctrl_m:
        problems.append("control tests do not pass on the mutant")
    return problems


def author(spec: dict[str, Any], design: dict[str, Any], d: pathlib.Path) -> dict[str, Any]:
    """Mutation agent, then the hidden-test agent; both in sessions of the target image."""
    lang = lang_of(spec["language"])
    policy = quality_policy()
    workdir = spec["workdir"]
    rules = {**item_rules(lang), "policy": policy, "build_jobs": spec.get("bundle", {}).get("build_jobs", 4)}
    loc = hidden_location(design, spec)
    hidden_rel = loc["path"]
    hidden_abs = workdir.rstrip("/") + "/" + hidden_rel
    append = loc.get("mode") == "append"
    patch_mode = loc.get("mode") == "patch"
    if patch_mode:
        file_rule = "Add your tests to the repository's test tree (see the language note); change nothing outside test directories and test build files."
        scope_rule = "Changes outside test directories and test build files are discarded."
        hidden_cmd, mutant_cmd = "ftool hidden", "ftool mutant-check"
    else:
        file_rule = (f"Append your tests at the END of the existing test file {hidden_rel}; keep everything already in it unchanged." if append
                     else f"Write exactly ONE new test file: {hidden_rel}")
        scope_rule = "Do not modify any other file."
        hidden_cmd, mutant_cmd = f"ftool hidden {hidden_rel}", f"ftool mutant-check {hidden_rel}"
    restore = (f"cd {shlex.quote(workdir)} && git checkout -q baseline -- {shlex.quote(hidden_rel)}" if append else f"rm -f {shlex.quote(hidden_abs)}")
    out: dict[str, Any] = {"hidden_path": hidden_rel, "hidden_mode": loc.get("mode", "new")}
    with open_session("mut", spec["image"], "mut") as ms:
        prepare(ms, spec, item=rules)
        system = MUTATION_RULES.format(language=lang.name, workdir=workdir, min_changed=policy.get("minimum_production_changed_lines", 17),
                                       min_functional=policy.get("minimum_functional_changed_lines", 16))
        out["mutation_agent"] = run_agent(ms, d / "mutation-agent", workdir, system, "Approved design:\n" + _design_text(design, True), 110, 4800)
        unsupported = ms.run("cat /env/unsupported.txt 2>/dev/null", 60)["stdout"].strip()
        if unsupported:
            return {**out, "status": "rejected", "phase": "mutation", "reason": "author: unsupported: " + unsupported[:600]}
        # Test-run by-products the agent left (caches, core dumps, probe files) go before the final check;
        # the layout commit holds every file of the healthy tree, so only post-layout files are removed.
        ms.run(f"cd {shlex.quote(workdir)} && git clean -fdq", 600)
        latent = tool(ms, "latent", 7200)
        out["latent"] = latent
        if not latent.get("ok"):
            return {**out, "status": "rejected", "phase": "mutation", "reason": "mutation not accepted: " + "; ".join(latent.get("problems", []))[:800]}
        tool(ms, f"diff {WORK}/inject.diff", 300)
        inject = ms.get_bytes(f"{WORK}/inject.diff")
        (d / "inject.diff").write_bytes(inject)

        def mutant_check(command: str) -> str | None:
            m = MUTANT_CHECK.match(command)
            if not m:
                return None
            if patch_mode:
                rep_diff = tool(ts, f"testdiff {WORK}/hidden.diff", 600)
                if not rep_diff.get("files"):
                    return "MUTANT CHECK: not yet: no changes to test files" + (f" (ignored non-test changes: {rep_diff.get('ignored_non_test_changes')})"
                                                                                 if rep_diff.get("ignored_non_test_changes") else "")
                data = ts.get_bytes(f"{WORK}/hidden.diff")
                with tempfile.NamedTemporaryFile(delete=False) as f:
                    f.write(data)
                    local = f.name
                try:
                    ms.put(local, f"{WORK}/hidden.diff")
                    applied = ms.run(f"cd {shlex.quote(workdir)} && git apply --whitespace=nowarn {WORK}/hidden.diff", 300)
                    if applied["rc"] != 0:
                        return "MUTANT CHECK: your test changes do not apply on the defective version: " + (applied["stderr"] or applied["stdout"])[-600:]
                    rep = tool(ms, "hidden", 3600)
                finally:
                    ms.run(f"cd {shlex.quote(workdir)} && git apply -R --whitespace=nowarn {WORK}/hidden.diff", 300)
                    pathlib.Path(local).unlink(missing_ok=True)
                verdict = _judge_hidden({"core": {k: "passed" for k in rep.get("core", {})}, "control": {k: "passed" for k in rep.get("control", {})}}, rep, lang)
                head = "MUTANT CHECK: ok" if not [p for p in verdict if "mutant" in p] else "MUTANT CHECK: not yet: " + "; ".join(p for p in verdict if "mutant" in p)
                return head + "\n" + _summary(rep)
            if not m.group(2):
                return f"usage: {mutant_cmd}"
            base = (m.group(1) or workdir).rstrip("/")
            if not base.startswith("/"):
                base = workdir.rstrip("/") + "/" + base
            target = m.group(2) if m.group(2).startswith("/") else base + "/" + m.group(2)
            target = str(pathlib.PurePosixPath(target))
            if target != hidden_abs:
                return f"mutant-check only runs {hidden_abs}"
            try:
                data = ts.get_bytes(hidden_abs)
            except Exception as error:  # noqa: BLE001
                return f"cannot read {hidden_abs}: {str(error)[-200:]}"
            with tempfile.NamedTemporaryFile(delete=False) as f:
                f.write(data)
                local = f.name
            try:
                ms.put(local, hidden_abs)
                rep = tool(ms, f"hidden {shlex.quote(hidden_abs)}", 3600)
            finally:
                ms.run(restore, 60)
                pathlib.Path(local).unlink(missing_ok=True)
            verdict = _judge_hidden({"core": {k: "passed" for k in rep.get("core", {})}, "control": {k: "passed" for k in rep.get("control", {})}}, rep, lang)
            head = "MUTANT CHECK: ok" if not [p for p in verdict if "mutant" in p] else "MUTANT CHECK: not yet: " + "; ".join(p for p in verdict if "mutant" in p)
            return head + "\n" + _summary(rep)

        with open_session("test", spec["image"], "test") as ts:
            prepare(ts, spec, item=rules)
            system = TEST_RULES.format(language=lang.name, workdir=workdir, naming_core=loc["naming_core"], naming_control=loc["naming_control"],
                                       language_note=loc["note"], file_rule=file_rule, scope_rule=scope_rule, hidden_cmd=hidden_cmd, mutant_cmd=mutant_cmd)
            out["test_agent"] = run_agent(ts, d / "test-agent", workdir, system, "Defect to detect:\n" + _design_text(design, False), 120, 5400,
                                          intercept=mutant_check)
            others = ""
            appended = ""
            if patch_mode:
                rep_diff = tool(ts, f"testdiff {WORK}/hidden.diff", 600)
                if not rep_diff.get("files"):
                    return {**out, "status": "rejected", "phase": "tests", "reason": "test agent changed no test files"}
                appended = ts.get_bytes(f"{WORK}/hidden.diff").decode("utf-8", errors="surrogateescape")
                out["hidden_files"] = rep_diff.get("files")
                if rep_diff.get("ignored_non_test_changes"):
                    out["other_changes_discarded"] = rep_diff.get("ignored_non_test_changes")
                clean = tool(ts, "hidden", 3600)
                text = appended
            else:
                exists = ts.run(f"test -f {shlex.quote(hidden_abs)} && echo yes", 60)["stdout"].strip() == "yes"
                if not exists:
                    return {**out, "status": "rejected", "phase": "tests", "reason": "test agent wrote no hidden test file"}
                others = ts.run(f"cd {shlex.quote(workdir)} && git status --porcelain | grep -v -F {shlex.quote(hidden_rel)} | head -20", 60)["stdout"].strip()
                if others:
                    # Only the hidden test file counts: anything else the agent changed is discarded.
                    keep = ts.get_bytes(hidden_abs)
                    ts.run(f"cd {shlex.quote(workdir)} && git checkout -q baseline -- . && git clean -fdq -e {shlex.quote('/' + hidden_rel)}", 300)
                    with tempfile.NamedTemporaryFile(delete=False) as f:
                        f.write(keep)
                        kept_local = f.name
                    try:
                        ts.put(kept_local, hidden_abs)
                    finally:
                        pathlib.Path(kept_local).unlink(missing_ok=True)
                if append:
                    appended = ts.run(f"cd {shlex.quote(workdir)} && git diff baseline -- {shlex.quote(hidden_rel)}", 120)["stdout"]
                    removed = [ln for ln in appended.splitlines() if ln.startswith("-") and not ln.startswith("---")]
                    if not appended.strip():
                        return {**out, "status": "rejected", "phase": "tests", "reason": "test agent appended no tests"}
                    if removed:
                        return {**out, "status": "rejected", "phase": "tests", "reason": f"hidden tests changed {len(removed)} existing lines of {hidden_rel}"}
                clean = tool(ts, f"hidden {shlex.quote(hidden_abs)}", 3600)
                text = ts.get_bytes(hidden_abs).decode("utf-8", errors="surrogateescape")
        (d / "hidden_test.txt").write_text(appended if (append or patch_mode) else text, encoding="utf-8", errors="surrogateescape")
        with tempfile.NamedTemporaryFile(delete=False) as f:
            f.write(text.encode("utf-8", errors="surrogateescape"))
            local = f.name
        try:
            if patch_mode:
                ms.put(local, f"{WORK}/hidden.diff")
                applied = ms.run(f"cd {shlex.quote(workdir)} && git apply --whitespace=nowarn {WORK}/hidden.diff", 300)
                if applied["rc"] != 0:
                    return {**out, "status": "rejected", "phase": "tests", "reason": "hidden tests do not apply on the defective version: "
                            + (applied["stderr"] or applied["stdout"])[-400:]}
                mutant = tool(ms, "hidden", 3600)
            else:
                ms.put(local, hidden_abs)
                mutant = tool(ms, f"hidden {shlex.quote(hidden_abs)}", 3600)
        finally:
            pathlib.Path(local).unlink(missing_ok=True)
    out["hidden_clean"] = {k: clean.get(k) for k in ("core", "control", "other", "error")}
    out["hidden_mutant"] = {k: mutant.get(k) for k in ("core", "control", "other", "error")}
    problems = _judge_hidden(clean, mutant, lang)
    if others:
        out["other_changes_discarded"] = others[:500]
    if problems:
        return {**out, "status": "rejected", "phase": "tests", "reason": "hidden tests not accepted: " + "; ".join(problems)}
    test_patch = appended if (append or patch_mode) else new_file_patch(hidden_rel, text)
    if not test_patch.endswith("\n"):
        test_patch += "\n"
    return {**out, "status": "authored", "test_patch": test_patch}


def verify(spec: dict[str, Any], design: dict[str, Any], d: pathlib.Path, inject: bytes, test_patch: str, core: list[str]) -> dict[str, Any]:
    """Fresh session: baseline = healthy + injection; the official grader with the oracle (reverse
    injection) and with an empty patch; visible suite of the mutant against the healthy base."""
    lang = lang_of(spec["language"])
    workdir = spec["workdir"]
    rules = {**item_rules(lang), "build_jobs": spec.get("bundle", {}).get("build_jobs", 4)}
    with open_session("verify", spec["image"], "verify") as s:
        prepare(s, spec, patches=[("injection", inject.decode("utf-8", errors="surrogateescape"))], item=rules)
        check(s, f"cd {shlex.quote(workdir)} && git apply -R --whitespace=nowarn {WORK}/extra-0.diff && git diff --binary baseline > {WORK}/gold.patch "
                 f"&& git reset -q --hard baseline && git clean -fdq", 600)
        gold = s.get_bytes(f"{WORK}/gold.patch")
        r = s.run(f"cd / && {DRIVE} base --runs 3 --out /env/mutant-base.json", 3 * 3700 + 600)
        try:
            base = s.get_json("/env/mutant-base.json")
        except CCEError:
            # The driver wrote no result (killed at its time limit or crashed): try one shorter run before
            # judging, instead of raising and re-authoring the whole bug three times (2026-11-23: 19 such raises).
            r = s.run(f"cd / && {DRIVE} base --runs 1 --out /env/mutant-base.json", 3700 + 600)
            try:
                base = s.get_json("/env/mutant-base.json")
            except CCEError:
                return {"ok": False, "reason": "visible suite on the mutant gave no result", "rc": r["rc"],
                        "tail": (r["stderr"] or r["stdout"])[-1200:]}
        if not base.get("complete"):
            return {"ok": False, "reason": "visible suite on the mutant did not run cleanly", "base": {k: v for k, v in base.items() if k not in ("passing", "ignored")},
                    "rc": r["rc"]}
        healthy = read(pathlib.Path(spec["target_dir"]) / "base_tests.json")
        # Lost = never passes on the mutant; a test that passes in some runs only is unstable, not broken.
        ever = set(base.get("ever_passing") or base["passing"])
        lost = sorted(set(healthy["passing"]) - ever)
        contaminated: list[str] = []
        if lost:
            # The env stage's base may hold tests that only passed with state its eval.sh run left behind;
            # the healthy tree in this fresh session tells them apart from tests the mutation breaks.
            check(s, f"cd {shlex.quote(workdir)} && git apply --whitespace=nowarn {WORK}/gold.patch", 600)
            s.run(f"cd / && {DRIVE} base --runs 1 --out /env/healthy-fresh.json", 3700 + 600)
            try:
                fresh = s.get_json("/env/healthy-fresh.json")
            except Exception:  # noqa: BLE001
                fresh = {}
            check(s, f"cd {shlex.quote(workdir)} && git reset -q --hard baseline && git clean -fdq", 600)
            if fresh.get("complete"):
                fresh_ok = set(fresh.get("ever_passing") or fresh.get("passing") or [])
                contaminated = [t for t in lost if t not in fresh_ok]
                lost = [t for t in lost if t in fresh_ok]
        if lost:
            return {"ok": False, "reason": f"{len(lost)} healthy-passing visible tests fail on the mutant", "lost": lost[:30],
                    "contaminated": contaminated[:30]}
        flaky = set(healthy["passing"]) - set(base["passing"])
        unstable = set(healthy.get("ignored", [])) | flaky
        fixture_base = {"passing": sorted(set(base["passing"]) - unstable), "ignored": sorted(set(base.get("ignored", [])) | unstable), "n_runs": 3}
        local = d / "verify-tests"
        bid = design["id"]
        targets = sorted({ln[6:] for ln in gold.decode("utf-8", "surrogateescape").splitlines() if ln.startswith("+++ b/")})

        def put_fixture() -> None:
            import shutil
            shutil.rmtree(local, ignore_errors=True)
            build_fixture(local, task="mt-verify", version="v", workdir=workdir, bundle=spec["bundle"],
                          subtasks=[{"id": bid, "test_patch": test_patch, "gold_patch": gold, "f2p": core, "target_files": targets}], base=fixture_base)
            with tempfile.NamedTemporaryFile(delete=False, suffix=".tgz") as f:
                f.write(tar_bytes(local))
                tgz = f.name
            try:
                s.put(tgz, f"{WORK}/vt.tgz")
            finally:
                pathlib.Path(tgz).unlink(missing_ok=True)
            check(s, f"rm -rf {WORK}/vt && mkdir -p {WORK}/vt && tar -xzf {WORK}/vt.tgz -C {WORK}/vt && : > {WORK}/empty.patch", 120)

        put_fixture()
        oracle = []
        for _ in range(2):
            o = tool(s, f"grade {WORK}/vt --oracle", 7200)
            if o.get("error") and "sentinel" in str(o["error"]) and o.get("regressions"):
                # A visible test that failed on the untouched tree: unstable; ignored from here on, graded again.
                newly = set(o["regressions"]) - unstable
                unstable |= newly
                flaky |= newly
                fixture_base = {"passing": sorted(set(fixture_base["passing"]) - newly), "ignored": sorted(set(fixture_base["ignored"]) | newly), "n_runs": 3}
                put_fixture()
                o = tool(s, f"grade {WORK}/vt --oracle", 7200)
            oracle.append(o)
        empty = tool(s, f"grade {WORK}/vt --patch {WORK}/empty.patch", 7200)
    res = {"gold_patch": gold.decode("utf-8", "surrogateescape"), "mutant_base": {"passing": base["passing"], "ignored": base.get("ignored", [])},
           "oracle": oracle, "empty": empty, "flaky": sorted(flaky), "contaminated": len(contaminated)}
    sub_o = [(o.get("subtasks") or {}).get(bid, {}) for o in oracle]
    sub_e = (empty.get("subtasks") or {}).get(bid, {})
    problems = []
    for o, so in zip(oracle, sub_o):
        if o.get("error"):
            problems.append("oracle grading error: " + str(o["error"])[:300])
        if not so.get("resolved"):
            problems.append("oracle does not resolve the subtask: " + str(so.get("error") or so.get("failed"))[:300])
    if sub_e.get("resolved"):
        problems.append("empty patch resolves the subtask")
    failed_core = [x for x in sub_e.get("failed", []) if lang.is_core(x)]
    if len({lang.test_key(x) for x in failed_core}) < 2:
        problems.append("fewer than 2 core tests fail under the empty patch")
    res["ok"] = not problems
    res["problems"] = problems
    return res


async def run(spec: dict[str, Any], design: dict[str, Any], gates: Any = None) -> dict[str, Any]:
    bid = design["id"]
    d = bug_dir(bid)
    done = read(d / "result.json", {})
    if done.get("status") in ("accepted", "rejected"):
        return done
    started = time.time()
    lang = lang_of(spec["language"])
    checkout = pathlib.Path(spec["target_dir"]) / "checkout"

    def finish(value: dict[str, Any]) -> dict[str, Any]:
        value = {**value, "bug_id": bid, "tid": spec["tid"], "seconds": round(time.time() - started, 1)}
        save(d / "result.json", value)
        return value

    sources = {f: (checkout / f).read_text(errors="replace")[:200000] for f in design["production_files"] if (checkout / f).is_file()}
    original = next((b for b in seed_bugs(spec["seed"]) if b["bug_id"] == design["source_swe_sweep_bug_id"]), {})
    review = await ask(REVIEW_DESIGN, {"design": design, "baseline_sources": sources, "atomic_quality_policy": quality_policy(),
                                       "original_bug": {k: original.get(k) for k in ("bug_id", "artifacts", "f2p")}}, d / "design-review", "design_review")
    save(d / "design-review.json", review)
    if not (review.get("approved") is True and review.get("feasible") is not False and review.get("contract_supported") is not False):
        return finish({"status": "rejected", "phase": "design_review", "reason": str(review.get("reason", ""))[:600]})
    try:
        hidden_location(design, spec)
    except ValueError as error:
        return finish({"status": "rejected", "phase": "hidden_location", "reason": str(error)[:400]})
    async with (gates.author if gates else contextlib.nullcontext()):
        authored = await asyncio.to_thread(author, spec, design, d)
    save(d / "authored.json", {k: v for k, v in authored.items() if k != "test_patch"})
    if authored.get("status") != "authored":
        return finish({k: authored.get(k) for k in ("status", "phase", "reason")})
    inject = (d / "inject.diff").read_bytes()
    size = changed_line_counts(inject.decode("utf-8", "surrogateescape"), lang)
    policy = quality_policy()
    if size["production_changed_lines"] < policy.get("minimum_production_changed_lines", 17) or \
            size["production_functional_changed_lines"] < policy.get("minimum_functional_changed_lines", 16):
        return finish({"status": "rejected", "phase": "size", "reason": f"size below the atomic floor: {size}"})
    core = sorted(k for k, v in (authored["hidden_mutant"].get("core") or {}).items() if v == "failed")
    control = sorted((authored["hidden_mutant"].get("control") or {}).keys())
    async with (gates.verify if gates else contextlib.nullcontext()):
        verified = await asyncio.to_thread(verify, spec, design, d, inject, authored["test_patch"], core)
    save(d / "verify.json", {k: v for k, v in verified.items() if k not in ("gold_patch", "mutant_base")})
    if not verified.get("ok"):
        return finish({"status": "rejected", "phase": "verify", "reason": "; ".join(verified.get("problems") or [verified.get("reason", "")])[:800]})
    final = await ask(REVIEW_FINAL, {"design": design, "injection_diff": inject.decode("utf-8", "surrogateescape")[:60000], "hidden_test": authored["test_patch"][:60000],
                                     "runtime": {"hidden_on_mutant": authored["hidden_mutant"], "hidden_on_correct": authored["hidden_clean"],
                                                 "empty_patch_grade": (verified["empty"].get("subtasks") or {}).get(bid)},
                                     "size": size, "original_bug": {k: original.get(k) for k in ("bug_id", "artifacts", "f2p")}}, d / "final-review", "final_review")
    save(d / "final-review.json", final)
    keys = ("approved", "mechanism_preserved", "source_mechanism_preserved", "tests_fair", "discoverable")
    if not all(final.get(k) is True for k in keys):
        return finish({"status": "rejected", "phase": "final_review", "reason": str(final.get("reason", ""))[:600],
                       "flags": {k: final.get(k) for k in keys}})
    (d / "gold.patch").write_text(verified["gold_patch"], encoding="utf-8", errors="surrogateescape")
    (d / "test.patch").write_text(authored["test_patch"], encoding="utf-8", errors="surrogateescape")
    accepted = {"status": "accepted", "bug_id": bid, "tid": spec["tid"], "language": lang.name, "inject": str(d / "inject.diff"), "gold": str(d / "gold.patch"),
                "test": str(d / "test.patch"), "hidden_path": authored["hidden_path"], "core": core, "control": control, "size": size,
                "flaky": verified.get("flaky", []),
                "mechanism": design["mechanism"], "mechanism_label": design.get("mechanism_label"), "source_question_id": design["source_question_id"],
                "design_review": review, "final_review": final}
    save(d / "accepted.json", accepted)
    return finish({"status": "accepted", "core": len(core), "control": len(control), "size": size})
