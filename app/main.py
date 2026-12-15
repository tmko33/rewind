from __future__ import annotations

from pathlib import Path

from fastapi import FastAPI
from fastapi.staticfiles import StaticFiles
from starlette.responses import Response
from starlette.types import Scope

from app import __version__
from app.config import get_settings
from app.web.auth import BasicAuthMiddleware
from app.web.routes import router

WEB_DIR = Path(__file__).resolve().parent / "web"
STATIC_DIR = WEB_DIR / "static"


class CachedStaticFiles(StaticFiles):
    """Static assets with explicit browser caching (fonts/artwork 7 days, CSS/JS 1 hour)."""

    async def get_response(self, path: str, scope: Scope) -> Response:
        response = await super().get_response(path, scope)
        if response.status_code == 200:
            long_lived = path.replace("\\", "/").startswith(("fonts/", "img/"))
            response.headers.setdefault(
                "Cache-Control",
                "public, max-age=604800" if long_lived else "public, max-age=3600",
            )
        return response


def create_app() -> FastAPI:
    settings = get_settings()
    settings.images_dir.mkdir(parents=True, exist_ok=True)
    application = FastAPI(
        title=settings.app_name,
        version=__version__,
        description="A self-hosted, open-source listening history dashboard.",
    )
    application.mount("/static", CachedStaticFiles(directory=STATIC_DIR), name="static")
    # /media is a route in the router: local cache first, then media_blobs in Postgres.
    application.add_middleware(BasicAuthMiddleware)
    application.include_router(router)
    return application


app = create_app()
