"""Repository chats, saved per user so every browser they sign in from shows the same ones.

The browser builds the messages (a reply carries its diff, review and rating), so they are stored as it sends them.
Two browsers can write to one chat at once: a save carries only the messages it adds or changes, matched by `id`, so
neither browser can overwrite what the other just wrote.
"""
from datetime import datetime, timezone
from typing import List, Optional

from sqlalchemy import delete, select
from sqlalchemy.exc import IntegrityError

from backend.db_models import Chat

MAX_TITLE_CHARS = 200


def merge_messages(stored: List[dict], incoming: List[dict]) -> List[dict]:
    """`incoming` replaces stored messages with the same id and adds the rest, in the order they were written."""
    merged = {m["id"]: m for m in stored}
    merged.update((m["id"], m) for m in incoming)
    return sorted(merged.values(), key=lambda m: m.get("timestamp") or "")


async def list_chats(db, *, user_id: str, repository_id: str) -> List[dict]:
    """Newest first, without the messages: they hold whole files."""
    rows = await db.execute(
        select(Chat.id, Chat.title, Chat.updated_at)
        .where(Chat.user_id == user_id, Chat.repository_id == repository_id).order_by(Chat.updated_at.desc())
    )
    return [{"id": r.id, "title": r.title, "updatedAt": r.updated_at.isoformat()} for r in rows]


async def get_chat(db, *, chat_id: str, user_id: str, repository_id: str) -> Optional[Chat]:
    return (await db.execute(select(Chat).where(
        Chat.id == chat_id, Chat.user_id == user_id, Chat.repository_id == repository_id))).scalar_one_or_none()


async def save_chat(db, *, chat_id: str, user_id: str, repository_id: str, title: str, messages: List[dict]) -> bool:
    """Create the chat, or add `messages` to it. False if the id belongs to someone else's chat or another repository."""
    for _ in range(2):   # two browsers can race to create the same chat; the second pass finds the row and merges
        chat = (await db.execute(select(Chat).where(Chat.id == chat_id).with_for_update())).scalar_one_or_none()
        if chat is None:
            chat = Chat(id=chat_id, user_id=user_id, repository_id=repository_id, messages=[])
            db.add(chat)
        elif (chat.user_id, chat.repository_id) != (user_id, repository_id):
            return False
        chat.title = title[:MAX_TITLE_CHARS]
        chat.messages = merge_messages(chat.messages, messages)
        # When it was last talked in, so chats uploaded from a browser keep their place in the list
        last = chat.messages[-1].get("timestamp") if chat.messages else None
        chat.updated_at = _parse_time(last) or datetime.now(timezone.utc)
        try:
            await db.commit()
            return True
        except IntegrityError:
            await db.rollback()
    raise RuntimeError("could not save chat")


async def delete_chat(db, *, chat_id: str, user_id: str, repository_id: str) -> None:
    await db.execute(delete(Chat).where(
        Chat.id == chat_id, Chat.user_id == user_id, Chat.repository_id == repository_id))
    await db.commit()


def _parse_time(value) -> Optional[datetime]:
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
        return parsed if parsed.tzinfo else parsed.replace(tzinfo=timezone.utc)
    except (AttributeError, ValueError):
        return None
