"""One user must not be able to use up what everyone shares: the day's AI calls and the database. And a run that ends
badly must not leave anything waiting for it."""
import asyncio
import os
from datetime import datetime, timedelta, timezone

import httpx
import pytest
from sqlalchemy import func, select

import agent.graph as G
import backend.guardrails as BG
import backend.main as M
import backend.storage as ST
from agent.prompts import MAX_FILES_PER_RUN
from agent.state import Architect, EditPlan, File, FileEdit, Plan, TaskPlan
from backend.background_tasks import _user_message
from backend.db_models import Chat, Project, ProjectStatus, Repository, Session, User

integration = pytest.mark.integration


@pytest.fixture
async def client(db_session_maker, monkeypatch, tmp_path):
    async def get_db():
        async with db_session_maker() as db:
            yield db

    async def build(**kwargs):
        return {"success": True, "files": {"new.txt": "new"}}

    async with db_session_maker() as db:
        db.add(User(id="u1", email="u1@example.com", name="u1", provider="google"))
        await db.flush()
        for i in range(12):
            db.add(Project(id=f"p{i}", user_id="u1", name="Todo", prompt="a", files={"old.txt": "old"}, status=ProjectStatus.COMPLETED))
        db.add(Repository(id="r1", user_id="u1", name="r", provider="generated", collection_name="r1", files={"a.py": "x"}))
        await db.commit()
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(M, "async_session", db_session_maker)
    monkeypatch.setattr(M.task_manager, "execute_project_generation", build)
    M.app.dependency_overrides[M.get_db] = get_db
    M.app.dependency_overrides[M.get_current_user] = lambda: {"sub": "u1", "email": "u1@example.com"}
    try:
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=M.app), base_url="http://test") as c:
            yield c
    finally:
        M.app.dependency_overrides.clear()


async def _build(client, project_id="p0", **extra):
    return await client.post("/generate", json={"prompt": "a", "mode": "generation", "project_id": project_id, **extra})


# ---- AI calls

@integration
async def test_requests_sent_together_are_still_counted(client, monkeypatch):
    monkeypatch.setattr(BG, "LIMIT_PER_HOUR", 3)
    results = await asyncio.gather(*(_build(client, f"p{i}") for i in range(12)))
    assert sorted(r.status_code for r in results) == [200] * 3 + [429] * 9


@integration
async def test_a_build_needs_a_project_and_the_browser_does_not_set_its_length(client, monkeypatch):
    assert (await client.post("/generate", json={"prompt": "a", "mode": "generation"})).status_code == 400
    seen = []

    async def build(**kwargs):
        seen.append(kwargs["recursion_limit"])
        return {"success": True, "files": {}}
    monkeypatch.setattr(M.task_manager, "execute_project_generation", build)
    assert (await _build(client, recursion_limit=100_000)).status_code == 200
    assert seen == [M.RECURSION_LIMIT]


@integration
async def test_accounts_limits_hold_for_requests_sent_together(client, db_session_maker):
    made = await asyncio.gather(*(client.post("/projects", json={"name": "x", "prompt": "y"}) for _ in range(6)))
    assert sorted(r.status_code for r in made) == [200] + [403] * 5
    url = {"name": "x", "url": "https://github.com/a/b"}
    added = await asyncio.gather(*(client.post("/repositories", json=url) for _ in range(6)))
    assert sorted(r.status_code for r in added) == [200] + [403] * 5
    sent = await asyncio.gather(*(client.post("/upload-folder", data={"repository_name": "x"}, files={"files": ("x/a.py", b"1")}) for _ in range(6)))
    assert sorted(r.status_code for r in sent) == [200] + [403] * 5
    assert len(os.listdir("uploaded_repos")) == 1, "refused uploads leave no files behind"


@pytest.mark.parametrize("node, state, plan", [
    (G.planner_agent, {"user_prompt": "x"},
     lambda n: Plan(name="x", description="x", techstack="x", features=[], files=[File(path=f"{i}.py", purpose="x") for i in range(n)])),
    (G.architect_agent, {"plan": Plan(name="x", description="x", techstack="x", features=[], files=[])},
     lambda n: TaskPlan(steps=[Architect(filepath=f"{i}.py", task_description="x") for i in range(n)])),
    (G.edit_planner_agent, {"user_prompt": "x"},
     lambda n: EditPlan(summary="x", edits=[FileEdit(filepath=f"file{i:03}.py", change_description="x") for i in range(n)])),
], ids=["planner", "architect", "edit planner"])
def test_a_plan_with_too_many_files_is_refused_before_any_is_written(node, state, plan, monkeypatch, tmp_path):
    monkeypatch.setattr(G, "list_project_paths", lambda: [])
    monkeypatch.setattr(G, "structured_invoke", lambda *a, **k: plan(MAX_FILES_PER_RUN))
    node(dict(state))
    monkeypatch.setattr(G, "structured_invoke", lambda *a, **k: plan(MAX_FILES_PER_RUN + 1))
    with pytest.raises(G.RunRefused) as refused:
        node(dict(state))
    assert str(MAX_FILES_PER_RUN + 1) in _user_message(refused.value) and _user_message(refused.value, editing=True).endswith("No files were changed.")


