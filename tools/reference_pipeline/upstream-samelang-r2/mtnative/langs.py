"""Per-language rules: source/test file classification, comments, function catalogue, hidden-test
conventions and the official evaluator suite. Go is complete; other languages are added here."""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any


@dataclass(frozen=True)
class Lang:
    name: str
    ext: tuple[str, ...]
    test_path: str                     # regex on a repository-relative path
    skip_dirs: frozenset[str]
    line_comment: str = "//"
    block_comment: tuple[str, str] = ("/*", "*/")
    core_prefix: str = "mtcore"        # marker every core hidden test's name carries (Go: name prefix)
    control_prefix: str = "mtcontrol"  # marker of control tests
    doc_exts: tuple[str, ...] = (".md", ".rst", ".txt", ".adoc")
    exclude_re: str = r"$^"            # source-looking files that are not sources (declaration files, minified)
    ts_names: dict[str, str] = field(default_factory=dict)   # extension -> tree-sitter grammar
    hidden_style: str = ""             # see bug.hidden_location
    # Extra variables exported in every session and baked into the task images (none by default:
    # construction and grading run with network, only the agent's solving phase is offline).
    offline_env: dict[str, str] = field(default_factory=dict)
    extra: dict[str, Any] = field(default_factory=dict)

    def is_test(self, path: str) -> bool:
        return bool(re.search(self.test_path, path))

    def is_source(self, path: str) -> bool:
        parts = path.split("/")
        if any(p in self.skip_dirs for p in parts[:-1]):
            return False
        return path.endswith(self.ext) and not self.is_test(path) and not re.search(self.exclude_re, path)

    def test_key(self, test_id: str) -> str:
        """One hidden test function (Go subtests fold into their top-level test)."""
        if self.name == "Go":
            return test_id.split("::")[-1].split("/")[0]
        return test_id

    def is_core(self, test_id: str) -> bool:
        if self.name == "Go":
            return self.test_key(test_id).startswith(self.core_prefix)
        return self.core_prefix in test_id.lower()

    def is_control(self, test_id: str) -> bool:
        if self.name == "Go":
            return self.test_key(test_id).startswith(self.control_prefix)
        return self.control_prefix in test_id.lower()


GO = Lang(
    name="Go",
    ext=(".go",),
    test_path=r"(^|/)[^/]+_test\.go$",
    skip_dirs=frozenset({"vendor", "testdata", "node_modules", ".git", "third_party"}),
    core_prefix="TestCore_",
    control_prefix="TestControl_",
    hidden_style="go",
)

PYTHON = Lang(
    name="Python",
    ext=(".py",),
    test_path=r"(^|/)(tests?|testing)/|(^|/)test_[^/]*\.py$|_test\.py$|(^|/)conftest\.py$",
    skip_dirs=frozenset({".git", "__pycache__", ".tox", ".nox", ".venv", "venv", "env", "build", "dist", "node_modules", "vendor",
                         "third_party", "extern", "external", "docs", "doc", "examples", "benchmarks", "asv_bench"}),
    line_comment="#",
    block_comment=("", ""),
    ts_names={".py": "python"},
    hidden_style="python",
)

_JS_EXT = (".js", ".mjs", ".cjs", ".jsx", ".ts", ".tsx", ".mts", ".cts")
_JS_TS = {".js": "javascript", ".mjs": "javascript", ".cjs": "javascript", ".jsx": "javascript", ".ts": "typescript", ".mts": "typescript",
          ".cts": "typescript", ".tsx": "tsx"}
_JS_SKIP = frozenset({"node_modules", "dist", "build", "coverage", ".git", "vendor", "bower_components", "out", ".next", "lib-cov", "__snapshots__",
                      "fixtures", "__fixtures__", "examples", "example", "benchmark", "benchmarks", "docs", "website"})
