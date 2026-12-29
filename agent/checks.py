"""Checks on written code that need no AI and never run it: does each file parse, and do the files fit together?

Used by the `verify` step in agent/graph.py, and by the evals (evals/evaluators/structural.py), which score with the same rules.
A project is a dict of posix-style relative path -> text. A wrong alarm costs an AI call and can break good code, so
anything that can't be known for sure (a star import, a build tool, a package installed by another one) is not reported.
"""
import ast
import builtins
import difflib
import json
import os
import re
import sys
from collections import Counter
from dataclasses import dataclass
from html.parser import HTMLParser
from pathlib import PurePosixPath
from typing import Iterable, Optional

CODE_EXTS = {".py", ".js", ".jsx", ".ts", ".tsx", ".html", ".css"}
JS_EXTS = (".js", ".jsx", ".mjs", ".cjs")

SYNTAX = "syntax"


@dataclass(frozen=True)
class Problem:
    kind: str                       # "syntax" | "name" | "import" | "package" | "html" | "element" | "placeholder"
    file: str
    message: str
    line: int = 0
    related: tuple = ()             # the other files it is about; the mistake may be in them

    @property
    def key(self) -> tuple:
        """What makes it the same problem before and after an edit: not its line, which moves with every edit. A file
        that didn't parse before and still doesn't is one problem, wherever the parser gives up."""
        return (self.kind, self.file, "" if self.kind == SYNTAX else self.message)

    def __str__(self) -> str:
        return f"{self.file}{f':{self.line}' if self.line else ''}: {self.message}"[:240]


def _parse(text: str) -> Optional[ast.Module]:
    try:
        return ast.parse(text)
    except (SyntaxError, ValueError, RecursionError, MemoryError):
        return None


# ---------------------------------------------------------------------------- does it parse?

def python_syntax(files: dict) -> list[Problem]:
    out = []
    for path in sorted(p for p in files if p.endswith(".py")):
        try:
            ast.parse(files[path])
        except SyntaxError as e:
            out.append(Problem(SYNTAX, path, f"Python syntax error: {e.msg}", e.lineno or 0))
        except ValueError as e:                                     # e.g. a null byte
            out.append(Problem(SYNTAX, path, f"Python syntax error: {e}"))
    return out


def _allows_comments(path: str) -> bool:
    """Config files that are JSON in name only: their tools accept comments and trailing commas."""
    p = PurePosixPath(path)
    return p.name.startswith(("tsconfig", "jsconfig", ".eslintrc", ".babelrc")) or bool({".vscode", ".devcontainer"} & set(p.parts))


def json_syntax(files: dict) -> list[Problem]:
    out = []
    for path in sorted(p for p in files if p.endswith(".json") and not _allows_comments(p)):
        try:
            json.loads(files[path])
        except ValueError as e:
            out.append(Problem(SYNTAX, path, f"invalid JSON: {e}", getattr(e, "lineno", 0)))
    return out


def javascript_syntax(files: dict) -> list[Problem]:
    """With tree-sitter, because the server has no Node. Its grammar also reads JSX."""
    paths = sorted(p for p in files if p.endswith(JS_EXTS))
    if not paths:
        return []
    import tree_sitter_javascript
    from tree_sitter import Language, Parser

    parser = Parser(Language(tree_sitter_javascript.language()))
    out = []
    for path in paths:
        root = parser.parse(files[path].encode("utf-8", "replace")).root_node
        if root.has_error:
            node = root
            while True:                                             # down to the smallest broken piece
                child = next((c for c in node.children if c.has_error or c.is_missing), None)
                if child is None or node.is_missing:
                    break
                node = child
            line = node.start_point[0] + 1
            code = files[path].splitlines()[line - 1:line]
            out.append(Problem(SYNTAX, path, f"JavaScript syntax error near: {code[0].strip()[:80] if code else 'the end'}", line))
    return out


# ---------------------------------------------------------------------- names nothing defines

_ALWAYS_DEFINED = set(dir(builtins)) | {"__file__", "__path__", "__annotations__", "__builtins__", "__class__", "__module__", "__qualname__"}


