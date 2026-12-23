"""Accounts are matched by email, so a login may only use an address its provider has verified."""
import httpx
import pytest
from fastapi.testclient import TestClient

import backend.auth as A
import backend.main as M


@pytest.fixture
def provider(monkeypatch):
    """Answers the provider's API with the given JSON per path."""
    real = httpx.AsyncClient

    def _install(responses):
        def handler(request):
            return httpx.Response(200, json=responses[request.url.path])
        monkeypatch.setattr(A.httpx, "AsyncClient", lambda *a, **kw: real(transport=httpx.MockTransport(handler)))
        for key in ("google_client_id", "google_client_secret", "github_client_id", "github_client_secret"):
            monkeypatch.setattr(A.oauth_config, key, "x")
    return _install


def _github(emails, profile_email=None):
    return {"/login/oauth/access_token": {"access_token": "t"},
            "/user": {"id": 1, "login": "mallory", "name": "Mallory", "email": profile_email},
            "/user/emails": emails}


def _google(**fields):
    return {"/token": {"access_token": "t"}, "/oauth2/v2/userinfo": {"id": "1", "email": "victim@example.com", "name": "M", **fields}}


VICTIM_UNVERIFIED = {"email": "victim@example.com", "primary": True, "verified": False}


@pytest.mark.parametrize("name,responses", [
    ("github", _github([VICTIM_UNVERIFIED])),
    ("github", _github([VICTIM_UNVERIFIED], profile_email="victim@example.com")),
    ("github", _github([VICTIM_UNVERIFIED, {"email": "mallory@example.com", "primary": False, "verified": True}])),
    ("github", _github([])),
    ("google", _google(verified_email=False)),
    ("google", _google()),
])
def test_an_unverified_email_cannot_sign_in(provider, name, responses):
    provider(responses)
    r = TestClient(M.app).get(f"/auth/{name}/callback?code=c")
    assert r.status_code == 400
    assert r.json()["message"].startswith("Please verify your email address with"), r.json()


@pytest.mark.parametrize("name,responses,email", [
    ("github", _github([{"email": "old@example.com", "primary": False, "verified": True},
                        {"email": "me@example.com", "primary": True, "verified": True}]), "me@example.com"),
    ("google", _google(verified_email=True), "victim@example.com"),
])
async def test_a_verified_email_signs_in(provider, name, responses, email):
    provider(responses)
    token = await A.oauth_callback(name, "c", "http://x")
    assert token.user["email"] == email and A.verify_token(token.access_token)["email"] == email
