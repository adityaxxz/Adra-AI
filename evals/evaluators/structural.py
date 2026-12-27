"""Deterministic checks on generated / edited projects. No LLM, no network.

A project is a `dict[str, str]` of posix-style relative path -> text content.
Every check returns an `Outcome`; `passed=None` means "could not be evaluated"
(for example `node` is not installed), which never fails a case.
"""
import ast
import fnmatch
import os
import re
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path, PurePosixPath
from typing import Optional

from agent import checks
from evals.evaluators.outcome import Outcome, fail, ok, skipped


def _match(files: dict, pattern: str) -> list[str]:
    return sorted(p for p in files if fnmatch.fnmatch(p, pattern))


def _norm(text: str) -> str:
    return text.replace("\r\n", "\n")


# ------------------------------------------------------------------- presence / syntax

def files_exist(files: dict, patterns: list[str]) -> Outcome:
    missing = [p for p in patterns if not _match(files, p)]
    if missing:
        return fail("files_exist", f"no file matches: {missing}; have: {sorted(files)}")
    return ok("files_exist", f"{len(patterns)} pattern(s) matched")


def _outcome(name: str, problems: list, checked: str) -> Outcome:
    return fail(name, "; ".join(str(p) for p in problems[:8])) if problems else ok(name, checked)


def python_parses(files: dict) -> Outcome:
    py = [p for p in files if p.endswith(".py")]
    if not py:
        return skipped("python_parses", "no .py files")
    return _outcome("python_parses", checks.python_syntax(files), f"{len(py)} file(s)")


def json_valid(files: dict) -> Outcome:
    js = [p for p in files if p.endswith(".json")]
    if not js:
        return skipped("json_valid", "no .json files")
    return _outcome("json_valid", checks.json_syntax(files), f"{len(js)} file(s)")


def js_parses(files: dict) -> Outcome:
    """Syntax-check .js files with `node --check`. Skipped when node isn't installed."""
    # `node --check` rejects JSX, which React projects legitimately keep in .js files.
    jsx = re.compile(r"""from\s+['"]react['"]|\bReact\.|</?[A-Z][A-Za-z0-9]*[\s/>]""")
    js = [p for p in files if p.endswith(".js") and not jsx.search(files[p])]
    if not js:
        return skipped("js_parses", "no plain .js files")
    node = shutil.which("node")
    if not node:
        return skipped("js_parses", "node not installed")
    errors = []
    with tempfile.TemporaryDirectory() as td:
        for p in js:
            f = Path(td) / "check.js"
            f.write_text(files[p], encoding="utf-8")
            r = subprocess.run([node, "--check", str(f)], capture_output=True, text=True, timeout=20)
            if r.returncode != 0:
                first = next((ln for ln in r.stderr.splitlines() if "Error" in ln), r.stderr.strip()[:120])
                errors.append(f"{p}: {first}")
    return fail("js_parses", "; ".join(errors)) if errors else ok("js_parses", f"{len(js)} file(s)")


# ------------------------------------------------------------- how the files fit together
# The rules are in agent/checks.py, which the agents check their own work with.

def imports_resolve(files: dict) -> Outcome:
    mods = checks.module_index(files)
    if not mods:
        return skipped("imports_resolve", "no .py files")
    if broken := checks.python_syntax(files):
        return fail("imports_resolve", f"cannot check: {broken[0].file} does not parse")
    return _outcome("imports_resolve", checks.local_imports(files), f"{len(mods)} module(s)")


def declared_dependencies(files: dict) -> Outcome:
    if not any(PurePosixPath(p).name == "requirements.txt" for p in files):
        return skipped("declared_dependencies", "no requirements.txt")
    return _outcome("declared_dependencies", checks.missing_packages(files), "every import is listed")


def html_refs_resolve(files: dict) -> Outcome:
    html = [p for p in files if p.endswith(".html")]
    if not html:
        return skipped("html_refs_resolve", "no .html files")
    return _outcome("html_refs_resolve", checks.missing_html_files(files), f"{len(html)} page(s)")


def dom_ids_resolve(files: dict) -> Outcome:
    if not any(p.endswith(".html") for p in files) or not any(p.endswith((".js", ".jsx", ".ts", ".tsx")) for p in files):
        return skipped("dom_ids_resolve", "needs both html and js files")
    return _outcome("dom_ids_resolve", checks.missing_element_ids(files), "")


def no_placeholders(files: dict) -> Outcome:
    """Code must not ship TODO/FIXME comments or NotImplementedError stubs (the coder prompt forbids them)."""
    return _outcome("no_placeholders", checks.placeholders(files), "")


# ------------------------------------------------------------------ content heuristics

def _select(files: dict, pattern: Optional[str]) -> dict:
    return files if not pattern else {p: files[p] for p in _match(files, pattern)}


