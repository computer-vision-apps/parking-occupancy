"""Loopback browser and bounded JSON request boundary."""

import re

from starlette.responses import JSONResponse

HOST = re.compile(r"(?:127\.0\.0\.1|localhost)(?::[0-9]{1,5})?\Z")
MAX_BODY = 32 * 1024
CSP = (
    "default-src 'none'; script-src 'self'; style-src 'self'; img-src 'self'; "
    "connect-src 'self'; base-uri 'none'; frame-ancestors 'none'; form-action 'self'"
)


class LocalBoundary:
    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        async def protected(message):
            if message["type"] == "http.response.start":
                message["headers"] = [
                    *message.get("headers", []),
                    (b"x-content-type-options", b"nosniff"),
                    (b"cache-control", b"no-store"),
                    (b"content-security-policy", CSP.encode("ascii")),
                    (b"referrer-policy", b"no-referrer"),
                    (b"permissions-policy", b"camera=(), microphone=(), geolocation=()"),
                ]
            await send(message)

        error = self.request_error(scope)
        if error:
            await JSONResponse({"code": error[0]}, status_code=error[1])(scope, receive, protected)
            return
        if scope["method"] == "POST":
            payload = bytearray()
            while True:
                message = await receive()
                if message["type"] == "http.disconnect":
                    return
                data = message.get("body", b"")
                if len(payload) + len(data) > MAX_BODY:
                    await JSONResponse({"code": "body_too_large"}, 413)(scope, receive, protected)
                    return
                payload.extend(data)
                if not message.get("more_body"):
                    break

            async def buffered():
                return {"type": "http.request", "body": bytes(payload), "more_body": False}

            await self.app(scope, buffered, protected)
            return
        await self.app(scope, receive, protected)

    @staticmethod
    def request_error(scope):
        client = scope.get("client")
        if not client or client[0] != "127.0.0.1":
            return "loopback_required", 403
        headers = scope["headers"]
        hosts = [value.decode("latin1") for key, value in headers if key == b"host"]
        if len(hosts) != 1 or not HOST.fullmatch(hosts[0]):
            return "invalid_host", 400
        origins = [value.decode("latin1") for key, value in headers if key == b"origin"]
        if origins and origins != [f"http://{hosts[0]}"]:
            return "invalid_origin", 403
        fetch = [value for key, value in headers if key == b"sec-fetch-site"]
        if fetch and fetch not in ([b"same-origin"], [b"none"]):
            return "cross_site", 403
        if scope["method"] == "POST":
            media = [v.partition(b";")[0].strip() for k, v in headers if k == b"content-type"]
            if media != [b"application/json"]:
                return "json_required", 415
        return None
