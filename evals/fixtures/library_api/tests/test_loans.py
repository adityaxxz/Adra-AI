import sys
from datetime import date, timedelta
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from fastapi.testclient import TestClient

import store
from main import app

client = TestClient(app)


@pytest.fixture(autouse=True)
def empty_library():
    store.clear()


def add(path, **body):
    return client.post(path, json=body).json()["id"]


def test_a_member_can_borrow_three_books():
    member = add("/members", name="Ada")
    codes = [client.post("/loans", json={"book_id": add("/books", title=t, author="A"), "member_id": member}).status_code for t in "abcd"]
    assert codes == [201, 201, 201, 409]


def test_a_late_book_costs_half_a_unit_a_day():
    member, book = add("/members", name="Ada"), add("/books", title="Dune", author="Frank Herbert")
    loan = client.post("/loans", json={"book_id": book, "member_id": member}).json()["id"]
    store.loans[loan].due = date.today() - timedelta(days=4)
    assert client.get(f"/members/{member}/fees").json()["total"] == 2
    assert client.post(f"/loans/{loan}/return").json()["fee"] == 2
