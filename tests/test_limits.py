"""Limits that keep one user from using up the free quotas, the disk or the database for everyone."""
import asyncio
import subprocess
from datetime import datetime, timezone

import httpx
import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select

import agent.repository.service as S
import backend.main as M
import backend.usage_store as U
from agent import usage
from backend import background_tasks as BT
from backend import guardrails as G
from backend.db_models import ApiUsage, Repository, User


@pytest.fixture(autouse=True)
def clean_usage():
    usage.take_pending()
    yield
    usage.take_pending()


# ---------------------------------------------------------------- cloning

@pytest.fixture
def origin(tmp_path):
    """A repository with two commits, reachable as a "GitHub" URL."""
    path = tmp_path / "github.com" / "someone" / "repo"
    path.mkdir(parents=True)

    def git(*args):
        subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@t", "-c", "commit.gpgsign=false", *args],
                       cwd=path, check=True, capture_output=True)
    git("init", "-q")
    for n in ("one", "two"):
        (path / f"{n}.py").write_text(n * 200)
        git("add", "-A")
        git("commit", "-qm", n)
    return path.as_uri()


def test_a_clone_takes_only_the_latest_version(origin, tmp_path):
    cloned = S.clone_github_repo(origin, str(tmp_path / "c"))
    log = subprocess.run(["git", "log", "--oneline"], cwd=cloned, capture_output=True, text=True).stdout
    assert len(log.splitlines()) == 1 and (tmp_path / "c" / "one.py").exists()


@pytest.mark.parametrize("limit,value,message", [
    ("MAX_CLONE_BYTES", 100, "too large"), ("CLONE_TIMEOUT_SEC", -1, "took too long")])
def test_a_clone_that_is_too_big_or_slow_is_refused_and_removed(origin, tmp_path, monkeypatch, limit, value, message):
    monkeypatch.setattr(S, limit, value)
    with pytest.raises(S.RepositoryRefused, match=message) as refused:
        S.clone_github_repo(origin, str(tmp_path / "c"))
    assert not (tmp_path / "c").exists()
    assert BT._indexing_message(refused.value) == str(refused.value), "the page shows the reason as it is"


# ---------------------------------------------------------------- indexing

class _Budget:
    def __init__(self, refuse=False):
        self.asked, self.spent, self.refuse = None, 0, refuse

    def approve(self, total, needed):
        self.asked = (total, needed)
        if self.refuse:
            raise S.RepositoryRefused("no")


@pytest.fixture
def store(monkeypatch):
    """The vector store, reduced to what was embedded."""
    embedded = []
    monkeypatch.setattr(S, "get_file_hashes", lambda c: {})
    monkeypatch.setattr(S, "get_files_in_collection", lambda c: set())
    monkeypatch.setattr(S, "set_file_hash", lambda *a: None)
    monkeypatch.setattr(S, "index_chunks", lambda chunks, c: embedded.extend(chunks))
    return embedded


def test_indexing_asks_before_embedding_anything(make_repo, store):
    repo = make_repo({f"f{i}.py": f"def f{i}():\n    return {i}\n" for i in range(4)})
    with pytest.raises(S.RepositoryRefused):
        S.index_repository(str(repo), "c", budget=_Budget(refuse=True))
    assert store == []

    budget = _Budget()
    S.index_repository(str(repo), "c", budget=budget)
    assert budget.asked == (len(store), len(store)) and budget.spent == len(store) > 0


@pytest.mark.integration
async def test_a_budget_enforces_each_limit_and_returns_what_was_not_used(db_session_maker, monkeypatch):
    monkeypatch.setattr(U, "MAX_REPO_PIECES", 50)
    monkeypatch.setattr(U, "INDEX_PIECES_PER_USER_PER_DAY", 60)
    monkeypatch.setattr(U, "INDEX_PIECES_PER_DAY", 100)

    def budget(user):
        return U.IndexBudget(user, db_session_maker)

    async def approve(b, total, needed):
        await asyncio.to_thread(b.approve, total, needed)

    with pytest.raises(S.RepositoryRefused, match="too large to index: .* 51 .* 50"):
        await approve(budget("u1"), 51, 51)

    first = budget("u1")
    await approve(first, 50, 40)
    first.spent = 30
    await first.settle()                                                 # 10 come back: u1 has used 30
    await approve(budget("u1"), 30, 30)                                  # exactly up to u1's 60
    with pytest.raises(S.RepositoryRefused, match="Please try again in"):
        await approve(budget("u1"), 1, 1)

    results = await asyncio.gather(*(approve(budget(f"v{i}"), 30, 30) for i in range(3)), return_exceptions=True)
    assert sum(r is None for r in results) == 1, "only 40 of everyone's 100 were left, so one more fits, not three"
    await approve(budget("u1"), 50, 0)                                   # nothing changed: always allowed


