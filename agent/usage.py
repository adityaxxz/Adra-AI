"""How much of the AI providers' daily quotas this app has used, for the admin page (backend/usage_store.py).

Calls are counted here, in memory, by the threads that make them; the backend adds them to the database. Groq also
reports its own request count on every reply, which is kept as it is: it includes calls made outside this app.
"""
import threading
from datetime import datetime, timezone
from typing import Optional

EMBEDDINGS = "embeddings"

_lock = threading.Lock()
_pending: dict[tuple[datetime, str], list[int]] = {}   # {(hour, name): [calls, tokens]}

groq_requests: Optional[dict] = None                   # Groq's latest report: limit, remaining, at
embeddings_exhausted_at: Optional[datetime] = None     # when Google last said the daily embedding quota was used up


def count(name: str, calls: int = 1, tokens: int = 0) -> None:
    hour = datetime.now(timezone.utc).replace(minute=0, second=0, microsecond=0)
    with _lock:
        entry = _pending.setdefault((hour, name), [0, 0])
        entry[0] += calls
        entry[1] += tokens


def take_pending() -> dict:
    """Everything counted since the last call."""
    global _pending
    with _lock:
        taken, _pending = _pending, {}
    return taken


def put_back(taken: dict) -> None:
    """Return counts that could not be saved."""
    with _lock:
        for key, (calls, tokens) in taken.items():
            entry = _pending.setdefault(key, [0, 0])
            entry[0] += calls
            entry[1] += tokens


def note_embeddings_exhausted() -> None:
    global embeddings_exhausted_at
    embeddings_exhausted_at = datetime.now(timezone.utc)


def read_groq_headers(response) -> None:
    """httpx response hook. These headers are per day for requests; Groq has none for tokens per day."""
    global groq_requests
    try:
        groq_requests = {
            "limit": int(response.headers["x-ratelimit-limit-requests"]),
            "remaining": int(response.headers["x-ratelimit-remaining-requests"]),
            "at": datetime.now(timezone.utc),
        }
    except (KeyError, ValueError):
        pass   # not every reply has them; a call must never fail over this
