"""Request security boundary, rate limits, concurrency gate, and streaming size bounds."""

import re
from contextlib import nullcontext
from pathlib import Path
from tempfile import NamedTemporaryFile

from starlette.responses import JSONResponse

from backend.demo_guard import allowed_hosts_set, is_demo_mode

HOST = re.compile(r"(?:127\.0\.0\.1|localhost)(?::[0-9]{1,5})?\Z")
DEMO_HOST = re.compile(r"(?:[A-Za-z0-9.-]+|\[[0-9a-fA-F:]+\])(?::[0-9]{1,5})?\Z")
MAX_BODY = 32 * 1024
MAX_IMPORT_BODY = 1024 * 1024
MAX_UPLOAD_BODY = 66 * 1024 * 1024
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

        demo = self._demo_enabled(scope)
        error = self.request_error(scope, demo=demo)
        if error:
            await JSONResponse({"code": error[0]}, status_code=error[1])(scope, receive, protected)
            return

        path = scope.get("path", "")
        method = scope["method"]
        is_heavy = method == "POST" and (path.endswith("/uploads") or path.endswith("/runs"))

        if demo:
            blocked = self._check_demo_limits(scope, heavy=is_heavy)
            if blocked is not None:
                code, retry_after = blocked
                await JSONResponse(
                    {"code": code}, status_code=429, headers={"Retry-After": str(retry_after)}
                )(scope, receive, protected)
                return

        if demo and is_heavy:
            sem = getattr(getattr(scope.get("app"), "state", None), "demo_semaphore", None)
            if sem is not None and not sem.acquire(blocking=False):
                await JSONResponse(
                    {"code": "processing_busy"}, status_code=429, headers={"Retry-After": "2"}
                )(scope, receive, protected)
                return
            try:
                await self._dispatch(scope, receive, protected, method=method, path=path)
            finally:
                if sem is not None:
                    sem.release()
            return

        await self._dispatch(scope, receive, protected, method=method, path=path)

    async def _dispatch(self, scope, receive, protected, *, method: str, path: str) -> None:
        if method == "POST":
            if path.endswith("/uploads"):
                await self._stream_upload_to_tempfile(scope, receive, protected)
                return
            limit = MAX_IMPORT_BODY if path.endswith("/layouts/import") else MAX_BODY
            await self._buffer_bounded_body(scope, receive, protected, limit)
            return
        with nullcontext():
            await self.app(scope, receive, protected)

    @staticmethod
    def _demo_enabled(scope) -> bool:
        state = getattr(scope.get("app"), "state", None)
        if state is not None and hasattr(state, "demo"):
            return bool(state.demo)
        return is_demo_mode()

    @staticmethod
    def _check_demo_limits(scope, *, heavy: bool) -> tuple[str, int] | None:
        state = getattr(scope.get("app"), "state", None)
        limiter = getattr(state, "rate_limiter", None) if state is not None else None
        if limiter is None:
            return None
        client = scope.get("client")
        client_key = client[0] if client else "unknown"
        if heavy:
            retry_heavy = limiter.check(client_key, heavy=True)
            if retry_heavy is not None:
                return "rate_limited", retry_heavy
        retry_gen = limiter.check(client_key, heavy=False)
        if retry_gen is not None:
            return "rate_limited", retry_gen
        return None

    async def _buffer_bounded_body(self, scope, receive, protected, limit: int) -> None:
        payload = bytearray()
        while True:
            message = await receive()
            if message["type"] == "http.disconnect":
                return
            data = message.get("body", b"")
            if len(payload) + len(data) > limit:
                await JSONResponse({"code": "body_too_large"}, 413)(scope, receive, protected)
                return
            payload.extend(data)
            if not message.get("more_body"):
                break

        async def buffered():
            return {"type": "http.request", "body": bytes(payload), "more_body": False}

        await self.app(scope, buffered, protected)

    async def _stream_upload_to_tempfile(self, scope, receive, protected) -> None:
        total = 0
        with NamedTemporaryFile(delete=False) as tmp:
            tmp_path = Path(tmp.name)
            try:
                while True:
                    message = await receive()
                    if message["type"] == "http.disconnect":
                        return
                    data = message.get("body", b"")
                    total += len(data)
                    if total > MAX_UPLOAD_BODY:
                        tmp.close()
                        await JSONResponse({"code": "media_too_large"}, 413)(scope, receive, protected)
                        return
                    if data:
                        tmp.write(data)
                    if not message.get("more_body"):
                        break
                tmp.close()
                with tmp_path.open("rb") as reader:

                    async def replay_stream():
                        chunk = reader.read(65536)
                        return {"type": "http.request", "body": chunk, "more_body": bool(chunk)}

                    await self.app(scope, replay_stream, protected)
            finally:
                tmp.close()
                tmp_path.unlink(missing_ok=True)

    @staticmethod
    def request_error(scope, *, demo: bool = False):
        client = scope.get("client")
        if not demo and (not client or client[0] != "127.0.0.1"):
            return "loopback_required", 403
        headers = scope["headers"]
        hosts = [value.decode("latin1") for key, value in headers if key == b"host"]
        if len(hosts) != 1:
            return "invalid_host", 400
        host_val = hosts[0]
        if demo:
            allowed = allowed_hosts_set()
            if not DEMO_HOST.fullmatch(host_val) or (allowed is not None and host_val.lower() not in allowed):
                return "invalid_host", 400
            origins = [value.decode("latin1") for key, value in headers if key == b"origin"]
            if origins and origins[0] not in (f"http://{host_val}", f"https://{host_val}"):
                return "invalid_origin", 403
        else:
            if not HOST.fullmatch(host_val):
                return "invalid_host", 400
            origins = [value.decode("latin1") for key, value in headers if key == b"origin"]
            if origins and origins != [f"http://{host_val}"]:
                return "invalid_origin", 403
        fetch = [value for key, value in headers if key == b"sec-fetch-site"]
        if fetch and fetch not in ([b"same-origin"], [b"none"]):
            return "cross_site", 403
        if scope["method"] == "POST":
            path = scope.get("path", "")
            media = [v.partition(b";")[0].strip().lower() for k, v in headers if k == b"content-type"]
            if path.endswith("/uploads"):
                if media != [b"multipart/form-data"]:
                    return "multipart_required", 415
            elif media != [b"application/json"]:
                return "json_required", 415
        return None
