"""Repository chats, saved per user so every browser they sign in from shows the same ones.

The browser builds the messages (a reply carries its diff, review and rating), so they are stored as it sends them.
Two browsers can write to one chat at once: a save carries only the messages it adds or changes, matched by `id`, so
neither browser can overwrite what the other just wrote.
"""
from datetime import datetime, timezone
from typing import List, Optional, Tuple

from sqlalchemy import delete, select, update
from sqlalchemy.exc import IntegrityError

from backend.db_models import Chat, Repository
from backend.storage import flush_chat

MAX_TITLE_CHARS = 200

# What a follow-up question carries of its chat: up to about 800 tokens (4 characters each).
HISTORY_EXCHANGES = 3
HISTORY_QUESTION_CHARS = 300
HISTORY_ANSWER_CHARS = 500
HISTORY_LAST_ANSWER_CHARS = 1200    # "explain that" is nearly always about the latest one


def _shorten(text: str, limit: int) -> str:
    text = text.strip()
    return text if len(text) <= limit else text[:limit].rstrip() + " ..."


def recent_history(messages: List[dict]) -> Tuple[str, str]:
    """(the last answered questions with their answers, the latest of those questions), or two empty strings."""
    exchanges = [
        (asked["content"], reply["content"]) for asked, reply in zip(messages, messages[1:])
        if asked.get("role") == "user" and reply.get("role") == "assistant" and not reply.get("retry")   # retry: it failed
    ][-HISTORY_EXCHANGES:]
    if not exchanges:
        return "", ""
    parts = []
    for i, (question, answer) in enumerate(exchanges, start=1):
        limit = HISTORY_LAST_ANSWER_CHARS if i == len(exchanges) else HISTORY_ANSWER_CHARS
        parts.append(f"User: {_shorten(question, HISTORY_QUESTION_CHARS)}\nYou: {_shorten(answer, limit)}")
    return "\n\n".join(parts), _shorten(exchanges[-1][0], HISTORY_QUESTION_CHARS)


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


async def recent_chats(db, *, user_id: str, limit: int = 5) -> List[dict]:
    """The user's latest chats across all their repositories."""
    rows = await db.execute(
        select(Chat.id, Chat.title, Chat.updated_at, Chat.repository_id, Repository.name)
        .join(Repository, Repository.id == Chat.repository_id)
        .where(Chat.user_id == user_id).order_by(Chat.updated_at.desc()).limit(limit)
    )
    return [{"id": r.id, "title": r.title, "updatedAt": r.updated_at.isoformat(),
             "repositoryId": r.repository_id, "repositoryName": r.name} for r in rows]


async def get_chat(db, *, chat_id: str, user_id: str, repository_id: str) -> Optional[Chat]:
    return (await db.execute(select(Chat).where(
        Chat.id == chat_id, Chat.user_id == user_id, Chat.repository_id == repository_id))).scalar_one_or_none()


async def save_chat(db, *, chat_id: str, user_id: str, repository_id: str, title: str, messages: List[dict]) -> bool:
    """Create the chat, or add `messages` to it. False if the id belongs to someone else's chat or another repository."""
    for _ in range(2):   # two browsers can race to create the same chat; the second pass finds the row and merges
        chat = (await db.execute(select(Chat).where(Chat.id == chat_id).with_for_update())).scalar_one_or_none()
        if chat is None:
            # The title is set once: a browser that still has the old one must not undo a rename.
            chat = Chat(id=chat_id, user_id=user_id, repository_id=repository_id, title=title[:MAX_TITLE_CHARS], messages=[])
            db.add(chat)
        elif (chat.user_id, chat.repository_id) != (user_id, repository_id):
            return False
        chat.messages = merge_messages(chat.messages, messages)
        # When it was last talked in, so chats uploaded from a browser keep their place in the list
        last = chat.messages[-1].get("timestamp") if chat.messages else None
        chat.updated_at = _parse_time(last) or datetime.now(timezone.utc)
        try:
            await flush_chat(db, user_id)
            await db.commit()
            return True
        except IntegrityError:
            await db.rollback()
    raise RuntimeError("could not save chat")


async def rename_chat(db, *, chat_id: str, user_id: str, repository_id: str, title: str) -> bool:
    renamed = await db.execute(update(Chat).where(
        Chat.id == chat_id, Chat.user_id == user_id, Chat.repository_id == repository_id).values(title=title))
    await db.commit()
    return renamed.rowcount > 0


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