def undefined_names(files: dict) -> list[Problem]:
    """Python names that nothing in their file defines, such as `true` (seen live in a generated API). Where in the file a
    name is defined is not looked at, so this misses some, but what it reports fails as soon as the line runs."""
    out = []
    for path in sorted(p for p in files if p.endswith(".py")):
        tree = _parse(files[path])
        if tree is None:
            continue
        defined, used = set(_ALWAYS_DEFINED), {}
        for node in ast.walk(tree):
            if isinstance(node, ast.Name):
                if isinstance(node.ctx, ast.Load):
                    used.setdefault(node.id, node.lineno)
                else:
                    defined.add(node.id)
            elif isinstance(node, (ast.Import, ast.ImportFrom)):
                defined.update((a.asname or a.name).split(".")[0] for a in node.names)
            elif isinstance(node, (ast.Global, ast.Nonlocal)):
                defined.update(node.names)
            elif isinstance(node, ast.arg):
                defined.add(node.arg)
            else:       # functions, classes, `except ... as name`, and the captures of `match`
                defined.update(n for n in (getattr(node, "name", None), getattr(node, "rest", None)) if isinstance(n, str))
        # Names can also come from a star import, or be handled when missing
        if "*" in defined or {"globals", "exec", "NameError"} & set(used):
            continue
        out += [Problem("name", path, f"'{name}' is not defined", line) for name, line in used.items() if name not in defined]
    return out


# --------------------------------------------------------------- imports between project files

def module_index(files: Iterable[str]) -> dict:
    """dotted module name -> file path, for every .py file in the project."""
    mods = {}
    for path in files:
        if not path.endswith(".py"):
            continue
        parts = list(PurePosixPath(path).with_suffix("").parts)
        if parts[-1] == "__init__":
            parts = parts[:-1]
        if parts:
            mods[".".join(parts)] = path
    return mods


def _defined_names(tree: ast.Module) -> Optional[set]:
    """Names a module defines at its top level, or None if they can't be known (a star import, or `__getattr__`)."""
    names: set = set()

    def visit(body):
        for node in body:
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
                names.add(node.name)
            elif isinstance(node, ast.Import):
                names.update((a.asname or a.name).split(".")[0] for a in node.names)
            elif isinstance(node, ast.ImportFrom):
                names.update(a.asname or a.name for a in node.names)
            else:
                # Every other statement: whatever it assigns (also in tuples, `with ... as`, `for`, `:=`)
                for attr in ("targets", "target", "items", "test", "value", "iter"):
                    part = getattr(node, attr, None)
                    for piece in part if isinstance(part, list) else [part]:
                        if isinstance(piece, ast.AST):
                            names.update(n.id for n in ast.walk(piece) if isinstance(n, ast.Name) and isinstance(n.ctx, ast.Store))
                for attr in ("body", "orelse", "finalbody"):
                    visit(getattr(node, attr, []) or [])
                for inner in [*(getattr(node, "handlers", []) or []), *(getattr(node, "cases", []) or [])]:
                    visit(inner.body)

    visit(tree.body)
    return None if names & {"*", "__getattr__"} else names


def local_imports(files: dict) -> list[Problem]:
    """Every import of a *project-local* module must resolve, and every name imported from one must be defined there.
    Stdlib and third-party imports are ignored (see `missing_packages`), and so are files that don't parse."""
    mods = module_index(files)
    roots = {m.split(".")[0] for m in mods}
    trees = {dotted: _parse(files[path]) for dotted, path in mods.items()}
    packages = {".".join(m.split(".")[:i]) for m in mods for i in range(1, m.count(".") + 1)}
    out = {}

    def report(path, line, message, *related):
        out.setdefault((path, message), Problem("import", path, message, line, related))

    def found_nearby(path, module):
        """Run from its own folder, `backend/main.py` may import `backend/utils` as `utils`."""
        folder = PurePosixPath(path).parent.parts
        return any(".".join([*folder[:i], module]) in mods or ".".join([*folder[:i], module]) in packages
                   for i in range(1, len(folder) + 1))

    def check_from(path, module, names, line):
        if module in mods:
            tree = trees[module]
            defined = _defined_names(tree) if tree is not None else None
            for n in names:
                if defined is not None and n != "*" and not n.startswith("__") and n not in defined and f"{module}.{n}" not in mods \
                        and f"{module}.{n}" not in packages:
                    report(path, line, f"'{n}' is not defined in {mods[module]}", mods[module])
        elif module in packages:
            for n in names:
                if n != "*" and f"{module}.{n}" not in mods and f"{module}.{n}" not in packages:
                    report(path, line, f"package '{module}' has no module '{n}'")
        else:
            report(path, line, f"module '{module}' does not exist in the project")

    for dotted, path in mods.items():
        if trees[dotted] is None:
            continue
        pkg = dotted.split(".") if path.endswith("__init__.py") else dotted.split(".")[:-1]
        for node in ast.walk(trees[dotted]):
            if isinstance(node, ast.Import):
                for a in node.names:
                    if a.name.split(".")[0] in roots and a.name not in mods and a.name not in packages and not found_nearby(path, a.name):
                        report(path, node.lineno, f"module '{a.name}' does not exist in the project")
            elif isinstance(node, ast.ImportFrom):
                names = [a.name for a in node.names]
                if node.level:                                      # relative import
                    base = pkg[: len(pkg) - (node.level - 1)] if node.level > 1 else pkg
                    module = ".".join(base + ([node.module] if node.module else []))
                    if module:
                        check_from(path, module, names, node.lineno)
                elif node.module and node.module.split(".")[0] in roots and not found_nearby(path, node.module):
                    check_from(path, node.module, names, node.lineno)
    return sorted(out.values(), key=lambda p: (p.file, p.line, p.message))


