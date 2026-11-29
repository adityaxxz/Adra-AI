"""Login token lifetime. It was 24 hours, which signed users out daily."""
from datetime import datetime, timedelta

from jose import jwt

from backend import auth


def test_login_token_lasts_seven_days():
    token = auth.create_access_token({"sub": "u1"})
    exp = datetime.utcfromtimestamp(jwt.get_unverified_claims(token)["exp"])
    assert abs(exp - (datetime.utcnow() + timedelta(days=7))) < timedelta(minutes=1)
    assert auth.verify_token(token)["sub"] == "u1"
