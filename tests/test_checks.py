"""The checks without AI (agent/checks.py): what they must catch, and above all what they must not flag, since a wrong
alarm spends an AI call and may "repair" working code. The plain cases are in test_eval_structural.py (same rules)."""
import pytest

from agent import checks as C


def _found(files, changed=None, new_project=True):
    return [str(p) for p in C.find_problems(files, changed or list(files), new_project)]


@pytest.mark.parametrize("name,code", [
    ("a.js", "function f( { return 1; }"),
    ("a.js", "if (a) {\n  b();\n"),
    ("a.jsx", "export default () => <div><p></div>;"),
    ("a.js", 'const x = \\"en\\";\n'),                                # quotes the model escaped
    ("a.js", "import x from 'y';\\nfunction f() {}\\n"),              # a whole file flattened to one line
])
def test_broken_javascript_is_caught_without_node(name, code):
    (p,) = C.javascript_syntax({name: code})
    assert p.kind == C.SYNTAX and p.file == name and p.line >= 1


@pytest.mark.parametrize("code", [
    "", "#!/usr/bin/env node\nrun()\n", "const el = a?.b ?? `x${1}`; class A { #x = 1_000n; static {} }\n",
    "import React from 'react';\nexport default function App() { return <><b a={1}>hi</b></>; }\n",
    "for await (const x of y) {}\n", "a ||= /[/]b/.test(c);\n",
])
def test_modern_javascript_and_jsx_are_not_flagged(code):
    assert C.javascript_syntax({"a.js": code}) == []


def test_the_line_and_the_code_of_a_syntax_error_are_named():
    (p,) = C.javascript_syntax({"a.js": "const a = 1;\nconst b = ;\n"})
    assert str(p).startswith("a.js:2: ") and "const b = ;" in str(p)


def test_a_problem_moved_by_an_edit_is_not_a_new_one():
    before = {"a.py": "from b import gone\n", "b.py": "x = 1\n"}
    after = {"a.py": "import os\n\nfrom b import gone\n", "b.py": "x = 1\n"}
    old, new = (C.find_problems(f, ["a.py"], False) for f in (before, after))
    assert old and new and C.new_problems(old, new) == []


def test_only_what_an_edit_broke_is_reported():
    before = {"a.py": "from b import keep, gone\n", "b.py": "keep = 1\n"}
    after = {**before, "b.py": "renamed = 1\n"}
    (p,) = C.new_problems(C.find_problems(before, ["b.py"], False), C.find_problems(after, ["b.py"], False))
    assert "'keep'" in str(p) and p.related == ("b.py",), "it can be fixed in b.py, the file that was edited"


def test_a_file_that_does_not_parse_does_not_blame_the_files_importing_it():
    found = C.find_problems({"a.py": "from b import x\n", "b.py": "x = (\n"}, ["a.py", "b.py"], True)
    assert [(p.kind, p.file) for p in found] == [(C.SYNTAX, "b.py")]


@pytest.mark.parametrize("files", [
    # run from its own folder
    {"utils/x.py": "", "backend/main.py": "from utils.db import get\n", "backend/utils/db.py": "def get(): ...\n"},
    # a module can make names up
    {"a.py": "from b import anything\n", "b.py": "def __getattr__(name): ...\n"},
    {"a.py": "from b import x, y, z, f\n", "b.py": "x, y = 1, 2\nwith open('q') as f:\n    pass\nmatch x:\n    case 1:\n        z = 1\n"},
    {"a.py": "from pkg import sub\n", "pkg/sub/mod.py": ""},
    {"a.py": "from b import __version__\n", "b.py": ""},
])
def test_imports_that_work_are_not_flagged(files):
    assert C.local_imports(files) == []


def test_a_name_nothing_defines_is_caught():
    """Seen live on 2026-12-27: a generated FastAPI app ended with JavaScript's `true` and crashed on every delete."""
    (p,) = C.undefined_names({"main.py": "def delete():\n    return {'ok': true}\n"})
    assert str(p) == "main.py:2: 'true' is not defined"
    assert _found({"main.py": "def delete():\n    return {'ok': true}\n"}) == [str(p)]


