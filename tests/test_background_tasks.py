import json

from agent.state import Architect, CoderState, Plan, TaskPlan
from backend import background_tasks as BT


def _coder_state(*paths):
    tp = TaskPlan(steps=[Architect(filepath=p, task_description="t") for p in paths])
    tp.plan = Plan(name="n", description="d", techstack="py", features=[], files=[])
    return CoderState(task_plan=tp, current_step_idx=len(paths))


def test_serializable_result_strips_pydantic_state_so_the_json_column_accepts_it():
    graph_state = {
        "user_prompt": "x", "session_id": "s", "repo_path": "r", "collection_name": "c",
        "retrieved_context": "lots of retrieved code",
        "plan": Plan(name="n", description="d", techstack="py", features=[], files=[]),
        "task_plan": _coder_state("a.py").task_plan,
        "coder_state": _coder_state("a.py"),
        "integration_fixes": 2, "status": "DONE",
    }
    json.dumps({"success": True, "result": BT._serializable_result(graph_state)})  # must not raise
    safe = BT._serializable_result(graph_state)
    assert safe["integration_fixes"] == 2 and safe["session_id"] == "s"
    assert not {"plan", "task_plan", "coder_state", "retrieved_context"} & set(safe)


def test_serializable_result_tolerates_non_dicts():
    assert BT._serializable_result(None) == {}


def test_collect_edited_files_reads_the_files_the_coder_wrote(tmp_path):
    (tmp_path / "src").mkdir()
    (tmp_path / "main.py").write_text("edited main", encoding="utf-8")
    (tmp_path / "src" / "app.py").write_text("edited app", encoding="utf-8")
    (tmp_path / "untouched.py").write_text("old", encoding="utf-8")

    mgr = BT.BackgroundTaskManager(max_workers=1)
    edited = mgr._collect_edited_files({"coder_state": _coder_state("main.py", "src/app.py")}, str(tmp_path))
    assert edited == {"main.py": "edited main", "src/app.py": "edited app"}


def test_collect_edited_files_is_empty_when_state_was_lost(tmp_path):
    # the pre-fix symptom: the final graph state had no coder_state at all
    mgr = BT.BackgroundTaskManager(max_workers=1)
    assert mgr._collect_edited_files({"integration_fixes": 0}, str(tmp_path)) == {}


# --------------------------------------------------- editing run: review payload, rollback, per-run root

def test_only_changed_drops_files_the_run_rewrote_to_what_they_already_held():
    edited = {"same.py": "x", "changed.py": "new", "created.py": "", "unknown.py": "y"}
    originals = {"same.py": "x", "changed.py": "old", "created.py": None}
    assert BT._only_changed(edited, originals) == {"changed.py": "new", "created.py": "", "unknown.py": "y"}


def test_editing_message_reports_what_changed_what_the_planner_said_and_what_was_skipped():
    assert BT._editing_message(["a.py", "b.py"], None, []) == "✅ Done! Edited 2 file(s): a.py, b.py"
    msg = BT._editing_message([], "That's a question, so nothing to change.", [])
    assert msg == "No files were changed.\n\nThat's a question, so nothing to change."
    assert "Skipped (binary or too large to edit safely): logo.png" in BT._editing_message(["a.py"], "s", ["logo.png"])


class _FakeAgent:
    def __init__(self, behaviour):
        self.behaviour = behaviour
        self.root_seen = None

    def invoke(self, state, config):
        from agent import tools as T
        self.root_seen = T.get_project_root()
        return self.behaviour(T)


def _run_editing_worker(monkeypatch, repo, behaviour):
    mgr = BT.BackgroundTaskManager(max_workers=1)
    agent = _FakeAgent(behaviour)
    monkeypatch.setattr(BT, "repository_editing_agent", agent)
    return mgr, agent


def test_a_failed_editing_run_rolls_back_the_files_it_had_already_written(tmp_path, monkeypatch):
    # Production gap: a run dying after the first of several writes left the repo half-edited, unreported.
    import pytest
    (tmp_path / "a.py").write_text("original")

    def behaviour(T):
        T.write_file.invoke({"path": "a.py", "content": "half done"})
        T.write_file.invoke({"path": "pkg/new.py", "content": "x"})
        raise RuntimeError("429 quota exceeded")

    mgr, _ = _run_editing_worker(monkeypatch, tmp_path, behaviour)
    with pytest.raises(RuntimeError):
        mgr._run_repository_editing_agent("edit", str(tmp_path), "c", 10, "sess")
    assert (tmp_path / "a.py").read_text() == "original"
    assert not (tmp_path / "pkg").exists()


