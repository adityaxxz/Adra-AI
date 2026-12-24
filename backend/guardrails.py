"""Request guardrails for §3.1 "Guardrails (input & output)": a size cap and per-user limits on agent runs.

Every agent request (a chat question, an edit, a new project) creates one `Session` row, so the limits count a user's
recent sessions in the database. That survives dyno restarts and needs no Redis. Limits are per logged-in user, not per
IP: behind Heroku's router every request arrives from an internal address, so per-IP limits would lump all users together.
"""
import os
import uuid
from datetime import datetime, timedelta, timezone
from typing import Optional

from fastapi import HTTPException, status
from sqlalchemy import delete, func, select

from backend.db_models import Session, User

MAX_PROMPT_CHARS = int(os.getenv("MAX_PROMPT_CHARS", "8000"))
# Everyone shares Groq's 100 requests a day (free tier): a question uses 1, an edit at least 3, a new project more.
LIMIT_PER_HOUR = int(os.getenv("GENERATION_LIMIT_PER_HOUR", "10"))     # 0 = no hourly limit
LIMIT_PER_DAY = int(os.getenv("GENERATION_LIMIT_PER_DAY", "20"))       # 0 = no daily limit


def check_prompt(prompt: str, max_chars: Optional[int] = None) -> None:
    """Refuse requests too long to be worth their token cost, with a message the user can act on."""
    limit = MAX_PROMPT_CHARS if max_chars is None else max_chars
    if limit > 0 and len(prompt) > limit:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail=f"Your request is {len(prompt):,} characters long; the limit is {limit:,}. Please shorten it and try again.",
        )


def wait_text(seconds: float) -> str:
    minutes = max(1, round(seconds / 60))
    if minutes < 60:
        return f"{minutes} minute{'s' if minutes != 1 else ''}"
    hours = round(minutes / 60)
    return f"{hours} hour{'s' if hours != 1 else ''}"


async def one_at_a_time(db, user_id: str) -> None:
    """Make this user's other requests wait here until the current transaction ends. Every "count, then add one" needs
    it: without it, requests sent together all count before any of them is saved, and all pass."""
    await db.execute(select(User.id).where(User.id == user_id).with_for_update(key_share=True))


async def enforce_rate_limit(db, user_id: str, *, per_hour: Optional[int] = None, per_day: Optional[int] = None,
                             now: Optional[datetime] = None) -> None:
    """Raise 429 (with Retry-After) if the user already made `per_hour` agent requests in the last hour or `per_day` in
    the last 24 hours. Sliding windows: a slot frees up exactly one hour/day after the request that used it.
    Save the request in the same transaction (see `one_at_a_time`)."""
    await one_at_a_time(db, user_id)
    now = now or datetime.now(timezone.utc)
    windows = ((timedelta(hours=1), LIMIT_PER_HOUR if per_hour is None else per_hour, "hour"),
               (timedelta(days=1), LIMIT_PER_DAY if per_day is None else per_day, "day"))
    for span, limit, label in windows:
        if limit <= 0:
            continue
        since = now - span
        count = (await db.execute(select(func.count()).select_from(Session).where(
            Session.user_id == user_id, Session.created_at >= since))).scalar_one()
        if count < limit:
            continue
        # The slot that frees up first belongs to the oldest request still inside the window.
        oldest = (await db.execute(select(Session.created_at).where(
            Session.user_id == user_id, Session.created_at >= since).order_by(Session.created_at.desc())
            .offset(limit - 1).limit(1))).scalar_one()
        if oldest.tzinfo is None:
            oldest = oldest.replace(tzinfo=timezone.utc)
        retry_after = max(1, int((oldest + span - now).total_seconds()))
        raise HTTPException(
            status_code=status.HTTP_429_TOO_MANY_REQUESTS,
            detail=f"You've reached the limit of {limit} requests per {label}. Please try again in {wait_text(retry_after)}.",
            headers={"Retry-After": str(retry_after)},
        )


async def request_allowance(db, user_id: str, *, per_hour: Optional[int] = None, per_day: Optional[int] = None,
                            now: Optional[datetime] = None) -> dict:
    """What `enforce_rate_limit` will allow: requests left in the last 24 hours, when the next used one comes back, and,
    if a request would be refused now, when one is accepted again."""
    now = now or datetime.now(timezone.utc)
    per_hour = LIMIT_PER_HOUR if per_hour is None else per_hour
    per_day = LIMIT_PER_DAY if per_day is None else per_day
    day, hour = timedelta(days=1), timedelta(hours=1)
    used = list((await db.execute(select(Session.created_at).where(
        Session.user_id == user_id, Session.created_at >= now - day).order_by(Session.created_at.desc()))).scalars())
    this_hour = [at for at in used if at >= now - hour]
    free_at = [times[limit - 1] + span for times, limit, span in ((this_hour, per_hour, hour), (used, per_day, day))
               if 0 < limit <= len(times)]
    counted = per_day > 0
    return {
        "limit": per_day if counted else None,
        "left": max(0, per_day - len(used)) if counted else None,
        "next_at": (used[-1] + day).isoformat() if counted and used else None,
        "blocked_until": max(free_at).isoformat() if free_at else None,
    }


async def delete_sessions(db, target) -> None:
    """Delete the runs of a project or repository (`target` is the condition that selects them), with everything they
    hold. The last day's leave a blank record, or deleting would give the user their requests back. The caller commits."""
    since = datetime.now(timezone.utc) - timedelta(days=1)
    counted = (await db.execute(select(Session.user_id, Session.mode, Session.created_at)
                                .where(target, Session.created_at >= since))).all()
    await db.execute(delete(Session).where(target))
    # A new id: a run still going looks its session up by id, and must not save its result into the blank one
    db.add_all(Session(id=str(uuid.uuid4()), user_id=r.user_id, mode=r.mode, created_at=r.created_at, messages=[], is_active=False)
               for r in counted)
