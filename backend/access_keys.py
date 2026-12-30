"""Keys that let a code editor use the MCP server (backend/mcp_server.py) as the user who made them.

A key is shown once, when it is made; only its hash is stored. It is random and long, so a plain SHA-256 can't be guessed
back into the key. Keys and logins are separate: a key opens nothing but the MCP server, and a login doesn't open that.
"""
import hashlib
import re
import secrets
import uuid
from datetime import datetime, timedelta, timezone
from typing import Optional, Tuple

from fastapi import HTTPException, status
from sqlalchemy import delete, func, select, update

from backend.db_models import AccessKey
from backend.guardrails import one_at_a_time

KEY_DAYS = 90
MAX_KEYS = 5            # that still work, per user
MAX_NAME_CHARS = 60
_KEY = re.compile(r"adra_[A-Za-z0-9_-]{43}", re.ASCII)
_NOTE_USE_EVERY = timedelta(minutes=5)   # an editor makes many calls in a row; "last used" needn't cost a write for each


def _hash(key: str) -> str:
    return hashlib.sha256(key.encode()).hexdigest()


def _as_dict(row: AccessKey) -> dict:
    return {
        "id": row.id, "name": row.name, "hint": row.hint,
        "created_at": row.created_at.isoformat(), "expires_at": row.expires_at.isoformat(),
        "last_used_at": row.last_used_at.isoformat() if row.last_used_at else None,
        "expired": row.expires_at <= datetime.now(timezone.utc),
    }


async def list_keys(db, user_id: str) -> list[dict]:
    rows = await db.execute(select(AccessKey).where(AccessKey.user_id == user_id).order_by(AccessKey.created_at.desc()))
    return [_as_dict(row) for row in rows.scalars()]


async def create_key(db, user_id: str, name: str) -> Tuple[str, dict]:
    """(the key, what the list shows of it). The key can't be had again."""
    await one_at_a_time(db, user_id)
    now = datetime.now(timezone.utc)
    working = (await db.execute(select(func.count()).select_from(AccessKey).where(
        AccessKey.user_id == user_id, AccessKey.expires_at > now))).scalar_one()
    if working >= MAX_KEYS:
        raise HTTPException(status.HTTP_409_CONFLICT, detail=f"You already have {MAX_KEYS} keys. Delete one to make another.")
    key = f"adra_{secrets.token_urlsafe(32)}"
    row = AccessKey(id=str(uuid.uuid4()), user_id=user_id, name=name, key_hash=_hash(key), hint=key[-4:],
                    created_at=now, expires_at=now + timedelta(days=KEY_DAYS))
    db.add(row)
    await db.commit()
    return key, _as_dict(row)


async def delete_key(db, user_id: str, key_id: str) -> bool:
    deleted = await db.execute(delete(AccessKey).where(AccessKey.id == key_id, AccessKey.user_id == user_id))
    await db.commit()
    return deleted.rowcount > 0


async def user_of_key(db, key: str) -> Optional[str]:
    """The id of the user a key belongs to, or None if it doesn't work (any more)."""
    if not _KEY.fullmatch(key):
        return None
    now = datetime.now(timezone.utc)
    row = (await db.execute(select(AccessKey.id, AccessKey.user_id, AccessKey.last_used_at).where(
        AccessKey.key_hash == _hash(key), AccessKey.expires_at > now))).first()
    if row is None:
        return None
    if row.last_used_at is None or now - row.last_used_at > _NOTE_USE_EVERY:
        await db.execute(update(AccessKey).where(AccessKey.id == row.id).values(last_used_at=now))
        await db.commit()
    return row.user_id