_JS_TEST = r"(\.(test|spec)\.[cm]?[jt]sx?$)|((^|/)(test|tests|__tests__|spec|specs|__mocks__|e2e|test-utils?)/)"
JAVASCRIPT = Lang(name="JavaScript", ext=_JS_EXT, test_path=_JS_TEST, skip_dirs=_JS_SKIP, exclude_re=r"(\.d\.[cm]?ts$)|(\.min\.js$)|((^|/)(umd|cjs|esm)/)",
                  ts_names=_JS_TS, hidden_style="js")
TYPESCRIPT = Lang(name="TypeScript", ext=_JS_EXT, test_path=_JS_TEST, skip_dirs=_JS_SKIP, exclude_re=r"(\.d\.[cm]?ts$)|(\.min\.js$)",
                  ts_names=_JS_TS, hidden_style="js")
JAVA = Lang(name="Java", ext=(".java",), test_path=r"(^|/)src/test/|(^|/)src/(it|integrationTest|testFixtures)/|(^|/)tests?/|Tests?\.java$|IT\.java$",
            skip_dirs=frozenset({"build", "target", ".gradle", ".git", "node_modules", "out", "generated", "generated-sources", "examples", "samples"}),
            ts_names={".java": "java"}, hidden_style="java")
RUST = Lang(name="Rust", ext=(".rs",), test_path=r"(^|/)(tests|benches|examples|fuzz)/",
            skip_dirs=frozenset({"target", ".git", "vendor", "node_modules", "fuzz", "benches", "examples"}), ts_names={".rs": "rust"}, hidden_style="rust")
_C_SKIP = frozenset({"build", ".git", "third_party", "thirdparty", "3rdparty", "vendor", "deps", "external", "extern", "node_modules", "examples",
                     "contrib", "subprojects"})
_C_TEST = r"(^|/)(tests?|testing|unittests?|unit_tests?|gtest|regress|regression)/|(^|/)test_[^/]*$|_test\.(c|cc|cpp|cxx)$|_unittest\.(c|cc|cpp|cxx)$"
C = Lang(name="C", ext=(".c", ".h"), test_path=_C_TEST, skip_dirs=_C_SKIP, ts_names={".c": "c", ".h": "c"}, hidden_style="c")
CPP = Lang(name="C++", ext=(".cc", ".cpp", ".cxx", ".c++", ".hpp", ".hh", ".hxx", ".h", ".ipp", ".inl", ".c"), test_path=_C_TEST, skip_dirs=_C_SKIP,
           ts_names={".c": "c", ".h": "cpp", **{e: "cpp" for e in (".cc", ".cpp", ".cxx", ".c++", ".hpp", ".hh", ".hxx", ".ipp", ".inl")}},
           hidden_style="c")
PHP = Lang(name="PHP", ext=(".php",), test_path=r"(^|/)(tests?|Tests?|spec)/|Test\.php$", line_comment="//",
           skip_dirs=frozenset({"vendor", ".git", "node_modules", "cache", "storage", "build", "docs"}), ts_names={".php": "php"}, hidden_style="php")
RUBY = Lang(name="Ruby", ext=(".rb",), test_path=r"(^|/)(test|tests|spec|specs)/|_test\.rb$|_spec\.rb$", line_comment="#", block_comment=("=begin", "=end"),
            skip_dirs=frozenset({"vendor", ".git", "node_modules", "tmp", "log", "coverage", "pkg"}), ts_names={".rb": "ruby"}, hidden_style="ruby")

LANGS: dict[str, Lang] = {x.name: x for x in (PYTHON, GO, JAVASCRIPT, TYPESCRIPT, JAVA, RUST, C, CPP, PHP, RUBY)}
LANGS["C/C++"] = CPP


def lang_of(name: str) -> Lang:
    if name not in LANGS:
        raise KeyError(f"language not supported yet: {name}")
    return LANGS[name]


