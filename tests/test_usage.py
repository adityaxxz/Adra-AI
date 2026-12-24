"""The admin page's quota numbers: counted per hour, Google's day ends at midnight Pacific, Groq's drains steadily."""
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import httpx
import pytest
from sqlalchemy import select

import backend.main as M
import backend.usage_store as U
from agent import usage
from backend.db_models import ApiUsage, User, UserRole

NOW = datetime(2026, 12, 24, 12, 30, tzinfo=timezone.utc)          # 04:30 Pacific


@pytest.fixture(autouse=True)
def clean():
    usage.take_pending()
    usage.groq_requests = usage.embeddings_exhausted_at = None
    yield
    usage.take_pending()
    usage.groq_requests = usage.embeddings_exhausted_at = None


def test_the_pacific_day_handles_winter_summer_and_clock_changes():
    def utc(*a):
        return datetime(*a, tzinfo=timezone.utc)
    assert U.pacific_day(NOW) == (utc(2026, 12, 24, 8), utc(2026, 12, 25, 8))
    assert U.pacific_day(utc(2026, 7, 1, 6, 59)) == (utc(2026, 6, 30, 7), utc(2026, 7, 1, 7))
    assert U.pacific_day(utc(2026, 3, 8, 12)) == (utc(2026, 3, 8, 8), utc(2026, 3, 9, 7))      # a 23-hour day


def test_groqs_quota_drains_at_the_rate_its_errors_show():
    # Real 429: "Limit 200000, Used 199400, Requested 2098. Please try again in 10m47.136s"
    after = NOW + timedelta(minutes=10, seconds=47.136)
    assert U.drained([(NOW, 199400)], 200_000, after) + 2098 == pytest.approx(200_000, abs=1)
    assert U.drained([(NOW - timedelta(days=2), 150_000), (NOW, 10)], 200_000, NOW) == 10       # fully drained between
    assert U.drained([], 200_000, NOW) == 0


def test_groqs_own_report_is_read_from_its_headers():
    usage.read_groq_headers(SimpleNamespace(headers={
        "x-ratelimit-limit-requests": "100", "x-ratelimit-remaining-requests": "98"}))
    assert (usage.groq_requests["limit"], usage.groq_requests["remaining"]) == (100, 98)
    usage.read_groq_headers(SimpleNamespace(headers={}))                                        # a reply without them
    assert usage.groq_requests["remaining"] == 98


def test_embedding_calls_and_a_used_up_day_are_noted(monkeypatch):
    from agent.repository import embeddings as E
    monkeypatch.setattr(E, "embeddings", SimpleNamespace(embed_query=lambda text, task_type: [0.1]))
    E.embed_text("x", task_type="RETRIEVAL_QUERY")
    assert [v for v in usage.take_pending().values()] == [[1, 0]] and usage.embeddings_exhausted_at is None

    def used_up(text, task_type):
        raise RuntimeError("429 RESOURCE_EXHAUSTED EmbedContentRequestsPerDayPerUserPerProjectPerModel-FreeTier, retry in 20h14m")
    monkeypatch.setattr(E, "embeddings", SimpleNamespace(embed_query=used_up))
    with pytest.raises(RuntimeError):
        E.embed_text("x", task_type="RETRIEVAL_QUERY")
    assert usage.take_pending() == {} and usage.embeddings_exhausted_at is not None


def test_llm_calls_are_counted_with_their_tokens():
    from agent.observability import record_call
    record_call("m", "groq", {"input_tokens": 70, "output_tokens": 30}, 5.0)
    record_call("m", "groq", None, 5.0)
    assert list(usage.take_pending().values()) == [[2, 100]]


@pytest.mark.integration
async def test_counts_add_up_across_saves(db_session_maker):
    async with db_session_maker() as db:
        for _ in range(2):
            usage.count("groq", tokens=50)
            usage.count(usage.EMBEDDINGS, calls=3)
            await U.save_usage(db)
        rows = (await db.execute(select(ApiUsage.name, ApiUsage.calls, ApiUsage.tokens).order_by(ApiUsage.name))).all()
    totals = {}
    for name, calls, tokens in rows:         # two rows each if the clock passed the hour in between
        c, t = totals.get(name, (0, 0))
        totals[name] = (c + calls, t + tokens)
    assert totals == {"embeddings": (6, 0), "groq": (2, 100)}


async def test_counts_survive_a_failed_save():
    class Broken:
        async def execute(self, *a): raise RuntimeError("db down")
        async def rollback(self): pass
    usage.count("groq", tokens=5)
    await U.save_usage(Broken())
    assert list(usage.take_pending().values()) == [[1, 5]]


@pytest.mark.integration
async def test_the_status_uses_each_providers_own_reset(db_session_maker):
    midnight = datetime(2026, 12, 24, 8, tzinfo=timezone.utc)
    async with db_session_maker() as db:
        db.add_all([
            ApiUsage(hour=midnight - timedelta(hours=1), name="embeddings", calls=900, tokens=0),     # yesterday
            ApiUsage(hour=midnight, name="embeddings", calls=120, tokens=0),
            ApiUsage(hour=NOW - timedelta(hours=12), name="groq", calls=30, tokens=150_000),
        ])
        await db.commit()
        status = await U.quota_status(db, NOW)
        assert status["embeddings"]["used"] == 120 and status["embeddings"]["remaining"] == 880
        assert status["embeddings"]["resets_at"] == "2026-12-25T08:00:00+00:00"
        assert status["groq"]["tokens"]["used"] == 50_000                                            # half a day drained 100k
        assert datetime.fromisoformat(status["groq"]["tokens"]["full_at"]) == NOW + timedelta(hours=6)
        assert status["groq"]["requests"]["reported_at"] is None and status["groq"]["requests"]["used"] == 0

        usage.groq_requests = {"limit": 100, "remaining": 40, "at": NOW - timedelta(hours=6)}
        usage.embeddings_exhausted_at = NOW
        status = await U.quota_status(db, NOW)
        assert (status["groq"]["requests"]["used"], status["groq"]["requests"]["limit"]) == (35, 100)  # 60, 25 came back
        assert status["embeddings"]["exhausted"] and status["embeddings"]["remaining"] == 0

        usage.embeddings_exhausted_at = midnight - timedelta(hours=2)                                # yesterday's news
        assert (await U.quota_status(db, NOW))["embeddings"]["remaining"] == 880


@pytest.mark.integration
async def test_the_quota_page_is_for_admins_only(db_session_maker):
    async def get_db():
        async with db_session_maker() as db:
            yield db
    async with db_session_maker() as db:
        db.add(User(id="a", email="a@x.com", name="a", provider="google", role=UserRole.ADMIN))
        db.add(User(id="u", email="u@x.com", name="u", provider="google"))
        await db.commit()
    M.app.dependency_overrides[M.get_db] = get_db
    try:
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=M.app), base_url="http://test") as c:
            for user, expected in (("u", 403), ("a", 200)):
                M.app.dependency_overrides[M.get_current_user] = lambda user=user: {"sub": user}
                assert (await c.get("/admin/quota")).status_code == expected
    finally:
        M.app.dependency_overrides.clear()