# ------------------------------------------------------------------------ requirements.txt

_ALIASES = {"yaml": "pyyaml", "pil": "pillow", "sklearn": "scikit_learn", "cv2": "opencv_python", "bs4": "beautifulsoup4",
            "dotenv": "python_dotenv", "jwt": "pyjwt", "jose": "python_jose", "dateutil": "python_dateutil",
            "multipart": "python_multipart", "psycopg2": "psycopg2_binary"}
# Installed by a package that is listed, so importing them works
_COMES_WITH = {"fastapi": {"pydantic", "starlette"}, "sqlmodel": {"sqlalchemy", "pydantic"},
               "flask": {"werkzeug", "jinja2", "markupsafe", "click", "itsdangerous"}}


def _is_requirements(path: str) -> bool:
    name = PurePosixPath(path).name.lower()
    return name.startswith("requirements") and name.endswith(".txt")


def missing_packages(files: dict) -> list[Problem]:
    """Third-party imports should be in the nearest requirements.txt. Import and package names differ, so a small alias
    table is used and a similar name counts (`google` for google-genai)."""
    manifests = {str(PurePosixPath(p).parent): p for p in files if PurePosixPath(p).name == "requirements.txt"}
    if not manifests:
        return []
    mods = module_index(files)
    known = set(sys.stdlib_module_names) | {part for m in mods for part in m.split(".")} | {"__future__"}
    declared = {}
    for folder in manifests:
        names = set()
        for path in (p for p in files if _is_requirements(p) and str(PurePosixPath(p).parent) == folder):
            for line in files[path].splitlines():
                line = line.split("#")[0].strip()
                if line.startswith("-r"):
                    names = None                                    # more is listed in a file elsewhere
                    break
                if line and not line.startswith("-"):
                    names.add(re.split(r"[<>=!~\[;@ ]", line)[0].lower().replace("-", "_"))
            if names is None:
                break
        if names is not None:
            names |= {extra for n in names for extra in _COMES_WITH.get(n, ())}
        declared[folder] = names

    users: dict = {}
    for path in sorted(mods.values()):
        folder = next((str(d) for d in PurePosixPath(path).parents if str(d) in manifests), None)
        tree = _parse(files[path])
        if folder is None or declared[folder] is None or tree is None:
            continue
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                names = [a.name for a in node.names]
            elif isinstance(node, ast.ImportFrom) and node.level == 0 and node.module:
                names = [node.module]
            else:
                continue
            for top in {n.split(".")[0] for n in names} - known:
                key = _ALIASES.get(top.lower(), top.lower()).replace("-", "_")
                if not any(d == key or d.startswith(key + "_") or d.endswith("_" + key) for d in declared[folder]):
                    users.setdefault((manifests[folder], top), path)
    out = []
    for (manifest, top), path in sorted(users.items()):
        # A misspelt module of the project, not a package: listing it would make the install fail
        if meant := difflib.get_close_matches(top, sorted({m.split(".")[0] for m in mods}), n=1, cutoff=0.85):
            out.append(Problem("import", path, f"module '{top}' does not exist (the project has '{meant[0]}')"))
        else:
            out.append(Problem("package", manifest, f"'{top}' is imported in {path}, but it is neither a file of this project nor listed here", related=(path,)))
    return out


