from datetime import date
from typing import Optional

from pydantic import BaseModel


class BookIn(BaseModel):
    title: str
    author: str


class Book(BookIn):
    id: int


class MemberIn(BaseModel):
    name: str


class Member(MemberIn):
    id: int


class LoanIn(BaseModel):
    book_id: int
    member_id: int


class Loan(LoanIn):
    id: int
    due: date
    returned: Optional[date] = None
