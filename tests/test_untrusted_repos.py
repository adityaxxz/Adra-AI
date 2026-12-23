"""Repositories and uploads are untrusted: they must never read or write outside their own folder, or share one."""
import os
import subprocess

import httpx
import pytest
from sqlalchemy import select

import agent.repository.service as S
import backend.main as M
from agent.repository.scanner import scan_repository
from backend.db_models import Repository, User


def _symlink(target, link):
    try:
        os.symlink(target, link)
    except OSError:
        pytest.skip("this machine can't create symlinks (Windows without Developer Mode); CI runs it on Linux")


@pytest.fixture
async def client(db_session_maker, monkeypatch, tmp_path):
    """Signed in as u1, running in an empty folder."""
    async def get_db():
        async with db_session_maker() as db:
            yield db

    async with db_session_maker() as db:
        db.add(User(id="u1", email="u1@example.com", name="u1", provider="google"))
        await db.commit()
    app_dir = tmp_path / "app"
    app_dir.mkdir()
    monkeypatch.chdir(app_dir)
    M.app.dependency_overrides[M.get_db] = get_db
    M.app.dependency_overrides[M.get_current_user] = lambda: {"sub": "u1"}
    try:
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=M.app), base_url="http://test") as c:
            yield c
    finally:
        M.app.dependency_overrides.clear()


def _all_files(root):
    return sorted(p.relative_to(root).as_posix() for p in root.rglob("*") if p.is_file())


# ---------------------------------------------------------------- links inside a repository

@pytest.fixture
def repo_with_links(tmp_path):
    """A repo whose links point at a server file, a server folder and one of its own files."""
    outside = tmp_path / "server"
    outside.mkdir()
    (outside / "secret.md").write_text("SECRET_KEY=abc")
    repo = tmp_path / "repo"
    repo.mkdir()
    (repo / "real.md").write_text("hello")
    _symlink(outside / "secret.md", repo / "notes.md")
    _symlink(outside, repo / "docs")
    _symlink(repo / "real.md", repo / "alias.md")
    return repo


def test_links_are_never_indexed_or_saved(repo_with_links):
    assert [f.path for f in scan_repository(str(repo_with_links))] == ["real.md"]
    assert S.snapshot_repo_files(str(repo_with_links)) == {"real.md": "hello"}


@pytest.mark.integration
async def test_the_files_panel_never_shows_a_link(client, db_session_maker, repo_with_links):
    async with db_session_maker() as db:
        # `files` lists the links too: that path is read separately from the folder walk
        db.add(Repository(id="r1", user_id="u1", name="r", provider="github", local_path=str(repo_with_links),
                          collection_name="c1", files={"real.md": "hello", "notes.md": "", "docs/secret.md": ""}))
        await db.commit()
    assert (await client.get("/repositories/r1")).json()["files"] == {"real.md": "hello"}


def test_cloning_turns_links_into_plain_text_files(tmp_path):
    def git(*args, **kw):
        return subprocess.run(["git", *args], cwd=origin, check=True, capture_output=True, text=True, **kw).stdout.strip()

    origin = tmp_path / "github.com" / "someone" / "evil"
    origin.mkdir(parents=True)
    git("init", "-q")
    blob = git("hash-object", "-w", "--stdin", input="/proc/self/environ")
    git("update-index", "--add", "--cacheinfo", f"120000,{blob},notes.md")       # a symlink, even on Windows
    git("-c", "user.name=t", "-c", "user.email=t@t", "-c", "commit.gpgsign=false", "commit", "-qm", "x")

    cloned = S.clone_github_repo(origin.as_uri(), str(tmp_path / "clone"))
    notes = tmp_path / "clone" / "notes.md"
    assert not notes.is_symlink() and notes.read_text() == "/proc/self/environ"
    assert subprocess.run(["git", "config", "core.symlinks"], cwd=cloned, capture_output=True, text=True).stdout.strip() == "false"