@pytest.mark.integration
async def test_yesterdays_indexing_does_not_count(db_session_maker, monkeypatch):
    monkeypatch.setattr(U, "INDEX_PIECES_PER_USER_PER_DAY", 10)
    start, _ = U.pacific_day(datetime.now(timezone.utc))
    async with db_session_maker() as db:
        db.add(ApiUsage(hour=start.replace(year=start.year - 1), name="indexing:u1", calls=10, tokens=0))
        await db.commit()
    await asyncio.to_thread(U.IndexBudget("u1", db_session_maker).approve, 10, 10)


def test_reindexing_after_an_edit_is_capped_too():
    budget = U.RefreshBudget()
    budget.approve(5000, U.MAX_REFRESH_PIECES)
    with pytest.raises(S.RepositoryRefused):
        budget.approve(5000, U.MAX_REFRESH_PIECES + 1)


# ---------------------------------------------------------------- endpoints

@pytest.fixture
async def client(db_session_maker, monkeypatch, tmp_path):
    async def get_db():
        async with db_session_maker() as db:
            yield db
    async with db_session_maker() as db:
        db.add(User(id="u1", email="u1@example.com", name="u1", provider="google"))
        await db.flush()
        db.add(Repository(id="r1", user_id="u1", name="r", provider="github", collection_name="c1"))
        await db.commit()
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(M, "indexing_repositories", set())
    monkeypatch.setattr(M, "ADMIN_EMAILS", {"u1@example.com"})           # admins are held to these limits as well
    M.app.dependency_overrides[M.get_db] = get_db
    M.app.dependency_overrides[M.get_current_user] = lambda: {"sub": "u1", "email": "u1@example.com"}
    try:
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=M.app), base_url="http://test") as c:
            yield c
    finally:
        M.app.dependency_overrides.clear()


@pytest.mark.integration
async def test_a_repository_is_indexed_once_at_a_time(client, monkeypatch):
    monkeypatch.setattr(M, "_run_indexing_task", lambda **kw: None)      # still running, as far as the endpoint knows
    assert (await client.post("/repositories/r1/index?session_id=a")).status_code == 200
    r = await client.post("/repositories/r1/index?session_id=b")
    assert r.status_code == 409 and "already being indexed" in r.json()["message"]


@pytest.mark.integration
async def test_a_finished_or_failed_run_frees_the_repository(client, db_session_maker, monkeypatch):
    monkeypatch.setattr(M, "async_session", db_session_maker)

    async def broken(*a, **kw):
        raise RuntimeError("boom")
    monkeypatch.setattr(M.task_manager, "index_repository_task", broken)
    monkeypatch.setattr(S, "clone_github_repo", broken)
    for session in ("a", "b"):
        assert (await client.post(f"/repositories/r1/index?session_id={session}")).status_code == 200


@pytest.mark.integration
@pytest.mark.parametrize("limit,value,files,message", [
    ("MAX_UPLOAD_FILES", 2, 3, "2 files"), ("MAX_UPLOAD_BYTES", 100, 1, "MB")])
async def test_an_upload_over_the_limit_is_refused_with_the_reason(client, db_session_maker, monkeypatch, tmp_path, limit, value, files, message):
    monkeypatch.setattr(M, limit, value)
    r = await client.post("/upload-folder", data={"repository_name": "big"},
                          files=[("files", (f"x/{i}.py", b"y" * 200)) for i in range(files)])
    assert r.status_code == 413 and message in r.json()["message"], r.text
    assert not (tmp_path / "uploaded_repos").exists()
    async with db_session_maker() as db:
        assert (await db.execute(select(Repository.id))).scalars().all() == ["r1"]


