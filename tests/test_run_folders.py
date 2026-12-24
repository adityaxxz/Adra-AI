"""A build writes files and reads back everything in its folder, so that folder must be the server's choice. It used to be
named after the `session_id` the browser sends: ".." made it the app itself, with every user's code and the server's own."""
import httpx
import pytest

import backend.background_tasks as BT
import backend.main as M
from agent.tools import write_file
from backend.db_models import Project, User

pytestmark = pytest.mark.integration


@pytest.fixture
async def client(db_session_maker, monkeypatch, tmp_path):
    async def get_db():
        async with db_session_maker() as db:
            yield db

    class Agent:
        """Writes one file, like a real build."""
        def invoke(self, state, config):
            write_file.invoke({"path": "backend/main.py", "content": "written by the build"})
            return dict(state)

    async with db_session_maker() as db:
        db.add(User(id="u1", email="u1@example.com", name="u1", provider="google"))
        await db.flush()
        db.add(Project(id="p1", user_id="u1", name="Todo", prompt="a", files={}))
        await db.commit()
    for path, text in (("backend/main.py", "server code"), ("uploaded_repos/other/secret.py", "private")):
        (tmp_path / path).parent.mkdir(parents=True)
        (tmp_path / path).write_text(text)
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(M, "async_session", db_session_maker)
    monkeypatch.setattr(BT, "project_generation_agent", Agent())
    M.app.dependency_overrides[M.get_db] = get_db
    M.app.dependency_overrides[M.get_current_user] = lambda: {"sub": "u1", "email": "u1@example.com"}
    try:
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=M.app), base_url="http://test") as c:
            c.root = tmp_path
            yield c
    finally:
        M.app.dependency_overrides.clear()


async def _build(client, session_id):
    return await client.post("/generate", json={"prompt": "a", "mode": "generation", "project_id": "p1", "session_id": session_id})


@pytest.mark.parametrize("session_id", ["..", "../..", "a/../..", "/etc", "..\\..", "C:\\app", "a b", "a\n", "", "x" * 101])
async def test_an_id_that_is_not_a_plain_name_is_refused(client, session_id):
    response = await _build(client, session_id)
    assert response.status_code == 422
    assert (client.root / "backend/main.py").read_text() == "server code"
    assert (await client.get("/projects/p1")).json()["status"] == "pending", "nothing was started"
    assert (await client.post("/repositories/r1/index", params={"session_id": session_id})).status_code == 422


async def test_a_builds_folder_has_nothing_to_do_with_the_browsers_id(client):
    (client.root / "generated_projects/generation-1-abc").mkdir(parents=True)
    (client.root / "generated_projects/generation-1-abc/left.py").write_text("another run's file")
    assert (await _build(client, "generation-1-abc")).status_code == 200
    files = {path.replace("\\", "/"): text for path, text in (await client.get("/projects/p1")).json()["files"].items()}
    assert files == {"backend/main.py": "written by the build"}
    assert (client.root / "backend/main.py").read_text() == "server code"