@pytest.mark.integration
async def test_a_repository_opens_right_after_its_folder_moves(client, db_session_maker):
    """Saving the new folder expired `updated_at`, and reading it for the response failed with a 500."""
    async with db_session_maker() as db:
        db.add(Repository(id="moved", user_id="u1", name="r", provider="github", collection_name="c", files={"a.py": "1"}))
        await db.commit()
    r = await client.get("/repositories/moved")
    assert r.status_code == 200, r.text
    assert r.json()["files"] == {"a.py": "1"}


# ---------------------------------------------------------------- POST /upload-folder

@pytest.mark.integration
@pytest.mark.parametrize("filename", ["x/../../escaped.py", "x/a/../../../escaped.py", "x/{abs}/escaped.py", "x\\..\\..\\escaped.py", "x/.."])
async def test_an_upload_cannot_write_outside_its_folder(client, db_session_maker, tmp_path, filename):
    files = [("files", ("x/ok.py", b"1")), ("files", (filename.replace("{abs}", tmp_path.as_posix()), b"evil"))]
    r = await client.post("/upload-folder", data={"repository_name": "x"}, files=files)
    assert r.status_code == 400, r.text
    assert _all_files(tmp_path) == [], "the rest of a refused upload must not be left behind"
    async with db_session_maker() as db:
        assert (await db.execute(select(Repository))).scalars().all() == []


@pytest.mark.integration
async def test_the_repository_name_is_never_part_of_the_upload_path(client, db_session_maker, tmp_path):
    r = await client.post("/upload-folder", data={"repository_name": "../../evil"}, files={"files": ("x/src/a.py", b"1")})
    assert r.status_code == 200, r.text
    repo_id = r.json()["repository_id"]
    assert _all_files(tmp_path) == [f"app/uploaded_repos/{repo_id}/src/a.py"]
    async with db_session_maker() as db:
        repo = await db.get(Repository, repo_id)
    assert repo.name == "../../evil" and repo.files == {"src/a.py": "1"}


# ---------------------------------------------------------------- one folder per repository

def test_each_repository_is_cloned_into_its_own_folder():
    assert S.clone_dir_for("id-1") == "./temp_repos/id-1" != S.clone_dir_for("id-2")


@pytest.mark.integration
async def test_older_github_repositories_stop_sharing_a_folder(db_session_maker, monkeypatch, tmp_path):
    """Clones used to be named after the repository, so two users' "my-app" had one folder between them."""
    monkeypatch.chdir(tmp_path)
    rows = {
        "alice": dict(provider="github", local_path="temp_repos/my-app", files={"a.py": "ALICE"}),
        "bob": dict(provider="github", local_path="temp_repos/my-app", files={"b.py": "BOB"}),
        "never-indexed": dict(provider="github", local_path="temp_repos/my-app", files={}),
        "new": dict(provider="github", local_path="temp_repos/new", files={"n.py": "N"}),
        "upload": dict(provider="local", local_path="uploaded_repos/u1_x_1", files={"u.py": "U"}),
        "made": dict(provider="generated", local_path="temp_repos/generated_made", files={"m.py": "M"}),
    }
    async with db_session_maker() as db:
        db.add(User(id="u1", email="u1@example.com", name="u1", provider="google"))
        await db.flush()
        for rid, values in rows.items():
            db.add(Repository(id=rid, user_id="u1", name="my-app", collection_name=rid, **values))
        await db.commit()
        for _ in range(2):                       # runs at every startup
            await db.execute(M.SEPARATE_CLONE_FOLDERS)
        await db.commit()
        paths = dict((await db.execute(select(Repository.id, Repository.local_path))).all())

    assert paths == {
        "alice": "temp_repos/alice", "bob": "temp_repos/bob",
        "never-indexed": None,                   # nothing saved to restore: cloned again when it is indexed
        "new": "temp_repos/new", "upload": "uploaded_repos/u1_x_1", "made": "temp_repos/generated_made",
    }
    for rid, expected in (("alice", ["a.py"]), ("bob", ["b.py"])):
        assert os.listdir(S.ensure_repo_on_disk(paths[rid], rows[rid]["files"], rid)) == expected
