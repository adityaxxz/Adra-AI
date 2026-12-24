"""One user must never reach another user's repositories, projects or runs, nor the server's own files."""

import httpx
import pytest
from fastapi.testclient import TestClient
from sqlalchemy import func, select
from starlette.websockets import WebSocketDisconnect

import backend.main as M
from backend.auth import create_access_token
from backend.db_models import Project, ProjectStatus, Repository, Session, User
from backend.websocket_manager import ConnectionManager


@pytest.fixture
async def client(db_session_maker, monkeypatch, tmp_path):
    """Signed in as u1. u2 owns repository r2 and project p2."""
    async def get_db():
        async with db_session_maker() as db:
            yield db

    async with db_session_maker() as db:
        for uid in ("u1", "u2"):
            db.add(User(id=uid, email=f"{uid}@example.com", name=uid, provider="google"))
        await db.flush()
        for uid, n in (("u1", "1"), ("u2", "2")):
            db.add(Repository(id=f"r{n}", user_id=uid, name="repo", provider="local", local_path=str(tmp_path),
                              collection_name=f"c{n}", files={}))
            db.add(Project(id=f"p{n}", user_id=uid, name="proj", prompt="make it", files={}))
        await db.commit()

    monkeypatch.chdir(tmp_path)
    M.app.dependency_overrides[M.get_db] = get_db
    M.app.dependency_overrides[M.get_current_user] = lambda: {"sub": "u1"}   # no email: not an admin
    try:
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=M.app), base_url="http://test") as c:
            yield c
    finally:
        M.app.dependency_overrides.clear()


@pytest.fixture
def started(monkeypatch):
    """The agent runs /generate would have started."""
    runs = []
    monkeypatch.setattr(M, "_run_generation_task", lambda **kw: runs.append(kw))
    return runs


# ---------------------------------------------------------------- POST /generate

@pytest.mark.integration
@pytest.mark.parametrize("body", [
    {"mode": "question_answering", "repository_id": "r2"},
    {"mode": "editing", "repository_id": "r2"},
    {"mode": "generation", "project_id": "p2"},
])
async def test_running_an_agent_on_someone_elses_repo_or_project_404s(client, db_session_maker, started, body):
    r = await client.post("/generate", json={"prompt": "hi", **body})
    assert r.status_code == 404
    assert started == []
    async with db_session_maker() as db:
        assert (await db.execute(select(func.count(Session.id)))).scalar() == 0
        project = await db.get(Project, "p2")
        assert project.status == ProjectStatus.PENDING, "the other user's project must not be touched"


@pytest.mark.integration
@pytest.mark.parametrize("body", [
    {"mode": "question_answering", "repository_id": "r1"},
    {"mode": "editing", "repository_id": "r1"},
    {"mode": "generation", "project_id": "p1"},
])
async def test_the_owner_can_still_run_agents(client, started, body):
    r = await client.post("/generate", json={"prompt": "hi", "session_id": "own-run", **body})
    assert r.status_code == 200, r.text
    assert len(started) == 1
    assert M.manager.session_owners.pop("own-run") == "u1"     # only u1 receives this run's frames


# ---------------------------------------------------------------- POST /repositories

@pytest.mark.integration
@pytest.mark.parametrize("body", [
    {"provider": "local", "local_path": "/app"},
    {"provider": "local", "url": "/app"},
    {"provider": "github", "url": "/app"},
    {"provider": "github", "url": "../backend"},
    {"provider": "github", "url": "file:///app"},
    {"provider": "github", "url": "http://169.254.169.254/github.com/a/b"},
    {"provider": "github", "url": "https://github.com/a/.."},
    {"provider": "github"},
])
async def test_a_repository_can_only_be_created_from_a_github_url(client, db_session_maker, body):
    r = await client.post("/repositories", json={"name": "x", **body})
    assert r.status_code == 400, r.text
    assert "GitHub" in r.json()["message"]
    async with db_session_maker() as db:
        assert (await db.execute(select(func.count(Repository.id)).where(Repository.name == "x"))).scalar() == 0