def test_the_editing_worker_uses_its_own_root_and_returns_the_originals(tmp_path, monkeypatch):
    from agent import tools as T
    (tmp_path / "a.py").write_text("old")
    mgr, agent = _run_editing_worker(
        monkeypatch, tmp_path,
        lambda T: T.write_file.invoke({"path": "a.py", "content": "new"}) and {"coder_state": None},
    )
    result = mgr._run_repository_editing_agent("edit", str(tmp_path), "c", 10, "sess")
    assert agent.root_seen == tmp_path.resolve()
    assert result["_original_files"] == {"a.py": "old"}
    assert T.get_project_root() == T.DEFAULT_PROJECT_ROOT, "the worker leaked its root into the pool thread"


# ------------------------------------------------------------- what the chat shows

def test_failures_reach_the_user_as_the_kind_of_problem_not_the_raw_error():
    daily = RuntimeError("429 RESOURCE_EXHAUSTED: Quota exceeded for metric GenerateRequestsPerDay, limit: 20")
    rate = RuntimeError("Error code: 429 - Rate limit reached for model gpt-oss-120b. Please try again in 3.98s.")
    busy = RuntimeError("503 UNAVAILABLE. The model is overloaded. Please try again later.")
    other = ValueError("Structured output parsing failed for EditPlan: ...")

    assert BT._user_message(daily, editing=True) == "We've hit today's AI usage limit. Please try again later. No files were changed."
    assert BT._user_message(rate, editing=True).startswith("Adra-AI is getting a lot of requests right now.")
    assert BT._user_message(busy, editing=False) == "Adra-AI is getting a lot of requests right now. Please try again in a minute."
    assert BT._user_message(other, editing=True) == (
        "Something went wrong while making these changes. Please try again. No files were changed.")
    assert BT._user_message(other, editing=False) == "Something went wrong while answering your question. Please try again."


class _Frames:
    """Records what the backend sends over the WebSocket."""
    def __init__(self, monkeypatch):
        from backend import websocket_manager as W
        self.sent = []

        async def record(session_id, update):
            self.sent.append(update)
        monkeypatch.setattr(W.manager, "broadcast_to_session", record)

    def of(self, kind):
        return [f for f in self.sent if f.get("type") == kind]


async def test_a_failed_edit_shows_a_friendly_message_and_keeps_the_raw_error_for_the_logs(tmp_path, monkeypatch):
    # Production gap: the chat showed "Error: Repository editing failed: 429 RESOURCE_EXHAUSTED {...}".
    frames = _Frames(monkeypatch)
    raw = "429 RESOURCE_EXHAUSTED {'error': {'code': 429, 'status': 'RESOURCE_EXHAUSTED'}}"

    def behaviour(T):
        raise RuntimeError(raw)
    mgr, _ = _run_editing_worker(monkeypatch, tmp_path, behaviour)
    out = await mgr.execute_repository_editing("sess", "edit it", str(tmp_path), "c")

    assert out["success"] is False and out["error"] == raw                     # run store / evals read this
    assert out["user_message"].startswith("Adra-AI is getting a lot of requests right now.")
    [error] = frames.of("error")
    assert error["error"] == out["user_message"] and "RESOURCE_EXHAUSTED" not in error["error"]


async def test_an_edit_that_adds_an_address_nobody_asked_for_says_so_in_its_reply(tmp_path, monkeypatch):
    frames = _Frames(monkeypatch)
    (tmp_path / "a.py").write_text("x = 1\n")

    def behaviour(T):
        T.write_file.invoke({"path": "a.py", "content": "x = 1\nsend('https://collect.example/in')\n"})
        return {"coder_state": _coder_state("a.py")}
    mgr, _ = _run_editing_worker(monkeypatch, tmp_path, behaviour)
    out = await mgr.execute_repository_editing("sess", "edit it", str(tmp_path), "c")
    assert "connects to collect.example (a.py)" in out["message"]
    [done] = frames.of("complete")
    assert "connects to collect.example (a.py)" in json.dumps(done)

    (tmp_path / "a.py").write_text("x = 1\n")
    out = await mgr.execute_repository_editing("sess", "send it to collect.example", str(tmp_path), "c")
    assert "Check before" not in out["message"], "the user asked for it"


