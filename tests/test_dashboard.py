"""What the dashboard shows besides the project and repository lists: recent chats, and how many requests are left."""
from datetime import datetime, timedelta, timezone

import httpx
import pytest
from fastapi import HTTPException
from sqlalchemy import select

import backend.guardrails as BG
import backend.main as M
from backend.db_models import AgentRun, Chat, Project, Repository, Session, SessionMode, User, UserRole

pytestmark = pytest.mark.integration

NOW = datetime(2026, 12, 24, 12, 0, tzinfo=timezone.utc)


@pytest.fixture
async def client(db_session_maker):
    """Signed in as `client.email`'s user id (u1). u1 owns r1 and r2; u2 owns r3."""
    async def get_db():
        async with db_session_maker() as db:
            yield db

    async with db_session_maker() as db:
        for uid in ("u1", "u2"):
            db.add(User(id=uid, email=f"{uid}@example.com", name=uid, provider="google"))
        await db.flush()
        for rid, uid in (("r1", "u1"), ("r2", "u1"), ("r3", "u2")):
            db.add(Repository(id=rid, user_id=uid, name=f"name of {rid}", provider="github", collection_name=rid))
        await db.commit()

    M.app.dependency_overrides[M.get_db] = get_db
    M.app.dependency_overrides[M.get_current_user] = lambda: {"sub": "u1", "email": "u1@example.com"}
    try:
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=M.app), base_url="http://test") as c:
            yield c
    finally:
        M.app.dependency_overrides.clear()


def _runs(*ages, user_id="u1", now=NOW):
    return [Session(id=f"{user_id}-{i}", user_id=user_id, mode=SessionMode.QUESTION_ANSWERING, messages=[],
                    is_active=False, created_at=now - age) for i, age in enumerate(ages)]


async def test_recent_chats_come_from_all_the_users_repositories_newest_first(client, db_session_maker):
    async with db_session_maker() as db:
        for i, repo in enumerate(["r1", "r2", "r1", "r2", "r1", "r2"]):
            db.add(Chat(id=f"c{i}", user_id="u1", repository_id=repo, title=f"chat {i}", messages=[],
                        updated_at=NOW - timedelta(hours=i)))
        db.add(Chat(id="other", user_id="u2", repository_id="r3", title="private", messages=[], updated_at=NOW))
        await db.commit()

    chats = (await client.get("/chats/recent")).json()
    assert [c["id"] for c in chats] == ["c0", "c1", "c2", "c3", "c4"]
    assert chats[1] == {"id": "c1", "title": "chat 1", "updatedAt": (NOW - timedelta(hours=1)).isoformat(),
                        "repositoryId": "r2", "repositoryName": "name of r2"}


async def test_the_request_count_and_when_the_next_one_comes_back(db_session_maker):
    async with db_session_maker() as db:
        db.add(User(id="u1", email="u1@example.com", name="u1", provider="google"))
        await db.flush()
        assert await BG.request_allowance(db, "u1", per_hour=10, per_day=20, now=NOW) == {
            "limit": 20, "left": 20, "next_at": None, "blocked_until": None}

        db.add_all(_runs(timedelta(hours=2), timedelta(hours=21), timedelta(hours=30)))     # the last is too old to count
        await db.commit()
        assert await BG.request_allowance(db, "u1", per_hour=10, per_day=20, now=NOW) == {
            "limit": 20, "left": 18, "next_at": (NOW + timedelta(hours=3)).isoformat(), "blocked_until": None}


@pytest.mark.parametrize("ages, left", [
    ([timedelta(minutes=5 * i + 1) for i in range(3)], 2),                          # the hourly limit, with some left today
    ([timedelta(hours=2 * i + 2) for i in range(5)], 0),                            # the daily limit
    ([timedelta(minutes=m) for m in (1, 2, 3, 700, 1400)], 0),                      # both: the later of the two counts
])
async def test_it_says_blocked_until_exactly_when_the_next_request_is_accepted(db_session_maker, ages, left):
    async with db_session_maker() as db:
        db.add(User(id="u1", email="u1@example.com", name="u1", provider="google"))
        await db.flush()
        db.add_all(_runs(*ages))
        await db.commit()
        limits = {"per_hour": 3, "per_day": 5}
        allowance = await BG.request_allowance(db, "u1", now=NOW, **limits)
        assert allowance["left"] == left
        free_at = datetime.fromisoformat(allowance["blocked_until"])
        with pytest.raises(HTTPException):
            await BG.enforce_rate_limit(db, "u1", now=free_at - timedelta(seconds=1), **limits)
        await BG.enforce_rate_limit(db, "u1", now=free_at + timedelta(seconds=1), **limits)


