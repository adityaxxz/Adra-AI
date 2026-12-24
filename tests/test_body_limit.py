"""No request may be kept in memory before it is known to be small enough, signed in or not."""
import tracemalloc

import httpx
import pytest

import backend.main as M
from backend.auth import create_access_token

MB = 1024 * 1024


async def _send(method, path, megabytes, *, token=None, with_length=False):
    """(status, megabytes of it held in memory at once, the response)"""
    async def body():
        for _ in range(megabytes):
            yield b"a" * MB
    headers = {"content-type": "application/json", **({"authorization": f"Bearer {token}"} if token else {}),
               **({"content-length": str(megabytes * MB)} if with_length else {})}
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=M.app, raise_app_exceptions=False), base_url="http://test") as c:
        tracemalloc.start()
        response = await c.request(method, path, content=body(), headers=headers)
        held = tracemalloc.get_traced_memory()[1] / MB
        tracemalloc.stop()
    return response.status_code, held, response


@pytest.mark.parametrize("method, path", [
    ("POST", "/feedback"), ("POST", "/projects"), ("POST", "/generate"), ("POST", "/no-such-page"), ("PUT", "/repositories/r/chats/c"),
])
async def test_a_huge_request_from_anyone_is_refused_early(method, path):
    for with_length in (False, True):
        status, held, response = await _send(method, path, 60, with_length=with_length)
        assert held < 10 and (status == 413 and "too large" in response.json()["message"] or status == 404)


@pytest.mark.parametrize("token", [None, "made-up", ""])
async def test_only_a_real_login_gets_the_larger_limit(token):
    assert (await _send("PUT", "/repositories/r/chats/c", 5, token=token, with_length=True))[0] == 413


async def test_signed_in_requests_are_limited_per_route():
    token = create_access_token({"sub": "u1"})
    for method, path, limit in (("PUT", "/repositories/r/chats/c", M.MAX_CHAT_SAVE_BYTES), ("POST", "/repositories/r/edits/s/resolve", M.MAX_CHAT_SAVE_BYTES),
                                ("POST", "/upload-folder", M.MAX_UPLOAD_BYTES)):
        over = limit // MB + 2
        status, held, _ = await _send(method, path, over, token=token, with_length=True)
        assert status == 413 and held < 10
    assert (await _send("POST", "/feedback", 2, token=token, with_length=True))[0] == 413, "the rest keep the small limit"


async def test_ordinary_requests_and_browsers_errors_still_work():
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=M.app), base_url="http://test") as c:
        assert (await c.post("/feedback", json={"session_id": "s", "rating": "up"})).status_code in (401, 403)      # read, then asked to sign in
        refused = await c.post("/feedback", content=b"a" * (2 * MB), headers={"origin": M._allowed_origins[0]})
        assert refused.status_code == 413 and refused.headers["access-control-allow-origin"] == M._allowed_origins[0]
