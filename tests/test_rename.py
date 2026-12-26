"""Renaming a project or a repository from the sidebar."""
import httpx
import pytest

import backend.main as M
from backend.db_models import Project, ProjectStatus, Repository, User

pytestmark = pytest.mark.integration


@pytest.fixture
async def client(db_session_maker):
    """Signed in as u1, who owns p1 and r1. u2 owns p2 and r2."""
    async def get_db():
        async with db_session_maker() as db:
            yield db
    async with db_session_maker() as db:
        for uid in ("u1", "u2"):
            db.add(User(id=uid, email=f"{uid}@example.com", name=uid, provider="google"))
        await db.flush()
        for pid, uid in (("p1", "u1"), ("p2", "u2")):
            db.add(Project(id=pid, user_id=uid, name=f"name of {pid}", prompt="a game", files={"a.py": "x = 1"}, status=ProjectStatus.COMPLETED))
        for rid, uid in (("r1", "u1"), ("r2", "u2")):
            db.add(Repository(id=rid, user_id=uid, name=f"name of {rid}", provider="github", url="https://github.com/a/b", collection_name=rid))
        await db.commit()
    M.app.dependency_overrides[M.get_db] = get_db
    M.app.dependency_overrides[M.get_current_user] = lambda: {"sub": "u1", "email": "u1@example.com"}
    try:
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=M.app), base_url="http://test") as c:
            yield c
    finally:
        M.app.dependency_overrides.clear()


async def test_a_new_name_is_saved_and_nothing_else_changes(client, db_session_maker):
    before = (await client.get("/projects/p1")).json()
    r = await client.patch("/projects/p1", json={"name": "  My game  "})
    assert r.status_code == 200 and r.json() == {"name": "My game"}
    after = (await client.get("/projects/p1")).json()
    assert after["name"] == "My game" and [p["name"] for p in (await client.get("/projects")).json()] == ["My game"]
    assert {k: after[k] for k in ("prompt", "files", "status")} == {k: before[k] for k in ("prompt", "files", "status")}


async def test_only_the_owner_can_rename_it(client, db_session_maker):
    assert (await client.patch("/projects/p2", json={"name": "mine now"})).status_code == 404
    assert (await client.patch("/projects/nope", json={"name": "x"})).status_code == 404
    async with db_session_maker() as db:
        assert (await db.get(Project, "p2")).name == "name of p2"


@pytest.mark.parametrize("name", ["", "   ", "x" * 201])
async def test_an_empty_or_very_long_name_is_refused(client, db_session_maker, name):
    assert (await client.patch("/projects/p1", json={"name": name})).status_code == 422
    async with db_session_maker() as db:
        assert (await db.get(Project, "p1")).name == "name of p1"


async def test_a_repository_is_renamed_here_and_keeps_its_link_and_index(client, db_session_maker):
    r = await client.patch("/repositories/r1", json={"name": " Shop "})
    assert r.status_code == 200 and r.json() == {"name": "Shop"}
    [listed] = (await client.get("/repositories")).json()
    assert (listed["name"], listed["url"], listed["collection_name"]) == ("Shop", "https://github.com/a/b", "r1")


async def test_a_repository_of_someone_else_or_a_bad_name_is_refused(client, db_session_maker):
    assert (await client.patch("/repositories/r2", json={"name": "mine now"})).status_code == 404
    assert (await client.patch("/repositories/r1", json={"name": "  "})).status_code == 422
    async with db_session_maker() as db:
        assert [(await db.get(Repository, i)).name for i in ("r1", "r2")] == ["name of r1", "name of r2"]
