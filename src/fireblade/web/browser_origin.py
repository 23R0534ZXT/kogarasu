"""Reject cross-origin browser writes at the public edge of either edition."""

from urllib.parse import urlsplit

from starlette.datastructures import Headers, MutableHeaders
from starlette.responses import JSONResponse


def matches_origin(origin, scheme, host):
    """Compare browser and effective request origins, including default ports."""
    if scheme not in ("http", "https") or not host:
        return False
    default_port = 443 if scheme == "https" else 80
    try:
        actual = urlsplit(origin)
        expected = urlsplit(f"{scheme}://{host}")
        if actual.scheme != scheme:
            return False
        for address in (actual, expected):
            if (
                not address.hostname
                or address.username is not None
                or address.path
                or address.query
                or address.fragment
            ):
                return False
        actual_port = actual.port if actual.port is not None else default_port
        expected_port = expected.port if expected.port is not None else default_port
        return (actual.hostname, actual_port) == (expected.hostname, expected_port)
    except ValueError:
        return False


class BrowserOrigin:
    def __init__(self, app, offline=False):
        self.app = app
        self.offline = offline

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":
            return await self.app(scope, receive, send)
        headers = Headers(scope=scope)
        if scope["method"] not in {"GET", "HEAD", "OPTIONS"}:
            origin = headers.get("origin")
            # Uvicorn resolves the external scheme for trusted proxy peers in the ASGI scope.
            if headers.get("sec-fetch-site") == "cross-site" or (
                origin is not None
                and not matches_origin(origin, scope["scheme"], headers.get("host"))
            ):
                reply = JSONResponse(
                    {"detail": "Open this command in the Kogarasu window."}, status_code=403
                )
                return await reply(scope, receive, send)

        async def security_headers(message):
            if message["type"] == "http.response.start":
                fields = MutableHeaders(scope=message)
                fields.setdefault("X-Content-Type-Options", "nosniff")
                fields.setdefault("Referrer-Policy", "no-referrer")
                policy = "frame-ancestors 'self'; base-uri 'self'; form-action 'self'"
                if self.offline:
                    # Keep the local UI, embedded previews and generated downloads working,
                    # but never fetch external browser resources or make external API calls.
                    policy += (
                        "; default-src 'self'; connect-src 'self'; "
                        "script-src 'self' 'unsafe-inline'; style-src 'self' 'unsafe-inline'; "
                        "img-src 'self' data: blob:; font-src 'self' data:; "
                        "media-src 'self' data: blob:; frame-src 'self' data: blob:; "
                        "worker-src 'self' blob:; object-src 'none'"
                    )
                    fields.append("Content-Security-Policy", policy)
                else:
                    fields.setdefault("Content-Security-Policy", policy)
            await send(message)

        await self.app(scope, receive, security_headers)
