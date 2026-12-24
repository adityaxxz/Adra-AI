"""Chats are saved per user, so every browser they sign in from shows the same conversation."""
import asyncio

import httpx
import pytest
from sqlalchemy import func, select

import backend.main as M
from backend.chat_store import merge_messages
from backend.db_models import Chat, Repository, User
from backend.websocket_manager import ConnectionManager

URL = "/repositories/r1/chats"


@pytest.fixture
async def client(db_session_maker):
    """Signed in as `client.user` (u1, who owns r1 and r1b). u2 owns r2."""
    async def get_db():
        async with db_session_maker() as db:
            yield db

    async with db_session_maker() as db:
        for uid in ("u1", "u2"):
            db.add(User(id=uid, email=f"{uid}@example.com", name=uid, provider="google"))
        await db.flush()
        for rid, uid in (("r1", "u1"), ("r1b", "u1"), ("r2", "u2")):
            db.add(Repository(id=rid, user_id=uid, name="repo", provider="github", collection_name=rid))
        await db.commit()

    M.app.dependency_overrides[M.get_db] = get_db
    try:
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=M.app), base_url="http://test") as c:
            c.user = "u1"
            M.app.dependency_overrides[M.get_current_user] = lambda: {"sub": c.user}
            yield c
    finally:
        M.app.dependency_overrides.clear()


def _msg(mid, second=0, **extra):
    return {"id": mid, "role": "user", "content": mid, "timestamp": f"2026-12-24T10:00:{second:02d}.000Z", **extra}


async def _save(client, *messages, chat="c1", title="Hello", url=URL):
    return await client.put(f"{url}/{chat}", json={"title": title, "messages": list(messages)})


def test_merging_updates_by_id_and_keeps_the_order_written():
    stored = [_msg("a", 1), _msg("c", 3)]
    merged = merge_messages(stored, [_msg("b", 2), _msg("a", 1, rating="up")])
    assert [m["id"] for m in merged] == ["a", "b", "c"] and merged[0]["rating"] == "up"


@pytest.mark.integration
async def test_a_chat_saved_in_one_browser_opens_in_another(client):
    reply = _msg("a1", 2, role="assistant", editedFiles={"a.py": "x"}, originalFiles={"a.py": None})
    assert (await _save(client, _msg("q1", 1))).status_code == 200
    assert (await _save(client, reply)).status_code == 200

    [listed] = (await client.get(URL)).json()
    assert listed["id"] == "c1" and listed["title"] == "Hello" and "messages" not in listed
    assert (await client.get(f"{URL}/c1")).json()["messages"] == [_msg("q1", 1), reply]


@pytest.mark.integration
async def test_two_browsers_writing_at_once_keep_both_messages(client):
    results = await asyncio.gather(*(_save(client, _msg(f"m{i}", i)) for i in range(6)))    # also races to create it
    assert [r.status_code for r in results] == [200] * 6
    assert [m["id"] for m in (await client.get(f"{URL}/c1")).json()["messages"]] == [f"m{i}" for i in range(6)]


@pytest.mark.integration
async def test_chats_are_listed_by_their_last_message(client):
    await _save(client, _msg("new", 30), chat="newer")
    await _save(client, _msg("old", 5), chat="older")         # uploaded later, but last talked in earlier
    assert [c["id"] for c in (await client.get(URL)).json()] == ["newer", "older"]


@pytest.mark.integration
async def test_nobody_can_reach_another_users_chats(client, db_session_maker):
    await _save(client, _msg("secret"))
    client.user = "u2"
    assert (await client.get(URL)).status_code == 404
    assert (await client.get(f"{URL}/c1")).status_code == 404
    assert (await _save(client, _msg("x"))).status_code == 404
    assert (await _save(client, _msg("x"), url="/repositories/r2/chats")).status_code == 404     # same chat id, own repo
    await client.delete(f"{URL}/c1")
    client.user = "u1"
    assert [m["id"] for m in (await client.get(f"{URL}/c1")).json()["messages"]] == ["secret"]
    assert (await client.get("/repositories/r1b/chats/c1")).status_code == 404                   # other repo


@pytest.mark.integration
async def test_deleting_a_chat_or_its_repository_removes_it(client, db_session_maker, monkeypatch):
    from agent.repository import vector_store
    monkeypatch.setattr(vector_store, "clear_collection", lambda name: None)
    await _save(client, _msg("a"))
    await _save(client, _msg("b"), chat="c2")
    assert (await client.delete(f"{URL}/c1")).status_code == 200
    assert [c["id"] for c in (await client.get(URL)).json()] == ["c2"]
    assert (await client.delete("/repositories/r1")).status_code == 200
    async with db_session_maker() as db:
        assert (await db.execute(select(func.count(Chat.id)))).scalar() == 0


@pytest.mark.integration
async def test_a_rename_lasts_and_is_private(client):
    await _save(client, _msg("a", 1), title="First question")
    assert (await client.patch(f"{URL}/c1", json={"title": "  Login work  "})).json() == {"title": "Login work"}
    await _save(client, _msg("b", 2), title="First question")              # another browser, still showing the old title
    assert (await client.get(URL)).json()[0]["title"] == "Login work"
    assert (await client.patch(f"{URL}/c1", json={"title": "   "})).status_code == 422
    client.user = "u2"
    assert (await client.patch(f"{URL}/c1", json={"title": "mine now"})).status_code == 404


@pytest.mark.integration
async def test_oversized_and_malformed_saves_are_refused(client, monkeypatch):
    assert (await client.put(f"{URL}/c1", json={"title": "x", "messages": [{"role": "user"}]})).status_code == 422
    assert (await client.put(f"{URL}/c1", json={"title": "x", "messages": []})).status_code == 422
    monkeypatch.setattr(M, "MAX_CHAT_SAVE_BYTES", 100)
    assert (await _save(client, _msg("a", content="x" * 200))).status_code == 413


@pytest.mark.integration
async def test_every_change_is_announced_to_the_user(client, monkeypatch):
    sent = []

    async def record(user_id, channel, message):
        sent.append((user_id, channel, message))
    monkeypatch.setattr(M.manager, "send_to_user", record)
    await client.put(f"{URL}/c1", json={"title": "x", "messages": [_msg("a")], "origin": "tab-1"})
    await client.delete(f"{URL}/c1?origin=tab-2")
    event = {"type": "chat_changed", "repository_id": "r1", "chat_id": "c1"}
    assert sent == [("u1", "chats", {**event, "origin": "tab-1"}), ("u1", "chats", {**event, "origin": "tab-2"})]


async def test_an_announcement_reaches_only_that_users_browsers():
    class Socket:
        def __init__(self):
            self.sent = []

        async def send_json(self, message):
            self.sent.append(message)

    manager, brave, chrome, stranger = ConnectionManager(), Socket(), Socket(), Socket()
    for socket, user in ((brave, "u1"), (chrome, "u1"), (stranger, "u2")):
        await manager.connect(socket, "chats", user)
        socket.sent.clear()
    await manager.send_to_user("u1", "chats", {"type": "chat_changed"})
    assert brave.sent == chrome.sent == [{"type": "chat_changed"}] and stranger.sent == []
