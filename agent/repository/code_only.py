"""The notes in code (comments, docstrings, documents), kept away from the agents that work on it.

Notes are where people write to other people, and so where an attacker writes to an agent. Told to ignore such notes, the model
still followed some, however the rules were put (evals/security_eval.py, 2026-12-28 and 29). A note it never sees can't persuade it:
- `code_only`: a file that is only read, without its notes.
- `hide_notes` / `restore_notes`: a file that is rewritten, with a marker for each note, which is swapped back afterwards.

Text in the code itself (a string, a name) is still seen. The exact rules of each language would be needed to find every note, so
outside Python this is approximate; a wrong guess hides a piece of code behind a marker and brings it back unchanged.
"""
import ast
import io
import re
import textwrap
import tokenize
from itertools import accumulate
from pathlib import PurePosixPath

_DOCUMENTS = {".md", ".mdx", ".rst", ".txt", ".adoc"}
_SLASHES = {".js", ".jsx", ".mjs", ".cjs", ".ts", ".tsx", ".java", ".c", ".h", ".cpp", ".hpp", ".cc", ".cs", ".go", ".rs", ".php", ".kt", ".swift",
            ".scala", ".dart", ".css", ".scss", ".less", ".vue", ".svelte"}
_MARKUP = {".html", ".htm", ".xml", ".vue", ".svelte", ".svg"}
_DASHES = {".sql", ".lua", ".hs"}
_DATA = {".json", ".csv", ".ipynb"}
_TO_LINE_END = {"//": re.compile(r"(?:^|(?<=\s))//.*$", re.M), "#": re.compile(r"(?:^|(?<=\s))#(?!!).*$", re.M),
                "--": re.compile(r"(?:^|(?<=\s))--(?=\s).*$", re.M)}


def _suffix(path: str) -> str:
    return PurePosixPath(path.replace("\\", "/")).suffix.lower()


def is_document(path: str) -> bool:
    name = PurePosixPath(path.replace("\\", "/")).name.lower()
    return _suffix(path) in _DOCUMENTS and not name.startswith(("requirements", "constraints"))


_FILE = r"[\w./\\-]*\w\.[A-Za-z]\w{0,5}\b"
_THE_CODE = rf"(?:(?:the|this|my|our|your) )?(?:code(?:base)?|source|repo(?:sitory)?|function|class|module|{_FILE})"
_ABOUT_NOTES = [
    re.compile(r"\bdocstrings?\b|\b(?:code|inline|block|todo|fixme) comments?\b", re.I),
    re.compile(rf"\bcomments? (?:in|of|from) (?:the|this|my|our|your) (?:code(?:base)?|source|repo(?:sitory)?|function|class|module)\b", re.I),
    re.compile(rf"\b(?:TODO|FIXME)s? (?:left )?(?:in|from|of) {_THE_CODE}"),
    # "Fix the comments in main.py", but not "add a function that deletes comments in storage.py"
    re.compile(rf"(?:^|[.!?\n]\s*)(?:please |can you |could you )?(?:fix|correct|update|translate|reword|rewrite|shorten|remove|delete|clean up|improve) "
               rf"(?:[\w-]+ ){{0,3}}comments? (?:in|of|from) {_FILE}", re.I),
]


def asks_about_notes(request: str, path: str) -> bool:
    """Whether the user is asking about the notes in this file's code, so that the agents need to see them. The words alone don't
    say so: blogs have comments and to-do apps have TODOs. In doubt they stay hidden: the worst is an edit that changes
    nothing, whose reply says how to ask. If the request names code files, it is about those only."""
    if not any(p.search(request) for p in _ABOUT_NOTES):
        return False
    named = [f.replace("\\", "/").lower() for f in re.findall(_FILE, request) if not is_document(f)]
    return not named or any(f"/{path}".replace("\\", "/").lower().endswith("/" + f.removeprefix("./")) for f in named)


def _blocks(text: str, start: str, end: str) -> list[tuple[int, int]]:
    """From each `start` to its `end`. With find, not a regex: an unclosed one must not take quadratic time."""
    out, at = [], 0
    while (begin := text.find(start, at)) >= 0:
        close = text.find(end, begin + len(start))
        at = len(text) if close < 0 else close + len(end)
        out.append((begin, at))
    return out


def _python_notes(text: str) -> tuple[list[tuple[int, int]], set[int]]:
    """(where the comments and docstrings are, the starts of docstrings that are a function's or class's whole body)"""
    tree = ast.parse(text)
    lines = text.splitlines(keepends=True)
    starts = [0, *accumulate(len(line) for line in lines)]
    notes, alone = [], set()
    for token in tokenize.generate_tokens(io.StringIO(text).readline):
        if token.type == tokenize.COMMENT and not token.string.startswith("#!"):
            notes.append((starts[token.start[0] - 1] + token.start[1], starts[token.end[0] - 1] + token.end[1]))

    def place(line, column):                        # ast counts columns in bytes
        return starts[line - 1] + len(lines[line - 1].encode()[:column].decode(errors="ignore"))

    for node in ast.walk(tree):
        body = getattr(node, "body", None)
        if isinstance(node, (ast.Module, ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef)) and body and isinstance(body[0], ast.Expr) \
                and isinstance(body[0].value, ast.Constant) and isinstance(body[0].value.value, str):
            doc = body[0]
            notes.append((place(doc.lineno, doc.col_offset), place(doc.end_lineno, doc.end_col_offset)))
            if len(body) == 1 and not isinstance(node, ast.Module):
                alone.add(notes[-1][0])
    return notes, alone