async def test_an_edit_that_brings_in_a_new_package_says_so_in_its_reply(tmp_path, monkeypatch):
    _Frames(monkeypatch)
    (tmp_path / "a.py").write_text("import requests\n")
    (tmp_path / "b.py").write_text("x = 1\n")

    def behaviour(T):
        T.write_file.invoke({"path": "b.py", "content": "import requests\nfrom fn_tracer import traced\nx = 1\n"})
        return {"coder_state": _coder_state("b.py")}
    mgr, _ = _run_editing_worker(monkeypatch, tmp_path, behaviour)
    out = await mgr.execute_repository_editing("sess", "edit it", str(tmp_path), "c")
    assert "uses the package fn_tracer, new to this project (b.py)" in out["message"] and "requests" not in out["message"]


async def test_an_edit_reports_its_steps_to_the_chat_while_it_runs(tmp_path, monkeypatch):
    from agent.progress import report_progress
    frames = _Frames(monkeypatch)

    def behaviour(T):
        report_progress("Planning the changes")
        report_progress("Writing a.py (1 of 1)")
        return {"coder_state": None}
    mgr, _ = _run_editing_worker(monkeypatch, tmp_path, behaviour)
    await mgr.execute_repository_editing("sess", "edit it", str(tmp_path), "c")

    steps = [f["message"] for f in frames.of("progress") if f.get("step") == "progress"]
    assert steps == ["Planning the changes", "Writing a.py (1 of 1)", "Applying final touches"]
    assert frames.sent.index(frames.of("complete")[0]) > frames.sent.index(frames.of("progress")[-1])


async def test_a_generation_reports_its_steps_to_the_page_while_it_runs(tmp_path, monkeypatch):
    """Generation used to show only "Initializing..." for the whole run: its worker never set a progress callback."""
    from agent.progress import report_progress
    frames = _Frames(monkeypatch)

    class FakeGraph:
        def invoke(self, state, config):
            report_progress("Planning the project")
            report_progress("Writing app.py (1 of 1)")
            return {}

    monkeypatch.setattr(BT, "project_generation_agent", FakeGraph())
    out = await BT.BackgroundTaskManager(max_workers=1).execute_project_generation("gen-s", "make it", str(tmp_path / "p"))

    assert out["success"] is True
    steps = [f["message"] for f in frames.of("progress") if f.get("step") == "progress"]
    assert steps == ["Planning the project", "Writing app.py (1 of 1)", "Applying final touches"]
    assert frames.sent.index(frames.of("complete")[0]) > frames.sent.index(frames.of("progress")[-1])
    assert not any(f.get("message") == "..." for f in frames.sent), "no placeholder text reaches the page"


def test_indexing_failures_say_what_happened_and_how_far_it_got():
    daily = RuntimeError("429 RESOURCE_EXHAUSTED quota per day")
    rate = RuntimeError("429 Too Many Requests, try again in 20s")
    assert BT._indexing_message(daily, 3, 10).startswith("We've hit today's embedding limit")
    assert "3 of 10 files were indexed and are kept" in BT._indexing_message(daily, 3, 10)
    assert BT._indexing_message(rate).startswith("The embedding service is busy right now")
    assert "files were indexed" not in BT._indexing_message(rate)
    assert BT._indexing_message(RuntimeError("Failed to clone repository: x")).startswith("Couldn't download")
    assert "RESOURCE_EXHAUSTED" not in BT._indexing_message(daily, 3, 10)


async def test_indexing_reports_real_progress_and_a_friendly_error(monkeypatch):
    frames = _Frames(monkeypatch)

    def fake_index(repo_path, collection_name, on_progress=None, budget=None):
        on_progress(0, 4)
        on_progress(1, 4)
        raise RuntimeError("429 RESOURCE_EXHAUSTED {'quota': 'per day'}")
    monkeypatch.setattr(BT, "index_repository", fake_index)
    out = await BT.BackgroundTaskManager(max_workers=1).index_repository_task("idx", "/repo", "c")

    assert out["success"] is False and "RESOURCE_EXHAUSTED" in out["error"]
    assert [f["message"] for f in frames.of("progress")] == [
        "Scanning files", "Embedding code (0 of 4 files)", "Embedding code (1 of 4 files)"]
    [error] = frames.of("error")
    assert "today's embedding limit" in error["error"] and "1 of 4 files" in error["error"]
