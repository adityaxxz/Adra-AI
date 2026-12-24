"""Images, fonts and other files that aren't indexed must survive a restart, which wipes the server's disk."""
import io
import shutil
import zipfile

import httpx
import pytest

import backend.main as M
import backend.other_files as O
from backend.db_models import Repository, User

pytestmark = pytest.mark.integration
PNG = b"\x89PNG\r\n\x1a\n\x00binary\xff"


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
    M.app.dependency_overrides[M.get_current_user] = lambda: {"sub": "u1"}
    try:
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=M.app), base_url="http://test") as c:
            yield c
    finally:
        M.app.dependency_overrides.clear()


async def _upload(client, files):
    r = await client.post("/upload-folder", data={"repository_name": "site"}, files=[("files", (f"site/{n}", c)) for n, c in files.items()])
    assert r.status_code == 200, r.text
    return r.json()["repository_id"]


async def _downloaded(client, repo_id):
    r = await client.get(f"/repositories/{repo_id}/download")
    assert r.status_code == 200, r.text
    with zipfile.ZipFile(io.BytesIO(r.content)) as z:
        return {n: z.read(n) for n in z.namelist()}


SITE = {"index.html": b"<img src=img/logo.png>", "img/logo.png": PNG, "notes.txt": b"hello", "font.woff2": b"\x00\x01font"}


async def test_a_download_after_a_restart_has_every_file(client, tmp_path):
    repo_id = await _upload(client, SITE)
    shutil.rmtree(tmp_path / "uploaded_repos")                 # what a restart does
    assert await _downloaded(client, repo_id) == SITE


async def test_a_folder_with_nothing_to_index_survives_too(client, tmp_path):
    repo_id = await _upload(client, {"logo.png": PNG})
    shutil.rmtree(tmp_path / "uploaded_repos")
    assert await _downloaded(client, repo_id) == {"logo.png": PNG}


async def test_edits_win_over_the_saved_copy(client, db_session_maker, tmp_path):
    repo_id = await _upload(client, SITE)
    async with db_session_maker() as db:                       # an edit to a file that isn't indexed
        repo = await db.get(Repository, repo_id)
        repo.files = {**repo.files, "notes.txt": "edited"}
        await db.commit()
    shutil.rmtree(tmp_path / "uploaded_repos")
    assert (await _downloaded(client, repo_id))["notes.txt"] == b"edited"


async def test_secrets_are_never_stored_and_dependencies_are_skipped(client, db_session_maker, tmp_path):
    repo_id = await _upload(client, {**SITE, ".env": b"KEY=secret", "node_modules/p/logo.png": PNG})
    async with db_session_maker() as db:
        saved = await O.load_other_files(db, repo_id)
    with zipfile.ZipFile(io.BytesIO(saved)) as z:
        assert sorted(z.namelist()) == ["font.woff2", "img/logo.png", "notes.txt"]


async def test_files_over_the_limit_are_reported(client, monkeypatch):
    monkeypatch.setattr(O, "MAX_OTHER_FILES_BYTES", 40)
    repo_id = await _upload(client, {**SITE, "video.mp4": b"v" * 500})
    assert (await client.get(f"/repositories/{repo_id}")).json()["not_saved"] == ["video.mp4"]


async def test_indexing_saves_a_cloned_repositorys_files(client, db_session_maker, monkeypatch, tmp_path):
    from agent.repository import service, vector_store

    def clone(url, target):
        root = tmp_path / target
        (root / "img").mkdir(parents=True)
        (root / "a.py").write_bytes(b"x = 1")
        (root / "img/logo.png").write_bytes(PNG)
        return target

    async def indexed(**kw):
        return {"success": True}
    monkeypatch.setattr(service, "clone_github_repo", clone)
    monkeypatch.setattr(vector_store, "count_chunks", lambda c: 1)
    monkeypatch.setattr(M.task_manager, "index_repository_task", indexed)
    async with db_session_maker() as db:
        db.add(Repository(id="gh", user_id="u1", name="r", provider="github", url="https://github.com/a/b", collection_name="c"))
        await db.commit()
    assert (await client.post("/repositories/gh/index?session_id=s")).status_code == 200
    shutil.rmtree(tmp_path / "temp_repos")
    assert await _downloaded(client, "gh") == {"a.py": b"x = 1", "img/logo.png": PNG}


async def test_deleting_the_repository_deletes_its_saved_files(client, db_session_maker, monkeypatch):
    from agent.repository import vector_store
    monkeypatch.setattr(vector_store, "clear_collection", lambda name: None)
    repo_id = await _upload(client, SITE)
    assert (await client.delete(f"/repositories/{repo_id}")).status_code == 200
    async with db_session_maker() as db:
        assert await O.load_other_files(db, repo_id) is None


async def test_all_repositories_together_have_a_limit(client, db_session_maker, monkeypatch, tmp_path):
    first = await _upload(client, SITE)
    async with db_session_maker() as db:
        used = len(await O.load_other_files(db, first))
    monkeypatch.setattr(O, "MAX_ALL_OTHER_FILES_BYTES", used + 50)

    monkeypatch.setattr(M, "ADMIN_EMAILS", [""])               # an ordinary user may upload only one folder
    second = await _upload(client, SITE)                       # still added, but its images aren't kept
    assert (await client.get(f"/repositories/{second}")).json()["not_saved"] == ["font.woff2", "img/logo.png", "notes.txt"]
    shutil.rmtree(tmp_path / "uploaded_repos")
    assert list(await _downloaded(client, second)) == ["index.html"]
    assert await _downloaded(client, first) == SITE, "what was already saved stays"


async def test_a_full_store_keeps_what_a_repository_already_had(client, db_session_maker, monkeypatch, tmp_path):
    def packed(files):
        root = tmp_path / str(len(files))
        root.mkdir()
        for name, content in files.items():
            (root / name).write_bytes(content)
        return O.pack_other_files(str(root), [])

    repo_id = await _upload(client, SITE)
    monkeypatch.setattr(O, "MAX_ALL_OTHER_FILES_BYTES", 1)
    async with db_session_maker() as db:
        before = await O.load_other_files(db, repo_id)
        bigger = {"notes.txt": b"hello", "font.woff2": b"\x00\x01font", "a.png": PNG * 9, "b.png": PNG * 99}
        await O.save_other_files(db, repo_id, *packed(bigger))
        await db.commit()
        assert await O.load_other_files(db, repo_id) == before
        assert await O.files_left_out(db, repo_id) == ["a.png", "b.png"]

        await O.save_other_files(db, repo_id, *packed({"notes.txt": b"hello"}))     # smaller is always fine
        await db.commit()
        assert O._names(await O.load_other_files(db, repo_id)) == ["notes.txt"]
        assert await O.files_left_out(db, repo_id) == []
