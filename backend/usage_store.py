"""Today's AI quota for the admin page: what was used, what is left, and when it comes back.

The two providers reset differently:
- Google (embeddings): the day's count goes back to zero at midnight Pacific time.
- Groq: no fixed reset. What was used drains away steadily, a full day's allowance every 24 hours. Its own errors show
  it: 1,498 tokens over a 200,000 limit asks for a wait of 10m47s, which is exactly 200,000 / 24h.
"""
import logging
import os
from datetime import datetime, timedelta, timezone
from typing import Iterable, Optional, Tuple
from zoneinfo import ZoneInfo

from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert

from agent import usage
from agent.llm_client import LLM_PROVIDER, MODEL_NAME
from backend.db_models import ApiUsage

logger = logging.getLogger(__name__)

# Free-tier limits, checked against the real keys on 2026-12-24. Neither provider reports these two in a normal reply.
EMBEDDINGS_PER_DAY = int(os.getenv("EMBEDDINGS_PER_DAY", "1000"))
GROQ_TOKENS_PER_DAY = int(os.getenv("GROQ_TOKENS_PER_DAY", "200000"))
GROQ_REQUESTS_PER_DAY = int(os.getenv("GROQ_REQUESTS_PER_DAY", "100"))   # until Groq's first reply reports the real one

PACIFIC = ZoneInfo("America/Los_Angeles")
DAY = timedelta(days=1)


async def save_usage(db) -> None:
    """Add what was counted since the last save. Never raises: losing a count must not break a run."""
    taken = usage.take_pending()
    if not taken:
        return
    try:
        for (hour, name), (calls, tokens) in taken.items():
            row = insert(ApiUsage).values(hour=hour, name=name, calls=calls, tokens=tokens)
            await db.execute(row.on_conflict_do_update(
                index_elements=[ApiUsage.hour, ApiUsage.name],
                set_={"calls": ApiUsage.calls + row.excluded.calls, "tokens": ApiUsage.tokens + row.excluded.tokens},
            ))
        await db.commit()
    except Exception as e:   # noqa: BLE001
        await db.rollback()
        usage.put_back(taken)
        logger.warning(f"could not save API usage, will retry: {e}")


def pacific_day(now: datetime) -> Tuple[datetime, datetime]:
    """Start and end of the current Pacific day. Not always 24 hours apart: clocks change twice a year."""
    today = now.astimezone(PACIFIC).date()
    start, end = (datetime.combine(d, datetime.min.time(), PACIFIC) for d in (today, today + DAY))
    return start.astimezone(timezone.utc), end.astimezone(timezone.utc)


def drained(amounts: Iterable[Tuple[datetime, int]], limit: int, now: datetime) -> float:
    """How much of a steadily refilling daily limit is still in use, from (time, amount) pairs, oldest first."""
    level, last = 0.0, None
    for at, amount in amounts:
        if last is not None:
            level = max(0.0, level - limit * ((at - last) / DAY))
        level, last = level + amount, at
    return max(0.0, level - limit * ((now - last) / DAY)) if last else 0.0


def _refilling(used: float, limit: int, now: datetime, reported_at: Optional[datetime] = None) -> dict:
    return {
        "limit": limit, "used": round(used), "remaining": max(0, limit - round(used)),
        "full_at": (now + DAY * (used / limit)).isoformat() if round(used) else None,
        "reported_at": reported_at.isoformat() if reported_at else None,     # None: counted by this app, not Groq
    }


async def quota_status(db, now: Optional[datetime] = None) -> dict:
    now = now or datetime.now(timezone.utc)
    await save_usage(db)
    rows = (await db.execute(
        select(ApiUsage).where(ApiUsage.hour >= now - 3 * DAY).order_by(ApiUsage.hour)
    )).scalars().all()

    day_start, day_end = pacific_day(now)
    embedded = sum(r.calls for r in rows if r.name == usage.EMBEDDINGS and r.hour >= day_start)
    exhausted = usage.embeddings_exhausted_at is not None and usage.embeddings_exhausted_at >= day_start
    status = {"embeddings": {
        "model": "gemini-embedding-001", "limit": EMBEDDINGS_PER_DAY, "used": embedded,
        "remaining": 0 if exhausted else max(0, EMBEDDINGS_PER_DAY - embedded),
        "exhausted": exhausted, "resets_at": day_end.isoformat(),
    }, "groq": None}

    if LLM_PROVIDER == "groq":
        groq = [r for r in rows if r.name == "groq"]
        reported = usage.groq_requests
        if reported:
            limit, at = reported["limit"], reported["at"]
            requests = _refilling(drained([(at, limit - reported["remaining"])], limit, now), limit, now, at)
        else:
            requests = _refilling(drained([(r.hour, r.calls) for r in groq], GROQ_REQUESTS_PER_DAY, now), GROQ_REQUESTS_PER_DAY, now)
        status["groq"] = {
            "model": MODEL_NAME, "requests": requests,
            "tokens": _refilling(drained([(r.hour, r.tokens) for r in groq], GROQ_TOKENS_PER_DAY, now), GROQ_TOKENS_PER_DAY, now),
        }
    return status
