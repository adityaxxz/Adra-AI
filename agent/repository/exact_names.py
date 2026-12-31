"""Questions that name something in the code ("where is mark_done used?"). Search by meaning is weak at these: a name says little about
what the code does. So the pieces that hold the exact name go first. Any other question is searched as before.

Measured with evals/search_eval.py on 50 questions: of the 15 about an exact name it finds 100% of the right files instead of 83%, and
no other question changed. Mixing in a keyword ranking for every question instead (the usual hybrid search) made some of them worse.
"""
import re

from agent.repository.models import SearchResult

EXACT_PIECES = 5        # at most, before the ones found by meaning
FEWER_PIECES = 2        # the exact ones are longer, so fewer go with them: about the same amount of text
MAX_NAMES = 3           # more than this is pasted code, not a question about a name

MAX_NAME_CHARS = 100
_CAPITAL_INSIDE = re.compile(r"[a-z][A-Z]")
_PRODUCTS = {"GitHub", "GitLab", "JavaScript", "TypeScript", "PostgreSQL", "GraphQL", "OpenAI", "LangChain", "LangGraph", "FastAPI", "DevOps", "macOS"}


def code_names(question: str) -> list[str]:
    """mark_done, _will_roll, MAX_SIZE, userErrorMessage, UserError. Not "save" or "Session": those could be ordinary words."""
    words = dict.fromkeys(re.findall(r"\w+", question, re.ASCII))      # word by word, so a very long one costs no time
    names = [w for w in words if len(w) <= MAX_NAME_CHARS and w not in _PRODUCTS
             and re.search("[A-Za-z]", w) and ("_" in w or _CAPITAL_INSIDE.search(w))]
    return names if len(names) <= MAX_NAMES else []


def holds(content: str, name: str) -> bool:
    """Whether `name` is in the code as a whole word: mark_done isn't in remark_done()."""
    return re.search(rf"(?<!\w){re.escape(name)}(?!\w)", content) is not None


# from a import b, from a import (b, c), import a, import {b, c} from "a"; the brackets can go over several lines.
# Pieces are at most 4,000 characters (code_aware_chunker), so the time this takes on odd text stays small.
_IMPORT = re.compile(r"^[ \t]*(?:from[ \t]+[\w.]+[ \t]+import[ \t]*(?:\([^)]*\)|[^\n]*)|import\b[^{\n]*(?:\{[^}]*\}[^\n]*)?)", re.MULTILINE)


def holding(found: list[SearchResult], name: str) -> list[SearchResult]:
    """The pieces with `name`: first where it is defined or used, then files that only import it. Without the second kind the answer to
    "where is it used?" was that a file imports it and never calls it, because search had brought the import and not the call."""
    found = [r for r in found if holds(r.content, name)]
    used = [r for r in found if holds(_IMPORT.sub("", r.content), name)]
    files = {r.file_path for r in used}
    return used + [r for r in found if r.file_path not in files]


def names_first(exact: list[SearchResult], by_meaning: list[SearchResult], k: int) -> list[SearchResult]:
    """The pieces to use. `exact` hold the name (see `holding`), `by_meaning` is the ordinary search; both best first."""
    exact = list({r.chunk_id: r for r in exact}.values())
    # A function and the whole file around it both hold the name: the function is enough
    exact = [r for r in exact if not any(o.file_path == r.file_path and len(o.content) < len(r.content) and o.content in r.content for o in exact)]
    if not exact:
        return by_meaning[:k]
    # "Where is it used?" is about several files: the best piece of each file, then the second best of each
    place, of_file = {}, {}
    for r in exact:
        place[r.chunk_id] = of_file[r.file_path] = of_file.get(r.file_path, 0) + 1
    first = sorted(exact, key=lambda r: place[r.chunk_id])[:EXACT_PIECES]
    taken = {r.chunk_id for r in first}
    return (first + [r for r in by_meaning if r.chunk_id not in taken])[:max(1, k - FEWER_PIECES)]