@pytest.mark.integration
@pytest.mark.parametrize("url", ["https://github.com/a/b", "https://github.com/a/b.git", "https://www.github.com/a-1/b_2.js/"])
async def test_a_github_repository_never_keeps_a_path_or_provider_sent_by_the_caller(client, db_session_maker, url):
    r = await client.post("/repositories", json={"name": "x", "url": url, "local_path": "/app", "provider": "generated"})
    assert r.status_code == 200, r.text
    async with db_session_maker() as db:
        repo = await db.get(Repository, r.json()["id"])
    assert repo.local_path is None and repo.provider == "github"


@pytest.mark.integration
@pytest.mark.parametrize("inside", [False, True])
async def test_deleting_a_repository_only_removes_folders_under_uploaded_repos(
        client, db_session_maker, monkeypatch, tmp_path, inside):
    from agent.repository import vector_store
    monkeypatch.setattr(vector_store, "clear_collection", lambda name: None)
    folder = tmp_path / ("uploaded_repos/u1_x_1" if inside else "backend")
    folder.mkdir(parents=True)
    (folder / "main.py").write_text("x")
    async with db_session_maker() as db:        # a row saved before local_path stopped being accepted
        db.add(Repository(id="old", user_id="u1", name="old", provider="local", local_path=str(folder), collection_name="old"))
        await db.commit()

    assert (await client.delete("/repositories/old")).status_code == 200
    assert folder.exists() is not inside


# ---------------------------------------------------------------- WebSocket

def _token(user_id):
    return create_access_token({"sub": user_id})


@pytest.mark.parametrize("first_message", [
    {"type": "auth", "token": "not-a-token"},
    {"type": "ping"},
    ["not", "an", "object"],
])
def test_the_socket_closes_without_a_valid_token(first_message):
    with TestClient(M.app).websocket_connect("/ws/s1?user_id=u1") as ws:
        ws.send_json(first_message)
        with pytest.raises(WebSocketDisconnect) as closed:
            ws.receive_json()
    assert closed.value.code == 1008


def test_the_socket_opens_with_a_valid_token():
    with TestClient(M.app).websocket_connect("/ws/s1") as ws:
        ws.send_json({"type": "auth", "token": _token("u1")})
        assert ws.receive_json()["type"] == "connected"
        ws.send_json({"type": "ping"})
        assert ws.receive_json()["type"] == "pong"


class _Socket:
    def __init__(self):
        self.sent = []

    async def send_json(self, message):
        self.sent.append(message)


async def test_only_the_user_who_started_a_run_receives_its_frames():
    manager, owner, stranger = ConnectionManager(), _Socket(), _Socket()
    await manager.connect(stranger, "run", "u2")        # connected first, before the run exists
    await manager.connect(owner, "run", "u1")
    owner.sent.clear(), stranger.sent.clear()

    await manager.broadcast_complete("run", {"answer": "secret"})
    assert owner.sent == stranger.sent == []            # nobody has started this run

    assert manager.claim_session("run", "u1") is True
    await manager.broadcast_complete("run", {"answer": "secret"})
    assert owner.sent[0]["result"] == {"answer": "secret"} and stranger.sent == []

    assert manager.claim_session("run", "u2") is False, "a run in progress can't be taken over"
    assert manager.claim_session("run", "u1") is True


@pytest.mark.integration
async def test_indexing_cannot_take_over_another_users_run(client, monkeypatch):
    monkeypatch.setattr(M, "_run_indexing_task", lambda **kw: None)
    monkeypatch.setattr(M, "indexing_repositories", set())     # the stub never finishes, so it would leave r1 busy
    monkeypatch.setitem(M.manager.session_owners, "theirs", "u2")
    assert (await client.post("/repositories/r1/index?session_id=theirs")).status_code == 409
    assert (await client.post("/repositories/r1/index?session_id=mine")).status_code == 200
    assert M.manager.session_owners.pop("mine") == "u1"
