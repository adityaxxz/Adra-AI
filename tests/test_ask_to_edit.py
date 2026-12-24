"""A change asked for in Ask mode: the reply says Ask can't edit files and offers to run it in Edit mode."""
import pytest

import agent.graph as G
from backend import background_tasks as BT


def _ask(monkeypatch, reply, question="change the font in style.css", **state):
    monkeypatch.setattr(G, "search_repository", lambda *a, **k: [type("H", (), dict(file_path="style.css", content="body{}"))()])
    monkeypatch.setattr(G, "simple_invoke", lambda p, **kw: reply)
    return G.question_answering_agent.invoke({"user_prompt": question, "collection_name": "c", "session_id": "s", **state})


@pytest.mark.parametrize("reply", [
    "[EDIT_REQUEST] Change the font family in style.css to Roboto.",
    "  `[EDIT_REQUEST]`\nChange the font family in style.css to Roboto.\n",
    "**[EDIT_REQUEST]:** Change the font family in style.css to Roboto.",
])
def test_a_change_is_offered_as_an_edit(monkeypatch, reply):
    out = _ask(monkeypatch, reply)
    assert out["suggest_edit"] == "change the font in style.css", "a first message is passed on in the user's own words"
    assert "EDIT_REQUEST" not in out["answer"] and "Edit mode" in out["answer"]


def test_after_earlier_messages_the_full_request_is_offered_and_shown(monkeypatch):
    """ "do that" means nothing to Edit, which doesn't see the chat; and the user must see what they are about to run."""
    out = _ask(monkeypatch, "[EDIT_REQUEST] Move the token to a cookie in auth.py", question="ok do that", history="User: ...\nYou: ...")
    assert out["suggest_edit"] == "Move the token to a cookie in auth.py" and "Move the token to a cookie in auth.py" in out["answer"]


def test_a_marker_without_a_request_falls_back_to_the_users_words(monkeypatch):
    assert _ask(monkeypatch, "[EDIT_REQUEST]", question="ok do that", history="User: x\nYou: y")["suggest_edit"] == "ok do that"


def test_ordinary_answers_are_untouched(monkeypatch):
    answer = "Edit style.css. The marker [EDIT_REQUEST] in the middle means nothing."
    out = _ask(monkeypatch, answer, question="how do I change the font?")
    assert out["answer"] == answer and not out.get("suggest_edit")


async def test_the_suggestion_reaches_the_page_and_the_saved_result(monkeypatch):
    sent = []

    async def record(session_id, update):
        sent.append(update)
    monkeypatch.setattr(BT.manager, "broadcast_to_session", record)
    mgr = BT.BackgroundTaskManager(max_workers=1)
    monkeypatch.setattr(mgr, "_run_question_answering_agent", lambda *a: {"answer": "Ask can't.", "suggest_edit": "do it"})
    out = await mgr.execute_question_answering("s", "do it", ".", "c")
    assert out["suggest_edit"] == "do it"                                      # read after a reload
    assert [f["result"]["suggest_edit"] for f in sent if f["type"] == "complete"] == ["do it"]
