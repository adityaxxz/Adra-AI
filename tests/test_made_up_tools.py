"""Files go to the AI as if a tool had returned them (SplitPrompt), so on a larger repository it sometimes calls a tool of its own making
to read more. Groq refuses such a reply. Live since 2026-12-29 and seen on 2026-12-31: 5 of 8 requests on larger repositories failed, each
after sending the same request 5 times."""
import pytest

import agent.llm_client as L
from agent import observability as O
from agent.prompts import SplitPrompt, edit_planner_prompt, explainer_prompt
from tests.test_llm_backup import ASK, BUSY, FakeModel, ProviderError, models  # noqa: F401 - `models` is a fixture

MADE_UP = ProviderError(400, "{'error': {'message': 'Tool choice is none, but model called a tool', 'type': 'invalid_request_error', "
                             "'code': 'tool_use_failed', 'failed_generation': '{\"name\": \"repo_browser.search\"}'}}")
PROMPT = SplitPrompt("RULES", "REQUEST", "FILES")


class Recorder(FakeModel):
    def invoke(self, prompt, config=None):
        self.__dict__.setdefault("sent", []).append(prompt)
        return super().invoke(prompt, config)


@pytest.mark.parametrize("kind", ASK)
def test_it_is_told_that_there_is_nothing_more_and_asked_again(models, kind):  # noqa: F811
    groq, gemini = Recorder(MADE_UP, "from groq"), FakeModel("from gemini")
    models(groq, gemini)
    assert ASK[kind](PROMPT) == "from groq" and gemini.asked == 0
    first, second = groq.sent
    assert [m.type for m in first] == ["system", "human", "ai", "tool"]
    assert second[:4] == first and [m.type for m in second[4:]] == ["ai", "tool"]     # rules, request and files stay as they were
    assert second[4].tool_calls[0]["id"] == second[5].tool_call_id != first[3].tool_call_id
    assert "repo_browser" not in str(second)                                       # what it made up isn't repeated to it


@pytest.mark.parametrize("kind", ASK)
def test_the_backup_answers_if_it_does_it_again(models, kind):  # noqa: F811
    groq, gemini = FakeModel(MADE_UP), FakeModel("from gemini")
    models(groq, gemini)
    assert ASK[kind](PROMPT) == "from gemini" and groq.asked == 2


def test_without_a_backup_it_fails_after_two_requests_not_five(models, monkeypatch):  # noqa: F811
    groq = FakeModel(MADE_UP)
    models(groq, None)
    monkeypatch.setattr(L, "BACKUP_MODEL", "off")
    with pytest.raises(ProviderError, match="called a tool"):
        ASK["text"](PROMPT)
    assert groq.asked == 2


def test_a_prompt_without_files_has_nothing_to_be_told(models):  # noqa: F811
    groq, gemini = FakeModel(MADE_UP), FakeModel("from gemini")
    models(groq, gemini)
    assert ASK["text"]("a plain prompt") == "from gemini" and groq.asked == 1


def test_it_counts_as_a_retry(models):  # noqa: F811
    models(FakeModel(MADE_UP, "from groq"), None)
    run = O.start_run("s")
    ASK["text"](PROMPT)
    assert run.retries == 1


def test_only_questions_say_that_there_are_no_other_files():
    """It keeps the model from looking for more. For edits it let one more planted order through, so they stay as measured."""
    question, edit = explainer_prompt("Where is x?", "[]"), edit_planner_prompt("Add x", "a.py", "code")
    assert L._messages(question, "groq")[3].content.startswith("These are all the files there are.\n")
    assert "all the files" not in L._messages(edit, "groq")[3].content
    assert [L._messages(p, "groq")[2].tool_calls[0]["name"] for p in (question, edit)] == ["attached_files", "read_repository"]


def test_other_errors_are_not_taken_for_it():
    assert L._called_a_tool(MADE_UP)
    assert not L._called_a_tool(BUSY) and not L._called_a_tool(ProviderError(400, "json_validate_failed"))