@pytest.mark.parametrize("code", [
    "def f():\n    return later()\n\ndef later(): ...\n",
    "try:\n    x()\nexcept OSError as e:\n    print(e, __file__, __name__)\n\ndef x(*args, k=1, **kw):\n    return args, k, kw\n",
    "import os.path, json as j\nprint(os, j, [y for y in range(3)], (z := 4), z, lambda q: q)\n",
    "match input():\n    case {'a': v, **others}:\n        print(v, others)\n    case [first, *tail]:\n        print(first, tail)\n    case str() as s:\n        print(s)\n",
    "from x import *\nprint(anything)\n",
    "try:\n    unicode\nexcept NameError:\n    pass\n",
    "def f():\n    global counter\n    counter = 1\nprint(counter)\n",
])
def test_names_that_are_defined_somehow_are_not_flagged(code):
    assert C.undefined_names({"a.py": code}) == []


@pytest.mark.parametrize("requirements,code", [
    ("fastapi\n", "import fastapi, pydantic, starlette\n"),          # installed with it
    ("google-genai\n", "from google import genai\n"),
    ("flask-sqlalchemy\n", "import sqlalchemy\n"),
    ("-r base.txt\n", "import anything\n"),
    ("fastapi @ https://x/y.zip\n", "import fastapi\n"),
])
def test_packages_that_get_installed_are_not_flagged(requirements, code):
    assert C.missing_packages({"requirements.txt": requirements, "a.py": code}) == []


def test_each_part_of_a_project_answers_to_its_own_requirements():
    files = {"api/requirements.txt": "fastapi\n", "api/requirements-dev.txt": "pytest\n", "api/main.py": "import fastapi, redis\n",
             "api/test_main.py": "import pytest\n", "scripts/run.py": "import httpx\n"}
    (p,) = C.missing_packages(files)
    assert p.file == "api/requirements.txt" and "redis" in str(p)


def test_addresses_a_server_decides_are_not_flagged_but_missing_files_are():
    page = '<link rel="stylesheet" href="/static/style.css"><script src="{{ url_for(\'x\') }}"></script><script src="/static/gone.js"></script>'
    files = {"app.py": "", "templates/index.html": page, "static/style.css": ""}
    (p,) = C.missing_html_files(files)
    assert "gone.js" in str(p)


def test_the_repair_is_told_which_files_and_modules_do_exist():
    (p,) = C.missing_html_files({"index.html": '<script src="script.js"></script>', "app.js": "", "style.css": ""})
    assert str(p) == "index.html: loads script.js, which does not exist (the project has app.js)"
    files = {"requirements.txt": "fastapi\n", "main.py": "import storages\nimport redis\n", "storage.py": ""}
    typo, package = sorted(C.missing_packages(files), key=lambda p: p.kind)
    assert (typo.kind, typo.file) == ("import", "main.py") and "'storage'" in str(typo), "not a package to add to requirements.txt"
    assert (package.kind, package.file) == ("package", "requirements.txt") and "redis" in str(package)


def test_config_files_with_comments_are_not_invalid_json():
    assert C.json_syntax({"tsconfig.json": "{ // strict\n}", ".vscode/settings.json": "{,}"}) == []
    assert len(C.json_syntax({"package.json": "{,}"})) == 1


def test_a_todo_is_a_problem_in_a_new_project_but_may_be_what_an_edit_asked_for():
    files = {"a.py": "# TODO: finish\nclass Base:\n    def run(self):\n        raise NotImplementedError\n"}
    assert len(_found(files)) == 1, "an abstract method is not unfinished code"
    assert _found(files, new_project=False) == []


def test_untouched_files_are_not_checked_for_syntax():
    assert _found({"old.py": "print 1\n", "new.py": "x = 1\n"}, ["new.py"], new_project=False) == []


def test_a_file_that_parses_beats_any_number_of_smaller_problems():
    syntax = C.Problem(C.SYNTAX, "a.py", "x")
    small = [C.Problem("import", "a.py", str(i)) for i in range(5)]
    assert C.severity(small) < C.severity([syntax]) < C.severity([syntax, *small])
    assert C.severity([]) < C.severity(small[:1])