# --- comments --------------------------------------------------------------------------------
def strip_comments(text: str, lang: Lang) -> str:
    """C-family comments removed (newlines kept); string, rune and raw-string literals respected."""
    out = []
    i, n = 0, len(text)
    lc = lang.line_comment
    bo, bc = lang.block_comment
    while i < n:
        ch = text[i]
        if text.startswith(lc, i):
            j = text.find("\n", i)
            i = n if j < 0 else j
            continue
        if bo and text.startswith(bo, i):
            j = text.find(bc, i + len(bo))
            block = text[i: (n if j < 0 else j + len(bc))]
            out.append("\n" * block.count("\n"))
            i = n if j < 0 else j + len(bc)
            continue
        if ch in "\"'`":
            j = i + 1
            while j < n:
                if text[j] == "\\" and ch != "`":
                    j += 2
                    continue
                if text[j] == ch or (ch != "`" and text[j] == "\n"):
                    break
                j += 1
            out.append(text[i: j + 1])
            i = j + 1
            continue
        out.append(ch)
        i += 1
    return "".join(out)


def changed_line_counts(diff: str, lang: Lang) -> dict[str, int]:
    """+/- lines of a unified diff and those that carry code once comments are removed."""
    changed = functional = 0
    in_block = False
    bo, bc = lang.block_comment
    for line in diff.splitlines():
        if line.startswith(("+++", "---", "diff --git", "index ", "@@")):
            continue
        if not line.startswith(("+", "-")):
            continue
        body = line[1:]
        changed += 1
        stripped = body.strip()
        if in_block:
            if bc in stripped:
                in_block = False
                stripped = stripped.split(bc, 1)[1].strip()
            else:
                continue
        if bo and stripped.startswith(bo) and bc not in stripped[len(bo):]:
            in_block = True
            continue
        code = strip_comments(stripped, lang).strip()
        if code:
            functional += 1
    return {"production_changed_lines": changed, "production_functional_changed_lines": functional}


# --- function catalogue (Go) ----------------------------------------------------------------------
_GO_FUNC = re.compile(r"^func\s*(?:\((?P<recv>[^)]*)\)\s*)?(?P<name>[A-Za-z_][A-Za-z0-9_]*)\s*(?:\[[^\]]*\])?\s*\(")


def go_functions(text: str) -> list[dict[str, Any]]:
    """Top-level functions and methods of a gofmt-formatted file: the body ends at the first
    following line that is exactly `}`; the doc comment is the run of `//` lines just above."""
    lines = text.splitlines()
    out = []
    i = 0
    while i < len(lines):
        m = _GO_FUNC.match(lines[i])
        if not m:
            i += 1
            continue
        start = i
        end = None
        if lines[i].rstrip().endswith("}") and lines[i].count("{") == lines[i].count("}"):
            end = i  # one-line function
        else:
            j = i + 1
            while j < len(lines):
                if lines[j] == "}":
                    end = j
                    break
                if _GO_FUNC.match(lines[j]):
                    break
                j += 1
        if end is None:
            i += 1
            continue
        sig_end = start
        while sig_end < end and not lines[sig_end].rstrip().endswith("{"):
            sig_end += 1
        doc_start = start
        while doc_start > 0 and lines[doc_start - 1].lstrip().startswith("//"):
            doc_start -= 1
        recv = (m.group("recv") or "").strip()
        rtype = re.sub(r"[\s*]", "", recv.split()[-1]) if recv else ""
        rtype = re.sub(r"\[.*\]$", "", rtype)
        name = m.group("name")
        out.append({"name": name, "symbol": f"{rtype}.{name}" if rtype else name, "receiver": rtype, "start": start + 1, "end": end + 1,
                    "sig_end": sig_end + 1, "doc_start": doc_start + 1, "exported": name[:1].isupper() and (not rtype or rtype[:1].isupper())})
        i = end + 1
    return out


# --- function catalogue (tree-sitter, every other language) -------------------------------------
_TS_FUNCS = {
    "python": {"function_definition"},
    "javascript": {"function_declaration", "generator_function_declaration", "method_definition"},
    "typescript": {"function_declaration", "generator_function_declaration", "method_definition"},
    "tsx": {"function_declaration", "generator_function_declaration", "method_definition"},
    "java": {"method_declaration", "constructor_declaration"},
    "rust": {"function_item"},
    "c": {"function_definition"},
    "cpp": {"function_definition"},
    "php": {"function_definition", "method_declaration"},
    "ruby": {"method", "singleton_method"},
}
_TS_OWNERS = {"class_definition", "class_declaration", "class", "class_specifier", "struct_specifier", "interface_declaration", "enum_declaration", "record_declaration",
              "impl_item", "trait_item", "module", "trait_declaration", "abstract_class_declaration", "namespace_definition", "object"}
