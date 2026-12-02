"""Reject cross-origin browser writes at the public edge of either edition."""

from urllib.parse import urlsplit

from starlette.datastructures import Headers, MutableHeaders
from starlette.responses import JSONResponse


class BrowserOrigin:
    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":
            return await self.app(scope, receive, send)
        headers = Headers(scope=scope)
        if scope["method"] not in {"GET", "HEAD", "OPTIONS"}:
            origin = headers.get("origin")
            same_origin = True
            if origin is not None:
                try:
                    parsed = urlsplit(origin)
                    port = parsed.port
                    authority = parsed.netloc.lower()
                    # Browsers omit default ports from Origin. Normalize an explicit Host port.
                    host = headers.get("host", "").lower()
                    default = ":443" if parsed.scheme == "https" else ":80"
                    same_origin = (
                        parsed.scheme in {"http", "https"}
                        and parsed.username is None
                        and not (parsed.path or parsed.query or parsed.fragment)
                        and bool(parsed.hostname)
                        and bool(host)
                        and (authority == host or (port is None and authority + default == host))
                    )
                except ValueError:
                    same_origin = False
            if headers.get("sec-fetch-site") == "cross-site" or not same_origin:
                reply = JSONResponse(
                    {"detail": "Open this command in the Kogarasu window."}, status_code=403
                )
                return await reply(scope, receive, send)

        async def security_headers(message):
            if message["type"] == "http.response.start":
                fields = MutableHeaders(scope=message)
                fields.setdefault("X-Content-Type-Options", "nosniff")
                fields.setdefault("Referrer-Policy", "no-referrer")
                fields.setdefault(
                    "Content-Security-Policy",
                    "frame-ancestors 'self'; base-uri 'self'; form-action 'self'",
                )
            await send(message)

        await self.app(scope, receive, security_headers)