@pytest.mark.integration
async def test_more_than_a_thousand_files_can_be_allowed(client, monkeypatch):
    """The framework refuses over 1,000 by itself unless told otherwise."""
    monkeypatch.setattr(M, "MAX_UPLOAD_FILES", 1100)
    r = await client.post("/upload-folder", data={"repository_name": "many"},
                          files=[("files", (f"x/{i}.txt", b"y")) for i in range(1050)])
    assert r.status_code == 200, r.text


@pytest.mark.integration
async def test_an_upload_needs_a_name_and_files(client):
    assert (await client.post("/upload-folder", data={"repository_name": "x"}, files={"other": ("a", b"")})).status_code == 422
    assert (await client.post("/upload-folder", files={"files": ("x/a.py", b"1")})).status_code == 422


def test_chat_limits_fit_groqs_free_hundred_requests():
    assert (G.LIMIT_PER_HOUR, G.LIMIT_PER_DAY) == (10, 20)


# ---------------------------------------------------------------- what outsiders and users can see

def test_metrics_need_a_key_in_production(monkeypatch):
    c = TestClient(M.app)
    assert c.get("/metrics").status_code == 200                          # local development
    monkeypatch.setattr(M, "IN_PRODUCTION", True)
    monkeypatch.delenv("METRICS_TOKEN", raising=False)
    assert c.get("/metrics").status_code == 404
    monkeypatch.setenv("METRICS_TOKEN", "k3y")
    assert c.get("/metrics", headers={"Authorization": "Bearer nope"}).status_code == 404
    assert c.get("/metrics", headers={"Authorization": "Bearer k3y"}).status_code == 200


def test_api_docs_are_off_in_production():
    code = ("import backend.main as M; from fastapi.testclient import TestClient; c = TestClient(M.app); "
            "print([c.get(p).status_code for p in ('/docs', '/redoc', '/openapi.json')])")
    import os, sys
    from pathlib import Path
    out = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, cwd=Path(__file__).parent.parent,
                         env={**os.environ, "DYNO": "web.1"})
    assert "[404, 404, 404]" in out.stdout, out.stderr[-500:]
    assert TestClient(M.app).get("/docs").status_code == 200


async def test_a_failed_generation_shows_a_friendly_message(monkeypatch, tmp_path):
    raw = "Error code: 429 - Rate limit reached in organization `org_123` on requests per day (RPD): Limit 100. Try again in 14m24s"
    sent = []

    async def record(session_id, update):
        sent.append(update)
    monkeypatch.setattr(BT.manager, "broadcast_to_session", record)
    mgr = BT.BackgroundTaskManager(max_workers=1)

    def fail(*a, **kw):
        raise RuntimeError(raw)
    monkeypatch.setattr(mgr, "_run_project_generation_agent", fail)
    out = await mgr.execute_project_generation("s", "make it", str(tmp_path))
    assert out["error"] == raw                                           # the run store and evals read this
    assert out["user_message"] == "We've hit today's AI usage limit. Please try again later."
    assert [f["error"] for f in sent if f["type"] == "error"] == [out["user_message"]]


@pytest.mark.integration
async def test_the_raw_error_never_leaves_the_server(client, db_session_maker, monkeypatch):
    from backend.db_models import Project
    monkeypatch.setattr(M, "async_session", db_session_maker)

    async def failed(**kw):
        return {"success": False, "error": "raw org_123", "user_message": "Friendly.", "metrics": None}
    monkeypatch.setattr(M.task_manager, "execute_project_generation", failed)
    async with db_session_maker() as db:
        db.add(Project(id="p1", user_id="u1", name="p", prompt="x", files={}))
        await db.commit()
    assert (await client.post("/generate", json={"prompt": "x", "mode": "generation", "project_id": "p1", "session_id": "s1"})).status_code == 200
    assert (await client.get("/projects/p1")).json()["error_message"] == "Friendly."
    assert (await client.get("/sessions/s1")).json()["result"]["error"] == "Friendly."
