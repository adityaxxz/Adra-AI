"""A question that names something in the code gets the pieces that hold that exact name first; other questions are searched as before."""
import time

import pytest

from agent.repository import retriever as R
from agent.repository import vector_store as V
from agent.repository.exact_names import EXACT_PIECES, code_names, holding, holds, names_first
from agent.repository.models import SearchResult


def piece(id, path, content="x"):
    return SearchResult(chunk_id=id, file_path=path, language="python", content=content, score=0.5)


MEANING = [piece(f"m{i}", f"m{i}.py") for i in range(8)]


def ids(results):
    return [r.chunk_id for r in results]


def test_what_counts_as_a_name():
    for question, names in {
        "Where is mark_done used?": ["mark_done"], "What does `_will_roll` check?": ["_will_roll"], "what is MAX_SIZE for": ["MAX_SIZE"],
        "Why does userErrorMessage() call UserError?": ["userErrorMessage", "UserError"], "mark_done or mark_done?": ["mark_done"],
        "How does the save button work?": [], "What is a Session?": [], "How does GitHub sign-in work in TypeScript?": [],
        "What is __ or _ or 1_000?": [], "Fix a_b c_d e_f g_h": [], "": [],      # four names: pasted code
    }.items():
        assert code_names(question) == names, question


def test_a_very_long_word_takes_no_time():
    start = time.perf_counter()
    assert code_names("a" * 200_000) == code_names("a_" * 100_000) == []
    assert time.perf_counter() - start < 1


def test_only_the_whole_name_counts():
    assert holds("x = mark_done(1)", "mark_done") and holds("mark_done", "mark_done")
    assert not holds("remark_done()", "mark_done") and not holds("mark_done_all()", "mark_done") and not holds("MARK_DONE", "mark_done")


def test_without_a_match_nothing_changes():
    assert names_first([], MEANING, 8) == MEANING


def test_every_file_comes_before_the_second_piece_of_one():
    exact = [piece("a1", "a.py", "1"), piece("a2", "a.py", "2"), piece("a3", "a.py", "3"), piece("b1", "b.py", "4"), piece("c1", "c.py", "5"),
             piece("d1", "d.py", "6")]
    found = names_first(exact, MEANING, 8)
    assert ids(found) == ["a1", "b1", "c1", "d1", "a2", "m0"] and EXACT_PIECES == 5
    assert ids(names_first(exact[:1], MEANING, 8)) == ["a1", "m0", "m1", "m2", "m3", "m4"]


@pytest.mark.parametrize("imported", [
    "from store import mark_done", "from store import (\n    load,\n    mark_done,\n)", "import mark_done", "import { load, mark_done } from './store';",
    "import {\n  load,\n  mark_done,\n} from './store';", "import type { mark_done } from './store'"])
def test_a_use_comes_before_an_import(imported):
    """Seen on 2026-12-31: search brought the imports of one_at_a_time, and the answer said that two files never call it."""
    only = piece("import", "a.py", imported)
    use, elsewhere = piece("use", "a.py", f"{imported}\n\nx = mark_done(1)"), piece("other", "b.py", imported)
    assert ids(holding([only, elsewhere, use, piece("no", "c.py", "x")], "mark_done")) == ["use", "other"]
    assert ids(holding([only], "mark_done")) == ["import"]          # better than nothing: the file does have to do with it


def test_a_definition_is_not_an_import():
    for code in ("def mark_done(): pass", "x = mark_done", "important = mark_done", "# from here, import mark_done"):
        assert ids(holding([piece("i", "a.py", "import mark_done"), piece("d", "a.py", code)], "mark_done")) == ["d"], code


def test_nothing_comes_twice():
    whole = piece("whole", "a.py", "import os\ndef f(): pass")
    function = piece("f", "a.py", "def f(): pass")
    assert ids(names_first([whole, function, function], [function, *MEANING], 8)) == ["f", "m0", "m1", "m2", "m3", "m4"]


@pytest.fixture
def index(monkeypatch):
    """`retrieve` on made-up answers from the search database. `asked` lists the exact names that were looked up."""
    asked = []

    def hit(id, path, content):
        return {"id": id, "score": 0.5, "payload": {"chunk_id": id, "file_path": path, "language": "python", "content": content}}
    monkeypatch.setattr(R, "embed_text", lambda text, **k: [0.1])
    monkeypatch.setattr(R, "search", lambda vector, collection_name, limit: [hit(f"m{i}", f"m{i}.py", "x") for i in range(limit)])
    monkeypatch.setattr(R, "search_holding", lambda name, vector, collection_name: asked.append(name) or [
        hit("wrong", "w.py", "mark all as done"), hit("right", "r.py", "mark_done(1)")])
    return asked


def test_the_search_uses_it(index):
    assert ids(R.retrieve("Where is mark_done used?", collection_name="c")) == ["right", "m0", "m1", "m2", "m3", "m4"] and index == ["mark_done"]
    assert len(R.retrieve("How are todos finished?", collection_name="c")) == 8 and index == ["mark_done"]


def test_the_ordinary_search_answers_when_the_exact_one_fails(index, monkeypatch):
    def down(*a, **k):
        raise RuntimeError("no index")
    monkeypatch.setattr(R, "search_holding", down)
    assert ids(R.retrieve("Where is mark_done used?", collection_name="c")) == [f"m{i}" for i in range(8)]


def test_an_older_collection_gets_the_index_it_needs(monkeypatch):
    class Client:
        indexed = 0

        def query_points(self, **kw):
            if not self.indexed:
                raise RuntimeError("Index required but not found for content")
            return type("Found", (), {"points": []})()

        def create_payload_index(self, collection_name, field_name, **kw):
            assert (collection_name, field_name) == ("c", "content")
            self.indexed += 1
    client = Client()
    monkeypatch.setattr(V, "client", client)
    assert V.search_holding("mark_done", [0.1], "c") == V.search_holding("mark_done", [0.1], "c") == [] and client.indexed == 1