_JS_IMPORT = re.compile(r"""(?:\bfrom\s*|\bimport\s*\(?\s*|\brequire\s*\(\s*)["'](?:node:)?((?:@[\w.-]+/)?[\w.-]+)[^"'\n]*["']""")
_PY_IMPORT = re.compile(r"^[ \t]*(?:from[ \t]+(\w+)[\w.]*[ \t]+import\b|import[ \t]+(\w+))", re.M)
_NODE = {"assert", "buffer", "child_process", "cluster", "crypto", "dns", "events", "fs", "http", "http2", "https", "module", "net", "os", "path",
         "perf_hooks", "process", "querystring", "readline", "stream", "string_decoder", "timers", "tls", "tty", "url", "util", "v8", "vm",
         "worker_threads", "zlib"}


def _package_name(name: str) -> str:
    return _ALIASES.get(name.lower(), name.lower()).replace("-", "_")


def imported_packages(path: str, text: str) -> set[str]:
    """The packages a file imports, by the names in its code. Not the standard library, and not files next to it ("./x")."""
    if path.endswith(".py"):
        return {a or b for a, b in _PY_IMPORT.findall(text)} - set(sys.stdlib_module_names) - {"__future__"}
    if path.endswith((*JS_EXTS, ".ts", ".tsx", ".vue", ".svelte")):
        return {n for n in _JS_IMPORT.findall(text) if not n.startswith(".")} - _NODE
    return set()


def packages_in_use(files: dict) -> set[str]:
    """What a project already imports, lists, or has as its own modules, as `new_packages` compares them."""
    found = {part for m in module_index(files) for part in m.split(".")}
    for path, text in files.items():
        name = PurePosixPath(path).name
        if _is_requirements(path):
            found |= {re.split(r"[<>=!~\[;@ ]", line.strip())[0] for line in text.splitlines() if line.strip()[:1].isalnum()}
        elif name in ("package.json", "pyproject.toml", "Pipfile"):
            found |= set(re.findall(r"""["']?(@?[A-Za-z][\w./-]*)""", text))
        else:
            found |= imported_packages(path, text)
    known = {_package_name(n) for n in found if n}
    return known | {extra for n in known for extra in _COMES_WITH.get(n, ())}


def new_packages(path: str, text: str, in_use: set[str]) -> list[str]:
    return sorted(n for n in imported_packages(path, text)
                  if not any(u == (key := _package_name(n)) or u.startswith(key + "_") or u.endswith("_" + key) for u in in_use))


# ----------------------------------------------------------------------------- web pages

_EXTERNAL_REF = re.compile(r"^([a-z][a-z0-9+.-]*:|//|#)", re.I)
_TEMPLATE_REF = re.compile(r"\{\{|\{%|<%|<\?|\$\{")


class _Refs(HTMLParser):
    def __init__(self):
        super().__init__()
        self.refs, self.ids = [], set()

    def handle_starttag(self, tag, attrs):
        a = dict(attrs)
        if a.get("id"):
            self.ids.add(a["id"])
        if tag == "script" and a.get("src"):
            self.refs.append(a["src"])
        if tag == "link" and a.get("href") and "stylesheet" in (a.get("rel") or ""):
            self.refs.append(a["href"])


def _read_html(text: str) -> _Refs:
    parser = _Refs()
    parser.feed(text)
    return parser


def missing_html_files(files: dict) -> list[Problem]:
    """Local <script src> / <link rel=stylesheet href> targets must exist. Where a server decides the address
    ("/static/app.js", or any page of a Python app), a file of that name anywhere in the project is enough."""
    served = any(p.endswith(".py") for p in files)
    names = {PurePosixPath(p).name for p in files}
    out = []
    for page in sorted(p for p in files if p.endswith(".html")):
        for ref in dict.fromkeys(_read_html(files[page]).refs):
            clean = ref.split("?")[0].split("#")[0]
            if not clean or _EXTERNAL_REF.match(ref) or _TEMPLATE_REF.search(ref):
                continue
            target = os.path.normpath(os.path.join(os.path.dirname(page), clean)).replace("\\", "/")
            if target in files or ((served or clean.startswith("/")) and PurePosixPath(clean).name in names):
                continue
            # Not told what does exist, the repair deleted the page's stylesheet link instead of correcting it
            others = [p for p in sorted(files) if PurePosixPath(p).suffix == PurePosixPath(clean).suffix][:5]
            out.append(Problem("html", page, f"loads {ref}, which does not exist" + (f" (the project has {', '.join(others)})" if others else "")))
    return out


