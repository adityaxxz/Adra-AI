"""How much users may store. Everything is in one database (1 GB on Neon's free plan); once it is full, nobody can save."""
import os

from fastapi import HTTPException, status
from sqlalchemy import func, select

from backend.db_models import Chat, Repository
from backend.guardrails import one_at_a_time

MB = 1024 * 1024
MAX_CHATS_BYTES = int(os.getenv("MAX_CHATS_MB", "20")) * MB            # per user, as stored
MAX_CHATS = int(os.getenv("MAX_CHATS", "500"))                         # per user
MAX_CODE_BYTES = int(os.getenv("MAX_CODE_MB", "300")) * MB             # the code of all repositories together

CHATS_FULL = "Your saved chats are full. Delete some old chats to keep saving new ones."
CODE_FULL = "Adra-AI's storage is full right now, so new repositories can't be added. Please try again later."


async def _chats(db, user_id: str):
    """(how many chats the user has, the bytes they take)"""
    return (await db.execute(select(func.count(), func.coalesce(func.sum(func.pg_column_size(Chat.messages)), 0))
                             .where(Chat.user_id == user_id))).one()


async def flush_chat(db, user_id: str) -> None:
    """Write the changed chat, unless that takes the user over a limit. The caller commits; on a refusal nothing is saved.
    A chat that gets smaller is always fine."""
    with db.no_autoflush:   # any query would write the change first
        await one_at_a_time(db, user_id)
        _, before = await _chats(db, user_id)
    await db.flush()
    count, after = await _chats(db, user_id)
    if after > before and (after > MAX_CHATS_BYTES or count > MAX_CHATS):
        await db.rollback()
        raise HTTPException(status_code=status.HTTP_413_REQUEST_ENTITY_TOO_LARGE, detail=CHATS_FULL)


async def code_is_full(db) -> bool:
    return (await db.execute(select(func.coalesce(func.sum(func.pg_column_size(Repository.files)), 0)))).scalar_one() >= MAX_CODE_BYTES
