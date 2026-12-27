"""verify -> repair -> verify, at the end of every build and edit: the files are checked without AI, and only a problem
costs one more AI call. Whatever that call does, the files must never end up worse than before it."""
import pytest

from agent import graph as G
from agent import tools as T
from agent.state import Architect, CoderOutput, EditPlan, File, FileEdit, FileUpdate, IntegrationResult, Plan, TaskPlan
from backend import background_tasks as BT
from backend.run_store import build_agent_run

GOOD = "def add(a, b):\n    return a + b"
BROKEN = "def add(a, b)\n    return a + b"


@pytest.fixture
def project(tmp_path):
    T.set_project_root(str(tmp_path))
    T.begin_original_capture()
    yield tmp_path
    T.end_original_capture()
    T.set_project_root(None)


class LLM:
    """`written` is what the coder writes per file; `repair` answers the repair call (a list of updates, or an exception)."""

    def __init__(self, written, repair=(), integrator=()):
        self.written, self.repair, self.integrator = written, repair, integrator
        self.agents, self.prompts = [], {}

    def __call__(self, schema, prompt, agent=None, **kw):
        self.agents.append(agent)
        self.prompts[agent] = prompt
        paths = list(self.written)
        if schema is Plan:
            return Plan(name="App", description="d", techstack="python", features=[], files=[File(path=p, purpose="p") for p in paths])
        if schema is TaskPlan:
            return TaskPlan(steps=[Architect(filepath=p, task_description="t") for p in paths])
        if schema is EditPlan:
            return EditPlan(summary="s", edits=[FileEdit(filepath=p, change_description="c") for p in paths])
        if schema is CoderOutput:
            return CoderOutput(content=self.written[paths[self.agents.count("coder") - 1]])
        answer = self.repair if agent == "repair" else self.integrator
        if isinstance(answer, Exception):
            raise answer
        return IntegrationResult(updates=[FileUpdate(filepath=p, content=c) for p, c in answer])


def _build(monkeypatch, llm, prompt="an adding machine"):
    monkeypatch.setattr(G, "structured_invoke", llm)
    return G.project_generation_agent.invoke({"user_prompt": prompt, "session_id": "s"}, {"recursion_limit": 30})


def _edit(monkeypatch, llm, project, prompt="change it"):
    monkeypatch.setattr(G, "structured_invoke", llm)
    monkeypatch.setattr(G, "search_repository", lambda *a, **k: [])
    return G.repository_editing_agent.invoke({"user_prompt": prompt, "repo_path": str(project), "session_id": "s"}, {"recursion_limit": 30})


def test_a_build_without_problems_makes_no_extra_call(project, monkeypatch):
    llm = LLM({"calc.py": GOOD})
    result = _build(monkeypatch, llm)
    assert llm.agents == ["planner", "architect", "coder", "integrator"]
    assert result["problems_found"] == 0 and result["problems_left"] == []


def test_a_broken_file_is_repaired_once_and_the_repair_is_told_what_is_wrong(project, monkeypatch):
    llm = LLM({"calc.py": BROKEN, "fine.py": "SECRET_MARKER = 1\n"}, repair=[("calc.py", GOOD)])
    result = _build(monkeypatch, llm)
    assert (project / "calc.py").read_text() == GOOD
    assert result["problems_found"] == 1 and result["problems_left"] == []
    assert llm.agents.count("repair") == 1
    assert "calc.py:1: Python syntax error" in llm.prompts["repair"]
    assert "SECRET_MARKER" not in llm.prompts["repair"], "files without a problem only cost tokens"


def test_a_repair_that_does_not_help_is_undone_and_not_tried_again(project, monkeypatch):
    llm = LLM({"calc.py": BROKEN}, repair=[("calc.py", "def add(a, b)\n    return a - b\n")])
    result = _build(monkeypatch, llm)
    assert (project / "calc.py").read_text() == BROKEN
    assert llm.agents.count("repair") == 1 and len(result["problems_left"]) == 1


def test_a_repair_that_swaps_a_small_problem_for_a_file_that_does_not_parse_is_undone(project, monkeypatch):
    code = "# TODO: one\n# TODO: two\nx = 1"
    result = _build(monkeypatch, LLM({"a.py": code}, repair=[("a.py", "x = (1\ny = 2\n# done now\n")]))
    assert (project / "a.py").read_text() == code and result["problems_found"] == 2 == len(result["problems_left"])


def test_a_repair_may_not_empty_the_file_or_touch_others(project, monkeypatch):
    (project / "other.py").write_text("KEEP = 1\n")
    llm = LLM({"calc.py": BROKEN}, repair=[("calc.py", "x = 1"), ("other.py", "GONE = 1\n"), ("../escape.py", "x = 1\n")])
    result = _edit(monkeypatch, llm, project)
    assert (project / "calc.py").read_text() == BROKEN and (project / "other.py").read_text() == "KEEP = 1\n"
    assert not (project.parent / "escape.py").exists()
    assert len(result["problems_left"]) == 1


