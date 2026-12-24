"""Gemini takes over when Groq can't take a request: it is too large, the day's limit is used up, or Groq is down."""
import pytest
from pydantic import BaseModel

import agent.graph as G
import agent.llm_client as L
from agent import observability as O
from agent.state import Architect, CoderState, TaskPlan
from agent.tools import set_project_root
from backend.background_tasks import UNCHECKED, _editing_message, _user_message
from backend.run_store import build_agent_run


class Out(BaseModel):
    value: str


class ProviderError(Exception):
    def __init__(self, status_code, message):
        super().__init__(f"Error code: {status_code} - {message}")
        self.status_code = status_code


TOO_LARGE = ProviderError(413, "Request too large for model `openai/gpt-oss-120b` on tokens per minute (TPM): Limit 8000, Requested 21072")
DAY_USED_UP = ProviderError(429, "Rate limit reached on requests per day (RPD): Limit 100. Please try again in 14m24s.")
DOWN = ProviderError(503, "Service unavailable")
BUSY = ProviderError(503, "UNAVAILABLE. This model is currently experiencing high demand.")


class FakeModel:
    """Answers with the given replies in turn (the last one for ever), for both kinds of call."""

    def __init__(self, *replies):
        self.replies, self.asked = list(replies), 0

    def with_structured_output(self, schema, **kwargs):
        self.structured = True
        return self

    def invoke(self, prompt, config=None):
        self.asked += 1
        reply = self.replies.pop(0) if len(self.replies) > 1 else self.replies[0]
        if isinstance(reply, Exception):
            raise reply
        return {"raw": None, "parsed": Out(value=reply), "parsing_error": None} if getattr(self, "structured", False) else type("R", (), {"content": reply})()


@pytest.fixture
def models(monkeypatch):
    """models(groq, gemini) puts the two in place. Waiting is recorded, not done."""
    waits = []
    monkeypatch.setattr(L.time, "sleep", waits.append)
    monkeypatch.setattr(L, "BACKUP_MODEL", "gemini-test")
    monkeypatch.setattr(L, "_primary_rests_until", 0.0)

    def put(groq, gemini):
        monkeypatch.setattr(L, "llm", groq)
        monkeypatch.setattr(L, "_backup_llm", gemini)
        return waits
    yield put
    O.current_run.set(None)


ASK = {"structured": lambda prompt="p": L.structured_invoke(Out, prompt).value, "text": lambda prompt="p": L.simple_invoke(prompt)}


@pytest.mark.parametrize("kind", ASK)
@pytest.mark.parametrize("refusal", [TOO_LARGE, DAY_USED_UP, DOWN], ids=["too large", "day used up", "down"])
def test_gemini_answers_when_groq_cannot(models, kind, refusal):
    groq, gemini = FakeModel(refusal), FakeModel("from gemini")
    models(groq, gemini)
    assert ASK[kind]() == "from gemini" and gemini.asked == 1
    if refusal is TOO_LARGE:
        assert groq.asked == 1, "sending it again can't help, and each try uses up a request"


@pytest.mark.parametrize("kind", ASK)
def test_groq_is_used_whenever_it_can_be(models, kind):
    groq, gemini = FakeModel("from groq"), FakeModel("from gemini")
    models(groq, gemini)
    assert ASK[kind]() == "from groq" and gemini.asked == 0


def test_a_prompt_known_to_be_too_large_goes_straight_to_gemini(models):
    groq, gemini = FakeModel("from groq"), FakeModel("from gemini")
    models(groq, gemini)
    assert ASK["text"]("x = compute(a, b)\n" * 3000) == "from gemini" and groq.asked == 0


def test_after_the_days_limit_groq_is_left_alone_for_a_while(models, monkeypatch):
    groq, gemini = FakeModel(DAY_USED_UP), FakeModel("from gemini")
    models(groq, gemini)
    assert [ASK["text"]() for _ in range(5)] == ["from gemini"] * 5 and groq.asked == 1
    monkeypatch.setattr(L, "_primary_rests_until", 0.0)      # its wait is over
    monkeypatch.setattr(L, "llm", FakeModel("from groq"))
    assert ASK["text"]() == "from groq"


def test_a_wrong_answer_is_not_a_reason_to_switch(models):
    groq, gemini = FakeModel(ValueError("bad json")), FakeModel("from gemini")
    models(groq, gemini)
    with pytest.raises(ValueError):
        ASK["structured"]()
    assert groq.asked == L.MAX_RETRIES and gemini.asked == 0


def test_a_busy_gemini_is_tried_again(models):
    gemini = FakeModel(BUSY, BUSY, "from gemini")
    waits = models(FakeModel(DAY_USED_UP), gemini)
    assert ASK["text"]() == "from gemini" and gemini.asked == 3
    assert [w for w in waits if w in L.BACKUP_BUSY_WAITS_SEC] == list(L.BACKUP_BUSY_WAITS_SEC[:2])


def test_when_both_fail_the_user_hears_about_groqs_limit(models):
    models(FakeModel(DAY_USED_UP), FakeModel(BUSY))
    with pytest.raises(ProviderError) as failed:
        ASK["text"]()
    assert failed.value is DAY_USED_UP and "today's AI usage limit" in _user_message(failed.value)


def test_without_a_backup_nothing_changes(models, monkeypatch):
    gemini = FakeModel("from gemini")
    models(FakeModel(DAY_USED_UP), gemini)
    monkeypatch.setattr(L, "BACKUP_MODEL", "off")
    with pytest.raises(ProviderError):
        ASK["text"]()
    assert gemini.asked == 0


def test_a_run_records_every_model_that_answered(models):
    models(FakeModel("from groq", TOO_LARGE), FakeModel("from gemini"))
    metrics = O.start_run("s")
    ASK["text"](), ASK["text"]()
    run = build_agent_run(session_id="s", mode="editing", prompt="p", task_result={"success": True, "metrics": metrics.snapshot()}, provider="groq", model=L.MODEL_NAME)
    assert run.model == f"{L.MODEL_NAME}, gemini-test" and run.llm_calls == 2


def test_the_files_are_kept_when_the_final_check_cannot_run(monkeypatch, tmp_path):
    (tmp_path / "a.py").write_text("x = 1")
    set_project_root(str(tmp_path))

    def refuses(*args, **kwargs):
        raise DAY_USED_UP
    monkeypatch.setattr(G, "structured_invoke", refuses)
    try:
        plan = TaskPlan(steps=[Architect(filepath="a.py", task_description="x")])
        state = G.integrator_agent({"coder_state": CoderState(task_plan=plan, current_step_idx=1)})
    finally:
        set_project_root(None)
    assert state["unchecked"] is True and state["integration_fixes"] == 0
    assert UNCHECKED in _editing_message(["a.py"], None, [], unchecked=True) and UNCHECKED not in _editing_message(["a.py"], None, [])
