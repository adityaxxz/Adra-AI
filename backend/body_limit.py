"""Refuse a request that is too large before it is read.

FastAPI reads the whole body into memory before it checks the login, so anyone could fill the server's memory with one
request. Routes that need more than DEFAULT_BYTES are listed in `larger`, and only a signed-in user gets the larger limit.
"""
import re
from typing import Callable, Dict, Tuple

from fastapi import HTTPException, status
from starlette.responses import JSONResponse

DEFAULT_BYTES = 1024 * 1024


class BodyLimit:
    """ASGI middleware. `larger` maps (method, path pattern) to a limit in bytes; `signed_in(token)` checks a login token."""

    def __init__(self, app, larger: Dict[Tuple[str, str], int], signed_in: Callable[[str], bool]):
        self.app, self.signed_in = app, signed_in
        self.larger = [(method, re.compile(path), limit) for (method, path), limit in larger.items()]

    def _limit(self, scope, headers) -> int:
        for method, path, limit in self.larger:
            if scope["method"] == method and path.fullmatch(scope["path"]):
                scheme, _, token = headers.get(b"authorization", b"").decode("latin-1").partition(" ")
                return limit if scheme.lower() == "bearer" and self.signed_in(token.strip()) else DEFAULT_BYTES
        return DEFAULT_BYTES

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":
            return await self.app(scope, receive, send)
        headers = dict(scope["headers"])
        limit = self._limit(scope, headers)
        length = headers.get(b"content-length", b"")
        if length.isdigit() and int(length) > limit:
            refusal = JSONResponse(status_code=status.HTTP_413_REQUEST_ENTITY_TOO_LARGE, content={
                "error": True, "message": "This request is too large.", "status_code": 413, "path": scope["path"]})
            return await refusal(scope, receive, send)

        received = 0

        async def counted():   # the length may be missing: count what really arrives
            nonlocal received
            message = await receive()
            received += len(message.get("body", b""))
            if received > limit:
                raise HTTPException(status.HTTP_413_REQUEST_ENTITY_TOO_LARGE, detail="This request is too large.")
            return message

        await self.app(scope, counted, send)