_ID_REFS = [re.compile(r"""getElementById\(\s*['"]([^'"]+)['"]\s*\)"""),
            re.compile(r"""querySelector(?:All)?\(\s*['"]#([\w-]+)['"]""")]
_ID_DEFS = [re.compile(r"""\bid\s*=\s*\\?["']([\w-]+)"""), re.compile(r"""\.id\s*=\s*['"]([\w-]+)['"]"""),
            re.compile(r"""setAttribute\(\s*['"]id['"]\s*,\s*['"]([\w-]+)['"]""")]


def missing_element_ids(files: dict) -> list[Problem]:
    """Element ids that JS looks up must exist in the HTML (or be created by the code itself)."""
    html = sorted(p for p in files if p.endswith(".html"))
    js = sorted(p for p in files if p.endswith((".js", ".jsx", ".ts", ".tsx")))
    if not html or not js:
        return []
    defined = set()
    for p in html:
        defined |= _read_html(files[p]).ids
    for p in html + js:
        for rx in _ID_DEFS:
            defined |= set(rx.findall(files[p]))
    return [Problem("element", p, f"looks up the element id '{i}', which no page has", related=tuple(html))
            for p in js for i in dict.fromkeys(i for rx in _ID_REFS for i in rx.findall(files[p])) if i not in defined]


# ----------------------------------------------------------------------- unfinished code

# A marker is TODO/FIXME/XXX in capitals right after a comment opener, or `todo:`/`fixme:` in any case. Matching them
# case-insensitively after "#" flagged `#todo-list { }` (a CSS id), `href="#todo"` and "/* Todo list styles */" in every
# to-do app. "#" only opens a comment in Python here.
_MARKER = r"(?:(?-i:TODO|FIXME|XXX)\b|(?i:todo|fixme)\s*:)"
_PLACEHOLDER = re.compile(r"(//|/\*|<!--)\s*" + _MARKER + r"|raise\s+NotImplementedError|\b(implement (me|this|here)|your code here)\b", re.I)
_PLACEHOLDER_PY = re.compile(r"#\s*" + _MARKER, re.I)


def placeholders(files: dict) -> list[Problem]:
    """TODO/FIXME comments and NotImplementedError stubs."""
    return [Problem("placeholder", p, f"unfinished code: {line.strip()[:80]}", i)
            for p, text in files.items() if PurePosixPath(p).suffix in CODE_EXTS
            for i, line in enumerate(text.splitlines(), 1)
            if _PLACEHOLDER.search(line) or (p.endswith(".py") and _PLACEHOLDER_PY.search(line))]


# ----------------------------------------------------------------------- the whole check

def find_problems(files: dict, changed: Iterable[str], new_project: bool, syntax_only: bool = False) -> list[Problem]:
    """What is wrong with the files a run wrote (`changed`), and with how the project fits together after it."""
    written = {p: files[p] for p in changed if files.get(p)}       # an empty one is either fine or wasn't read
    out = python_syntax(written) + json_syntax(written) + javascript_syntax(written)
    if syntax_only:
        return out
    if any(p.endswith(".py") or _is_requirements(p) for p in written):
        out += undefined_names(written) + local_imports(files) + missing_packages(files)
    if any(p.endswith((".html", ".js", ".jsx", ".ts", ".tsx")) for p in written):
        out += missing_html_files(files) + missing_element_ids(files)
    if new_project:
        # Not for an edit: the user may have asked for the TODO. NotImplementedError is also how abstract methods are written.
        out += [p for p in placeholders(written) if "NotImplementedError" not in p.message]
    return out


def new_problems(before: list[Problem], after: list[Problem]) -> list[Problem]:
    """The ones an edit introduced: a repository's own problems are not the edit's to report."""
    known, out = Counter(p.key for p in before), []
    for p in after:
        if known[p.key]:
            known[p.key] -= 1
        else:
            out.append(p)
    return out


def severity(problems: list[Problem]) -> tuple[int, int]:
    """Lower is better. A file that doesn't parse outweighs the rest, which can't even be seen until it does."""
    broken = sum(p.kind == SYNTAX for p in problems)
    return broken, len(problems) - broken