async def test_with_no_daily_limit_there_is_nothing_to_count(db_session_maker):
    async with db_session_maker() as db:
        allowance = await BG.request_allowance(db, "u1", per_hour=0, per_day=0, now=NOW)
    assert allowance == {"limit": None, "left": None, "next_at": None, "blocked_until": None}


async def test_a_user_who_made_their_one_project_is_told_they_cannot_make_another(client, monkeypatch):
    assert (await client.get("/me/limits")).json()["can_create_project"] is True
    project = await client.post("/projects", json={"name": "Todo", "prompt": "a todo app"})
    assert project.status_code == 200
    assert (await client.get("/me/limits")).json()["can_create_project"] is False

    await client.delete(f"/projects/{project.json()['id']}")                        # deleting it doesn't give it back
    assert (await client.get("/me/limits")).json()["can_create_project"] is False
    assert (await client.post("/projects", json={"name": "Two", "prompt": "x"})).status_code == 403

    monkeypatch.setattr(M, "ADMIN_EMAILS", ["u1@example.com"])
    assert (await client.get("/me/limits")).json()["can_create_project"] is True


async def test_it_says_which_kinds_of_repository_can_still_be_added(client, db_session_maker, monkeypatch):
    async def allowed():
        limits = (await client.get("/me/limits")).json()
        return limits["can_add_github"], limits["can_upload_folder"]

    async def add(provider):
        async with db_session_maker() as db:
            db.add(Repository(id=provider, user_id="u3", name="x", provider=provider, collection_name=provider))
            await db.commit()

    async with db_session_maker() as db:
        db.add(User(id="u3", email="u3@example.com", name="u3", provider="google"))
        await db.commit()
    M.app.dependency_overrides[M.get_current_user] = lambda: {"sub": "u3", "email": "u3@example.com"}
    await add("generated")                       # made from a project: counts towards neither
    assert await allowed() == (True, True)
    upload = {"data": {"repository_name": "x"}, "files": {"files": ("x/a.py", b"1")}}
    url = {"name": "x", "url": "https://github.com/a/b", "provider": "github"}
    await add("local")
    assert await allowed() == (True, False) and (await client.post("/upload-folder", **upload)).status_code == 403
    await add("github")
    assert await allowed() == (False, False) and (await client.post("/repositories", json=url)).status_code == 403
    monkeypatch.setattr(M, "ADMIN_EMAILS", ["u3@example.com"])
    assert await allowed() == (True, True)


@pytest.mark.parametrize("kind", ["repositories", "projects"])
async def test_deleting_does_not_give_requests_back_but_removes_what_they_held(client, db_session_maker, monkeypatch, kind):
    monkeypatch.setattr(BG, "LIMIT_PER_HOUR", 2)
    now = datetime.now(timezone.utc)
    column = {"repositories": "repository_id", "projects": "project_id"}[kind]
    async with db_session_maker() as db:
        db.add(Project(id="r1", user_id="u1", name="Todo", prompt="x", files={}))
        await db.flush()
        for run in _runs(timedelta(minutes=5), timedelta(minutes=10), timedelta(days=3), now=now):
            setattr(run, column, "r1")
            run.result = {"answer": "private"}
            db.add(run)
        await db.flush()
        db.add(AgentRun(id="a1", session_id="u1-0", mode="editing", user_prompt="private", status="success"))
        await db.commit()

    assert (await client.delete(f"/{kind}/r1")).status_code == 200
    assert (await client.get("/me/limits")).json()["requests"]["left"] == BG.LIMIT_PER_DAY - 2
    refused = await client.post("/generate", json={"prompt": "hello", "mode": "question_answering", "repository_id": "r2"})
    assert refused.status_code == 429

    async with db_session_maker() as db:
        kept = (await db.execute(select(Session))).scalars().all()
        assert len(kept) == 2, "the 3-day-old one no longer counts, so nothing of it is kept"
        assert not {s.id for s in kept} & {"u1-0", "u1-1"}, "a run still going must not find its session again"
        assert all(s.result is None and s.messages == [] and not s.repository_id and not s.project_id for s in kept)
        assert (await db.execute(select(AgentRun))).first() is None


async def test_only_those_who_can_open_the_admin_page_are_offered_it(client, db_session_maker, monkeypatch):
    async def offered_and_opens():
        return (await client.get("/me/limits")).json()["can_open_admin"], (await client.get("/admin/quota")).status_code
    assert await offered_and_opens() == (False, 403)
    monkeypatch.setattr(M, "ADMIN_EMAILS", ["u1@example.com"])
    assert await offered_and_opens() == (False, 403), "that list lifts the account limits; it doesn't open the page"
    async with db_session_maker() as db:
        (await db.get(User, "u1")).role = UserRole.ADMIN
        await db.commit()
    assert await offered_and_opens() == (True, 200)