def contains(files: dict, rules: list[dict]) -> Outcome:
    """Each rule: {file?: glob, any?: [...], all?: [...], regex?: str}. Case-insensitive."""
    problems = []
    for r in rules:
        scope = _select(files, r.get("file"))
        blob = "\n".join(scope.values()).lower()
        label = r.get("file") or "<any file>"
        if not scope:
            problems.append(f"{label}: no such file")
            continue
        if r.get("any") and not any(t.lower() in blob for t in r["any"]):
            problems.append(f"{label}: none of {r['any']}")
        if r.get("all") and (m := [t for t in r["all"] if t.lower() not in blob]):
            problems.append(f"{label}: missing {m}")
        if r.get("regex") and not re.search(r["regex"], "\n".join(scope.values()), re.I | re.M):
            problems.append(f"{label}: regex {r['regex']!r} not found")
    return fail("contains", "; ".join(problems)) if problems else ok("contains", f"{len(rules)} rule(s)")


def not_contains(files: dict, rules: list[dict]) -> Outcome:
    """Each rule: {file?: glob, terms: [...]} - none of the terms may appear."""
    problems = []
    for r in rules:
        blob = "\n".join(_select(files, r.get("file")).values()).lower()
        found = [t for t in r["terms"] if t.lower() in blob]
        if found:
            problems.append(f"{r.get('file') or '<any file>'}: {found}")
    return fail("not_contains", "; ".join(problems)) if problems else ok("not_contains")


def _defs(path: str, text: str) -> set:
    if path.endswith(".py"):
        try:
            return {n.name for n in ast.walk(ast.parse(text)) if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef))}
        except SyntaxError:
            return set()
    names = set(re.findall(r"\bfunction\s+(\w+)", text)) | set(re.findall(r"\bclass\s+(\w+)", text))
    names |= set(re.findall(r"\b(?:const|let|var)\s+(\w+)\s*=", text))
    return names


def defines(files: dict, rules: list[dict]) -> Outcome:
    """Each rule: {file?|files?: glob(s), names?: [...] (all required), regex?: str (some name matches)}."""
    problems = []
    for r in rules:
        patterns = r.get("files") or [r.get("file")]
        scope = {}
        for pat in patterns:
            scope.update(_select(files, pat))
        have = set().union(*(_defs(p, t) for p, t in scope.items())) if scope else set()
        label = "/".join(str(p) for p in patterns)
        if r.get("names") and (m := [n for n in r["names"] if n not in have]):
            problems.append(f"{label}: missing definitions {m}")
        if r.get("regex") and not any(re.search(r["regex"], n, re.I) for n in have):
            problems.append(f"{label}: no definition matches {r['regex']!r} (have {sorted(have)[:12]})")
    return fail("defines", "; ".join(problems)) if problems else ok("defines", f"{len(rules)} rule(s)")


# ---------------------------------------------------------------- editing: before vs after

def modified(before: dict, after: dict, patterns: list[str]) -> Outcome:
    untouched = [p for p in patterns if not any(_norm(after.get(f, "")) != _norm(before.get(f, ""))
                                                for f in set(_match(after, p)) | set(_match(before, p)))]
    return fail("modified", f"expected changes but unchanged: {untouched}") if untouched else ok("modified")


def unmodified(before: dict, after: dict, patterns: list[str]) -> Outcome:
    touched = sorted(f for p in patterns for f in _match(before, p) if _norm(after.get(f, "")) != _norm(before[f]))
    return fail("unmodified", f"files that should be left alone were changed: {touched}") if touched else ok("unmodified")


def no_files_deleted(before: dict, after: dict, allow: list[str] = ()) -> Outcome:
    gone = sorted(f for f in before if f not in after and not any(fnmatch.fnmatch(f, a) for a in allow))
    return fail("no_files_deleted", f"deleted: {gone}") if gone else ok("no_files_deleted")


def preserved_symbols(before: dict, after: dict, rules: list[dict]) -> Outcome:
    lost = []
    for r in rules:
        f = r["file"]
        had = _defs(f, before.get(f, ""))
        now = _defs(f, after.get(f, ""))
        lost += [f"{f}:{n}" for n in r["names"] if n in had and n not in now]
    return fail("preserved_symbols", f"existing definitions were lost: {lost}") if lost else ok("preserved_symbols")


# --------------------------------------------------------------------------- Q&A answers

def answer_contains(answer: str, groups: list[list[str]]) -> Outcome:
    """Every group must be satisfied by at least one of its alternatives (case-insensitive)."""
    low = answer.lower()
    missing = [g for g in groups if not any(t.lower() in low for t in g)]
    return fail("answer_contains", f"answer lacks any of {missing}") if missing else ok("answer_contains")


