from datetime import date

from config import FEE_PER_DAY
from models import Loan


def fee_for(loan: Loan) -> float:
    """What a loan costs: nothing until the due date, then FEE_PER_DAY for each day."""
    end = loan.returned or date.today()
    return max(0, (end - loan.due).days) * FEE_PER_DAY
