from fastapi import APIRouter, HTTPException

import store
from models import Member, MemberIn
from services.fees import fee_for
from services.loans import loans_of

router = APIRouter(prefix="/members", tags=["members"])


@router.post("", response_model=Member, status_code=201)
def add_member(payload: MemberIn):
    member = Member(id=store.next_id(), name=payload.name)
    store.members[member.id] = member
    return member


@router.get("/{member_id}/fees")
def member_fees(member_id: int):
    """What the member owes for all late books together."""
    if member_id not in store.members:
        raise HTTPException(status_code=404, detail="Member not found")
    return {"member_id": member_id, "total": sum(fee_for(loan) for loan in loans_of(member_id))}
