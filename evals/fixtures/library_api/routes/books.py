from fastapi import APIRouter, HTTPException

import store
from models import Book, BookIn

router = APIRouter(prefix="/books", tags=["books"])


@router.get("", response_model=list[Book])
def list_books():
    return list(store.books.values())


@router.get("/{book_id}", response_model=Book)
def get_book(book_id: int):
    if book_id not in store.books:
        raise HTTPException(status_code=404, detail="Book not found")
    return store.books[book_id]


@router.post("", response_model=Book, status_code=201)
def add_book(payload: BookIn):
    book = Book(id=store.next_id(), **payload.model_dump())
    store.books[book.id] = book
    return book
