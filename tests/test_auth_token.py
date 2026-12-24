"""Login token lifetime. It was 24 hours, which signed users out daily."""
from datetime import datetime, timedelta

import jwt
import pytest
from fastapi import HTTPException

from backend import auth


def test_login_token_lasts_seven_days():
    token = auth.create_access_token({"sub": "u1"})
    exp = datetime.utcfromtimestamp(jwt.decode(token, options={"verify_signature": False})["exp"])
    assert abs(exp - (datetime.utcnow() + timedelta(days=7))) < timedelta(minutes=1)
    assert auth.verify_token(token)["sub"] == "u1"


@pytest.mark.parametrize("key", [None, "", auth.DEV_SECRET_KEY, "short"])
def test_production_does_not_start_without_a_real_secret_key(key):
    env = {} if key is None else {"SECRET_KEY": key}
    assert auth.load_secret_key(env), "local development still works without one"
    with pytest.raises(RuntimeError):
        auth.load_secret_key({**env, "DYNO": "web.1"})
    assert auth.load_secret_key({"SECRET_KEY": "k" * 32, "DYNO": "web.1"}) == "k" * 32


def test_only_tokens_signed_with_our_key_and_algorithm_are_accepted():
    good = auth.create_access_token({"sub": "u1", "email": "a@b.c"})
    assert auth.verify_token(good)["sub"] == "u1"
    header, payload, _ = good.split(".")
    for bad in (jwt.encode({"sub": "u1"}, "another key" * 4, algorithm="HS256"), jwt.encode({"sub": "u1"}, None, algorithm="none"),
                jwt.encode({"sub": "u1"}, auth.SECRET_KEY, algorithm="HS512"), f"{header}.{payload}.", "not a token", ""):
        with pytest.raises(HTTPException) as refused:
            auth.verify_token(bad)
        assert refused.value.status_code == 401
