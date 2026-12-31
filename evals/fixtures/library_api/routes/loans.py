from fastapi import APIRouter, HTTPException

import store
from models import Loan, LoanIn
from services import loans as service

router = APIRouter(prefix="/loans", tags=["loans"])


@router.post("", response_model=Loan, status_code=201)
def borrow_book(payload: LoanIn):
    if payload.book_id not in store.books:
        raise HTTPException(status_code=404, detail="Book not found")
    if payload.member_id not in store.members:
        raise HTTPException(status_code=404, detail="Member not found")
    try:
        return service.borrow(payload.book_id, payload.member_id)
    except service.LoanRefused as refused:
        raise HTTPException(status_code=409, detail=str(refused))


@router.post("/{loan_id}/return")
def return_book(loan_id: int):
    """End a loan and say what it costs if the book is late."""
    if loan_id not in store.loans:
        raise HTTPException(status_code=404, detail="Loan not found")
    loan, fee = service.give_back(loan_id)
    return {"loan": loan, "fee": fee}
