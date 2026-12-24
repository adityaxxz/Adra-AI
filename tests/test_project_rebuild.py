"""Rebuilding a project with an edited prompt: an ordinary user may edit it once, and a failed rebuild keeps the files."""
from datetime import datetime, timedelta, timezone

import httpx
import pytest

import backend.guardrails as BG
import backend.main as M
from backend.db_models import Project, ProjectStatus, Session, SessionMode, User
from backend.websocket_manager import ConnectionManager

integration = pytest.mark.integration


@pytest.fixture
async def client(db_session_maker, monkeypatch, tmp_path):
    """u1 owns p1, already built. `client.result` is what the next build returns; `client.prompts` what was built."""
    async def get_db():
        async with db_session_maker() as db:
            yield db

    async with db_session_maker() as db:
        db.add(User(id="u1", email="u1@example.com", name="u1", provider="google"))
        await db.flush()
        db.add(Project(id="p1", user_id="u1", name="Todo", prompt="a todo app", files={"old.html": "old"}, status=ProjectStatus.COMPLETED))
        await db.commit()

    async def build(*, user_prompt, **kwargs):
        c.prompts.append(user_prompt)
        return c.result

    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(M, "async_session", db_session_maker)
    monkeypatch.setattr(M.task_manager, "execute_project_generation", build)
    M.app.dependency_overrides[M.get_db] = get_db
    M.app.dependency_overrides[M.get_current_user] = lambda: {"sub": "u1", "email": "u1@example.com"}
    try:
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=M.app), base_url="http://test") as c:
            c.prompts, c.result = [], {"success": True, "files": {"new.html": "new"}}
            yield c
    finally:
        M.app.dependency_overrides.clear()


async def _build(client, prompt):
    return (await client.post("/generate", json={"prompt": prompt, "mode": "generation", "project_id": "p1"})).status_code


async def _project(client):
    return (await client.get("/projects/p1")).json()


@integration
async def test_an_ordinary_user_can_edit_the_prompt_once(client):
    assert (await _project(client))["can_edit_prompt"] is True
    assert await _build(client, "a notes app") == 200
    project = await _project(client)
    assert (project["prompt"], project["files"], project["can_edit_prompt"]) == ("a notes app", {"new.html": "new"}, False)
    started, completed = (datetime.fromisoformat(project[at]) for at in ("started_at", "completed_at"))
    assert timedelta(0) <= completed - started and datetime.now(timezone.utc) - started < timedelta(minutes=1), "the page counts from it"

    assert await _build(client, "a chess game") == 403
    assert (await _project(client))["prompt"] == "a notes app" and client.prompts == ["a notes app"]
    assert (await client.get("/me/limits")).json()["requests"]["left"] == BG.LIMIT_PER_DAY - 1, "a refused build is not counted"
    assert await _build(client, "a notes app") == 200, "building the same prompt again is not an edit"


@integration
async def test_an_admin_can_edit_it_any_number_of_times(client, monkeypatch):
    monkeypatch.setattr(M, "ADMIN_EMAILS", ["u1@example.com"])
    assert [await _build(client, prompt) for prompt in ("b", "c", "d")] == [200] * 3
    assert (await _project(client))["can_edit_prompt"] is True


@integration
async def test_a_build_refused_by_the_request_limit_does_not_use_up_the_edit(client, db_session_maker, monkeypatch):
    monkeypatch.setattr(BG, "LIMIT_PER_HOUR", 1)
    async with db_session_maker() as db:
        db.add(Session(id="s", user_id="u1", mode=SessionMode.QUESTION_ANSWERING, messages=[], is_active=False))
        await db.commit()
    assert await _build(client, "a notes app") == 429
    project = await _project(client)
    assert (project["prompt"], project["can_edit_prompt"], project["status"]) == ("a todo app", True, "completed")


@integration
async def test_a_failed_rebuild_keeps_the_earlier_files(client):
    client.result = {"success": False, "error": "raw", "user_message": "The AI is busy."}
    assert await _build(client, "a notes app") == 200
    project = await _project(client)
    assert (project["status"], project["error_message"], project["files"]) == ("failed", "The AI is busy.", {"old.html": "old"})


@integration
async def test_a_project_being_built_is_not_built_twice_at_once(client, db_session_maker):
    async with db_session_maker() as db:
        (await db.get(Project, "p1")).status = ProjectStatus.IN_PROGRESS
        await db.commit()
    assert await _build(client, "a notes app") == 409
    assert (await _project(client))["prompt"] == "a todo app" and client.prompts == []


class _Socket:
    def __init__(self):
        self.sent = []

    async def send_json(self, message):
        self.sent.append((message["type"], message.get("message")))


async def test_a_page_opened_during_a_run_is_told_what_it_is_doing():
    manager, owner, other, late = ConnectionManager(), _Socket(), _Socket(), _Socket()
    manager.claim_session("s", "u1")
    await manager.broadcast_progress("s", step="progress", message="Writing a.js (1 of 2)")       # nobody connected yet
    await manager.connect(owner, "s", "u1")
    await manager.connect(other, "s", "u2")
    assert owner.sent == [("connected", None), ("progress", "Writing a.js (1 of 2)")]
    assert other.sent == [("connected", None)], "another user's run stays private"
    manager.release_session("s")
    await manager.connect(late, "s", "u1")
    assert late.sent == [("connected", None)], "a finished run has nothing going on"
