"""The search benchmark: an answer key that matches the code, scores that mean what they say, and no embedding made twice."""
from collections import Counter

import numpy as np
import pytest

from agent.repository.models import DEFAULT_RETRIEVAL_K
from evals import search_eval as S

QUESTIONS = S.load_questions()


@pytest.fixture(scope="module")
def parts():
    return {repo: S.pieces(repo) for repo in ("adra", "starlette")}


def test_the_set_is_as_planned():
    assert len(QUESTIONS) == len({q["id"] for q in QUESTIONS}) == len({q["question"] for q in QUESTIONS}) == 50
    assert Counter(q["kind"] for q in QUESTIONS) == {"meaning": 20, "name": 15, "several": 10, "text": 5}
    assert Counter((q["repo"], bool(q.get("held_out"))) for q in QUESTIONS) == {
        ("adra", False): 15, ("adra", True): 10, ("starlette", False): 15, ("starlette", True): 10}
    assert all(len(q["answer"]) > 1 for q in QUESTIONS if q["kind"] == "several")


def test_every_answer_can_be_found(parts):
    """An answer that no piece holds would count against every search, however good."""
    for q in QUESTIONS:
        for path, lines in q["answer"].items():
            holding = [p for p in parts[q["repo"]] if p["path"] == path and any(line in p["content"] for line in lines)]
            assert holding, (q["id"], path)


def test_a_question_about_an_exact_name_says_it_as_the_code_does():
    for q in QUESTIONS:
        if q["kind"] == "name":
            code = "\n".join(S.repo_files(q["repo"]).values())
            assert any(word.strip("?,.") in code and ("_" in word or word.strip("?") != word.lower()) for word in q["question"].split()[1:]), q["id"]


def test_the_scores():
    q = {"answer": {"a.py": ["def one"], "b.py": ["def two", "two()"]}}

    def score(*found):
        return S.score(q, [{"path": p, "content": c} for p, c in found])
    perfect = score(("a.py", "def one(): pass"), ("b.py", "x = two()"))
    assert (perfect["recall"], perfect["all_files"], perfect["right_part"], perfect["mrr"], perfect["missed"]) == (1, True, 1, 1, [])
    wrong_part = score(("c.py", "def one"), ("a.py", "import os"))
    assert (wrong_part["recall"], wrong_part["all_files"], wrong_part["right_part"], wrong_part["mrr"]) == (0.5, False, 0, 0.5)
    assert wrong_part["missed"] == ["b.py"] and score(("c.py", ""))["recall"] == 0


def test_a_named_file_is_read_in_full_once():
    files = {"a.py": "def one(): pass\ndef two(): pass", "b.py": "x = 1"}
    found = [{"path": "a.py", "content": "def two(): pass"}, {"path": "b.py", "content": "x = 1"}]
    assert S.as_ask_reads("What is in a.py?", files, found) == [{"path": "a.py", "content": files["a.py"]}, found[1]]
    assert S.as_ask_reads("What is x?", files, found) == found


def test_embeddings_are_made_once_and_the_best_pieces_come_first(tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(S, "SECONDS_APART", 0)
    made = []

    def embed(text, *, task_type):
        """Made up: how often each letter occurs, so that similar texts are near each other."""
        made.append((task_type, text))
        return [text.lower().count(c) + 0.01 for c in "abcdefghijklmnopqrstuvwxyz_"]
    questions = [q for q in QUESTIONS if q["repo"] == "starlette"]
    first = S.run(questions, S.Embeddings(tmp_path / "v.sqlite", embed), k=DEFAULT_RETRIEVAL_K)
    assert len(made) == len(set(made)) and {t for t, _ in made} == {"RETRIEVAL_DOCUMENT", "RETRIEVAL_QUERY"}
    again = S.Embeddings(tmp_path / "v.sqlite", lambda *a, **k: pytest.fail("made again"))
    assert S.run(questions, again, k=DEFAULT_RETRIEVAL_K) == first and again.made == 0
    result = S.summary(first)
    assert result["search"]["all"]["questions"] == 25 and result["search"]["held out"]["questions"] == 10

    vectors = np.array([[1, 0], [0.6, 0.8], [0, 1]], dtype=np.float32)
    assert S.search(np.array([0.7, 0.7], dtype=np.float32), vectors, 2) == [1, 0]
