"""Repositories are untrusted and one server indexes them for everyone, so no file may take long or much memory to split.
A 100 KB style sheet with no braces used to freeze every user for over a minute."""
import threading
import time

import pytest

import agent.repository.service as S
from agent.repository.code_aware_chunker import MAX_FILE_CHARS, MAX_OVERLAP, MAX_PIECE_CHARS, CodeAwareChunker
from agent.repository.models import RepositoryFile

SIZE = 300_000


def _file(name, language, content):
    return RepositoryFile(path=name, language=language, content=content, file_hash="x")


def _split(name, language, content):
    """(pieces, seconds it took, longest time no other thread could run)"""
    frozen, last, done = 0.0, time.perf_counter(), False

    def other_users():
        nonlocal frozen, last
        while not done:
            time.sleep(0.005)
            now = time.perf_counter()
            frozen, last = max(frozen, now - last), now
    watcher = threading.Thread(target=other_users)
    watcher.start()
    start = time.perf_counter()
    try:
        pieces = CodeAwareChunker().chunk_file(_file(name, language, content))
    finally:
        took, done = time.perf_counter() - start, True
        watcher.join()
    return pieces, took, frozen


AWKWARD = {
    "css without braces": ("a.css", "css", "a " * (SIZE // 2)),
    "css of at signs": ("a.css", "css", "@a " * (SIZE // 3)),
    "html nested deeply": ("a.html", "html", "<section>\n" * (SIZE // 21) + "</section>\n" * (SIZE // 21)),
    "html never closed": ("a.html", "html", "<nav>" * (SIZE // 12) + "</main>" * (SIZE // 12)),
    "js functions never closed": ("a.js", "javascript", "".join(f"function a{i}(\n" for i in range(SIZE // 16))),
    "js long runs of spaces": ("a.js", "javascript", ("const a = b" + " " * 5000 + ";\n") * (SIZE // 5013)),
    "js long runs of spaces before an arrow": ("a.js", "javascript", ("const a =" + " " * 5000 + "b=>1\n") * (SIZE // 5013)),
    "one long line": ("a.sql", "sql", "x" * SIZE),
}


@pytest.mark.parametrize("name", AWKWARD)
def test_an_awkward_file_is_split_quickly_without_blocking_anyone(name):
    pieces, took, frozen = _split(*AWKWARD[name])
    assert took < 20 and frozen < 2                                        # it takes about 2 s and 0.05 s; CI is slower
    assert sum(len(p.content) for p in pieces) <= 2 * MAX_OVERLAP * SIZE


@pytest.mark.parametrize("name, language, content", [
    ("a.py", "python", "x = " + "-" * 20000 + "1"), ("a.json", "json", "[" * 20000 + "]" * 20000)], ids=["python", "json"])
def test_a_file_nested_too_deeply_for_the_parser_is_still_split(name, language, content):
    assert CodeAwareChunker().chunk_file(_file(name, language, content))


def test_a_long_function_is_cut_into_parts_that_cover_it():
    lines = [f"    total_{i} = compute(total_{i - 1}, {i})" for i in range(1, 400)]
    pieces = CodeAwareChunker().chunk_file(_file("a.py", "python", "def long():\n" + "\n".join(lines)))
    assert len(pieces) > 1 and len({p.chunk_id for p in pieces}) == len(pieces) and all(len(p.content) <= MAX_PIECE_CHARS for p in pieces)
    text = "\n".join(p.content for p in pieces)
    assert all(line.strip() in text for line in lines) and {p.function_name for p in pieces} == {"long"}


def test_a_data_file_is_kept_but_not_indexed():
    assert CodeAwareChunker().chunk_file(_file("a.json", "json", "[1, " * (MAX_FILE_CHARS // 4 + 1))) == []


def test_counting_stops_once_a_repository_is_far_over_the_limit(tmp_path, monkeypatch):
    monkeypatch.setattr(S, "MAX_COUNTED_PIECES", 3)
    monkeypatch.setattr(S, "get_file_hashes", lambda name: {})
    monkeypatch.setattr(S, "get_files_in_collection", lambda name: set())
    split = []
    real = S.chunk_repository
    monkeypatch.setattr(S, "chunk_repository", lambda files: split.extend(files) or real(files))
    for i in range(20):
        (tmp_path / f"f{i}.py").write_text(f"a = {i}\n")

    class Refuses:
        def approve(self, total, needed):
            raise S.RepositoryRefused(f"{total}")
    with pytest.raises(S.RepositoryRefused):
        S.index_repository(str(tmp_path), "c", budget=Refuses())
    assert len(split) < 5