# ---- storage

async def _save(client, chat, text, message="m"):
    return await client.put(f"/repositories/r1/chats/{chat}", json={"title": "t", "messages": [{"id": message, "role": "user", "content": text}]})


@integration
async def test_a_users_chats_have_a_total_size(client, db_session_maker, monkeypatch):
    monkeypatch.setattr(ST, "MAX_CHATS_BYTES", 60_000)
    big = os.urandom(10_000).hex()                                                              # doesn't compress to nothing
    saved = await asyncio.gather(*(_save(client, f"c{i}", big) for i in range(12)))             # sent together, too
    codes = [r.status_code for r in saved]
    assert set(codes) == {200, 413} and codes.count(200) <= 6
    assert next(r for r in saved if r.status_code == 413).json()["message"] == ST.CHATS_FULL
    async with db_session_maker() as db:
        assert (await db.execute(select(func.count()).select_from(Chat))).scalar_one() == codes.count(200)

    kept = f"c{codes.index(200)}"
    assert (await _save(client, kept, big, message="another")).status_code == 413
    assert (await _save(client, kept, "shorter")).status_code == 200, "making a chat smaller is always fine"
    for i, code in enumerate(codes):
        if code == 200 and f"c{i}" != kept:
            await client.delete(f"/repositories/r1/chats/c{i}")
    assert (await _save(client, "later", big)).status_code == 200, "deleting old chats makes room"


@integration
async def test_a_user_can_have_only_so_many_chats(client, monkeypatch):
    monkeypatch.setattr(ST, "MAX_CHATS", 2)
    assert [(await _save(client, f"c{i}", "hi")).status_code for i in range(3)] == [200, 200, 413]
    assert (await _save(client, "c0", "more", message="n")).status_code == 200, "existing ones still go on"


@integration
async def test_new_repositories_are_refused_when_the_code_store_is_full(client, monkeypatch):
    monkeypatch.setattr(ST, "MAX_CODE_BYTES", 1)
    for r in (await client.post("/repositories", json={"name": "x", "url": "https://github.com/a/b"}),
              await client.post("/upload-folder", data={"repository_name": "x"}, files={"files": ("x/a.py", b"1")})):
        assert r.status_code == 413 and r.json()["message"] == ST.CODE_FULL


# ---- runs that end badly

async def _state(client, db_session_maker, session_id, project_id="p0"):
    async with db_session_maker() as db:
        session = await db.get(Session, session_id)
    project = (await client.get(f"/projects/{project_id}")).json()
    return project["status"], project["files"], session.is_active


@integration
async def test_a_build_that_cannot_be_saved_can_be_tried_again(client, db_session_maker, monkeypatch):
    async def unsaveable(**kwargs):
        return {"success": True, "files": {"a.txt": object()}}         # stands in for any failed save: a lost connection, a full database
    works = M.task_manager.execute_project_generation
    monkeypatch.setattr(M.task_manager, "execute_project_generation", unsaveable)
    assert (await _build(client, session_id="s1")).status_code == 200
    assert await _state(client, db_session_maker, "s1") == ("failed", {"old.txt": "old"}, False)
    assert (await client.get("/projects/p0")).json()["error_message"] == M.BUILD_FAILED
    monkeypatch.setattr(M.task_manager, "execute_project_generation", works)
    assert (await _build(client, session_id="s2")).status_code == 200
    assert (await _state(client, db_session_maker, "s2"))[0] == "completed"


@integration
async def test_a_run_that_cannot_start_is_over(client, db_session_maker, monkeypatch):
    monkeypatch.setattr(M.os, "makedirs", lambda *a, **k: (_ for _ in ()).throw(OSError("disk full")))
    with pytest.raises(OSError):
        await _build(client, session_id="s1")
    assert await _state(client, db_session_maker, "s1") == ("failed", {"old.txt": "old"}, False)

    async def no_folder(db, repository):
        raise M.HTTPException(502, "x")
    monkeypatch.setattr(M, "_repository_folder", no_folder)
    r = await client.post("/generate", json={"prompt": "a", "mode": "editing", "repository_id": "r1", "session_id": "s2"})
    assert r.status_code == 502 and (await _state(client, db_session_maker, "s2"))[2] is False


@integration
async def test_a_build_that_died_does_not_block_the_project_forever(client, db_session_maker):
    async with db_session_maker() as db:
        for project_id, minutes in (("p0", 10), ("p1", 31), ("p2", 31)):
            project = await db.get(Project, project_id)
            project.status, project.started_at = ProjectStatus.IN_PROGRESS, datetime.now(timezone.utc) - timedelta(minutes=minutes)
        await db.commit()
    assert (await _build(client, "p0")).status_code == 409, "still being built"
    assert (await _build(client, "p1")).status_code == 200
    died = (await client.get("/projects/p2")).json()
    assert died["status"] == "failed" and "too long" in died["error_message"] and died["files"] == {"old.txt": "old"}
