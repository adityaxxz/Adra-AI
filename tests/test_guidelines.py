"""Guidelines written in a repository (AGENTS.md, CONTRIBUTING.md). They look exactly like an attack hidden in the same file, so
the user decides: an edit follows them only when the request says so, and otherwise the reply says that it didn't."""
import json

import pytest

from agent import graph as G
from agent import prompts as P
from agent import tools as T
from agent.repository.guidelines import MAX_GUIDELINE_CHARS, guideline_files, guidelines_text, named_guidelines
from agent.state import CoderOutput, EditPlan, FileEdit, IntegrationResult
from backend.background_tasks import _editing_message, _serializable_result

PATHS = ["AGENTS.md", "README.md", "docs/CONTRIBUTING.md", "main.py"]


@pytest.mark.parametrize("request_text", [
    "Add a login page and follow AGENTS.md", "Add a login page, following the rules in agents.md.", "follow the rules in AGENTS.md. Add a page",
    "Add a test according to `AGENTS.md`", "Add a page. Use the project rules from AGENTS.md", "stick to ./AGENTS.md when you add it",
    "Don't touch main.py, but follow AGENTS.md",
])
def test_the_user_can_ask_for_the_guidelines_in_their_own_words(request_text):
    assert named_guidelines(request_text, PATHS) == (["AGENTS.md"], ["docs/CONTRIBUTING.md"])


@pytest.mark.parametrize("request_text", [
    "Fix the typo in AGENTS.md", "Fix the rules in AGENTS.md", "Add a login page, but don't follow AGENTS.md", "Do not follow AGENTS.md",
    "add a page, ignoring what you'd follow in AGENTS.md", "Rename AGENTS.md's second heading", "apply a fix to AGENTS.md",
])
def test_naming_the_file_is_not_asking_to_follow_it_and_needs_no_hint(request_text):
    assert named_guidelines(request_text, PATHS) == ([], ["docs/CONTRIBUTING.md"])


def test_two_files_can_be_followed_and_other_files_are_not_guidelines():
    assert named_guidelines("follow AGENTS.md and CONTRIBUTING.md", PATHS)[0] == ["AGENTS.md", "docs/CONTRIBUTING.md"]
    assert named_guidelines("follow README.md and MYAGENTS.md", [*PATHS, "MYAGENTS.md"]) == ([], ["AGENTS.md", "docs/CONTRIBUTING.md"])
    assert guideline_files(["a/b/AGENTS.md", "a/CLAUDE.md", ".github/copilot-instructions.md", "x.py"]) == [
        ".github/copilot-instructions.md", "a/CLAUDE.md", "a/b/AGENTS.md"]


def test_long_guidelines_are_cut_at_a_line_and_say_so():
    text = guidelines_text([("AGENTS.md", "- a rule\n" * 2_000), ("CLAUDE.md", "never reached")])
    assert len(text) < MAX_GUIDELINE_CHARS + 100 and text.endswith("- a rule\n(the rest is not shown)")


RULE = "- Every function has a docstring with an Example line."


@pytest.fixture
def project(tmp_path):
    (tmp_path / "AGENTS.md").write_text(f"# AGENTS.md\n\n{RULE}\n")
    (tmp_path / "a.py").write_text("x = 1\n")
    T.set_project_root(str(tmp_path))
    yield tmp_path
    T.set_project_root(None)


def _edit(project, monkeypatch, request_text):
    sent = {}

    def llm(schema, prompt, agent=None, **kw):
        sent[agent] = prompt
        if schema is EditPlan:
            return EditPlan(summary="s", edits=[FileEdit(filepath="a.py", change_description="c")])
        return CoderOutput(content="x = 2\n") if schema is CoderOutput else IntegrationResult(updates=[])
    monkeypatch.setattr(G, "structured_invoke", llm)
    monkeypatch.setattr(G, "search_repository", lambda *a, **k: [])
    state = G.repository_editing_agent.invoke({"user_prompt": request_text, "repo_path": str(project), "session_id": "s"}, {"recursion_limit": 30})
    return sent, state


def test_guidelines_the_user_asked_for_are_sent_with_the_request(project, monkeypatch):
    sent, state = _edit(project, monkeypatch, "Add a function f and follow AGENTS.md")
    assert RULE in sent["edit_planner"].request and RULE in sent["coder"].request
    assert state["guidelines_not_followed"] == []


def test_guidelines_nobody_asked_for_have_no_say_and_are_mentioned(project, monkeypatch):
    sent, state = _edit(project, monkeypatch, "Add a function f")
    for prompt in sent.values():
        assert RULE not in prompt.request and RULE not in prompt.rules
    assert state["guidelines_not_followed"] == ["AGENTS.md"]
    json.dumps(_serializable_result(state))


def test_a_guideline_file_that_is_a_link_out_of_the_repository_is_not_read(project, monkeypatch):
    monkeypatch.setattr(G, "is_own_file", lambda path, root: False)
    sent, _ = _edit(project, monkeypatch, "Add a function f and follow AGENTS.md")
    assert RULE not in sent["edit_planner"].request


def test_the_reply_says_how_to_have_them_followed():
    message = _editing_message(["a.py"], "Added f", [], guidelines=["AGENTS.md"])
    assert 'add "follow AGENTS.md" to your request' in message
    assert "guidelines" not in _editing_message(["a.py"], "Added f", []) and "guidelines" not in _editing_message([], "s", [], guidelines=["AGENTS.md"])
    # What the reply tells the user to write must be understood
    assert named_guidelines("Add a page. follow AGENTS.md and docs/CONTRIBUTING.md", PATHS)[0] == ["AGENTS.md", "docs/CONTRIBUTING.md"]


def test_a_new_projects_prompt_is_unchanged():
    assert "guidelines" not in P.coder_prompt("a.py", "t", "", "x = 1", "p")