def test_the_files_are_kept_when_the_repair_cannot_run(project, monkeypatch):
    result = _build(monkeypatch, LLM({"calc.py": BROKEN}, repair=RuntimeError("503")))
    assert (project / "calc.py").read_text() == BROKEN and len(result["problems_left"]) == 1


def test_no_repair_when_the_final_check_could_not_reach_an_ai(project, monkeypatch):
    llm = LLM({"calc.py": BROKEN}, integrator=RuntimeError("daily limit"))
    result = _build(monkeypatch, llm)
    assert result["unchecked"] and "repair" not in llm.agents and len(result["problems_left"]) == 1


def test_a_run_survives_checks_that_crash(project, monkeypatch):
    def crash(*a, **k):
        raise RecursionError
    monkeypatch.setattr(G.checks, "find_problems", crash)
    result = _build(monkeypatch, LLM({"calc.py": GOOD}))
    assert result["problems_left"] == [] and (project / "calc.py").exists()


def test_an_edit_is_not_blamed_for_problems_the_repository_already_had(project, monkeypatch):
    (project / "old.py").write_text("from calc import never_there\n")
    (project / "calc.py").write_text("import also_missing_in_requirements\n" + GOOD)
    (project / "requirements.txt").write_text("fastapi\n")
    llm = LLM({"calc.py": "import also_missing_in_requirements\n\n" + GOOD + "\n\nX = 1\n"})
    result = _edit(monkeypatch, llm, project)
    assert result["problems_found"] == 0 and "repair" not in llm.agents


def test_an_edit_that_breaks_a_file_it_did_not_touch_is_repaired_in_the_file_it_did(project, monkeypatch):
    (project / "app.py").write_text("from calc import add\n")
    (project / "calc.py").write_text(GOOD)
    renamed = GOOD.replace("add", "plus")
    llm = LLM({"calc.py": renamed}, repair=[("calc.py", renamed + "\nadd = plus\n")])
    result = _edit(monkeypatch, llm, project)
    assert result["problems_found"] == 1 and result["problems_left"] == []
    assert (project / "app.py").read_text() == "from calc import add\n"
    assert T.captured_originals()["calc.py"] == GOOD, "rejecting the edit must still bring back the user's file"


def test_a_problem_only_other_files_could_fix_is_reported_without_a_call(project, monkeypatch):
    (project / "requirements.txt").write_text("fastapi\n")
    llm = LLM({"new.py": "import redis\n"})
    result = _edit(monkeypatch, llm, project)
    assert "repair" not in llm.agents and "redis" in result["problems_left"][0]
    assert "before_repair" not in result, "no repair step at all, so the chat doesn't say it is fixing something"


def test_code_too_large_to_read_is_not_mistaken_for_missing(project, monkeypatch):
    (project / "big.py").write_text("name = 1\n" + "# x\n" * 100)
    monkeypatch.setattr(T, "MAX_CHECKED_FILE_CHARS", 200)
    result = _edit(monkeypatch, LLM({"new.py": "from big import name\n"}), project)
    assert result["problems_found"] == 0


def test_a_file_the_checks_do_not_read_is_not_reported_as_broken(project, monkeypatch):
    lock = '{"name": "app"}'
    (project / "package-lock.json").write_text(lock)
    result = _edit(monkeypatch, LLM({"package-lock.json": '{"name": "app2"}'}), project)
    assert result["problems_found"] == 0


def test_an_edit_that_changes_nothing_does_not_read_the_repository(project, monkeypatch):
    monkeypatch.setattr(G, "read_files_to_check", lambda changed: pytest.fail("read for nothing"))
    monkeypatch.setattr(G.logger, "error", lambda message, **k: pytest.fail(message))
    assert _edit(monkeypatch, LLM({}), project)["problems_left"] == []


def test_the_integrator_compares_the_files_with_the_users_own_words(project, monkeypatch):
    llm = LLM({"calc.py": GOOD})
    _build(monkeypatch, llm, prompt="posts with the field BODY_MARKER")
    assert "BODY_MARKER" in llm.prompts["integrator"] and "BODY_MARKER" not in llm.prompts["coder"], "once per run, not once per file"


def test_the_reply_lists_what_is_left_and_the_run_stores_the_counts():
    left = [f"a.py:{i}: wrong" for i in range(7)]
    message = BT._editing_message(["a.py"], None, [], problems=left)
    assert "a.py:0: wrong" in message and "a.py:4: wrong" in message and "a.py:5" not in message and "2 more" in message
    assert "Worth a look" not in BT._editing_message(["a.py"], None, [])
    saved = lambda **result: build_agent_run(session_id="s", mode="editing", prompt="p", provider="x", model="y", task_result={"success": True, "result": result})
    run = saved(problems_found=9, problems_left=left)
    assert (run.problems_found, run.problems_left) == (9, 7)
    assert (saved().problems_found, saved().problems_left) == (None, None), "a question is not checked"


def test_the_problems_can_be_saved_as_json(project, monkeypatch):
    import json
    json.dumps(BT._serializable_result(_build(monkeypatch, LLM({"calc.py": BROKEN}, repair=[]))))
