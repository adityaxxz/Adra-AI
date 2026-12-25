"""Files a question names ("what does script.js do?"). Search finds pieces by meaning, and for such a question it can
return a few one-line constants and miss the file's functions, so the file itself goes with the question."""
import re
from typing import Optional

MAX_NAMED_FILES = 3
MAX_NAMED_CHARS = 8_000    # for all of them together: at most about 2,800 tokens, a few hundred for a small file

# A follow-up this short ("explain that in more detail") rarely names what it is about, so the question before it
# counts too, here and in the code search.
SHORT_QUESTION_WORDS = 12


def _paths_named_in(question: str, paths: list[str]) -> list[str]:
    """The files `question` calls by name or by the end of their path (app.py, src/app.py), in the order it does."""
    found: list[str] = []
    for word in re.findall(r"[^\s`'\"“”‘’(),;:?!<>|]+", question.replace("\\", "/")):
        word = word.strip("*").rstrip(".").removeprefix("./")
        if "." in word:
            word = word.lower()
            fits = [p for p in paths if f"/{p}".lower().endswith(f"/{word}")]
        elif word != word.lower():    # Dockerfile, but not a file called "run": that is an ordinary word
            fits = [p for p in paths if f"/{p}".endswith(f"/{word}")]
        else:
            continue
        if len(fits) <= MAX_NAMED_FILES:    # more than that (every index.js) doesn't say which one is meant
            found += [p for p in fits if p not in found]
    return found[:MAX_NAMED_FILES]


def named_files(question: str, files: Optional[dict], previous_question: str = "") -> list[dict]:
    """The files the question is about, as [{path, content, whole}]. A short follow-up that names none is about the
    ones the question before it named. `files` is Repository.files: {path: content}."""
    files = {path: content for path, content in (files or {}).items() if isinstance(content, str) and content.strip()}
    paths = _paths_named_in(question, list(files))
    if not paths and len(question.split()) <= SHORT_QUESTION_WORDS:
        paths = _paths_named_in(previous_question, list(files))

    chosen, left = [], MAX_NAMED_CHARS
    for path in sorted(paths, key=lambda p: len(files[p])):    # the shortest first, so a long one can't crowd it out
        content = files[path]
        if len(content) > left:
            content = content[:left].rpartition("\n")[0]
        if content:
            chosen.append({"path": path, "content": content, "whole": content == files[path]})
            left -= len(content)
    return chosen


def named_files_context(named: list[dict]) -> str:
    """The files as the agents and the judge read them, before the pieces search found."""
    return "\n\n".join(
        f"FILE: {f['path']} ({'the whole file' if f['whole'] else 'only the beginning of the file, the rest is not shown'})"
        f"\n\n{f['content']}" for f in named)
