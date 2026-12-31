"""Keeps the data in memory."""
from itertools import count

books: dict = {}
members: dict = {}
loans: dict = {}

_ids = count(1)


def next_id() -> int:
    return next(_ids)


def clear() -> None:
    for table in (books, members, loans):
        table.clear()
