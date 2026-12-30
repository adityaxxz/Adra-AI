"""Today's AI quota for the admin page: what was used, what is left, and when it comes back.

The two providers reset differently:
- Google (embeddings): the day's count goes back to zero at midnight Pacific time.
- Groq: no fixed reset. What was used drains away steadily, a full day's allowance every 24 hours. Its own errors show
  it: 1,498 tokens over a 200,000 limit asks for a wait of 10m47s, which is exactly 200,000 / 24h.
"""
import asyncio
import logging
import os
from datetime import datetime, timedelta, timezone
from typing import Iterable, Optional, Tuple
from zoneinfo import ZoneInfo

from sqlalchemy import func, select
from sqlalchemy.dialects.postgresql import insert

from agent import usage
from agent.llm_client import BACKUP_MODEL, LLM_PROVIDER, MODEL_NAME
from agent.repository.service import RepositoryRefused
from backend.db_models import ApiUsage
from backend.guardrails import wait_text

logger = logging.getLogger(__name__)

# Free-tier limits, checked against the real keys on 2026-12-24. Neither provider reports these two in a normal reply.
EMBEDDINGS_PER_DAY = int(os.getenv("EMBEDDINGS_PER_DAY", "1000"))
GROQ_TOKENS_PER_DAY = int(os.getenv("GROQ_TOKENS_PER_DAY", "200000"))
GROQ_REQUESTS_PER_DAY = int(os.getenv("GROQ_REQUESTS_PER_DAY", "100"))   # until Groq's first reply reports the real one

GEMINI_REQUESTS_PER_DAY = int(os.getenv("GEMINI_REQUESTS_PER_DAY", "500"))   # the backup; the online-eval judge shares it

# Indexing limits, for everyone including admins: they share the one embedding quota. A piece is one chunk of code, and
# each costs one embedding. Indexing gets 800 of the day's 1,000, so questions (one each) and edits keep working.
MAX_REPO_PIECES = int(os.getenv("MAX_REPO_PIECES", "500"))
INDEX_PIECES_PER_USER_PER_DAY = int(os.getenv("INDEX_PIECES_PER_USER_PER_DAY", "500"))
INDEX_PIECES_PER_DAY = int(os.getenv("INDEX_PIECES_PER_DAY", "800"))
MAX_REFRESH_PIECES = int(os.getenv("MAX_REFRESH_PIECES", "200"))   # re-indexing the files one edit changed

# Searches by meaning from code editors (backend/mcp_server.py), one embedding each. An agent can ask for dozens in a row.
MCP_SEARCHES_PER_USER_PER_DAY = int(os.getenv("MCP_SEARCHES_PER_USER_PER_DAY", "30"))
MCP_SEARCHES_PER_DAY = int(os.getenv("MCP_SEARCHES_PER_DAY", "60"))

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
    }, "groq": None, "backup": None}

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
        if BACKUP_MODEL.lower() != "off":
            used = sum(r.calls for r in rows if r.name == "gemini" and r.hour >= day_start)
            status["backup"] = {"model": BACKUP_MODEL, "limit": GEMINI_REQUESTS_PER_DAY, "used": used,
                                "remaining": max(0, GEMINI_REQUESTS_PER_DAY - used), "resets_at": day_end.isoformat()}
    return status


_approving = asyncio.Lock()   # two runs must not both be given the last of the day's pieces


class IndexBudget:
    """One indexing run's share of the day's embeddings. Create it on the event loop; the run uses it from its thread."""

    def __init__(self, user_id: str, session_factory):
        self.user_id, self.session_factory, self.loop = user_id, session_factory, asyncio.get_running_loop()
        self.approved = self.spent = 0

    def approve(self, total: int, needed: int) -> None:
        """Set `needed` pieces aside, or raise RepositoryRefused if the repository or the day's use is over a limit."""
        asyncio.run_coroutine_threadsafe(self._approve(total, needed), self.loop).result()

    async def _approve(self, total: int, needed: int) -> None:
        if total > MAX_REPO_PIECES:
            raise RepositoryRefused(
                f"This repository is too large to index: it has about {total:,} pieces of code, and the limit is {MAX_REPO_PIECES:,}.")
        async with _approving, self.session_factory() as db:
            await save_usage(db)
            now = datetime.now(timezone.utc)
            day_start, day_end = pacific_day(now)
            used = dict((await db.execute(
                select(ApiUsage.name, func.sum(ApiUsage.calls)).group_by(ApiUsage.name)
                .where(ApiUsage.hour >= day_start, ApiUsage.name.in_(["indexing", f"indexing:{self.user_id}"]))
            )).all())
            for name, limit, whose in ((f"indexing:{self.user_id}", INDEX_PIECES_PER_USER_PER_DAY, "your"),
                                       ("indexing", INDEX_PIECES_PER_DAY, "Adra-AI's")):
                left = max(0, limit - used.get(name, 0))
                if needed > left:
                    raise RepositoryRefused(
                        f"Indexing this needs about {needed:,} pieces of code, and {whose} limit for today has {left:,} left. "
                        f"Please try again in {wait_text((day_end - now).total_seconds())}.")
            self._count(needed)
            await save_usage(db)
            self.approved = needed

    async def settle(self) -> None:
        """Give back what was set aside but not embedded: unchanged pieces, or a run that failed."""
        if self.approved > self.spent:
            self._count(self.spent - self.approved)
            async with self.session_factory() as db:
                await save_usage(db)

    def _count(self, pieces: int) -> None:
        for name in ("indexing", f"indexing:{self.user_id}"):
            usage.count(name, calls=pieces)


class RefreshBudget:
    """For re-indexing after an edit. It uses the part of the day's quota kept back from indexing, so it is only capped."""
    spent = 0

    def approve(self, total: int, needed: int) -> None:
        if needed > MAX_REFRESH_PIECES:
            raise RepositoryRefused(f"{needed} pieces changed, more than the {MAX_REFRESH_PIECES} an edit may re-index")


async def claim_mcp_search(user_id: str, session_factory) -> None:
    """Count one search by meaning, or raise RepositoryRefused if the user's or everyone's are used up for today."""
    async with _approving, session_factory() as db:
        await save_usage(db)
        now = datetime.now(timezone.utc)
        day_start, day_end = pacific_day(now)
        mine, everyone = f"mcp-search:{user_id}", "mcp-search"
        used = dict((await db.execute(
            select(ApiUsage.name, func.sum(ApiUsage.calls)).group_by(ApiUsage.name)
            .where(ApiUsage.hour >= day_start, ApiUsage.name.in_([mine, everyone]))
        )).all())
        for name, limit, whose in ((mine, MCP_SEARCHES_PER_USER_PER_DAY, "Your"), (everyone, MCP_SEARCHES_PER_DAY, "Adra-AI's")):
            if used.get(name, 0) >= limit:
                raise RepositoryRefused(f"{whose} {limit} searches by meaning for today are used up. They come back in "
                                        f"{wait_text((day_end - now).total_seconds())}.")
        for name in (mine, everyone):
            usage.count(name)
        await save_usage(db)