_TS_WRAPPERS = {"export_statement", "decorated_definition", "template_declaration"}
_TS_SKIP_BETWEEN = {"attribute_item", "decorator", "annotation", "marker_annotation", "inner_attribute_item"}
_PARSERS: dict[str, Any] = {}


def _parser(grammar: str):
    if grammar not in _PARSERS:
        from tree_sitter_language_pack import get_parser  # batch-local dependency (mtnative/__init__)
        _PARSERS[grammar] = get_parser(grammar)
    return _PARSERS[grammar]


def _ts_name(node, grammar: str, src: bytes) -> str:
    n = node.child_by_field_name("name")
    if n is not None:
        return src[n.start_byte:n.end_byte].decode("utf-8", "replace")
    d = node.child_by_field_name("declarator")
    while d is not None:  # C/C++: unwrap pointer/reference declarators down to the function declarator's name
        inner = d.child_by_field_name("declarator")
        if d.type in ("function_declarator",) and inner is not None:
            return src[inner.start_byte:inner.end_byte].decode("utf-8", "replace")
        if inner is None:
            return src[d.start_byte:d.end_byte].decode("utf-8", "replace")
        d = inner
    return ""


def _owner(node, src: bytes) -> str:
    p = node.parent
    while p is not None:
        if p.type in _TS_OWNERS:
            n = p.child_by_field_name("name") or p.child_by_field_name("type")
            if n is not None:
                return src[n.start_byte:n.end_byte].decode("utf-8", "replace")
        p = p.parent
    return ""


def _exported(node, grammar: str, src: bytes, name: str) -> bool:
    head = src[node.start_byte:node.end_byte][:400].decode("utf-8", "replace")
    if grammar == "java":
        mods = next((c for c in node.children if c.type == "modifiers"), None)
        text = src[mods.start_byte:mods.end_byte].decode("utf-8", "replace") if mods is not None else ""
        return "private" not in text
    if grammar == "rust":
        return any(c.type == "visibility_modifier" for c in node.children)
    if grammar in ("c", "cpp"):
        return not head.lstrip().startswith("static")
    if grammar == "php":
        return "private" not in head.split("(")[0]
    if grammar == "python":
        return not name.startswith("_") or (name.startswith("__") and name.endswith("__"))
    return not name.startswith(("_", "#"))


