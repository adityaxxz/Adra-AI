"""The rules for borrowing and giving back."""
from datetime import date, timedelta

import store
from config import LOAN_DAYS, MAX_LOANS
from models import Loan
from services.fees import fee_for


class LoanRefused(Exception):
    """A rule doesn't allow this loan. The message is shown to the member."""


def loans_of(member_id: int) -> list[Loan]:
    return [loan for loan in store.loans.values() if loan.member_id == member_id]


def borrow(book_id: int, member_id: int) -> Loan:
    open_loans = [loan for loan in loans_of(member_id) if loan.returned is None]
    if len(open_loans) >= MAX_LOANS:
        raise LoanRefused(f"A member can borrow at most {MAX_LOANS} books at a time")
    if any(loan.book_id == book_id for loan in open_loans):
        raise LoanRefused("This book is already borrowed")
    loan = Loan(id=store.next_id(), book_id=book_id, member_id=member_id, due=date.today() + timedelta(days=LOAN_DAYS))
    store.loans[loan.id] = loan
    return loan


def give_back(loan_id: int) -> tuple[Loan, float]:
    loan = store.loans[loan_id]
    if loan.returned is None:
        loan.returned = date.today()
    return loan, fee_for(loan)
