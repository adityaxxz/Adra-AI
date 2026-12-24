"""API-level tests for what the repository page relies on after an editing run (need Postgres)."""
import httpx
import pytest
from sqlalchemy import select

import backend.main as M
from backend.db_models import Repository, Session, SessionMode, User

pytestmark = pytest.mark.integration


@pytest.fixture
async def client(db_session_maker):
    async def get_db():
        async with db_session_maker() as db:
            yield db

    M.app.dependency_overrides[M.get_db] = get_db
    M.app.dependency_overrides[M.get_current_user] = lambda: {"sub": "u1"}
    try:
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=M.app), base_url="http://test") as c:
            yield c
    finally:
        M.app.dependency_overrides.clear()


async def _seed(db, tmp_path, snapshot, *, session_result=None, session_owner="u1"):
    db.add(User(id="u1", email="u1@example.com", name="u1", provider="google"))
    db.add(User(id="u2", email="u2@example.com", name="u2", provider="google"))
    await db.flush()
    db.add(Repository(id="r1", user_id="u1", name="r", provider="github", collection_name="repo_r1",
                      local_path=str(tmp_path), files=snapshot))
    if session_result is not None:
        db.add(Session(id="s1", user_id=session_owner, mode=SessionMode.EDITING, repository_id="r1",
                       messages=[], is_active=False, result=session_result))
    await db.commit()


async def test_files_panel_lists_files_the_agent_created_whatever_their_extension(client, db_session_maker, tmp_path):
    # Production bug: the listing only knew 9 extensions, so a created todo.txt never appeared in the panel.
    (tmp_path / "index.html").write_text("<html>", encoding="utf-8")
    (tmp_path / "todo.txt").write_text("buy milk", encoding="utf-8")
    (tmp_path / "style.cc").write_text("// a", encoding="utf-8")
    (tmp_path / "data.csv").write_text("a,b", encoding="utf-8")          # in the repo, never touched by the agent
    async with db_session_maker() as db:
        await _seed(db, tmp_path, {"index.html": "<html>", "todo.txt": "buy milk", "style.cc": "// a"})

    files = (await client.get("/repositories/r1")).json()["files"]
    assert {k.replace("\\", "/") for k in files} == {"index.html", "todo.txt", "style.cc"}
    assert files["todo.txt"] == "buy milk"


async def test_files_panel_shows_what_is_on_disk_now_and_drops_files_that_are_gone(client, db_session_maker, tmp_path):
    (tmp_path / "index.html").write_text("<html>NEW</html>", encoding="utf-8")
    async with db_session_maker() as db:      # snapshot is stale and also lists a file that no longer exists
        await _seed(db, tmp_path, {"index.html": "<html>OLD</html>", "gone.txt": "x"})

    files = (await client.get("/repositories/r1")).json()["files"]
    assert files == {"index.html": "<html>NEW</html>"}


def _run_result():
    return {
        "success": True,
        "edited_files": {"a.py": "new a", "new.txt": "created"},
        "original_files": {"a.py": "old a", "new.txt": None},
    }


async def test_resolve_reject_restores_disk_snapshot_and_persists_the_decision(client, db_session_maker, tmp_path):
    (tmp_path / "a.py").write_text("new a", encoding="utf-8")
    (tmp_path / "new.txt").write_text("created", encoding="utf-8")
    async with db_session_maker() as db:
        await _seed(db, tmp_path, {"a.py": "new a", "new.txt": "created"}, session_result=_run_result())

    r = await client.post("/repositories/r1/edits/s1/resolve", json={"reject": ["a.py", "new.txt"]})
    assert r.status_code == 200 and r.json()["review"] == {"a.py": "rejected", "new.txt": "rejected"}
    assert (tmp_path / "a.py").read_text(encoding="utf-8") == "old a" and not (tmp_path / "new.txt").exists()

    async with db_session_maker() as db:
        repo = (await db.execute(select(Repository))).scalar_one()
        session = (await db.execute(select(Session))).scalar_one()
    assert repo.files == {"a.py": "old a"}                                  # snapshot follows the disk
    assert session.result["edit_review"] == {"a.py": "rejected", "new.txt": "rejected"}   # survives a reload

    again = await client.post("/repositories/r1/edits/s1/resolve", json={"accept": ["a.py"]})
    assert again.json()["review"]["a.py"] == "rejected"                     # a decided file can't be flipped


async def test_resolve_accept_with_a_hand_edit_writes_it_everywhere(client, db_session_maker, tmp_path):
    (tmp_path / "a.py").write_text("new a", encoding="utf-8")
    async with db_session_maker() as db:
        await _seed(db, tmp_path, {"a.py": "new a"}, session_result=_run_result())

    r = await client.post("/repositories/r1/edits/s1/resolve", json={"accept": ["a.py"], "edited": {"a.py": "my a"}})
    assert r.json()["review"] == {"a.py": "accepted"}
    assert (tmp_path / "a.py").read_text(encoding="utf-8") == "my a"
    async with db_session_maker() as db:
        assert (await db.execute(select(Repository))).scalar_one().files == {"a.py": "my a"}


async def test_resolve_leaves_a_file_alone_if_it_changed_since_the_run(client, db_session_maker, tmp_path):
    (tmp_path / "a.py").write_text("a later run's work", encoding="utf-8")
    async with db_session_maker() as db:
        await _seed(db, tmp_path, {"a.py": "a later run's work"}, session_result=_run_result())

    r = await client.post("/repositories/r1/edits/s1/resolve", json={"reject": ["a.py"]})
    assert r.json()["conflicts"] == ["a.py"]
    assert (tmp_path / "a.py").read_text(encoding="utf-8") == "a later run's work"