def ts_functions(text: str, path: str, lang: Lang) -> list[dict[str, Any]]:
    grammar = next((g for e, g in lang.ts_names.items() if path.endswith(e)), None)
    if grammar is None:
        return []
    src = text.encode("utf-8", "surrogateescape")
    try:
        tree = _parser(grammar).parse(src)
    except Exception:  # noqa: BLE001 - an unparsable file has no catalogue entries
        return []
    kinds = _TS_FUNCS[grammar]
    out = []
    stack = [tree.root_node]
    while stack:
        node = stack.pop()
        named = node.type in kinds
        if not named and node.type == "variable_declarator" and grammar in ("javascript", "typescript", "tsx"):
            value = node.child_by_field_name("value")
            named = value is not None and value.type in ("arrow_function", "function_expression", "function")
        if not named and node.type == "pair" and grammar in ("javascript", "typescript", "tsx"):
            value = node.child_by_field_name("value")
            named = value is not None and value.type in ("function_expression", "function", "arrow_function") and value.end_point[0] - value.start_point[0] >= 2
        if not named and node.type == "assignment_expression" and grammar in ("javascript", "typescript", "tsx"):
            value = node.child_by_field_name("right")
            named = value is not None and value.type in ("function_expression", "function", "arrow_function")
        if named:
            body = node.child_by_field_name("body")
            if body is None and node.type in ("variable_declarator", "pair", "assignment_expression"):
                value = node.child_by_field_name("value") or node.child_by_field_name("right")
                body = value.child_by_field_name("body") if value is not None else None
            if body is None and grammar == "ruby":
                body = node
            if body is not None:
                if node.type in ("pair",):
                    key = node.child_by_field_name("key")
                    name = src[key.start_byte:key.end_byte].decode("utf-8", "replace").strip("'\"") if key is not None else ""
                elif node.type == "assignment_expression":
                    left = node.child_by_field_name("left")
                    name = src[left.start_byte:left.end_byte].decode("utf-8", "replace").split(".")[-1] if left is not None else ""
                else:
                    name = _ts_name(node, grammar, src)
                outer = node
                while outer.parent is not None and outer.parent.type in _TS_WRAPPERS | {"lexical_declaration", "variable_declaration", "expression_statement"}:
                    outer = outer.parent
                doc_start = outer.start_point[0]
                sib = outer.prev_named_sibling
                while sib is not None and (sib.type in _TS_SKIP_BETWEEN or "comment" in sib.type) and sib.end_point[0] >= doc_start - 1:
                    if "comment" in sib.type:
                        doc_start = sib.start_point[0]
                    elif sib.type not in _TS_SKIP_BETWEEN:
                        break
                    sib = sib.prev_named_sibling
                owner = _owner(node, src)
                start = node.start_point[0]
                sig_end = body.start_point[0] if body is not node else start
                docstring = ""
                if grammar == "python" and body is not None and body.named_children:
                    first_stmt = body.named_children[0]
                    str_node = first_stmt if first_stmt.type == "string" else (
                        first_stmt.named_children[0] if first_stmt.type == "expression_statement" and first_stmt.named_children and first_stmt.named_children[0].type == "string" else None
                    )
                    if str_node is not None:
                        docstring = src[str_node.start_byte:str_node.end_byte].decode("utf-8", "replace").strip()
                if name and node.end_point[0] > start:
                    out.append({"name": name, "symbol": f"{owner}.{name}" if owner else name, "receiver": owner, "start": start + 1,
                                "end": node.end_point[0] + 1, "sig_end": sig_end + 1, "doc_start": doc_start + 1,
                                "docstring": docstring, "exported": _exported(node, grammar, src, name)})
        stack.extend(reversed(node.children))
    out.sort(key=lambda f: (f["start"], f["end"]))
    return out


def functions(text: str, lang: Lang, path: str = "") -> list[dict[str, Any]]:
    if lang.name == "Go":
        return go_functions(text)
    return ts_functions(text, path, lang)


# --- official evaluator suite ---------------------------------------------------------------------
def go_args_from_eval(eval_script: str) -> list[str]:
    args: list[str] = []
    for line in eval_script.splitlines():
        if line.lstrip().startswith("#") or not re.search(r"\bgo\s+test\b", line):
            continue
        m = re.search(r"-tags[= ]+(\"[^\"]+\"|'[^']+'|\S+)", line)
        if m and "-tags" not in args:
            args += ["-tags", m.group(1).strip("'\"")]
    return args


def suite_bundle(lang: Lang, roots: list[str], eval_script: str) -> dict[str, Any]:
    if lang.name == "Go":
        suite = {"type": "go", "eval_roots": roots or ["."]}
        go_args = go_args_from_eval(eval_script)
        if go_args:
            suite["go_args"] = go_args
        return {"reproduction": {"needs_build": False, "suite": suite},
                "evaluation": {"suite": "reproduction", "test_timeout": 900, "visible_timeout": 3600}, "build_jobs": 4}
    raise KeyError(f"no suite rule for {lang.name}")


def item_rules(lang: Lang) -> dict[str, Any]:
    """What the in-session tool needs to know about the language (written to /env/item.json)."""
    return {"language": lang.name, "test_path_re": lang.test_path, "line_comment": lang.line_comment,
            "block_comment": list(lang.block_comment), "core_prefix": lang.core_prefix, "control_prefix": lang.control_prefix,
            "marker_mode": "prefix" if lang.name == "Go" else "substring", "source_exts": list(lang.ext)}
