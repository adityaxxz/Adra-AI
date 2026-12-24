"""Deleting a repository removes everything of it: the database rows, its search index (in another database) and its files."""
import os

import httpx
import pytest
from sqlalchemy import select

import backend.main as M
from agent.repository import vector_store
from backend.db_models import Chat, DeletedIndex, Repository, RepositoryOtherFiles, Session, SessionMode, User

pytestmark = pytest.mark.integration


@pytest.fixture
async def client(db_session_maker, monkeypatch, tmp_path):
    async def get_db():
        async with db_session_maker() as db:
            yield db

    async with db_session_maker() as db:
        db.add(User(id="u1", email="u1@example.com", name="u1", provider="google"))
        await db.commit()
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(M, "async_session", db_session_maker)
    M.app.dependency_overrides[M.get_db] = get_db
    M.app.dependency_overrides[M.get_current_user] = lambda: {"sub": "u1", "email": "u1@example.com"}
    try:
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=M.app), base_url="http://test") as c:
            yield c
    finally:
        M.app.dependency_overrides.clear()


async def _add(db_session_maker, repo_id, provider="github", path=None):
    async with db_session_maker() as db:
        db.add(Repository(id=repo_id, user_id="u1", name="r", provider=provider, collection_name=f"repo_{repo_id}", local_path=path, files={"a.py": "x"}))
        await db.flush()
        db.add(Chat(id=f"chat-{repo_id}", user_id="u1", repository_id=repo_id, title="t", messages=[], updated_at=M.datetime.now(M.timezone.utc)))
        db.add(RepositoryOtherFiles(repository_id=repo_id, archive=b"zip"))
        db.add(Session(id=f"run-{repo_id}", user_id="u1", repository_id=repo_id, mode=SessionMode.EDITING, messages=[], result={"code": "x"}, is_active=False))
        await db.commit()
    if path:
        os.makedirs(f"{path}/src")
        with open(f"{path}/src/a.py", "w") as f:
            f.write("x")


async def _waiting(db_session_maker):
    async with db_session_maker() as db:
        return set((await db.execute(select(DeletedIndex.collection_name))).scalars())


async def test_an_index_that_cannot_be_deleted_now_is_deleted_later(client, db_session_maker, monkeypatch):
    indexes, down = {"repo_r1", "repo_r2", "repo_r3"}, True

    def delete_index(name):
        if down:
            raise ConnectionError("the search database is down")
        indexes.discard(name)
    monkeypatch.setattr(vector_store, "delete_index", delete_index)
    for repo_id in ("r1", "r2", "r3"):
        await _add(db_session_maker, repo_id)

    assert (await client.delete("/repositories/r1")).status_code == 200
    assert "repo_r1" in indexes and await _waiting(db_session_maker) == {"repo_r1"}
    down = False
    assert (await client.delete("/repositories/r2")).status_code == 200          # the next delete also clears the old one
    assert indexes == {"repo_r3"} and await _waiting(db_session_maker) == set()

    down = True
    await client.delete("/repositories/r3")
    down = False
    await M.remove_deleted_indexes()                                             # what every start does
    assert indexes == set() and await _waiting(db_session_maker) == set()

    async with db_session_maker() as db:
        for model in (Repository, Chat, RepositoryOtherFiles):
            assert (await db.execute(select(model))).first() is None, model.__name__
        assert all(s.result is None and s.repository_id is None for s in (await db.execute(select(Session))).scalars())


@pytest.mark.parametrize("provider, path, removed", [
    ("github", "temp_repos/r1", True), ("generated", "temp_repos/generated_r1", True), ("local", "uploaded_repos/r1", True),
    ("github", "temp_repos/r2", False), ("github", "temp_repos", False), ("github", "backend", False), ("local", "uploaded_repos", False),
])
async def test_only_the_repositorys_own_folder_is_removed(client, db_session_maker, monkeypatch, provider, path, removed):
    monkeypatch.setattr(vector_store, "delete_index", lambda name: None)
    await _add(db_session_maker, "r1", provider, path)
    assert (await client.delete("/repositories/r1")).status_code == 200
    assert os.path.exists(f"{path}/src/a.py") is not removed