@pytest.fixture
def index_calls(monkeypatch):
    calls = []
    monkeypatch.setattr(M, "index_repository", lambda path, collection, budget: calls.append((str(path), collection)))
    return calls


async def test_a_reject_refreshes_the_search_index_so_answers_follow_the_disk(client, db_session_maker, tmp_path, index_calls):
    """Live bug: after an edit, Ask mode kept answering from the pre-edit code (the index was never refreshed)."""
    (tmp_path / "a.py").write_text("new a", encoding="utf-8")
    (tmp_path / "new.txt").write_text("created", encoding="utf-8")
    async with db_session_maker() as db:
        await _seed(db, tmp_path, {"a.py": "new a", "new.txt": "created"}, session_result=_run_result())
    await client.post("/repositories/r1/edits/s1/resolve", json={"reject": ["a.py"]})
    assert index_calls == [(str(tmp_path), "repo_r1")]


async def test_a_plain_accept_changes_nothing_on_disk_so_no_reindex(client, db_session_maker, tmp_path, index_calls):
    (tmp_path / "a.py").write_text("new a", encoding="utf-8")
    async with db_session_maker() as db:
        await _seed(db, tmp_path, {"a.py": "new a"}, session_result=_run_result())
    await client.post("/repositories/r1/edits/s1/resolve", json={"accept": ["a.py"]})
    assert index_calls == []


async def test_resolve_404s_for_someone_elses_session(client, db_session_maker, tmp_path):
    async with db_session_maker() as db:
        await _seed(db, tmp_path, {}, session_result=_run_result(), session_owner="u2")
    r = await client.post("/repositories/r1/edits/s1/resolve", json={"reject": ["a.py"]})
    assert r.status_code == 404


async def test_a_review_waits_until_the_running_edit_has_finished(client, db_session_maker, tmp_path, monkeypatch):
    """Both write files and then save the whole list of them: at once, the review would drop what the edit had just saved."""
    (tmp_path / "a.py").write_text("new a", encoding="utf-8")
    (tmp_path / "new.txt").write_text("created", encoding="utf-8")
    async with db_session_maker() as db:
        await _seed(db, tmp_path, {"a.py": "new a", "new.txt": "created"}, session_result=_run_result())
    monkeypatch.setattr(M, "async_session", db_session_maker)
    reject = lambda: client.post("/repositories/r1/edits/s1/resolve", json={"reject": ["a.py"]})
    during, reindexing = [], []

    async def run(**kwargs):
        during.append(await reject())
        (tmp_path / "b.py").write_text("from the second edit", encoding="utf-8")
        return {"success": True, "edited_files": {"b.py": "from the second edit"}, "original_files": {"b.py": None}}

    async def refresh(*args):
        if not reindexing:
            reindexing.append(await reject())        # the user has the result already, and may answer at once
    monkeypatch.setattr(M.task_manager, "execute_repository_editing", run)
    monkeypatch.setattr(M, "refresh_repository_index", refresh)

    started = await client.post("/generate", json={"prompt": "x", "mode": "editing", "repository_id": "r1"})
    assert started.status_code == 200
    assert during[0].status_code == 409 and "Another edit is running" in during[0].json()["message"]
    assert reindexing[0].status_code == 200 and (tmp_path / "a.py").read_text(encoding="utf-8") == "old a"
    async with db_session_maker() as db:
        assert (await db.get(Repository, "r1")).files == {"a.py": "old a", "new.txt": "created", "b.py": "from the second edit"}


async def test_a_failed_edit_does_not_block_reviews_forever(client, db_session_maker, tmp_path, monkeypatch):
    (tmp_path / "a.py").write_text("new a", encoding="utf-8")
    async with db_session_maker() as db:
        await _seed(db, tmp_path, {"a.py": "new a"}, session_result=_run_result())
    monkeypatch.setattr(M, "async_session", db_session_maker)

    async def dies(**kwargs):
        raise RuntimeError("lost connection")
    monkeypatch.setattr(M.task_manager, "execute_repository_editing", dies)
    await client.post("/generate", json={"prompt": "x", "mode": "editing", "repository_id": "r1"})
    assert (await client.post("/repositories/r1/edits/s1/resolve", json={"accept": ["a.py"]})).status_code == 200


async def test_deleting_a_repository_while_it_is_indexed_leaves_no_index_behind(client, db_session_maker, tmp_path, monkeypatch):
    """The indexing went on and made the index again, so code someone had deleted stayed in the search database."""
    from agent.repository import vector_store
    (tmp_path / "a.py").write_text("x = 1", encoding="utf-8")
    async with db_session_maker() as db:
        await _seed(db, tmp_path, {"a.py": "x = 1"})
    monkeypatch.setattr(M, "async_session", db_session_maker)
    monkeypatch.setattr(vector_store, "count_chunks", lambda name: 1)
    indexes = set()
    monkeypatch.setattr(vector_store, "delete_index", indexes.discard)
    deleted = []

    async def index(**kwargs):
        if deleted == ["next"]:
            deleted.append((await client.delete("/repositories/r1")).status_code)
        indexes.add("repo_r1")
        return {"success": True}
    monkeypatch.setattr(M.task_manager, "index_repository_task", index)

    await client.post("/repositories/r1/index?session_id=s")
    assert indexes == {"repo_r1"}, "an ordinary run keeps its index"
    deleted.append("next")
    await client.post("/repositories/r1/index?session_id=s")
    assert deleted[1] == 200 and indexes == set()

    monkeypatch.setattr(M, "index_repository", lambda *args, **kwargs: indexes.add("repo_r1"))
    await M.refresh_repository_index(str(tmp_path), "repo_r1")          # the re-indexing after an edit
    assert indexes == set()