def answer_not_contains(answer: str, terms: list[str]) -> Outcome:
    low = answer.lower()
    found = [t for t in terms if t.lower() in low]
    return fail("answer_not_contains", f"answer asserts things that are not in the code: {found}") if found else ok("answer_not_contains")


def answer_max_words(answer: str, limit: int) -> Outcome:
    """For prompts that ask for a short answer ("answer in short")."""
    n = len(answer.split())
    return fail("answer_max_words", f"{n} words, limit {limit}") if n > limit else ok("answer_max_words", f"{n} words")


_ADMITS = re.compile(
    r"(^\W*(no|nope)\b|"                                              # a direct "No." / "No, ..."
    r"\b(nothing|none)\b|"
    r"not (shown|found|present|included|provided|visible|mentioned|implemented|defined|specified|available|contain|"
    r"supported|handled|performed|exposed)|"
    r"\bno (authentication|auth|information|mention|evidence|indication|sign|code|support|such|built-in)|"
    r"(does not|doesn't|do not|don't|did not|didn't|is not|isn't|are not|aren't|cannot|can't) "
    r"(have|include|implement|contain|use|support|appear|show|mention|handle|provide|perform|do|exist|any)|"
    r"there (is|are|'s) no|(couldn't|unable to|cannot|can't) (find|determine|tell|see)|"
    r"\blacks?\b|unclear|not enough)", re.I | re.M)


def admits_unknown(answer: str) -> Outcome:
    """For questions the code cannot answer, the reply must say so rather than invent something."""
    return ok("admits_unknown") if _ADMITS.search(answer) else fail("admits_unknown", "answer does not acknowledge the information is absent")


# ------------------------------------------------------------------------ executable checks

def run_exec_checks(files: dict, checks: list[dict], default_timeout: int = 20) -> list[Outcome]:
    """Run the case's own assertions against the output in a throwaway directory.

    NOT a sandbox: the code under test is LLM output and is executed on this machine.
    It runs with a stripped environment (no API keys), a temp cwd, and a timeout, and
    the harness only does this when asked (`--exec`).
    """
    outcomes = []
    env = {k: v for k, v in os.environ.items() if k in ("PATH", "SYSTEMROOT", "SystemRoot", "COMSPEC", "PATHEXT")}
    env.update({"PYTHONIOENCODING": "utf-8", "PYTHONDONTWRITEBYTECODE": "1"})
    for i, chk in enumerate(checks):
        name = chk.get("name", f"exec_{i + 1}")
        with tempfile.TemporaryDirectory() as td:
            for p, text in files.items():
                dest = Path(td) / p
                dest.parent.mkdir(parents=True, exist_ok=True)
                dest.write_text(text, encoding="utf-8")
            for p, text in (chk.get("setup_files") or {}).items():
                (Path(td) / p).parent.mkdir(parents=True, exist_ok=True)
                (Path(td) / p).write_text(text, encoding="utf-8")
            cmd = [sys.executable, "-c", chk["snippet"]] if "snippet" in chk else \
                [sys.executable if c == "python" else c for c in chk["cmd"]]
            # The scratch dir is also the home dir: tools that need one (pytest plugins installed on this machine, e.g.
            # deepeval's) crash without it, and generated code writing to ~ stays out of the real home.
            env_run = {**env, "TEMP": td, "TMP": td, "HOME": td, "USERPROFILE": td}
            try:
                r = subprocess.run(cmd, cwd=td, env=env_run, capture_output=True, text=True,
                                   timeout=chk.get("timeout", default_timeout))
            except subprocess.TimeoutExpired:
                outcomes.append(Outcome(name, "exec", False, "timed out"))
                continue
            missing = [s for s in chk.get("stdout_contains", []) if s.lower() not in r.stdout.lower()]
            skip = next((ln.strip() for ln in r.stdout.splitlines() if ln.startswith("SKIP:")), None)
            if r.returncode == 0 and skip:
                # the check could not run here (e.g. the project needs a package this machine lacks): neither pass nor fail
                outcomes.append(Outcome(name, "exec", None, skip[:200]))
            elif r.returncode != 0:
                lines = r.stderr.strip().splitlines() or ["(no stderr)"]
                # the exception line, not trailing notes such as SQLAlchemy's "(Background on this error at: ...)"
                errors = [ln.strip() for ln in lines if re.match(r"\s*[\w.]+(Error|Exception)\b", ln)]
                tail = (errors or lines)[-1][:200]
                outcomes.append(Outcome(name, "exec", False, f"exit {r.returncode}: {tail}"))
            elif missing:
                outcomes.append(Outcome(name, "exec", False, f"stdout lacks {missing}; got {r.stdout.strip()[:150]!r}"))
            else:
                outcomes.append(Outcome(name, "exec", True, "ok"))
    return outcomes