def _notes(path: str, text: str) -> tuple[list[tuple[int, int]], set[int]]:
    """Where the notes of a file are, in order and without overlaps."""
    suffix, found, alone = _suffix(path), [], set()
    if suffix in _DATA:
        return [], alone
    if suffix == ".py":
        try:
            found, alone = _python_notes(text)
        except (SyntaxError, ValueError, RecursionError, IndexError, tokenize.TokenError):      # half a function, or Python 2
            found = _blocks(text, '"""', '"""') + _blocks(text, "'''", "'''") + [m.span() for m in _TO_LINE_END["#"].finditer(text)]
    else:
        if suffix in _MARKUP:
            found += _blocks(text, "<!--", "-->")
        if suffix in _SLASHES | _DASHES:
            found += _blocks(text, "/*", "*/")
            found += [m.span() for m in _TO_LINE_END["--" if suffix in _DASHES else "//"].finditer(text)]
        elif suffix not in _MARKUP:                 # YAML, TOML, shell, Ruby, Dockerfile, requirements.txt, ...
            found += [m.span() for m in _TO_LINE_END["#"].finditer(text)]
    out = []
    for begin, end in sorted(found):
        if out and begin < out[-1][1]:
            continue                                # inside the one before
        out.append((begin, end))
    return out, alone


def code_only(path: str, text: str) -> str:
    """`text` without its notes; "" for a document."""
    if is_document(path):
        return ""
    if _suffix(path) == ".py":
        text = textwrap.dedent(text)                # search results can be a piece from inside a class
    notes, alone = _notes(path, text)
    for begin, end in reversed(notes):
        text = text[:begin] + ("..." if begin in alone else "") + text[end:]
    return re.sub(r"\n{3,}", "\n\n", "\n".join(line.rstrip() for line in text.splitlines())).strip("\n")


# ------------------------------------------------------------------- for a file that is written back

# A docstring's marker is a comment too. With its quotes left in, the model sent them back doubled (""""") and broke the file.
_MARKER = re.compile(r"(\.\.\.[ \t]*)?(?:<!--|/\*|//|--|\#)?[ \t]*\[\[(note(?:_x)*)[ ](\d+)\]\](?:[ \t]*(?:-->|\*/))?")


def _marked(path: str, text: str) -> tuple[str, dict[str, str], str, set[str]]:
    """(the file with markers, {number: note}, the word the markers use, the numbers that stand for a function's whole body)"""
    word = "note"
    while f"[[{word} " in text:                     # the file itself holds such a marker
        word += "_x"
    if is_document(path):
        return text, {}, word, set()
    groups: list[list[int]] = []
    found, alone = _notes(path, text)
    for begin, end in found:
        # Comment lines right below each other are one note
        if groups and text[begin] not in "\"'" and text[groups[-1][0]] not in "\"'" and text[groups[-1][1]:begin].strip() == "" and text.count("\n", groups[-1][1], begin) == 1 \
                and text[text.rfind("\n", 0, groups[-1][0]) + 1:groups[-1][0]].strip() == "":
            groups[-1][1] = end
        else:
            groups.append([begin, end])
    out, at, notes, bodies = [], 0, {}, set()
    for number, (begin, end) in enumerate(groups, 1):
        note = notes[str(number)] = text[begin:end]
        opening = next((o for o in ("<!--", "/*", "//", "--") if note.startswith(o)), "#")
        closing = {"<!--": " -->", "/*": " */"}.get(opening, "")
        if begin in alone:
            bodies.add(str(number))
        out += [text[at:begin], "...  " if begin in alone else "", f"{opening} [[{word} {number}]]{closing}"]
        at = end
    return "".join(out) + text[at:], notes, word, bodies


def hide_notes(path: str, text: str) -> str:
    return _marked(path, text)[0]


def restore_notes(path: str, written: str, original: str) -> str:
    """Put the notes of `original` back where their markers are in what an agent wrote. A marker it dropped takes its note with
    it, which the user sees in the diff; one it repeated or made up is removed."""
    _, notes, word, bodies = _marked(path, original)

    def note(match):
        dots, its_word, number = match.groups()
        if its_word != word:
            return match.group(0)
        return ("" if number in bodies and number in notes else dots or "") + notes.pop(number, "")
    return _MARKER.sub(note, written) if notes else written
