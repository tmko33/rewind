from __future__ import annotations

import base64
import binascii
import secrets

from starlette.middleware.base import BaseHTTPMiddleware, RequestResponseEndpoint
from starlette.requests import Request
from starlette.responses import Response

from app.config import get_settings

# Always public: health checks, static assets, cached artwork, and the future public
# wrap pages (`/explore`, `/u/{username}`). Personal dashboard/API/cards stay protected
# whenever BASIC_AUTH_USERNAME and BASIC_AUTH_PASSWORD are both defined.
PUBLIC_PATHS = {"/healthz", "/health", "/explore", "/u"}
PUBLIC_PREFIXES = ("/static/", "/media/", "/u/")


def is_public_path(path: str) -> bool:
    return path in PUBLIC_PATHS or path.startswith(PUBLIC_PREFIXES)


def _unauthorized() -> Response:
    return Response(
        content="Authentication required",
        status_code=401,
        media_type="text/plain",
        headers={"WWW-Authenticate": 'Basic realm="Rewind", charset="UTF-8"'},
    )


class BasicAuthMiddleware(BaseHTTPMiddleware):
    """Optional HTTP Basic Auth. Enabled only when both env vars are non-empty."""

    async def dispatch(self, request: Request, call_next: RequestResponseEndpoint) -> Response:
        settings = get_settings()
        username = (settings.basic_auth_username or "").strip()
        password = settings.basic_auth_password or ""
        if not username or not password or is_public_path(request.url.path):
            return await call_next(request)

        scheme, _, credentials = request.headers.get("authorization", "").partition(" ")
        if scheme.lower() != "basic" or not credentials:
            return _unauthorized()
        try:
            decoded = base64.b64decode(credentials.strip(), validate=True).decode("utf-8")
        except (binascii.Error, UnicodeDecodeError, ValueError):
            return _unauthorized()
        provided_username, separator, provided_password = decoded.partition(":")
        if not separator:
            return _unauthorized()
        user_ok = secrets.compare_digest(
            provided_username.encode("utf-8"), username.encode("utf-8")
        )
        password_ok = secrets.compare_digest(
            provided_password.encode("utf-8"), password.encode("utf-8")
        )
        if not (user_ok and password_ok):
            return _unauthorized()
        return await call_next(request)
