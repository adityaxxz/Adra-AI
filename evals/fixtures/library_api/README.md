# Library API

A small library: books, members, and loans. Everything is kept in memory and is gone after a restart.

- `routes/` turns requests into calls, `services/` holds the rules, `store.py` keeps the data
- The limits (how many books, for how long, what a late day costs) are in `config.py`

Run it with `uvicorn main:app`, and the tests with `pytest`.
