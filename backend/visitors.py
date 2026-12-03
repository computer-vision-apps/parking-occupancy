"""Anonymous visitor identity for the public demo.

A browser gets a random bearer token in an HttpOnly cookie. The server only keeps a SHA-256 of it (the "owner"),
so a database leak does not reveal usable tokens. Outside demo mode there is one local user and no cookie.
"""

import hashlib
import os
import re
import secrets
from http.cookies import SimpleCookie

from starlette.responses import JSONResponse

from backend.demo_guard import is_demo_mode
from backend.storage import LOCAL_OWNER

COOKIE_NAME = "parking_visitor"
TOKEN = re.compile(r"[A-Za-z0-9_-]{43}")
ANONYMOUS_OWNER = "anonymous"
LOOPBACK_HOSTS = ("127.0.0.1", "localhost", "[::1]")


def owner_for(token: str) -> str:
    return hashlib.sha256(token.encode("ascii")).hexdigest()[:32]


def _cookie_values(headers: list[tuple[bytes, bytes]]) -> list[str]:
    values: list[str] = []
    for key, raw in headers:
        if key != b"cookie":
            continue
        for part in raw.decode("latin1").split(";"):
            name, _, value = part.strip().partition("=")
            if name == COOKIE_NAME:
                values.append(value)
    return values


def _use_secure(scope) -> bool:
    if scope.get("scheme") == "https" or os.getenv("PARKING_COOKIE_SECURE") == "1":
        return True
    host = next((v.decode("latin1") for k, v in scope["headers"] if k == b"host"), "")
    return not host.lower().startswith(LOOPBACK_HOSTS)


def _set_cookie(token: str, *, max_age: int, secure: bool) -> bytes:
    cookie: SimpleCookie = SimpleCookie()
    cookie[COOKIE_NAME] = token
    morsel = cookie[COOKIE_NAME]
    morsel["path"] = "/"
    morsel["httponly"] = True
    morsel["samesite"] = "Lax"
    morsel["max-age"] = str(max_age)
    if secure:
        morsel["secure"] = True
    return morsel.OutputString().encode("latin1")


class VisitorScope:
    """Resolve `scope["parking_owner"]` for every request; mint a visitor cookie on first API contact."""

    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        state = getattr(scope.get("app"), "state", None)
        demo = bool(state.demo) if state is not None and hasattr(state, "demo") else is_demo_mode()
        if not demo:
            scope["parking_owner"] = LOCAL_OWNER
            await self.app(scope, receive, send)
            return

        tokens = _cookie_values(scope["headers"])
        if len(tokens) > 1:
            await JSONResponse({"code": "invalid_visitor"}, status_code=400)(scope, receive, send)
            return
        if tokens and TOKEN.fullmatch(tokens[0]):
            scope["parking_owner"] = owner_for(tokens[0])
            await self.app(scope, receive, send)
            return
        if not scope.get("path", "").startswith("/api/"):
            scope["parking_owner"] = ANONYMOUS_OWNER
            await self.app(scope, receive, send)
            return

        token = secrets.token_urlsafe(32)
        scope["parking_owner"] = owner_for(token)
        header = _set_cookie(token, max_age=int(getattr(state, "demo_ttl", 900)), secure=_use_secure(scope))

        async def with_cookie(message):
            if message["type"] == "http.response.start":
                message["headers"] = [*message.get("headers", []), (b"set-cookie", header)]
            await send(message)

        await self.app(scope, receive, with_cookie)
